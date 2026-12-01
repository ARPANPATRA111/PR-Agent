"""Instant, model-free capture of common messages, with one-tap Undo.

Typed expenses and reminders with an unambiguous shape are saved directly:
no AI allowance is used and the reply arrives immediately. Every save carries
an Undo button instead of asking for confirmation first.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from assistant.context import _default_currency
from domain.errors import DomainError, RecordNotFound
from domain.schemas import LedgerCreate, ReminderCreate
from domain.services import DomainServices
from fast_paths import (
    LedgerCapture,
    ReminderCapture,
    guess_category,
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
            return row.public_id, row.category

        try:
            public_id, category = await asyncio.to_thread(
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
            f"· {escape(capture.description)}{tail}",
            reply_markup=undo_markup("le", public_id),
        )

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
