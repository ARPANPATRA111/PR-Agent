"""Instant, model-free capture of common messages, with one-tap Undo.

Typed expenses and reminders with an unambiguous shape are saved directly:
no AI allowance is used and the reply arrives immediately. Every save carries
an Undo button instead of asking for confirmation first.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from assistant.context import _default_currency
from domain.budgets import (
    BudgetService,
    budget_warning_for,
    format_budget_overview,
    format_minor,
)
from domain.errors import DomainError, RecordNotFound
from domain.schemas import LedgerCreate, ReminderCreate, ReminderUpdate
from domain.services import DomainServices
from fast_paths import (
    BudgetCapture,
    LedgerCapture,
    ReminderCapture,
    guess_category,
    parse_budget,
    parse_ledger,
    parse_reminder,
)
from models import TelegramMessage
from observability import runtime_metrics
from public_models import LedgerEntry, Note, Reminder, WorkLog

logger = logging.getLogger(__name__)

# Callback codes -> (model, whether the code carries the owner-scoped public id).
UNDO_TARGETS = {
    "le": (LedgerEntry, True),
    "no": (Note, True),
    "wl": (WorkLog, True),
    "re": (Reminder, False),
}
REMOVE_WORDS = {"off", "remove", "delete", "clear", "none", "0"}
SNOOZE_MINUTES = {"10", "60"}
CURRENCY_SIGNS = {"₹", "$", "€", "£"}
_DELETE = {
    LedgerEntry: "delete_ledger_entry",
    Note: "delete_note",
    WorkLog: "delete_work_log",
    Reminder: "delete_reminder",
}


def undo_markup(code: str, identifier: int) -> dict:
    return {
        "inline_keyboard": [
            [{"text": "↩️ Undo", "callback_data": f"undo:{code}:{identifier}"}]
        ]
    }


def money(amount: Decimal, currency: str) -> str:
    symbol = {"INR": "₹", "USD": "$", "EUR": "€", "GBP": "£"}.get(currency)
    shown = f"{amount:,.2f}".rstrip("0").rstrip(".")
    return f"{symbol}{shown}" if symbol else f"{shown} {currency}"


def friendly_time(start: datetime, now: datetime) -> str:
    day = start.date()
    if day == now.date():
        label = "today"
    elif (day - now.date()).days == 1:
        label = "tomorrow"
    else:
        label = start.strftime("%a %d %b")
    return f"{label}, {start.strftime('%I:%M %p').lstrip('0')}"


class FastCaptureMixin:
    """Requires ``self.telegram`` and ``self.memory`` from BotHandler."""

    def _owner_defaults(self, message: TelegramMessage) -> tuple[int, str, str | None]:
        with self.memory.get_session() as session:
            service = DomainServices(session)
            owner = service.ensure_owner(
                telegram_id=message.from_user.id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            )
            tz = service.get_schedule_preferences(owner.id)["timezone"]
            return owner.id, tz, _default_currency(session, owner.id, tz)

    async def _fast_capture(self, message: TelegramMessage) -> bool:
        text = " ".join((message.text or "").split())
        if message.from_user is None or not text or len(text) > 300:
            return False
        lowered = text.lower()
        might_ledger = any(ch.isdigit() for ch in text)
        might_reminder = lowered.startswith("remind me")
        if not (might_ledger or might_reminder):
            return False
        _, tz_name, currency = await asyncio.to_thread(self._owner_defaults, message)
        zone = ZoneInfo(tz_name)
        now_local = datetime.now(timezone.utc).astimezone(zone).replace(tzinfo=None)

        if might_reminder:
            reminder = parse_reminder(text, now_local)
            if reminder is not None:
                await self._save_fast_reminder(message, reminder, tz_name, now_local)
                return True
            return False
        if "budget" in lowered:
            budget = parse_budget(text, currency)
            if budget is not None:
                await self._save_fast_budget(message, budget)
                return True
            return False
        ledger = parse_ledger(text, currency)
        if ledger is not None:
            await self._save_fast_ledger(message, ledger, tz_name)
            return True
        return False

    async def _save_fast_ledger(
        self, message: TelegramMessage, capture: LedgerCapture, tz_name: str
    ) -> None:
        data = LedgerCreate(
            direction=capture.direction,
            amount=capture.amount,
            currency=capture.currency,
            description=capture.description,
            category=guess_category(capture.description),
            timezone=tz_name,
            capture_source="telegram_text",
            transaction_at_local=datetime.fromtimestamp(message.date, timezone.utc)
            .astimezone(ZoneInfo(tz_name))
            .replace(tzinfo=None),
            idempotency_key=f"tg:{message.chat.get('id')}:{message.message_id}:fast",
        )

        def operation(service: DomainServices, owner_id: int):
            row = service.create_ledger_entry(owner_id, data)
            return (
                row.public_id,
                row.category,
                budget_warning_for(service.session, row),
            )

        try:
            public_id, category, warning = await asyncio.to_thread(
                self._run_domain, message, operation
            )
        except (DomainError, ValueError) as exc:
            await self.telegram.send_message(
                message.chat.get("id"), f"❌ {escape(str(exc))}"
            )
            return
        runtime_metrics.increment("fast_path_ledger")
        icon = "💸" if capture.direction == "expense" else "💰"
        label = "Expense" if capture.direction == "expense" else "Income"
        tail = f" · {escape(category)}" if category else ""
        await self.telegram.send_message(
            message.chat.get("id"),
            f"{icon} {label} saved: <b>{money(capture.amount, capture.currency)}</b> "
            f"· {escape(capture.description)}{tail}{warning}",
            reply_markup=undo_markup("le", public_id),
        )

    async def _v2_budgets(self, message: TelegramMessage) -> None:
        """/budget, /budget food 3000 [INR], /budget food off."""
        parts = (message.text or "").split(maxsplit=1)
        body = " ".join(parts[1].split()) if len(parts) == 2 else ""
        if not body:
            await self._domain_reply(
                message,
                lambda service, owner_id: format_budget_overview(
                    BudgetService(service.session).progress(owner_id)
                ),
            )
            return
        words = body.split()
        if len(words) >= 2 and words[-1].lower() in REMOVE_WORDS:
            capture = BudgetCapture(" ".join(words[:-1]).lower(), None, None)
        else:
            if message.from_user is None:
                return
            _, _, currency = await asyncio.to_thread(self._owner_defaults, message)
            split = next(
                (
                    index
                    for index, word in enumerate(words)
                    if any(ch.isdigit() for ch in word) or word in CURRENCY_SIGNS
                ),
                len(words),
            )
            category = " ".join(words[:split])
            capture = (
                parse_budget(f"{category} budget {' '.join(words[split:])}", currency)
                if category
                else None
            )
        if capture is None:
            await self.telegram.send_message(
                message.chat.get("id"),
                "Use <code>/budget</code> to see budgets, "
                "<code>/budget food 3000</code> to set one, or "
                "<code>/budget food off</code> to remove it.",
            )
            return
        await self._save_fast_budget(message, capture)

    async def _save_fast_budget(
        self, message: TelegramMessage, capture: BudgetCapture
    ) -> None:
        def operation(service: DomainServices, owner_id: int) -> str:
            budgets = BudgetService(service.session)
            if capture.amount is None:
                removed = budgets.delete_budget_by_category(owner_id, capture.category)
                if removed:
                    return f"🗑 Removed your <b>{escape(capture.category)}</b> budget."
                return f"You have no <b>{escape(capture.category)}</b> budget."
            row = budgets.set_budget(
                owner_id, capture.category, capture.amount, capture.currency
            )
            progress = next(
                item for item in budgets.progress(owner_id) if item.id == row.id
            )
            spent = format_minor(progress.spent_minor, progress.currency)
            return (
                f"🎯 Monthly <b>{escape(row.category)}</b> budget set to "
                f"<b>{money(capture.amount, capture.currency)}</b>.\n"
                f"Spent so far this month: {spent} "
                f"({progress.as_dict()['percent']}%). "
                "I'll warn you at 80% and 100%."
            )

        try:
            reply = await asyncio.to_thread(self._run_domain, message, operation)
        except (DomainError, ValueError) as exc:
            await self.telegram.send_message(
                message.chat.get("id"), f"❌ {escape(str(exc))}"
            )
            return
        runtime_metrics.increment("fast_path_budget")
        await self.telegram.send_message(message.chat.get("id"), reply)

    async def _save_fast_reminder(
        self,
        message: TelegramMessage,
        capture: ReminderCapture,
        tz_name: str,
        now_local: datetime,
    ) -> None:
        data = ReminderCreate(
            title=capture.title,
            schedule_type="once",
            start_at_local=capture.start_local,
            timezone=tz_name,
            idempotency_key=f"tg:{message.chat.get('id')}:{message.message_id}:fast",
        )
        try:
            reminder_id = await asyncio.to_thread(
                self._run_domain,
                message,
                lambda service, owner_id: service.create_reminder(owner_id, data).id,
            )
        except (DomainError, ValueError) as exc:
            await self.telegram.send_message(
                message.chat.get("id"), f"❌ {escape(str(exc))}"
            )
            return
        runtime_metrics.increment("fast_path_reminder")
        await self.telegram.send_message(
            message.chat.get("id"),
            f"⏰ Reminder set: <b>{escape(capture.title)}</b>\n"
            f"🗓 {friendly_time(capture.start_local, now_local)}",
            reply_markup=undo_markup("re", reminder_id),
        )

    def _undo_record(
        self, message: TelegramMessage, code: str, identifier: int
    ) -> bool:
        model, public = UNDO_TARGETS[code]

        def operation(service: DomainServices, owner_id: int) -> bool:
            column = model.public_id if public else model.id
            row = (
                service.session.query(model)
                .filter(model.owner_id == owner_id, column == identifier)
                .one_or_none()
            )
            if row is None:
                return False
            getattr(service, _DELETE[model])(owner_id, row.id)
            return True

        try:
            return self._run_domain(message, operation)
        except RecordNotFound:
            return False

    def _snooze_reminder(
        self, message: TelegramMessage, reminder_id: int, minutes: int
    ) -> datetime:
        """Move a one-time reminder, or add a one-off copy of a recurring one."""

        def operation(service: DomainServices, owner_id: int) -> datetime:
            reminder = service.get_reminder(owner_id, reminder_id)
            zone = ZoneInfo(reminder.timezone)
            due_local = (
                datetime.now(timezone.utc).astimezone(zone).replace(tzinfo=None)
                + timedelta(minutes=minutes)
            ).replace(second=0, microsecond=0)
            if reminder.schedule_type == "once":
                service.update_reminder(
                    owner_id,
                    reminder.id,
                    ReminderUpdate(
                        version=reminder.version,
                        start_at_local=due_local,
                        enabled=True,
                    ),
                )
            else:
                service.create_reminder(
                    owner_id,
                    ReminderCreate(
                        title=reminder.title,
                        description=reminder.description,
                        schedule_type="once",
                        start_at_local=due_local,
                        timezone=reminder.timezone,
                        idempotency_key=(
                            f"snooze:{reminder.id}:{message.message_id}:{minutes}"
                        ),
                    ),
                )
            return due_local

        return self._run_domain(message, operation)

    async def _handle_reminder_callback(self, callback, actor_message, parts) -> bool:
        """rem:snooze:<id>:<minutes> and rem:done:<id> on delivered reminders."""
        if len(parts) < 3 or parts[0] != "rem" or not parts[2].isdigit():
            return False
        reminder_id = int(parts[2])
        original = escape(callback.message.text or "")
        if parts[1] == "snooze" and len(parts) == 4 and parts[3] in SNOOZE_MINUTES:
            try:
                due_local = await asyncio.to_thread(
                    self._snooze_reminder, actor_message, reminder_id, int(parts[3])
                )
            except (DomainError, ValueError):
                await self.telegram.answer_callback_query(
                    callback.id, "This reminder no longer exists."
                )
                return True
            label = due_local.strftime("%I:%M %p").lstrip("0")
            await self.telegram.answer_callback_query(
                callback.id, f"Snoozed to {label}"
            )
            footer = f"😴 Snoozed until {label}."
            runtime_metrics.increment("reminder_snoozed")
        elif parts[1] == "done" and len(parts) == 3:
            await self.telegram.answer_callback_query(callback.id, "Nice work!")
            footer = "✅ Done."
            runtime_metrics.increment("reminder_done")
        else:
            return False
        try:
            await self.telegram.edit_message_text(
                actor_message.chat.get("id"),
                callback.message.message_id,
                f"{original}\n\n{footer}",
                reply_markup={"inline_keyboard": []},
            )
        except Exception:
            logger.warning("Unable to update reminder message")
        return True

    async def _handle_undo_callback(self, callback, actor_message, parts) -> bool:
        if len(parts) != 3 or parts[0] != "undo" or parts[1] not in UNDO_TARGETS:
            return False
        if not parts[2].isdigit():
            return False
        removed = await asyncio.to_thread(
            self._undo_record, actor_message, parts[1], int(parts[2])
        )
        await self.telegram.answer_callback_query(
            callback.id, "Undone" if removed else "Already removed"
        )
        try:
            original = callback.message.text or ""
            await self.telegram.edit_message_text(
                actor_message.chat.get("id"),
                callback.message.message_id,
                (
                    f"<s>{escape(original)}</s>\n↩️ Undone."
                    if removed
                    else escape(original)
                ),
                reply_markup={"inline_keyboard": []},
            )
        except Exception:
            logger.warning("Unable to update undone message")
        if removed:
            runtime_metrics.increment("undo_used")
        return True


__all__ = ["FastCaptureMixin", "undo_markup", "money", "friendly_time"]
