"""Read-only aggregates for the Mini App home dashboard.

One request returns everything the home screen draws, so the dashboard opens
with a single round trip on a cold free-tier instance. Every query is scoped to
the owner and bounded by date, so cost stays flat as history grows.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from assistant.context import _default_currency
from domain.budgets import BudgetService
from domain.services import DomainServices
from public_models import (
    LedgerEntry,
    Note,
    NutritionLog,
    Reminder,
    TrackedGoal,
    WorkLog,
)

UTC = timezone.utc
WINDOW_DAYS = 14
STREAK_LOOKBACK_DAYS = 120
TOP_CATEGORIES = 6


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


def _previous_month_same_period(today: date) -> tuple[date, date]:
    """First day of last month up to the same day-of-month (clamped)."""
    first_this = today.replace(day=1)
    last_prev = first_this - timedelta(days=1)
    first_prev = last_prev.replace(day=1)
    return first_prev, min(last_prev, first_prev + timedelta(days=today.day - 1))


def current_streak(active_days: set[date], today: date) -> int:
    """Consecutive active days ending today, or yesterday if today is empty."""
    day = today if today in active_days else today - timedelta(days=1)
    streak = 0
    while day in active_days:
        streak += 1
        day -= timedelta(days=1)
    return streak


class InsightsService:
    def __init__(self, session: Session):
        self.session = session

    def overview(self, owner_id: int, *, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        timezone_name = DomainServices(self.session).get_schedule_preferences(owner_id)[
            "timezone"
        ]
        today = now.astimezone(ZoneInfo(timezone_name)).date()
        currency = _default_currency(self.session, owner_id, timezone_name) or "INR"
        return {
            "today": today.isoformat(),
            "timezone": timezone_name,
            "currency": currency,
            "spending": self._spending(owner_id, today, currency),
            "activity": self._activity(owner_id, today),
            "nutrition": self._nutrition(owner_id, today),
            "budgets": [
                item.as_dict()
                for item in BudgetService(self.session).progress(owner_id, now=now)
            ],
            "upcoming_reminders": self._upcoming_reminders(owner_id, now),
            "goals": self._goals(owner_id),
        }

    def _expense_query(self, owner_id: int, currency: str, start: date, end: date):
        return self.session.query(LedgerEntry).filter(
            LedgerEntry.owner_id == owner_id,
            LedgerEntry.currency == currency,
            LedgerEntry.user_local_date >= start,
            LedgerEntry.user_local_date <= end,
        )

    def _spending(self, owner_id: int, today: date, currency: str) -> dict[str, Any]:
        window_start = today - timedelta(days=WINDOW_DAYS - 1)
        month_start = today.replace(day=1)
        start = min(window_start, month_start)
        rows = (
            self._expense_query(owner_id, currency, start, today)
            .with_entities(
                LedgerEntry.user_local_date,
                LedgerEntry.direction,
                LedgerEntry.category,
                LedgerEntry.amount_minor,
            )
            .all()
        )
        daily = {day: 0 for day in _days(window_start, today)}
        by_category: dict[str, int] = {}
        month_expense = month_income = 0
        for local_date, direction, category, amount in rows:
            amount = int(amount)
            if direction == "expense" and local_date in daily:
                daily[local_date] += amount
            if local_date < month_start:
                continue
            if direction == "income":
                month_income += amount
                continue
            month_expense += amount
            key = (category or "other").lower()
            by_category[key] = by_category.get(key, 0) + amount

        ranked = sorted(by_category.items(), key=lambda item: item[1], reverse=True)
        top = ranked[:TOP_CATEGORIES]
        rest = sum(amount for _, amount in ranked[TOP_CATEGORIES:])
        if rest:
            top.append(("everything else", rest))

        prev_start, prev_end = _previous_month_same_period(today)
        previous = (
            self._expense_query(owner_id, currency, prev_start, prev_end)
            .filter(LedgerEntry.direction == "expense")
            .with_entities(func.coalesce(func.sum(LedgerEntry.amount_minor), 0))
            .scalar()
        )
        return {
            "currency": currency,
            "daily": [
                {"date": day.isoformat(), "amount_minor": amount}
                for day, amount in daily.items()
            ],
            "month_expense_minor": month_expense,
            "month_income_minor": month_income,
            "previous_month_same_period_minor": int(previous or 0),
            "month_by_category": [
                {"category": name, "amount_minor": amount} for name, amount in top
            ],
        }

    def _activity(self, owner_id: int, today: date) -> dict[str, Any]:
        window_start = today - timedelta(days=WINDOW_DAYS - 1)
        lookback = today - timedelta(days=STREAK_LOOKBACK_DAYS)
        work_by_day = dict(
            self.session.query(WorkLog.user_local_date, func.count(WorkLog.id))
            .filter(
                WorkLog.owner_id == owner_id,
                WorkLog.user_local_date >= window_start,
                WorkLog.user_local_date <= today,
            )
            .group_by(WorkLog.user_local_date)
            .all()
        )
        active: set[date] = set()
        for model, extra in (
            (WorkLog, ()),
            (LedgerEntry, ()),
            (NutritionLog, (NutritionLog.status.in_(("confirmed", "unestimated")),)),
        ):
            active.update(
                day
                for (day,) in self.session.query(model.user_local_date)
                .filter(
                    model.owner_id == owner_id,
                    model.user_local_date >= lookback,
                    model.user_local_date <= today,
                    *extra,
                )
                .distinct()
            )
        notes = (
            self.session.query(func.count(Note.id))
            .filter(Note.owner_id == owner_id)
            .scalar()
        )
        return {
            "streak_days": current_streak(active, today),
            "active_days_last_30": sum(
                1 for day in active if day > today - timedelta(days=30)
            ),
            "work_logs_daily": [
                {"date": day.isoformat(), "count": int(work_by_day.get(day, 0))}
                for day in _days(window_start, today)
            ],
            "notes_total": int(notes or 0),
        }

    def _nutrition(self, owner_id: int, today: date) -> dict[str, Any]:
        start = today - timedelta(days=6)
        rows = (
            self.session.query(
                NutritionLog.user_local_date,
                func.coalesce(func.sum(NutritionLog.total_calories), 0),
                func.coalesce(func.sum(NutritionLog.total_protein_grams), 0),
            )
            .filter(
                NutritionLog.owner_id == owner_id,
                NutritionLog.status == "confirmed",
                NutritionLog.user_local_date >= start,
                NutritionLog.user_local_date <= today,
            )
            .group_by(NutritionLog.user_local_date)
            .all()
        )
        totals = {day: (Decimal(cal), Decimal(pro)) for day, cal, pro in rows}
        preferences = DomainServices(self.session).get_nutrition_preferences(owner_id)
        today_calories, today_protein = totals.get(today, (Decimal(0), Decimal(0)))

        def number(value) -> float | None:
            return None if value is None else round(float(value), 1)

        return {
            "today_calories": number(today_calories),
            "today_protein_grams": number(today_protein),
            "calorie_target": number(preferences.calorie_target),
            "protein_target_grams": number(preferences.protein_target_grams),
            "daily_calories": [
                {
                    "date": day.isoformat(),
                    "calories": number(totals.get(day, (Decimal(0),))[0]),
                }
                for day in _days(start, today)
            ],
        }

    def _upcoming_reminders(self, owner_id: int, now: datetime) -> list[dict]:
        rows = (
            self.session.query(Reminder)
            .filter(
                Reminder.owner_id == owner_id,
                Reminder.enabled.is_(True),
                Reminder.next_run_at_utc.is_not(None),
                Reminder.next_run_at_utc >= now,
            )
            .order_by(Reminder.next_run_at_utc)
            .limit(3)
            .all()
        )
        return [
            {
                "id": row.id,
                "title": row.title,
                "next_run_at_utc": row.next_run_at_utc.isoformat(),
                "schedule_type": row.schedule_type,
            }
            for row in rows
        ]

    def _goals(self, owner_id: int) -> list[dict]:
        rows = (
            self.session.query(TrackedGoal)
            .filter(TrackedGoal.owner_id == owner_id, TrackedGoal.status == "active")
            .order_by(TrackedGoal.due_date.is_(None), TrackedGoal.due_date)
            .limit(5)
            .all()
        )
        result = []
        for row in rows:
            target = row.target_value
            current = row.current_value or 0
            percent = (
                min(100, int(Decimal(current) / Decimal(target) * 100))
                if target
                else None
            )
            result.append(
                {
                    "id": row.id,
                    "title": row.title,
                    "current_value": float(current),
                    "target_value": float(target) if target else None,
                    "unit": row.unit,
                    "due_date": row.due_date.isoformat() if row.due_date else None,
                    "percent": percent,
                }
            )
        return result
