"""/feedback for everyone, and /stats for the operator."""

from __future__ import annotations

import asyncio
import logging
from html import escape

from abuse_controls import QuotaExceeded, QuotaService
from config import settings
from domain.analytics import format_usage_report, usage_report
from domain.errors import DomainError
from domain.services import DomainServices
from models import TelegramMessage
from observability import runtime_metrics
from public_models import UserFeedback

logger = logging.getLogger(__name__)

MAX_FEEDBACK_LENGTH = 2000
DAILY_FEEDBACK_LIMIT = 10


class OperatorCommandMixin:
    """Requires ``self.telegram``, ``self.memory`` and ``_run_domain``."""

    async def _v2_feedback(self, message: TelegramMessage) -> None:
        chat_id = message.chat.get("id")
        parts = (message.text or "").split(maxsplit=1)
        text = parts[1].strip() if len(parts) == 2 else ""
        if not text:
            await self.telegram.send_message(
                chat_id,
                "💬 Tell me what to improve, what broke, or what you would like "
                "next:\n<code>/feedback The reminder arrived late</code>",
            )
            return
        if len(text) > MAX_FEEDBACK_LENGTH:
            await self.telegram.send_message(
                chat_id,
                f"❌ Please keep feedback under {MAX_FEEDBACK_LENGTH} characters.",
            )
            return

        def operation(service: DomainServices, owner_id: int) -> None:
            QuotaService(service.session).require(
                owner_id, "feedback", limit=DAILY_FEEDBACK_LIMIT
            )
            service.session.add(UserFeedback(owner_id=owner_id, message=text))
            service.session.flush()

        try:
            await asyncio.to_thread(self._run_domain, message, operation)
        except QuotaExceeded:
            await self.telegram.send_message(
                chat_id, "You have sent a lot of feedback today. Thank you! 🙏"
            )
            return
        except DomainError as exc:
            await self.telegram.send_message(chat_id, f"❌ {escape(str(exc))}")
            return
        runtime_metrics.increment("feedback_received")
        await self.telegram.send_message(
            chat_id, "🙏 Thank you! Your feedback goes straight to the maker."
        )
        await self._notify_admins(message, text)

    async def _notify_admins(self, message: TelegramMessage, text: str) -> None:
        sender = message.from_user
        who = escape(sender.first_name or "Someone") if sender else "Someone"
        if sender and sender.username:
            who += f" (@{escape(sender.username)})"
        for admin_id in settings.admin_telegram_id_set:
            try:
                await self.telegram.send_message(
                    admin_id, f"💬 <b>Feedback from {who}</b>\n\n{escape(text)}"
                )
            except Exception:
                logger.warning("Unable to forward feedback to an operator")

    async def _v2_stats(self, message: TelegramMessage) -> None:
        chat_id = message.chat.get("id")
        sender_id = message.from_user.id if message.from_user else None
        if sender_id not in settings.admin_telegram_id_set:
            # Showing someone their own ID is harmless and lets the operator
            # bootstrap ADMIN_TELEGRAM_IDS without another tool.
            await self.telegram.send_message(
                chat_id,
                "This command is for the bot operator. Your Telegram ID is "
                f"<code>{sender_id}</code>.",
            )
            return

        def build() -> str:
            with self.memory.get_session() as session:
                return format_usage_report(
                    usage_report(session),
                    global_ai_limit=settings.global_daily_ai_limit,
                )

        await self.telegram.send_message(chat_id, await asyncio.to_thread(build))


__all__ = ["OperatorCommandMixin"]
