import logging
import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict

import httpx
from html import escape

from assistant import ActorContext, AssistantReply, BoundedAssistant
from assistant.providers import ProviderUnavailable, get_intent_provider
from abuse_controls import (
    BetaAccessRequired,
    InviteService,
    QuotaExceeded,
    QuotaService,
)
from config import settings
from domain.errors import DomainError, RecordNotFound
from domain.services import DomainServices
from models import TelegramUpdate, TelegramMessage
from memory import get_memory_manager
from nutrition.providers import get_nutrition_provider
from privacy import PrivacyService
from telegram_commands import DeterministicCommandMixin
from telegram_fast_capture import FastCaptureMixin, undo_markup
from telegram_operator import OperatorCommandMixin
from fast_paths import canned_reply
from voice import (
    daily_voice_unit_limit,
    transcribe_telegram_voice,
    validate_voice_metadata,
    voice_quota_units,
)

logger = logging.getLogger(__name__)


class TelegramClient:
    def __init__(self, token: str):
        self.token = token
        self.base_url = f"https://api.telegram.org/bot{token}"
        self._max_retries = 3
        self._base_delay = 1.0

    async def _request_with_retry(self, method: str, endpoint: str, **kwargs) -> dict:
        import asyncio
        import random

        last_error = None

        for attempt in range(self._max_retries + 1):
            try:
                async with httpx.AsyncClient() as client:
                    if method.upper() == "GET":
                        response = await client.get(
                            f"{self.base_url}/{endpoint}", timeout=30, **kwargs
                        )
                    else:
                        response = await client.post(
                            f"{self.base_url}/{endpoint}", timeout=30, **kwargs
                        )

                    result = response.json()

                    if not result.get("ok") and result.get("error_code") == 429:
                        retry_after = result.get("parameters", {}).get("retry_after", 5)
                        logger.warning(
                            f"Rate limited by Telegram. Waiting {retry_after}s..."
                        )
                        await asyncio.sleep(retry_after)
                        continue

                    return result

            except (httpx.TimeoutException, httpx.NetworkError) as e:
                last_error = e

                if attempt < self._max_retries:
                    delay = self._base_delay * (2**attempt) + random.random()
                    logger.warning(
                        "Telegram API request failed; retrying",
                        extra={
                            "error_category": type(e).__name__,
                            "attempt": attempt + 1,
                        },
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        "Telegram API retries exhausted",
                        extra={"error_category": type(e).__name__},
                    )
                    raise

        raise last_error

    async def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str = "HTML",
        reply_to_message_id: Optional[int] = None,
        reply_markup: Optional[dict] = None,
        queue_cleanup: bool = True,
    ) -> dict:
        payload = {"chat_id": chat_id, "text": text, "parse_mode": parse_mode}

        if reply_to_message_id:
            payload["reply_to_message_id"] = reply_to_message_id
        if reply_markup:
            payload["reply_markup"] = reply_markup

        result = await self._request_with_retry(
            "POST",
            "sendMessage",
            json=payload,
        )
        if settings.message_cleanup_enabled and queue_cleanup and result.get("ok"):
            message_id = (result.get("result") or {}).get("message_id")
            if message_id is not None:
                try:
                    await asyncio.to_thread(
                        self._queue_outbound_cleanup,
                        chat_id,
                        int(message_id),
                    )
                except Exception:
                    logger.exception("Unable to queue outbound Telegram cleanup")
        return result

    async def send_photo(
        self,
        chat_id: int,
        photo_url: str,
        *,
        caption: str | None = None,
        parse_mode: str = "HTML",
        queue_cleanup: bool = True,
    ) -> dict:
        """Send a remotely hosted welcome image without persisting its bytes."""
        payload = {
            "chat_id": chat_id,
            "photo": photo_url,
            "parse_mode": parse_mode,
        }
        if caption:
            payload["caption"] = caption
        result = await self._request_with_retry("POST", "sendPhoto", json=payload)
        if settings.message_cleanup_enabled and queue_cleanup and result.get("ok"):
            message_id = (result.get("result") or {}).get("message_id")
            if message_id is not None:
                try:
                    await asyncio.to_thread(
                        self._queue_outbound_cleanup,
                        chat_id,
                        int(message_id),
                    )
                except Exception:
                    logger.exception("Unable to queue welcome-image cleanup")
        return result

    @staticmethod
    def _queue_outbound_cleanup(chat_id: int, message_id: int) -> None:
        from telegram_cleanup import queue_telegram_message

        memory = get_memory_manager()
        now = datetime.now(timezone.utc)
        with memory.get_session() as session:
            queue_telegram_message(
                session,
                telegram_id=chat_id,
                chat_id=chat_id,
                message_id=message_id,
                direction="outbound",
                purpose="bot_response",
                processed_at=now,
                delete_after=now
                + timedelta(seconds=settings.message_cleanup_delay_seconds),
            )

    async def delete_message(self, chat_id: int, message_id: int) -> dict:
        return await self._request_with_retry(
            "POST",
            "deleteMessage",
            json={"chat_id": chat_id, "message_id": message_id},
        )

    async def edit_message_text(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        *,
        reply_markup: Optional[dict] = None,
        parse_mode: str = "HTML",
    ) -> dict:
        payload = {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": parse_mode,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return await self._request_with_retry("POST", "editMessageText", json=payload)

    async def answer_callback_query(
        self,
        callback_query_id: str,
        text: str | None = None,
    ) -> dict:
        payload = {"callback_query_id": callback_query_id}
        if text:
            payload["text"] = text[:200]
        return await self._request_with_retry(
            "POST",
            "answerCallbackQuery",
            json=payload,
        )

    async def send_typing_action(self, chat_id: int) -> None:
        try:
            await self._request_with_retry(
                "POST", "sendChatAction", json={"chat_id": chat_id, "action": "typing"}
            )
        except Exception:
            pass

    async def set_webhook(self, url: str, secret_token: str) -> dict:
        if not secret_token:
            raise ValueError("Telegram webhook secret is required")
        return await self._request_with_retry(
            "POST",
            "setWebhook",
            json={
                "url": url,
                "secret_token": secret_token,
                "allowed_updates": ["message", "callback_query"],
            },
        )

    async def set_my_commands(self) -> dict:
        """Publish a short command menu so nobody has to type /help.

        Telegram renders these behind the chat's menu button. The full command
        surface keeps working when typed; showing forty entries to a new user
        only obscures that the bot is meant to be spoken to.
        """
        commands = [
            {"command": "start", "description": "What I can do"},
            {"command": "today", "description": "What I did today"},
            {"command": "week", "description": "This week so far"},
            {"command": "spending", "description": "Money in and out"},
            {"command": "budget", "description": "Monthly budgets"},
            {"command": "notes", "description": "My notes"},
            {"command": "reminders", "description": "My reminders"},
            {"command": "goals", "description": "My goals"},
            {"command": "settings", "description": "Preferences"},
            {"command": "deleteaccount", "description": "Delete all my data"},
            {"command": "feedback", "description": "Tell the maker what to improve"},
            {"command": "privacy", "description": "How your data is used"},
            {"command": "help", "description": "All commands"},
        ]
        if settings.vault_enabled:
            commands.insert(
                8,
                {"command": "vault", "description": "Encrypted private facts"},
            )
        return await self._request_with_retry(
            "POST",
            "setMyCommands",
            json={"commands": commands},
        )

    async def delete_webhook(self) -> dict:
        return await self._request_with_retry("POST", "deleteWebhook")

    async def get_webhook_info(self) -> dict:
        return await self._request_with_retry("GET", "getWebhookInfo")


class BotHandler(DeterministicCommandMixin, FastCaptureMixin, OperatorCommandMixin):
    def __init__(self):
        self.telegram = TelegramClient(settings.telegram_bot_token)
        self.memory = get_memory_manager()
        self.bounded_assistant: BoundedAssistant | None = None

    async def handle_update(self, update: TelegramUpdate) -> None:
        if update.callback_query:
            await self._handle_callback_update(update)
            return
        if not update.message:
            logger.debug("Update has no message, skipping")
            return

        message = update.message
        chat_id = message.chat.get("id")

        # Everything this bot stores is one person's private record. In a group
        # the reply, and every listing inside it, would be readable by every
        # member, so refuse before any record is read or written.
        if not self._is_private_chat(message.chat):
            await self._decline_group_chat(chat_id)
            return

        if message.pinned_message is not None:
            await asyncio.to_thread(
                self._protect_pinned_message,
                int(chat_id),
                message.pinned_message.message_id,
            )
            return

        try:
            if settings.public_v2_enabled and settings.invite_only:
                try:
                    await asyncio.to_thread(
                        self._require_beta_access,
                        message,
                    )
                except BetaAccessRequired:
                    await self.telegram.send_message(
                        chat_id,
                        "Beta access is required. If you have an invite, send "
                        "<code>/start YOUR_INVITE_CODE</code>.",
                    )
                    return

            spoken = message.spoken_audio
            if spoken is not None:
                await self._handle_bounded_voice(message, update.update_id)
            elif message.text or message.caption:
                body = message.text or message.caption or ""
                if body.startswith("/"):
                    await self._handle_command(message)
                else:
                    await self._handle_bounded_text(message, update.update_id)
            else:
                await self.telegram.send_message(
                    chat_id,
                    "🎙️ Send me a voice note, or type what you want to record. "
                    "I can also read forwarded voice messages and audio files.",
                )

        except Exception:
            logger.exception("Telegram update handler failed")
            await self.telegram.send_message(
                chat_id, "❌ Sorry, something went wrong. Please try again."
            )

    async def _handle_callback_update(self, update: TelegramUpdate) -> None:
        callback = update.callback_query
        if callback is None or callback.message is None:
            return
        actor_message = TelegramMessage(
            message_id=callback.message.message_id,
            date=callback.message.date,
            chat=callback.message.chat,
            from_user=callback.from_user,
            text=callback.data,
        )
        chat_id = actor_message.chat.get("id")
        try:
            if not self._is_private_chat(actor_message.chat):
                await self.telegram.answer_callback_query(
                    callback.id,
                    "This only works in a direct message.",
                )
                return
            if settings.public_v2_enabled and settings.invite_only:
                await asyncio.to_thread(self._require_beta_access, actor_message)
            parts = (callback.data or "").split(":")
            if await self._handle_undo_callback(callback, actor_message, parts):
                return
            if await self._handle_reminder_callback(callback, actor_message, parts):
                return
            if (
                len(parts) == 3
                and parts[0] == "nutrition"
                and parts[1] in {"confirm", "cancel"}
                and parts[2].isdigit()
            ):
                assistant = self._get_bounded_assistant()
                handler = (
                    assistant.confirm_nutrition_preview
                    if parts[1] == "confirm"
                    else assistant.cancel_nutrition_preview
                )
                reply = await asyncio.to_thread(
                    handler,
                    self._actor(actor_message),
                    int(parts[2]),
                )
                await self.telegram.answer_callback_query(
                    callback.id,
                    (
                        "Meal confirmed"
                        if reply.status == "completed"
                        else (
                            "Preview discarded"
                            if reply.status == "cancelled"
                            else "Unavailable"
                        )
                    ),
                )
                await self._send_assistant_reply(chat_id, reply)
                try:
                    await self.telegram.delete_message(
                        chat_id,
                        callback.message.message_id,
                    )
                except Exception:
                    logger.warning("Unable to remove resolved food preview")
                return
            if (
                len(parts) == 3
                and parts[0] == "account"
                and parts[1] == "keep"
                and parts[2].isdigit()
            ):
                if callback.from_user.id != int(parts[2]):
                    await self.telegram.answer_callback_query(
                        callback.id,
                        "This confirmation belongs to another account.",
                    )
                    return
                await self.telegram.answer_callback_query(callback.id, "Data kept")
                await self.telegram.send_message(chat_id, "Nothing was deleted.")
                try:
                    await self.telegram.delete_message(
                        chat_id,
                        callback.message.message_id,
                    )
                except Exception:
                    logger.warning("Unable to remove account reset confirmation")
                return
            if (
                len(parts) == 3
                and parts[0] == "account"
                and parts[1] == "reset"
                and parts[2].isdigit()
            ):
                if callback.from_user.id != int(parts[2]):
                    await self.telegram.answer_callback_query(
                        callback.id,
                        "This confirmation belongs to another account.",
                    )
                    return
                deleted = await asyncio.to_thread(
                    self._delete_account_from_telegram,
                    actor_message,
                )
                await self.telegram.answer_callback_query(
                    callback.id,
                    "Account deleted" if deleted else "Already deleted",
                )
                await self.telegram.send_message(
                    chat_id,
                    "Your PR-Agent account and stored records have been "
                    "permanently deleted.",
                    queue_cleanup=False,
                )
                try:
                    await self.telegram.delete_message(
                        chat_id,
                        callback.message.message_id,
                    )
                except Exception:
                    logger.warning("Unable to remove completed account reset prompt")
                return
            if (
                len(parts) not in {3, 4}
                or parts[0] != "agent"
                or not parts[2].isdigit()
                or (len(parts) == 4 and not parts[3].isdigit())
            ):
                await self.telegram.answer_callback_query(
                    callback.id,
                    "This action is no longer available.",
                )
                return
            pending_id = int(parts[2])
            assistant = self._get_bounded_assistant()
            if parts[1] == "pick" and len(parts) == 4:
                reply = await asyncio.to_thread(
                    assistant.choose,
                    self._actor(actor_message),
                    pending_id,
                    int(parts[3]),
                )
                callback_text = (
                    "Selected" if reply.status == "confirmation" else "Unavailable"
                )
            elif parts[1] == "confirm":
                reply = await asyncio.to_thread(
                    assistant.confirm,
                    self._actor(actor_message),
                    pending_id,
                )
                callback_text = "Saved" if reply.status == "completed" else "Not saved"
            elif parts[1] == "cancel":
                cancelled = await asyncio.to_thread(
                    assistant.cancel,
                    self._actor(actor_message),
                    pending_id,
                )
                callback_text = "Cancelled"
                reply = AssistantReply(
                    "Nothing was saved. Send a new voice note and I will try again.",
                    cancelled.status,
                )
            else:
                await self.telegram.answer_callback_query(
                    callback.id,
                    "Unsupported action.",
                )
                return
            await self.telegram.answer_callback_query(callback.id, callback_text)
            await self._send_assistant_reply(chat_id, reply)
            try:
                await self.telegram.delete_message(
                    chat_id,
                    callback.message.message_id,
                )
            except Exception:
                logger.warning(
                    "Unable to remove resolved Telegram confirmation",
                    extra={"callback_stage": "confirmation_cleanup"},
                )
        except BetaAccessRequired:
            await self.telegram.answer_callback_query(
                callback.id,
                "Beta access is required.",
            )
        except ProviderUnavailable:
            await self.telegram.answer_callback_query(
                callback.id,
                "I could not finish that just now.",
            )
        except Exception:
            logger.exception("Telegram callback handling failed")
            await self.telegram.answer_callback_query(
                callback.id,
                "Please try again.",
            )

    @staticmethod
    def _is_private_chat(chat: dict) -> bool:
        """Treat anything that is not a one-to-one chat as unsafe to answer.

        An unknown or missing chat type is refused rather than assumed private,
        because the cost of guessing wrong is publishing someone's records.
        """
        return str((chat or {}).get("type", "")).lower() == "private"

    async def _decline_group_chat(self, chat_id: int) -> None:
        await self.telegram.send_message(
            chat_id,
            "🔒 I only work in a direct message, because everything I store is "
            "private to one account. Open a private chat with me and send your "
            "voice note there.",
            queue_cleanup=False,
        )

    def _require_beta_access(self, message: TelegramMessage) -> None:
        if message.from_user is None:
            raise BetaAccessRequired()
        invite_code = None
        parts = (message.text or "").split(maxsplit=1)
        if parts and parts[0].lower() == "/start" and len(parts) == 2:
            invite_code = parts[1].strip()
        with self.memory.get_session() as session:
            owner = DomainServices(session).ensure_owner(
                telegram_id=message.from_user.id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            )
            invites = InviteService(session)
            invite_claimed = False
            if invite_code:
                try:
                    invites.claim(owner.id, invite_code)
                    invite_claimed = True
                except DomainError as exc:
                    raise BetaAccessRequired() from exc
            if not invite_claimed and not invites.has_access(owner.id):
                raise BetaAccessRequired()

    @staticmethod
    def _protect_pinned_message(chat_id: int, message_id: int) -> None:
        from telegram_cleanup import protect_pinned_telegram_message

        memory = get_memory_manager()
        with memory.get_session() as session:
            protect_pinned_telegram_message(
                session,
                chat_id=chat_id,
                message_id=message_id,
            )

    async def _handle_command(self, message: TelegramMessage) -> None:
        chat_id = message.chat.get("id")
        body = message.text or message.caption or ""
        # "/today@BotName" is how Telegram sends commands picked from a menu
        # in some clients; the suffix is not part of the command name.
        command = body.split()[0].split("@", 1)[0].lower()

        commands = {
            "/start": self._cmd_start,
            "/help": self._cmd_help,
            "/log": self._v2_create_work_log,
            "/logs": self._v2_list_work_logs,
            "/editlog": self._v2_edit_work_log,
            "/deletelog": self._v2_delete_work_log,
            "/note": self._v2_create_note,
            "/notes": self._v2_list_notes,
            "/editnote": self._v2_edit_note,
            "/deletenote": self._v2_delete_note,
            "/pin": self._v2_toggle_note_pin,
            "/expense": self._v2_create_expense,
            "/income": self._v2_create_income,
            "/ledger": self._v2_list_ledger,
            "/editledger": self._v2_edit_ledger,
            "/deleteledger": self._v2_delete_ledger,
            "/remind": self._v2_create_reminder,
            "/reminders": self._v2_list_reminders,
            "/editreminder": self._v2_edit_reminder,
            "/pausereminder": self._v2_pause_reminder,
            "/resumereminder": self._v2_resume_reminder,
            "/deletereminder": self._v2_delete_reminder,
            "/food": self._v2_create_food,
            "/nutrition": self._v2_nutrition_summary,
            "/confirmfood": self._v2_confirm_food,
            "/savefoodnote": self._v2_save_unestimated_food,
            "/editfood": self._v2_edit_food_item,
            "/deletefood": self._v2_delete_food,
            "/nutritiontargets": self._v2_nutrition_targets,
            "/goal": self._v2_create_goal,
            "/set_goal": self._v2_create_goal,
            "/goals": self._v2_list_goals,
            "/editgoal": self._v2_edit_goal,
            "/goalprogress": self._v2_progress_goal,
            "/completegoal": self._v2_complete_goal,
            "/pausegoal": self._v2_pause_goal,
            "/deletegoal": self._v2_delete_goal,
            "/answeragent": self._v2_answer_agent,
            "/confirmagent": self._v2_confirm_agent,
            "/cancelagent": self._v2_cancel_agent,
            # Deliberately omitted from /help and Telegram's command menu.
            "/resetmydata": self._v2_reset_my_data,
            "/today": self._v2_today_summary,
            "/week": self._v2_week_summary,
            "/summary": self._v2_week_summary,
            "/spending": self._v2_spending_summary,
            "/budget": self._v2_budgets,
            "/budgets": self._v2_budgets,
            "/settings": self._v2_settings_link,
            "/vault": self._v2_vault_link,
            "/export": self._v2_export_link,
            "/deleteaccount": self._v2_reset_my_data,
            "/privacy": self._cmd_privacy,
            "/feedback": self._v2_feedback,
            "/stats": self._v2_stats,
        }

        handler = commands.get(command)

        if handler:
            await handler(message)
        else:
            await self.telegram.send_message(
                chat_id, "❓ Unknown command. Use /help to see available commands."
            )

    async def _v2_reset_my_data(self, message: TelegramMessage) -> None:
        """Typed-only account reset with a second human confirmation."""
        if not settings.public_v2_enabled or message.from_user is None:
            await self.telegram.send_message(
                message.chat.get("id"),
                "This command is not available here.",
            )
            return
        supplied = message.text or ""
        valid_phrases = {
            "/deleteaccount DELETE MY ACCOUNT",
            "/resetmydata DELETE MY ACCOUNT",
        }
        if supplied not in valid_phrases:
            command = (
                "/deleteaccount"
                if supplied.startswith("/deleteaccount")
                else "/resetmydata"
            )
            await self.telegram.send_message(
                message.chat.get("id"),
                "Nothing was deleted. If you intentionally want a full reset, type "
                f"<code>{command} DELETE MY ACCOUNT</code> exactly.",
            )
            return
        await self.telegram.send_message(
            message.chat.get("id"),
            "Permanently delete your account and every stored record? "
            "This cannot be undone.",
            reply_markup={
                "inline_keyboard": [
                    [
                        {
                            "text": "Delete everything",
                            "callback_data": f"account:reset:{message.from_user.id}",
                        },
                        {
                            "text": "Keep my data",
                            "callback_data": f"account:keep:{message.from_user.id}",
                        },
                    ]
                ]
            },
        )

    def _delete_account_from_telegram(self, message: TelegramMessage) -> bool:
        if message.from_user is None:
            raise ValueError("Telegram user identity is required")
        with self.memory.get_session() as session:
            try:
                owner = DomainServices(session).get_owner_by_telegram_id(
                    message.from_user.id
                )
            except RecordNotFound:
                return False
            return PrivacyService(session).delete_account(
                owner.id,
                message.from_user.id,
                audit_secret=settings.effective_session_signing_secret,
            )

    def _get_bounded_assistant(self) -> BoundedAssistant:
        if self.bounded_assistant is None:
            self.bounded_assistant = BoundedAssistant(
                self.memory.SessionLocal,
                get_intent_provider(),
                get_nutrition_provider(settings.nutrition_provider),
                min_confidence=settings.ai_agent_min_confidence,
                pending_ttl_minutes=settings.agent_pending_ttl_minutes,
                max_input_length=settings.max_agent_input_length,
                daily_ai_limit=settings.per_user_daily_ai_limit,
                daily_summary_limit=settings.per_user_daily_summary_limit,
                global_daily_ai_limit=settings.global_daily_ai_limit,
            )
        return self.bounded_assistant

    @staticmethod
    def _choice_label(label: str, limit: int = 60) -> str:
        """Telegram button text is short, so keep the recognisable part."""
        normalized = " ".join((label or "").split()) or "Untitled"
        return normalized if len(normalized) <= limit else normalized[: limit - 1] + "…"

    @staticmethod
    def _actor(message: TelegramMessage) -> ActorContext:
        if message.from_user is None:
            raise ValueError("Telegram user identity is required")
        return ActorContext(
            telegram_id=message.from_user.id,
            first_name=message.from_user.first_name,
            last_name=message.from_user.last_name,
            username=message.from_user.username,
        )

    async def _send_assistant_reply(
        self,
        chat_id: int,
        reply: AssistantReply,
    ) -> None:
        reply_markup = None
        if reply.status == "confirmation" and reply.pending_id is not None:
            reply_markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": "✅ Correct",
                            "callback_data": f"agent:confirm:{reply.pending_id}",
                        },
                        {
                            "text": "❌ Wrong",
                            "callback_data": f"agent:cancel:{reply.pending_id}",
                        },
                    ]
                ]
            }
        elif reply.status == "nutrition_confirmation" and reply.record_id is not None:
            if reply.pending_id is not None:
                confirm_callback = f"agent:confirm:{reply.pending_id}"
                cancel_callback = f"agent:cancel:{reply.pending_id}"
            else:
                callback_record_id = reply.public_id or reply.record_id
                confirm_callback = f"nutrition:confirm:{callback_record_id}"
                cancel_callback = f"nutrition:cancel:{callback_record_id}"
            reply_markup = {
                "inline_keyboard": [
                    [
                        {
                            "text": "✅ Correct",
                            "callback_data": confirm_callback,
                        },
                        {
                            "text": "❌ Wrong",
                            "callback_data": cancel_callback,
                        },
                    ]
                ]
            }
        elif reply.undoable and reply.status == "completed":
            target = {
                "ledger_entry": ("le", reply.public_id),
                "note": ("no", reply.public_id),
                "work_log": ("wl", reply.public_id),
                "reminder": ("re", reply.record_id),
            }.get(reply.record_type or "")
            if target and target[1] is not None:
                reply_markup = undo_markup(*target)
        elif reply.status == "disambiguation" and reply.pending_id is not None:
            # One row per candidate keeps the record id in callback data, so
            # the user picks by reading the record instead of quoting a number.
            rows = [
                [
                    {
                        "text": self._choice_label(label),
                        "callback_data": (f"agent:pick:{reply.pending_id}:{record_id}"),
                    }
                ]
                for record_id, label in reply.options
            ]
            rows.append(
                [
                    {
                        "text": "❌ Cancel",
                        "callback_data": f"agent:cancel:{reply.pending_id}",
                    }
                ]
            )
            reply_markup = {"inline_keyboard": rows}
        await self.telegram.send_message(
            chat_id,
            reply.text,
            reply_markup=reply_markup,
        )

    async def _handle_bounded_text(
        self,
        message: TelegramMessage,
        update_id: int,
    ) -> None:
        if len(message.text or "") > settings.max_agent_input_length:
            await self.telegram.send_message(
                message.chat.get("id"),
                "That message is too long. Please split it into smaller entries.",
            )
            return
        if await self._handle_typed_shortcut(message):
            return
        if not settings.ai_agent_enabled:
            await self.telegram.send_message(
                message.chat.get("id"),
                "Natural-language assistance is disabled. Use /help for "
                "deterministic commands.",
            )
            return
        try:
            reply = await self._interpret(
                message,
                message.text or "",
                update_id=update_id,
            )
            await self._send_assistant_reply(message.chat.get("id"), reply)
        except ProviderUnavailable:
            await self.telegram.send_message(
                message.chat.get("id"),
                "I could not interpret that message just now. Please resend it, "
                "or use /help for a direct command.",
            )

    async def _handle_typed_shortcut(self, message: TelegramMessage) -> bool:
        """Handle the most common explicit typed writes without an AI call."""
        original = " ".join((message.text or "").strip().split())
        lowered = original.lower()
        if lowered in {
            "what did i do today",
            "show me today",
            "today summary",
            "today's summary",
        }:
            await self._v2_today_summary(message)
            return True
        if lowered in {
            "how much did i spend this month",
            "show my spending",
            "spending this month",
            "my spending this month",
        }:
            await self._v2_spending_summary(message)
            return True
        if lowered in {
            "what did i eat today",
            "how much protein did i eat today",
            "how much protein today",
            "protein today",
            "today's protein",
        }:
            await self._v2_nutrition_summary(
                message.model_copy(update={"text": "/nutrition"})
            )
            return True
        greeting = canned_reply(
            original,
            escape(message.from_user.first_name if message.from_user else "there"),
        )
        if greeting is not None:
            await self.telegram.send_message(message.chat.get("id"), greeting)
            return True
        if await self._fast_capture(message):
            return True

        for prefix, command in (
            ("note:", "/note"),
            ("log:", "/log"),
            ("work:", "/log"),
        ):
            if lowered.startswith(prefix) and original[len(prefix) :].strip():
                rewritten = message.model_copy(
                    update={"text": f"{command} {original[len(prefix):].strip()}"}
                )
                handler = (
                    self._v2_create_note
                    if command == "/note"
                    else self._v2_create_work_log
                )
                await handler(rewritten)
                return True

        food_prefixes = ("i ate ", "ate ", "i had ")
        food_terms = {
            "dal",
            "paneer",
            "roti",
            "chapati",
            "rice",
            "chawal",
            "egg",
            "idli",
            "dosa",
            "rajma",
            "chole",
            "sambar",
            "khichdi",
            "dahi",
            "curd",
            "sprouts",
            "soy",
            "soya",
            "poha",
            "upma",
            "milk",
            "banana",
            "paratha",
            "sabzi",
            "meal",
            "breakfast",
            "lunch",
            "dinner",
        }
        prefix = next(
            (value for value in food_prefixes if lowered.startswith(value)), None
        )
        has_explicit_macros = bool(
            re.search(r"\b\d+(?:\.\d+)?\s*(?:kcal|calories?|cals?)\b", lowered)
            and (
                re.search(
                    r"\b\d+(?:\.\d+)?\s*(?:g|grams?)?\s*(?:of\s+)?protein\b",
                    lowered,
                )
                or re.search(
                    r"\bprotein\s*\d+(?:\.\d+)?\s*(?:g|grams?)?\b",
                    lowered,
                )
            )
        )
        if (
            prefix
            and not has_explicit_macros
            and any(
                re.search(rf"\b{re.escape(term)}\b", lowered[len(prefix) :])
                for term in food_terms
            )
        ):
            rewritten = message.model_copy(
                update={"text": f"/food {original[len(prefix):].strip()}"}
            )
            await self._v2_create_food(rewritten)
            return True
        return False

    async def _interpret(
        self,
        message: TelegramMessage,
        text: str,
        *,
        update_id: int,
        review_required: bool = False,
        quota_reserved: bool = False,
        source: str = "text",
    ) -> AssistantReply:
        """Continue an open question when one is waiting, else start fresh."""
        assistant = self._get_bounded_assistant()
        actor = self._actor(message)
        pending_id = await asyncio.to_thread(
            assistant.open_clarification_id,
            actor.telegram_id,
        )
        if pending_id is not None:
            replacement = self._clarification_replacement(text)
            if replacement is not None:
                await asyncio.to_thread(assistant.cancel, actor, pending_id)
                if not replacement:
                    return AssistantReply(
                        "Okay, I dropped that request. Nothing was saved.",
                        "cancelled",
                    )
                handle_options = {
                    "update_id": update_id,
                    "review_required": review_required,
                }
                if source != "text":
                    handle_options["source"] = source
                if quota_reserved:
                    handle_options["quota_reserved"] = True
                return await asyncio.to_thread(
                    assistant.handle,
                    actor,
                    replacement,
                    **handle_options,
                )
            clarification_options = {"quota_reserved": True} if quota_reserved else {}
            return await asyncio.to_thread(
                assistant.answer_clarification,
                actor,
                pending_id,
                text,
                **clarification_options,
            )
        confirmation_id = await asyncio.to_thread(
            assistant.open_confirmation_id,
            actor.telegram_id,
        )
        confirmation = self._confirmation_response(text)
        if confirmation_id is not None and confirmation is not None:
            handler = assistant.confirm if confirmation else assistant.cancel
            return await asyncio.to_thread(handler, actor, confirmation_id)
        handle_options = {
            "update_id": update_id,
            "review_required": review_required,
        }
        if source != "text":
            handle_options["source"] = source
        if quota_reserved:
            handle_options["quota_reserved"] = True
        return await asyncio.to_thread(
            assistant.handle,
            actor,
            text,
            **handle_options,
        )

    @staticmethod
    def _clarification_replacement(text: str) -> str | None:
        """Return a new request when the user explicitly abandons a question."""
        match = re.match(
            r"^\s*(?:forget\s+(?:it|that)|never\s*mind|nevermind|"
            r"cancel\s+(?:it|that)|drop\s+(?:it|that)|leave\s+(?:it|that)|"
            r"skip\s+(?:it|that))\b(?P<rest>.*)$",
            text,
            re.IGNORECASE,
        )
        if match is None:
            return None
        rest = re.sub(
            r"^[\s,.;:—-]*(?:(?:and|but)\s+)?(?:just\s+)?",
            "",
            match.group("rest"),
            flags=re.IGNORECASE,
        )
        return rest.strip()

    @staticmethod
    def _confirmation_response(text: str) -> bool | None:
        """Recognise an explicit yes/no reply without spending another AI call."""
        normalized = " ".join(re.findall(r"[a-z]+", text.casefold()))
        if not normalized:
            return None
        negative = (
            r"^(?:no|nope|cancel|wrong|stop)\b",
            r"\b(?:not right|not correct|do not|don't|cancel it)\b",
        )
        if any(re.search(pattern, normalized) for pattern in negative):
            return False
        positive = (
            r"^(?:yes|yep|yeah|correct|confirm|okay|ok|sure)\b",
            r"\b(?:looks right|that is right|this is right|go ahead|do it|"
            r"please save|please set|please create)\b",
        )
        if any(re.search(pattern, normalized) for pattern in positive):
            return True
        return None

    async def _handle_bounded_voice(
        self,
        message: TelegramMessage,
        update_id: int,
    ) -> None:
        spoken = message.spoken_audio
        if spoken is None:
            return
        try:
            validate_voice_metadata(
                duration_seconds=spoken.duration,
                file_size=spoken.file_size,
                mime_type=spoken.mime_type,
            )
        except ValueError as exc:
            await self.telegram.send_message(
                message.chat.get("id"),
                str(exc),
            )
            return
        if not settings.ai_agent_enabled:
            await self.telegram.send_message(
                message.chat.get("id"),
                "Voice interpretation is disabled. Use /help for commands.",
            )
            return
        try:
            await asyncio.to_thread(
                self._consume_voice_quota,
                message,
            )
        except QuotaExceeded as exc:
            await self.telegram.send_message(
                message.chat.get("id"),
                str(exc),
            )
            return
        await self.telegram.send_typing_action(message.chat.get("id"))
        processing = await self.telegram.send_message(
            message.chat.get("id"),
            "Voice received. Processing securely...",
            reply_to_message_id=message.message_id,
            queue_cleanup=False,
        )
        processing_message_id = (processing.get("result") or {}).get("message_id")
        try:
            try:
                transcript = await transcribe_telegram_voice(
                    spoken.file_id,
                    settings.telegram_bot_token,
                )
            except Exception:
                logger.exception(
                    "Bounded voice transcription failed",
                    extra={"voice_stage": "transcription"},
                )
                await self.telegram.send_message(
                    message.chat.get("id"),
                    "I could not transcribe that voice note. No action was taken.",
                )
                return
            try:
                reply = await self._interpret(
                    message,
                    transcript,
                    update_id=update_id,
                    review_required=True,
                    quota_reserved=True,
                    source="voice",
                )
                await self._send_assistant_reply(message.chat.get("id"), reply)
            except ProviderUnavailable:
                await self.telegram.send_message(
                    message.chat.get("id"),
                    "I could not interpret that voice note just now. Nothing was "
                    "saved; please resend it, or type the request.",
                )
            except Exception:
                logger.exception(
                    "Bounded voice intent handling failed",
                    extra={"voice_stage": "intent"},
                )
                await self.telegram.send_message(
                    message.chat.get("id"),
                    "I could not process that voice note. No action was taken.",
                )
        finally:
            if processing_message_id is not None:
                try:
                    await self.telegram.delete_message(
                        message.chat.get("id"),
                        int(processing_message_id),
                    )
                except Exception:
                    logger.warning(
                        "Unable to remove Telegram voice processing notice",
                        extra={"voice_stage": "processing_notice_cleanup"},
                    )

    def _consume_voice_quota(self, message: TelegramMessage) -> None:
        """Atomically reserve every provider-backed allowance before upload."""
        spoken = message.spoken_audio
        if message.from_user is None or spoken is None:
            raise ValueError("Voice identity is missing.")
        with self.memory.get_session() as session:
            owner = DomainServices(session).ensure_owner(
                telegram_id=message.from_user.id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            )
            quotas = QuotaService(session)
            quotas.require(
                owner.id,
                "voice_units",
                limit=daily_voice_unit_limit(),
                units=voice_quota_units(spoken.duration),
            )
            quotas.require(
                owner.id,
                "ai_classifications",
                limit=settings.per_user_daily_ai_limit,
            )
            if settings.global_daily_ai_limit > 0:
                quotas.require_global(
                    "ai_classifications",
                    limit=settings.global_daily_ai_limit,
                )

    async def _v2_answer_agent(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) != 3 or not parts[1].isdigit():
            await self.telegram.send_message(
                message.chat.get("id"),
                "Usage: <code>/answeragent ID your answer</code>",
            )
            return
        try:
            reply = await asyncio.to_thread(
                self._get_bounded_assistant().answer_clarification,
                self._actor(message),
                int(parts[1]),
                parts[2],
            )
            await self._send_assistant_reply(message.chat.get("id"), reply)
        except ProviderUnavailable:
            await self.telegram.send_message(
                message.chat.get("id"),
                "I could not interpret that answer just now. Please resend it.",
            )

    async def _v2_confirm_agent(self, message: TelegramMessage) -> None:
        await self._bounded_pending_command(message, "confirm")

    async def _v2_cancel_agent(self, message: TelegramMessage) -> None:
        await self._bounded_pending_command(message, "cancel")

    async def _bounded_pending_command(
        self,
        message: TelegramMessage,
        operation: str,
    ) -> None:
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            await self.telegram.send_message(
                message.chat.get("id"),
                f"Usage: <code>/{operation}agent ID</code>",
            )
            return
        try:
            assistant = self._get_bounded_assistant()
            handler = assistant.confirm if operation == "confirm" else assistant.cancel
            reply = await asyncio.to_thread(
                handler,
                self._actor(message),
                int(parts[1]),
            )
            await self.telegram.send_message(message.chat.get("id"), reply.text)
        except ProviderUnavailable:
            await self.telegram.send_message(
                message.chat.get("id"),
                "I could not finish that just now. Please try once more.",
            )

    TEXT_LOG_PREFIXES = ["#log", "#progress", "/log"]

    _pending_clarifications: Dict[int, Dict] = {}


_bot_handler: Optional[BotHandler] = None


def get_bot_handler() -> BotHandler:
    global _bot_handler
    if _bot_handler is None:
        _bot_handler = BotHandler()
    return _bot_handler
