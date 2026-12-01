"""Read-only listing and summary queries over the owner's records."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo


from abuse_controls import QuotaService
from assistant.schemas import (
    ListRecordsAction,
    QueryAction,
)
from domain.services import DomainServices
from public_models import (
    Note,
)
from assistant.types import (
    UTC,
)


class RetrievalMixin:
    def _list_records(
        self,
        service: DomainServices,
        owner_id: int,
        action: ListRecordsAction,
    ) -> str:
        QuotaService(service.session).require(
            owner_id,
            "summaries",
            limit=self.daily_summary_limit,
        )
        renderer = {
            "work_log": self._list_work_logs,
            "note": self._list_notes,
            "reminder": self._list_reminders,
            "ledger_entry": self._list_ledger_entries,
            "nutrition_log": self._list_nutrition_logs,
            "goal": self._list_goals,
        }[action.record_type]
        heading, lines = renderer(service, owner_id, action)
        if not lines:
            return f"No {heading} matched that."
        return "\n".join([f"{heading.capitalize()}:", *lines])

    @staticmethod
    def _clip(value: object, limit: int = 140) -> str:
        normalized = " ".join(str(value or "").split())
        if len(normalized) > limit:
            normalized = normalized[: limit - 1] + "…"
        return escape(normalized)

    def _list_work_logs(self, service, owner_id, action):
        rows = service.list_work_logs(
            owner_id,
            start_date=action.start_date,
            end_date=action.end_date,
            tag=action.tag,
            search=action.search,
            limit=action.limit,
        )
        return "work logs", [
            f"• #{row.public_id} · {row.user_local_date} — "
            f"{self._clip(row.original_text)}"
            for row in rows
        ]

    def _list_notes(self, service, owner_id, action):
        rows = service.list_notes(
            owner_id,
            search=action.search,
            tag=action.tag,
            pinned=True if action.status == "pinned" else None,
            start_date=action.start_date,
            end_date=action.end_date,
            timezone_name=action.timezone,
            limit=action.limit,
        )
        zone = ZoneInfo(action.timezone)

        def local_created_date(row: Note) -> date:
            created_at = row.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=UTC)
            return created_at.astimezone(zone).date()

        return "notes", [
            f"• #{row.public_id} · {local_created_date(row)} "
            f"{'📌 ' if row.pinned else ''}"
            f"{self._clip(row.title, 60)} — {self._clip(row.body, 110)}"
            for row in rows
        ]

    def _list_reminders(self, service, owner_id, action):
        enabled = {"enabled": True, "active": True, "paused": False, "disabled": False}
        rows = service.list_reminders(
            owner_id,
            enabled=enabled.get(action.status or ""),
            limit=action.limit,
        )
        lines = []
        for row in rows:
            when = (
                row.next_run_at_utc.astimezone(ZoneInfo(row.timezone)).strftime(
                    "%Y-%m-%d %H:%M"
                )
                if row.next_run_at_utc is not None
                else "not scheduled"
            )
            state = "" if row.enabled else " (paused)"
            lines.append(
                f"• #{row.id} {self._clip(row.title, 70)} — "
                f"{row.schedule_type}, next {when} {row.timezone}{state}"
            )
        return "reminders", lines

    def _list_ledger_entries(self, service, owner_id, action):
        rows = service.list_ledger_entries(
            owner_id,
            start_date=action.start_date,
            end_date=action.end_date,
            search=action.search,
            limit=action.limit,
        )
        return "ledger entries", [
            f"• #{row.public_id} · {row.user_local_date} — {row.direction} "
            f"{row.currency} {self._major_amount(row.amount_minor, row.currency)}"
            f" — {self._clip(row.description, 90)}"
            for row in rows
        ]

    def _list_nutrition_logs(self, service, owner_id, action):
        status = action.status if action.status in {"draft", "confirmed"} else None
        rows = service.list_nutrition_logs(
            owner_id,
            start_date=action.start_date,
            end_date=action.end_date,
            status=status,
            limit=action.limit,
        )
        return "food logs", [
            f"• #{row.public_id} · {row.user_local_date} [{row.status}] "
            f"{self._clip(row.meal_name or row.original_text, 90)} — "
            f"approximately {row.total_calories} kcal, "
            f"{row.total_protein_grams} g protein"
            for row in rows
        ]

    def _list_goals(self, service, owner_id, action):
        status = (
            action.status
            if action.status in {"active", "paused", "completed"}
            else None
        )
        rows = service.list_goals(owner_id, status=status, limit=action.limit)
        lines = []
        for row in rows:
            progress = (
                f" — {self._display_decimal(row.current_value)}/"
                f"{self._display_decimal(row.target_value)} {row.unit or ''}".rstrip()
                if row.target_value is not None
                else ""
            )
            lines.append(
                f"• #{row.id} {self._clip(row.title, 80)} " f"[{row.status}]{progress}"
            )
        return "goals", lines

    def _query(
        self,
        service: DomainServices,
        owner_id: int,
        action: QueryAction,
    ) -> str:
        QuotaService(service.session).require(
            owner_id,
            "summaries",
            limit=self.daily_summary_limit,
        )
        now_utc = self.clock().astimezone(UTC)
        today = now_utc.astimezone(ZoneInfo(action.timezone)).date()
        rolling_start = (
            now_utc - timedelta(hours=action.lookback_hours)
            if action.lookback_hours is not None
            else None
        )
        if action.query_type in {"today", "week", "work"}:
            if action.query_type == "today":
                start = end = today
                period = "today"
            elif action.query_type == "week":
                start = action.start_date or today - timedelta(days=today.weekday())
                end = action.end_date or today
                period = (
                    "this week"
                    if action.start_date is None and action.end_date is None
                    else f"{start.isoformat()} to {end.isoformat()}"
                )
            else:
                start = action.start_date or today
                end = action.end_date or today
                period = (
                    f"the last {action.lookback_hours} hours"
                    if rolling_start is not None
                    else f"{start.isoformat()} to {end.isoformat()}"
                )
            rows = service.list_work_logs(
                owner_id,
                start_date=None if rolling_start else start,
                end_date=None if rolling_start else end,
                start_at_utc=rolling_start,
                end_at_utc=now_utc if rolling_start else None,
                limit=50,
            )
            return (
                f"No work logged for {period}."
                if not rows
                else f"Work for {period}: "
                + "; ".join(escape(row.original_text[:120]) for row in rows)
            )
        if action.query_type == "notes":
            start = action.start_date or today
            end = action.end_date or today
            period = (
                f"the last {action.lookback_hours} hours"
                if rolling_start is not None
                else f"{start.isoformat()} to {end.isoformat()}"
            )
            rows = service.list_notes(
                owner_id,
                start_date=None if rolling_start else start,
                end_date=None if rolling_start else end,
                timezone_name=action.timezone,
                start_at_utc=rolling_start,
                end_at_utc=now_utc if rolling_start else None,
                limit=50,
            )
            return (
                f"No notes saved for {period}."
                if not rows
                else f"Notes for {period}: "
                + "; ".join(
                    f"{escape(row.title[:60])}: {escape(row.body[:120])}"
                    for row in rows
                )
            )
        if action.query_type == "spending":
            start = action.start_date or today.replace(day=1)
            end = action.end_date or today
            if end < start:
                return "The requested spending period is invalid."
            analysis = service.analyze_expenses(
                owner_id,
                start_date=start,
                end_date=end,
                search=action.search,
            )
            period = (
                "this month"
                if start == today.replace(day=1) and end == today
                else f"{start.isoformat()} to {end.isoformat()}"
            )
            if not analysis["entries"]:
                matching = (
                    f" matching “{escape(action.search)}”" if action.search else ""
                )
                return f"No expenses recorded for {period}{matching}."
            if action.ranking:
                label = "Most" if action.ranking == "highest" else "Least"
                lines = []
                currencies = sorted({row["currency"] for row in analysis["categories"]})
                for currency in currencies:
                    candidates = [
                        row
                        for row in analysis["categories"]
                        if row["currency"] == currency
                    ]
                    selected = (
                        max(candidates, key=lambda row: row["amount_minor"])
                        if action.ranking == "highest"
                        else min(candidates, key=lambda row: row["amount_minor"])
                    )
                    lines.append(
                        f"{escape(selected['category'])}: {currency} "
                        f"{self._major_amount(selected['amount_minor'], currency)} "
                        f"across {selected['count']} expense"
                        f"{'s' if selected['count'] != 1 else ''}"
                    )
                return f"{label} spending category for {period}: " + "; ".join(lines)
            if action.search:
                return (
                    f"Spending matching “{escape(action.search)}” for {period}: "
                    + "; ".join(
                        f"{row['currency']} "
                        f"{self._major_amount(row['amount_minor'], row['currency'])} "
                        f"across {row['count']} expense"
                        f"{'s' if row['count'] != 1 else ''}"
                        for row in analysis["totals"]
                    )
                )
            totals = service.summarize_ledger(
                owner_id,
                start_date=start,
                end_date=end,
            )
            return f"Ledger summary for {period}: " + "; ".join(
                f"{row['currency']} expenses "
                f"{self._major_amount(row['expense_minor'], row['currency'])}, "
                f"income {self._major_amount(row['income_minor'], row['currency'])}"
                for row in totals
            )
        if action.query_type in {"nutrition", "nutrition_advice"}:
            start = action.start_date or today
            end = action.end_date or today
            period = (
                f"the last {action.lookback_hours} hours"
                if rolling_start is not None
                else (
                    "today"
                    if start == today and end == today
                    else f"{start.isoformat()} to {end.isoformat()}"
                )
            )
            meals = service.list_nutrition_logs(
                owner_id,
                start_date=None if rolling_start else start,
                end_date=None if rolling_start else end,
                start_at_utc=rolling_start,
                end_at_utc=now_utc if rolling_start else None,
                status="confirmed",
                limit=100,
            )
            if not meals:
                return f"No confirmed food logs for {period}."
            calories = sum(
                (meal.total_calories for meal in meals),
                Decimal("0"),
            )
            protein = sum(
                (meal.total_protein_grams for meal in meals),
                Decimal("0"),
            )
            lines = [f"Confirmed food for {period}:"]
            for meal in reversed(meals):
                label = meal.meal_name or meal.original_text
                lines.append(
                    f"• {escape(label[:160])}: approximately "
                    f"{meal.total_calories} kcal, "
                    f"{meal.total_protein_grams} g protein"
                )
            lines.append(
                f"Total: approximately {calories} kcal and {protein} g protein "
                f"across {len(meals)} meal{'s' if len(meals) != 1 else ''}."
            )
            if action.query_type == "nutrition_advice":
                days = (
                    Decimal(action.lookback_hours) / Decimal("24")
                    if action.lookback_hours is not None
                    else Decimal((end - start).days + 1)
                )
                daily_calories = calories / days
                daily_protein = protein / days
                preferences = service.get_nutrition_preferences(owner_id)
                suggestions = [
                    "Keep portions and drinks in the log so the comparison is complete."
                ]
                if preferences.protein_target_grams is not None:
                    if daily_protein < preferences.protein_target_grams * Decimal(
                        "0.85"
                    ):
                        suggestions.append(
                            "Your logged protein averaged approximately "
                            f"{daily_protein.quantize(Decimal('0.1'))} g/day versus "
                            f"your {preferences.protein_target_grams} g target; "
                            "consider adding a protein-rich item to meals."
                        )
                    else:
                        suggestions.append(
                            "Your logged protein is close to or above your saved "
                            "target; "
                            "focus on consistency and variety."
                        )
                else:
                    suggestions.append(
                        "Set a protein target in Settings if you want a "
                        "target-based comparison."
                    )
                if preferences.calorie_target is not None and (
                    daily_calories < preferences.calorie_target * Decimal("0.70")
                    or daily_calories > preferences.calorie_target * Decimal("1.30")
                ):
                    suggestions.append(
                        "Logged calories differ substantially from your saved target; "
                        "first check for missing meals or portion errors before "
                        "changing intake."
                    )
                suggestions.append(
                    "Aim for a varied mix of vegetables or fruit, fibre-rich foods, "
                    "and hydration where those are not already covered."
                )
                lines.append("Suggestions based on those logs:")
                lines.extend(f"• {escape(value)}" for value in suggestions)
                lines.append(
                    "These are general logging and meal-balance suggestions, "
                    "not medical advice."
                )
            return "\n".join(lines)
        goals = service.list_goals(owner_id, status="active", limit=20)
        return (
            "No active goals."
            if not goals
            else "Active goals: "
            + "; ".join(f"#{row.id} {escape(row.title[:100])}" for row in goals)
        )

    @staticmethod
    def _major_amount(amount_minor: int, currency: str) -> str:
        """Render integer minor units as a fixed-precision major amount."""
        from domain.schemas import (
            THREE_DECIMAL_CURRENCIES,
            ZERO_DECIMAL_CURRENCIES,
        )

        digits = (
            0
            if currency in ZERO_DECIMAL_CURRENCIES
            else 3 if currency in THREE_DECIMAL_CURRENCIES else 2
        )
        major = Decimal(amount_minor) / (Decimal(10) ** digits)
        return f"{major.quantize(Decimal(1).scaleb(-digits)):f}"

    @staticmethod
    def _display_decimal(value: Decimal) -> str:
        rendered = format(value, "f")
        if "." in rendered:
            rendered = rendered.rstrip("0").rstrip(".")
        return rendered or "0"
