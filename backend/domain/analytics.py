"""Operator-only usage report: growth, activity, AI spend and feedback.

Counts only. No record content leaves this module except feedback text, which
users write specifically for the operator.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from public_models import (
    AgentRun,
    LedgerEntry,
    Note,
    NutritionLog,
    PublicUser,
    RateLimitBucket,
    Reminder,
    UserFeedback,
    WorkLog,
)

UTC = timezone.utc
WINDOWS = (1, 7, 30)
ACTIVITY_MODELS = {
    "ai_turns": AgentRun,
    "expenses_and_income": LedgerEntry,
    "work_logs": WorkLog,
    "notes": Note,
    "meals": NutritionLog,
    "reminders": Reminder,
}


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def usage_report(session: Session, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    since = {days: now - timedelta(days=days) for days in WINDOWS}
    oldest = since[max(WINDOWS)]

    created = [
        _aware(value)
        for (value,) in session.query(PublicUser.created_at).filter(
            PublicUser.created_at >= oldest
        )
    ]
    total_users = int(session.query(func.count(PublicUser.id)).scalar() or 0)

    last_seen: dict[int, datetime] = {}
    records_7d: dict[str, int] = {}
    for label, model in ACTIVITY_MODELS.items():
        for owner_id, latest in (
            session.query(model.owner_id, func.max(model.created_at))
            .filter(model.created_at >= oldest)
            .group_by(model.owner_id)
        ):
            latest = _aware(latest)
            if owner_id not in last_seen or latest > last_seen[owner_id]:
                last_seen[owner_id] = latest
        records_7d[label] = int(
            session.query(func.count(model.id))
            .filter(model.created_at >= since[7])
            .scalar()
            or 0
        )

    sources: Counter[str] = Counter()
    for (preferences,) in session.query(PublicUser.preferences).filter(
        PublicUser.created_at >= oldest
    ):
        sources[(preferences or {}).get("acquisition_source", "unknown")] += 1

    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    ai_today = (
        session.query(func.coalesce(func.sum(RateLimitBucket.request_count), 0))
        .filter(
            RateLimitBucket.subject_key == "global",
            RateLimitBucket.scope == "ai_classifications",
            RateLimitBucket.window_start >= today_start,
        )
        .scalar()
    )
    feedback = (
        session.query(UserFeedback)
        .filter(UserFeedback.created_at >= since[7])
        .order_by(UserFeedback.created_at.desc())
        .limit(5)
        .all()
    )
    feedback_7d = int(
        session.query(func.count(UserFeedback.id))
        .filter(UserFeedback.created_at >= since[7])
        .scalar()
        or 0
    )
    return {
        "generated_at": now.isoformat(),
        "users_total": total_users,
        "new_users": {
            f"{days}d": sum(1 for value in created if value and value >= since[days])
            for days in WINDOWS
        },
        "active_users": {
            f"{days}d": sum(1 for value in last_seen.values() if value >= since[days])
            for days in WINDOWS
        },
        "ai_turns_today": int(ai_today or 0),
        "records_7d": records_7d,
        "sources_30d": dict(sources.most_common(8)),
        "feedback_7d": feedback_7d,
        "recent_feedback": [row.message for row in feedback],
    }


def format_usage_report(report: dict[str, Any], *, global_ai_limit: int) -> str:
    new, active = report["new_users"], report["active_users"]
    records = report["records_7d"]
    sources = (
        " · ".join(
            f"{escape(name)} {count}" for name, count in report["sources_30d"].items()
        )
        or "none yet"
    )
    lines = [
        "📈 <b>PR-Agent usage</b>",
        "",
        f"👥 Users: <b>{report['users_total']}</b> · new "
        f"{new['1d']} today / {new['7d']} week / {new['30d']} month",
        f"🔥 Active: {active['1d']} today / {active['7d']} week / "
        f"{active['30d']} month",
        f"🤖 AI turns today: {report['ai_turns_today']} of {global_ai_limit}",
        "",
        "<b>Last 7 days</b>",
        f"💸 {records['expenses_and_income']} money · 📝 {records['work_logs']} logs · "
        f"🗒 {records['notes']} notes",
        f"⏰ {records['reminders']} reminders · 🍽 {records['meals']} meals · "
        f"🤖 {records['ai_turns']} AI turns",
        "",
        f"📣 <b>New users by source (30 days)</b>\n{sources}",
        "",
        f"💬 <b>Feedback (7 days): {report['feedback_7d']}</b>",
    ]
    for message in report["recent_feedback"][:3]:
        preview = message if len(message) <= 160 else message[:157] + "…"
        lines.append(f"• {escape(preview)}")
    return "\n".join(lines)
