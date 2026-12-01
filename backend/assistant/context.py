"""Deterministic context handed to the intent model with every request.

The model is good at language and poor at calendar arithmetic, so every date
it might need ("last week", "tomorrow", "on Friday") is resolved here and
passed in. A compact owner profile (default currency, recent activity, active
titles) lets it resolve "change that to 300" or "pause my water reminder"
without asking.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import desc
from sqlalchemy.orm import Session

from public_models import (
    LedgerEntry,
    Note,
    NutritionLog,
    Reminder,
    TrackedGoal,
    WorkLog,
)

UTC = timezone.utc
RECENT_ACTIVITY_WINDOW = timedelta(minutes=30)
RECENT_ACTIVITY_LIMIT = 3
TITLE_LIMIT = 5

# Timezones whose users overwhelmingly mean INR when they omit a currency.
_INR_TIMEZONES = {"Asia/Kolkata", "Asia/Calcutta"}


def _week_bounds(day: date) -> tuple[date, date]:
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def _month_bounds(day: date) -> tuple[date, date]:
    start = day.replace(day=1)
    next_month = (start + timedelta(days=32)).replace(day=1)
    return start, next_month - timedelta(days=1)


def build_time_context(now_utc: datetime, timezone_name: str) -> dict[str, Any]:
    try:
        zone = ZoneInfo(timezone_name)
    except Exception:
        zone = ZoneInfo("UTC")
        timezone_name = "UTC"
    local = now_utc.astimezone(zone)
    today = local.date()
    this_week = _week_bounds(today)
    last_week = _week_bounds(today - timedelta(days=7))
    this_month = _month_bounds(today)
    last_month = _month_bounds(this_month[0] - timedelta(days=1))
    upcoming = {}
    for offset in range(1, 8):
        day = today + timedelta(days=offset)
        upcoming[day.strftime("%A").lower()] = day.isoformat()

    def span(bounds: tuple[date, date]) -> list[str]:
        return [bounds[0].isoformat(), bounds[1].isoformat()]

    return {
        "current_utc": now_utc.astimezone(UTC).isoformat(timespec="seconds"),
        "timezone": timezone_name,
        "local_now": local.strftime("%Y-%m-%dT%H:%M"),
        "weekday": local.strftime("%A"),
        "today": today.isoformat(),
        "yesterday": (today - timedelta(days=1)).isoformat(),
        "tomorrow": (today + timedelta(days=1)).isoformat(),
        "this_week": span(this_week),
        "last_week": span(last_week),
        "this_month": span(this_month),
        "last_month": span(last_month),
        "next_weekday_dates": upcoming,
    }


def _clip(value: object, limit: int = 60) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _money(amount_minor: int, currency: str) -> str:
    major = Decimal(amount_minor) / Decimal(100)
    shown = f"{major:.2f}".rstrip("0").rstrip(".")
    return f"{shown} {currency}"


def _recent_activity(
    session: Session, owner_id: int, now_utc: datetime
) -> list[dict[str, Any]]:
    cutoff = now_utc - RECENT_ACTIVITY_WINDOW
    found: list[tuple[datetime, dict[str, Any]]] = []

    def collect(model, record_type: str, describe) -> None:
        rows = (
            session.query(model)
            .filter(model.owner_id == owner_id, model.updated_at >= cutoff)
            .order_by(desc(model.updated_at))
            .limit(RECENT_ACTIVITY_LIMIT)
            .all()
        )
        for row in rows:
            stamp = row.updated_at
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=UTC)
            found.append(
                (
                    stamp,
                    {
                        "record_type": record_type,
                        "summary": describe(row),
                        "minutes_ago": max(0, int((now_utc - stamp).seconds // 60)),
                    },
                )
            )

    collect(
        LedgerEntry,
        "ledger_entry",
        lambda r: f"{r.direction} {_money(r.amount_minor, r.currency)} "
        f"{_clip(r.description, 40)}",
    )
    collect(WorkLog, "work_log", lambda r: _clip(r.cleaned_text or r.original_text))
    collect(Note, "note", lambda r: _clip(r.title or r.body))
    collect(Reminder, "reminder", lambda r: _clip(r.title))
    collect(NutritionLog, "nutrition_log", lambda r: _clip(r.original_text))
    collect(TrackedGoal, "goal", lambda r: _clip(r.title))
    found.sort(key=lambda item: item[0], reverse=True)
    return [entry for _, entry in found[:RECENT_ACTIVITY_LIMIT]]


def _default_currency(
    session: Session, owner_id: int, timezone_name: str
) -> str | None:
    rows = (
        session.query(LedgerEntry.currency)
        .filter(LedgerEntry.owner_id == owner_id)
        .order_by(desc(LedgerEntry.transaction_at_utc))
        .limit(50)
        .all()
    )
    if rows:
        return Counter(currency for (currency,) in rows).most_common(1)[0][0]
    if timezone_name in _INR_TIMEZONES:
        return "INR"
    return None


def build_owner_context(
    session: Session,
    owner_id: int,
    *,
    now_utc: datetime,
    timezone_name: str,
) -> dict[str, Any]:
    reminders = [
        _clip(title, 50)
        for (title,) in session.query(Reminder.title)
        .filter(Reminder.owner_id == owner_id, Reminder.enabled.is_(True))
        .order_by(desc(Reminder.updated_at))
        .limit(TITLE_LIMIT)
        .all()
    ]
    goals = [
        _clip(title, 50)
        for (title,) in session.query(TrackedGoal.title)
        .filter(TrackedGoal.owner_id == owner_id, TrackedGoal.status == "active")
        .order_by(desc(TrackedGoal.updated_at))
        .limit(TITLE_LIMIT)
        .all()
    ]
    categories = Counter(
        category
        for (category,) in session.query(LedgerEntry.category)
        .filter(
            LedgerEntry.owner_id == owner_id,
            LedgerEntry.category.isnot(None),
        )
        .order_by(desc(LedgerEntry.transaction_at_utc))
        .limit(100)
        .all()
    )
    profile: dict[str, Any] = {
        "default_currency": _default_currency(session, owner_id, timezone_name),
        "recent_activity": _recent_activity(session, owner_id, now_utc),
        "active_reminders": reminders,
        "active_goals": goals,
        "expense_categories": [name for name, _ in categories.most_common(6)],
    }
    # Drop empty entries so the prompt stays small.
    return {key: value for key, value in profile.items() if value}
