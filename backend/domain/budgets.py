"""Monthly category budgets and the alerts they drive."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from domain.errors import DomainError, RecordNotFound
from domain.services import DomainServices, amount_to_minor
from public_models import Budget, LedgerEntry

UTC = timezone.utc
ALERT_THRESHOLDS = (Decimal("0.8"), Decimal("1"))
MAX_BUDGETS = 30


@dataclass(frozen=True)
class BudgetProgress:
    id: int
    category: str
    currency: str
    limit_minor: int
    spent_minor: int

    @property
    def ratio(self) -> Decimal:
        return Decimal(self.spent_minor) / Decimal(self.limit_minor)

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "category": self.category,
            "currency": self.currency,
            "limit_minor": self.limit_minor,
            "spent_minor": self.spent_minor,
            "percent": int((self.ratio * 100).to_integral_value()),
        }


def format_minor(amount_minor: int, currency: str) -> str:
    from domain.schemas import THREE_DECIMAL_CURRENCIES, ZERO_DECIMAL_CURRENCIES

    places = (
        0
        if currency in ZERO_DECIMAL_CURRENCIES
        else 3 if currency in THREE_DECIMAL_CURRENCIES else 2
    )
    major = Decimal(amount_minor) / (Decimal(10) ** places)
    shown = f"{major:,.{places}f}"
    if places:
        shown = shown.rstrip("0").rstrip(".")
    symbol = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}.get(currency)
    return f"{symbol}{shown}" if symbol else f"{shown} {currency}"


def format_budget_alert(progress: "BudgetProgress") -> str:
    limit = format_minor(progress.limit_minor, progress.currency)
    spent = format_minor(progress.spent_minor, progress.currency)
    if progress.ratio >= 1:
        return (
            f"🚨 <b>{progress.category.title()} budget exceeded</b>: {spent} of "
            f"{limit} spent this month."
        )
    percent = int((progress.ratio * 100).to_integral_value())
    return (
        f"⚠️ {percent}% of your {limit} <b>{progress.category}</b> budget used "
        "this month."
    )


def progress_bar(ratio: Decimal, width: int = 10) -> str:
    filled = min(width, int((ratio * width).to_integral_value()))
    return "▓" * filled + "░" * (width - filled)


def format_budget_overview(items: list[BudgetProgress]) -> str:
    """Telegram HTML for the month's budgets, most-used first."""
    from html import escape

    if not items:
        return (
            "🎯 <b>No budgets yet.</b>\n\n"
            "Set one with <code>/budget food 3000</code>, or just say "
            "<i>set food budget to 3000</i>. I'll warn you at 80% and 100%."
        )
    lines = ["🎯 <b>Budgets this month</b>", ""]
    for item in sorted(items, key=lambda entry: entry.ratio, reverse=True):
        icon = (
            "🚨" if item.ratio >= 1 else "⚠️" if item.ratio >= Decimal("0.8") else "✅"
        )
        spent = format_minor(item.spent_minor, item.currency)
        limit = format_minor(item.limit_minor, item.currency)
        lines.append(
            f"{icon} <b>{escape(item.category.title())}</b> "
            f"{progress_bar(item.ratio)} {item.as_dict()['percent']}%\n"
            f"      {spent} of {limit}"
        )
    lines.append("")
    lines.append(
        "Change: <code>/budget food 4000</code> · "
        "Remove: <code>/budget food off</code>"
    )
    return "\n".join(lines)


def budget_warning_for(session: Session, row: LedgerEntry) -> str:
    """Alert text to append after saving ``row``, or an empty string.

    Shared by every expense capture path (instant, assistant and slash
    command) so a crossed budget threshold is reported exactly once, on the
    expense that crossed it.
    """
    if row.direction != "expense" or not row.category:
        return ""
    progress = BudgetService(session).alert_after_expense(
        row.owner_id,
        category=row.category,
        currency=row.currency,
        amount_minor=int(row.amount_minor),
    )
    return f"\n\n{format_budget_alert(progress)}" if progress else ""


def normalize_category(value: str) -> str:
    category = " ".join(value.strip().lower().split())
    if not category or len(category) > 64:
        raise DomainError("Use a category name between 1 and 64 characters.")
    return category


def _month_bounds_utc(today: date, timezone_name: str) -> tuple[datetime, datetime]:
    zone = ZoneInfo(timezone_name)
    start = today.replace(day=1)
    next_month = (start + timedelta(days=32)).replace(day=1)
    return (
        datetime.combine(start, time.min, tzinfo=zone).astimezone(UTC),
        datetime.combine(next_month, time.min, tzinfo=zone).astimezone(UTC),
    )


class BudgetService:
    def __init__(self, session: Session):
        self.session = session

    def _timezone(self, owner_id: int) -> str:
        return DomainServices(self.session).get_schedule_preferences(owner_id)[
            "timezone"
        ]

    def set_budget(
        self, owner_id: int, category: str, amount: Decimal, currency: str
    ) -> Budget:
        category = normalize_category(category)
        from domain.schemas import SUPPORTED_CURRENCIES

        currency = currency.strip().upper()
        if currency not in SUPPORTED_CURRENCIES:
            raise DomainError("Use a three-letter currency code such as INR.")
        if amount <= 0:
            raise DomainError("A budget must be greater than zero.")
        limit_minor = amount_to_minor(amount, currency)
        row = (
            self.session.query(Budget)
            .filter(
                Budget.owner_id == owner_id,
                Budget.category == category,
                Budget.currency == currency,
            )
            .one_or_none()
        )
        if row is None:
            count = (
                self.session.query(func.count(Budget.id))
                .filter(Budget.owner_id == owner_id)
                .scalar()
            )
            if count >= MAX_BUDGETS:
                raise DomainError(f"You can keep up to {MAX_BUDGETS} budgets.")
            row = Budget(
                owner_id=owner_id,
                category=category,
                currency=currency,
                monthly_limit_minor=limit_minor,
            )
            self.session.add(row)
        else:
            row.monthly_limit_minor = limit_minor
            row.version = (row.version or 1) + 1
        self.session.flush()
        return row

    def delete_budget(self, owner_id: int, budget_id: int) -> None:
        deleted = (
            self.session.query(Budget)
            .filter(Budget.owner_id == owner_id, Budget.id == budget_id)
            .delete(synchronize_session=False)
        )
        if not deleted:
            raise RecordNotFound("Budget not found.")

    def delete_budget_by_category(self, owner_id: int, category: str) -> int:
        return (
            self.session.query(Budget)
            .filter(
                Budget.owner_id == owner_id,
                Budget.category == normalize_category(category),
            )
            .delete(synchronize_session=False)
        )

    def progress(
        self, owner_id: int, *, now: datetime | None = None
    ) -> list[BudgetProgress]:
        budgets = (
            self.session.query(Budget)
            .filter(Budget.owner_id == owner_id)
            .order_by(Budget.category)
            .all()
        )
        if not budgets:
            return []
        timezone_name = self._timezone(owner_id)
        today = (now or datetime.now(UTC)).astimezone(ZoneInfo(timezone_name)).date()
        start, end = _month_bounds_utc(today, timezone_name)
        spent = dict(
            (
                (category, currency),
                int(total or 0),
            )
            for category, currency, total in self.session.query(
                LedgerEntry.category,
                LedgerEntry.currency,
                func.sum(LedgerEntry.amount_minor),
            )
            .filter(
                LedgerEntry.owner_id == owner_id,
                LedgerEntry.direction == "expense",
                LedgerEntry.transaction_at_utc >= start,
                LedgerEntry.transaction_at_utc < end,
            )
            .group_by(LedgerEntry.category, LedgerEntry.currency)
            .all()
        )
        return [
            BudgetProgress(
                id=row.id,
                category=row.category,
                currency=row.currency,
                limit_minor=int(row.monthly_limit_minor),
                spent_minor=spent.get((row.category, row.currency), 0),
            )
            for row in budgets
        ]

    def alert_after_expense(
        self,
        owner_id: int,
        *,
        category: str | None,
        currency: str,
        amount_minor: int,
        now: datetime | None = None,
    ) -> BudgetProgress | None:
        """Return progress when this expense crossed 80% or 100% of a budget."""
        if not category:
            return None
        match = next(
            (
                item
                for item in self.progress(owner_id, now=now)
                if item.category == category.lower() and item.currency == currency
            ),
            None,
        )
        if match is None:
            return None
        before = Decimal(match.spent_minor - amount_minor) / Decimal(match.limit_minor)
        after = match.ratio
        crossed = any(before < limit <= after for limit in ALERT_THRESHOLDS)
        return match if crossed else None
