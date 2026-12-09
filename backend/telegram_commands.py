"""Deterministic Telegram commands backed by the shared domain services."""

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape
import logging
import re
from zoneinfo import ZoneInfo

from abuse_controls import QuotaService
from config import settings
from domain.budgets import budget_warning_for
from domain.errors import DomainError
from domain.schemas import (
    GoalCreate,
    GoalUpdate,
    LedgerCreate,
    LedgerUpdate,
    NoteCreate,
    NoteUpdate,
    NutritionDraftCreate,
    NutritionItemUpdate,
    NutritionPreferenceUpdate,
    ReminderCreate,
    ReminderUpdate,
    WorkLogCreate,
    WorkLogUpdate,
)
from domain.services import DomainServices
from fast_paths import guess_category
from models import TelegramMessage
from nutrition.providers import get_nutrition_provider

logger = logging.getLogger(__name__)

# Deep-link payloads such as "yt_s01" or "public"; anything else is "direct".
SOURCE_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")


class DeterministicCommandMixin:
    """CRUD commands that remain available when every AI provider is down."""

    async def _cmd_start(self, message: TelegramMessage) -> None:
        # First contact decides whether someone ever sends a second message, so
        # this leads with the one thing to try rather than a list of commands.
        first_name = (
            escape(message.from_user.first_name) if message.from_user else "there"
        )
        mini_app_url = settings.telegram_mini_app_url
        reply_markup = (
            {
                "inline_keyboard": [
                    [{"text": "📊 Open my dashboard", "web_app": {"url": mini_app_url}}]
                ]
            }
            if mini_app_url.startswith("https://")
            else None
        )
        chat_id = message.chat.get("id")
        image_url = settings.telegram_welcome_image_url.strip()
        if not image_url and settings.frontend_base_url.startswith("https://"):
            image_url = settings.frontend_base_url.rstrip("/") + "/pr-agent-welcome.png"
        if image_url.startswith("https://"):
            try:
                await self.telegram.send_photo(
                    chat_id,
                    image_url,
                    queue_cleanup=False,
                )
            except Exception:
                # Onboarding text is the reliable fallback if Telegram cannot
                # fetch the static asset during a deploy or CDN transition.
                logger.exception("Unable to send Telegram welcome image")

        show_pin_tip, timezone_name = await asyncio.to_thread(
            self._start_bookkeeping,
            message,
        )
        pin_tip = (
            "\n\n📌 <b>One-time tip:</b> Pin this chat in Telegram now. I remove "
            "processed messages after about 40 hours to keep things tidy, and "
            "pinning the conversation keeps PR-Agent easy to find."
            if show_pin_tip
            and settings.public_v2_enabled
            and settings.message_cleanup_enabled
            else ""
        )
        await self.telegram.send_message(
            chat_id,
            f"👋 <b>Hi {first_name}!</b>\n\n"
            "I keep track of your day so you do not have to. Just talk to me — "
            "hold the microphone button and say what happened.\n\n"
            "<b>Try saying:</b>\n"
            '🎙️ <i>"Spent 200 rupees on lunch"</i>\n'
            '🎙️ <i>"Remind me to call Ravi tomorrow at 6 pm"</i>\n'
            '🎙️ <i>"I had two parathas and a cup of tea"</i>\n'
            '🎙️ <i>"Set my food budget to 3000"</i>\n\n'
            "I track work, notes, reminders, goals, money, budgets, and meals. "
            "Clear requests are saved straight away with an ↩️ Undo button; "
            "if I am unsure what you meant, I ask before saving.\n\n"
            f"🕐 Times use <b>{escape(timezone_name)}</b>. Not right? Change it "
            "in /settings.\n\n"
            "🔒 Your records are private to your Telegram account. Nobody else "
            "can see them, and you can export or delete everything at any time."
            f"{self._privacy_sentence()}\n\n"
            "Typing works too. /help lists every command." + pin_tip,
            reply_markup=reply_markup,
            queue_cleanup=False,
        )

    def _start_bookkeeping(self, message: TelegramMessage) -> tuple[bool, str]:
        """Record first-touch attribution; return (show pin tip, timezone).

        ``/start yt_s01`` deep links tag which video or post brought someone
        in. Only the first source is kept, and only a short slug is stored.
        """
        if message.from_user is None:
            return False, settings.timezone
        parts = (message.text or "").split(maxsplit=1)
        source = parts[1].strip().lower() if len(parts) == 2 else ""
        with self.memory.get_session() as session:
            service = DomainServices(session)
            owner = service.ensure_owner(
                telegram_id=message.from_user.id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            )
            preferences = dict(owner.preferences or {})
            changed = False
            if "acquisition_source" not in preferences:
                now = datetime.now(timezone.utc)
                created = owner.created_at or now
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if now - created > timedelta(hours=1):
                    # Joined before attribution existed: not a new arrival.
                    label = "pre_tracking"
                else:
                    label = source if SOURCE_PATTERN.fullmatch(source) else "direct"
                preferences["acquisition_source"] = label
                preferences["acquired_on"] = created.date().isoformat()
                changed = True
            show_tip = not preferences.get("pin_chat_tip_shown")
            if show_tip:
                preferences["pin_chat_tip_shown"] = True
                changed = True
            if changed:
                owner.preferences = preferences
                session.flush()
            return show_tip, service.get_schedule_preferences(owner.id)["timezone"]

    @staticmethod
    def _privacy_sentence() -> str:
        """Link the policy only once it is actually hosted."""
        url = settings.privacy_policy_url.strip()
        if not url.startswith("https://"):
            return ""
        return f' <a href="{escape(url, quote=True)}">Privacy policy</a>.'

    async def _cmd_privacy(self, message: TelegramMessage) -> None:
        url = settings.privacy_policy_url.strip()
        link = (
            f'\n\n<a href="{escape(url, quote=True)}">Read the full privacy policy</a>'
            if url.startswith("https://")
            else "\n\nThe full written policy is being published; ask the "
            "operator if you need it before then."
        )
        await self.telegram.send_message(
            message.chat.get("id"),
            "🔒 <b>Your data</b>\n\n"
            "• Everything you record is private to your Telegram account. No "
            "other user can read it.\n"
            "• Voice notes are transcribed by a third-party provider and the "
            "audio is not kept afterwards.\n"
            "• Processed chat messages are removed after about 40 hours unless "
            "you pin them. The welcome message stays.\n"
            "• /export downloads everything held about you.\n"
            "• /deleteaccount permanently erases it." + link,
        )

    async def _cmd_help(self, message: TelegramMessage) -> None:
        account_commands = "/settings · /export · /deleteaccount · /privacy · /feedback"
        if settings.vault_enabled:
            account_commands += " · /vault"
        await self.telegram.send_message(
            message.chat.get("id"),
            "<b>PR-Agent help</b>\n\n"
            "Speak or type naturally. Use these reliable shortcuts when you "
            "want an exact action.\n\n"
            "<b>Capture</b>\n"
            "/log TEXT\n"
            "/note TEXT\n"
            "/expense AMOUNT CURRENCY DESCRIPTION\n"
            "/income AMOUNT CURRENCY DESCRIPTION\n"
            "/goal TEXT\n"
            "/budget CATEGORY AMOUNT\n"
            "/food FOOD\n"
            "/remind once YYYY-MM-DD HH:MM TIMEZONE TEXT\n\n"
            "<b>Review</b>\n"
            "/today · /week · /logs · /notes · /ledger\n"
            "/spending · /budget · /nutrition · /goals · /reminders\n\n"
            "<b>Account</b>\n"
            f"{account_commands}\n\n"
            "Examples:\n"
            "<code>/log Finished release testing</code>\n"
            "<code>/note Submit scholarship form</code>\n"
            "<code>/expense 240 INR dinner</code>\n\n"
            f"Natural-language text and voice requests share a "
            f"{settings.per_user_daily_ai_limit}-request daily "
            "allowance. At the limit, voice is stopped before transcription. "
            "Slash commands remain available. Processed chat messages are "
            "removed after about 40 hours unless pinned; saved records remain "
            "in the dashboard.",
        )

    def _run_domain(self, message: TelegramMessage, operation):
        if not settings.public_v2_enabled and settings.app_env in {
            "staging",
            "production",
        }:
            raise DomainError("Public v2 is not enabled yet.")
        if message.from_user is None:
            raise DomainError("Telegram user identity is required.")
        with self.memory.get_session() as session:
            service = DomainServices(session)
            owner = service.ensure_owner(
                telegram_id=message.from_user.id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            )
            return operation(service, owner.id)

    @staticmethod
    def _consume_summary_quota(service: DomainServices, owner_id: int) -> None:
        QuotaService(service.session).require(
            owner_id,
            "summaries",
            limit=settings.per_user_daily_summary_limit,
        )

    async def _domain_reply(self, message: TelegramMessage, operation) -> None:
        chat_id = message.chat.get("id")
        try:
            response = await asyncio.to_thread(
                self._run_domain,
                message,
                operation,
            )
            await self.telegram.send_message(chat_id, response)
        except (DomainError, ValueError, InvalidOperation) as exc:
            await self.telegram.send_message(
                chat_id,
                f"❌ {escape(str(exc))}",
            )
        except Exception:
            logger.exception("Deterministic command failed")
            await self.telegram.send_message(
                chat_id,
                "❌ I could not complete that request. Check the format and try again.",
            )

    @staticmethod
    def _command_body(message: TelegramMessage) -> str:
        parts = (message.text or "").split(maxsplit=1)
        return parts[1].strip() if len(parts) == 2 else ""

    @staticmethod
    def _telegram_idempotency(
        message: TelegramMessage,
        operation: str,
    ) -> str:
        return f"tg:{message.chat.get('id')}:{message.message_id}:{operation}"

    @staticmethod
    def _money_value(amount_minor: int, currency: str) -> str:
        from domain.schemas import THREE_DECIMAL_CURRENCIES, ZERO_DECIMAL_CURRENCIES

        places = (
            0
            if currency in ZERO_DECIMAL_CURRENCIES
            else 3 if currency in THREE_DECIMAL_CURRENCIES else 2
        )
        major = Decimal(amount_minor) / (Decimal(10) ** places)
        return f"{major.quantize(Decimal(1).scaleb(-places)):f} {currency}"

    async def _v2_create_work_log(self, message: TelegramMessage) -> None:
        body = self._command_body(message)
        if not body:
            await self.telegram.send_message(
                message.chat.get("id"),
                "Usage: <code>/log what you completed</code>",
            )
            return
        data = WorkLogCreate(
            original_text=body,
            timezone=settings.timezone,
            capture_source="telegram_text",
            logged_at_local=datetime.fromtimestamp(message.date, timezone.utc),
            idempotency_key=self._telegram_idempotency(message, "log"),
        )
        await self._domain_reply(
            message,
            lambda service, owner: (
                lambda row: f"✅ Work log <b>#{row.public_id}</b> saved."
            )(service.create_work_log(owner, data)),
        )

    async def _v2_list_work_logs(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            rows = service.list_work_logs(owner, limit=10)
            if not rows:
                return "No work logs yet. Use <code>/log ...</code>."
            return "<b>Recent work logs</b>\n" + "\n".join(
                f"• <b>#{row.public_id}</b> {escape(row.original_text[:120])}"
                for row in rows
            )

        await self._domain_reply(message, operation)

    async def _v2_edit_work_log(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) != 3 or not parts[1].isdigit():
            await self._usage(message, "/editlog ID replacement text")
            return
        record_id, text = int(parts[1]), parts[2]

        def operation(service, owner):
            current = service.get_work_log_by_public_id(owner, record_id)
            row = service.update_work_log(
                owner,
                current.id,
                WorkLogUpdate(version=current.version, original_text=text),
            )
            return f"✅ Work log <b>#{row.public_id}</b> updated."

        await self._domain_reply(message, operation)

    async def _v2_delete_work_log(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deletelog",
            "work log",
            lambda service, owner, record_id: service.delete_work_log(
                owner, service.get_work_log_by_public_id(owner, record_id).id
            ),
        )

    async def _v2_create_note(self, message: TelegramMessage) -> None:
        body = self._command_body(message)
        if not body:
            await self._usage(message, "/note note text")
            return
        data = NoteCreate(
            body=body,
            capture_source="telegram_text",
            idempotency_key=self._telegram_idempotency(message, "note"),
        )
        await self._domain_reply(
            message,
            lambda service, owner: (
                lambda row: f"✅ Note <b>#{row.public_id}</b> saved."
            )(service.create_note(owner, data)),
        )

    async def _v2_list_notes(self, message: TelegramMessage) -> None:
        query = self._command_body(message) or None

        def operation(service, owner):
            rows = service.list_notes(owner, search=query, limit=10)
            if not rows:
                return "No matching notes."
            return "<b>Notes</b>\n" + "\n".join(
                f"{'📌' if row.pinned else '•'} <b>#{row.public_id}</b> "
                f"{escape(row.title[:100])}"
                for row in rows
            )

        await self._domain_reply(message, operation)

    async def _v2_edit_note(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) != 3 or not parts[1].isdigit():
            await self._usage(message, "/editnote ID replacement text")
            return
        record_id, body = int(parts[1]), parts[2]

        def operation(service, owner):
            current = service.get_note_by_public_id(owner, record_id)
            row = service.update_note(
                owner,
                current.id,
                NoteUpdate(version=current.version, body=body),
            )
            return f"✅ Note <b>#{row.public_id}</b> updated."

        await self._domain_reply(message, operation)

    async def _v2_toggle_note_pin(self, message: TelegramMessage) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(message, "/pin NOTE_ID")
            return

        def operation(service, owner):
            current = service.get_note_by_public_id(owner, record_id)
            row = service.update_note(
                owner,
                current.id,
                NoteUpdate(
                    version=current.version,
                    pinned=not current.pinned,
                ),
            )
            state = "pinned" if row.pinned else "unpinned"
            return f"✅ Note <b>#{row.public_id}</b> {state}."

        await self._domain_reply(message, operation)

    async def _v2_delete_note(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deletenote",
            "note",
            lambda service, owner, record_id: service.delete_note(
                owner, service.get_note_by_public_id(owner, record_id).id
            ),
        )

    async def _v2_create_expense(self, message: TelegramMessage) -> None:
        await self._v2_create_ledger_direction(message, "expense")

    async def _v2_create_income(self, message: TelegramMessage) -> None:
        await self._v2_create_ledger_direction(message, "income")

    async def _v2_create_ledger_direction(
        self,
        message: TelegramMessage,
        direction: str,
    ) -> None:
        parts = (message.text or "").split(maxsplit=3)
        if len(parts) != 4:
            await self._usage(
                message,
                f"/{direction} AMOUNT CURRENCY DESCRIPTION",
            )
            return
        try:
            data = LedgerCreate(
                direction=direction,
                amount=Decimal(parts[1]),
                currency=parts[2],
                description=parts[3],
                category=guess_category(parts[3]),
                timezone=settings.timezone,
                capture_source="telegram_text",
                transaction_at_local=datetime.fromtimestamp(message.date, timezone.utc),
                idempotency_key=self._telegram_idempotency(message, direction),
            )
        except Exception as exc:
            await self.telegram.send_message(
                message.chat.get("id"),
                f"❌ {escape(str(exc))}",
            )
            return

        def operation(service: DomainServices, owner: int) -> str:
            # The owner's timezone decides which local day the entry counts on.
            owner_timezone = service.get_schedule_preferences(owner)["timezone"]
            row = service.create_ledger_entry(
                owner, data.model_copy(update={"timezone": owner_timezone})
            )
            category = f" · {escape(row.category)}" if row.category else ""
            return (
                f"✅ {direction.title()} <b>#{row.public_id}</b> saved{category}."
                f"{budget_warning_for(service.session, row)}"
            )

        await self._domain_reply(message, operation)

    async def _v2_list_ledger(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            rows = service.list_ledger_entries(owner, limit=10)
            today = datetime.now(ZoneInfo(settings.timezone)).date()
            start = today.replace(day=1)
            totals = service.summarize_ledger(
                owner,
                start_date=start,
                end_date=today,
            )
            if not rows:
                return "No ledger entries yet."
            total_text = "\n".join(
                f"• {item['currency']}: income "
                f"{self._money_value(item['income_minor'], item['currency'])}, "
                f"expense {self._money_value(item['expense_minor'], item['currency'])}"
                for item in totals
            )
            row_text = "\n".join(
                f"• <b>#{row.public_id}</b> {row.direction} "
                f"{self._money_value(row.amount_minor, row.currency)} — "
                f"{escape(row.description[:80])}"
                for row in rows
            )
            return f"<b>This month's ledger</b>\n{total_text}\n\n{row_text}"

        await self._domain_reply(message, operation)

    async def _v2_edit_ledger(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=4)
        if len(parts) != 5 or not parts[1].isdigit():
            await self._usage(
                message,
                "/editledger ID AMOUNT CURRENCY DESCRIPTION",
            )
            return
        try:
            record_id = int(parts[1])
            update_amount = Decimal(parts[2])
            update_data = (parts[3], parts[4])
        except InvalidOperation:
            await self._usage(
                message,
                "/editledger ID AMOUNT CURRENCY DESCRIPTION",
            )
            return

        def operation(service, owner):
            current = service.get_ledger_entry_by_public_id(owner, record_id)
            row = service.update_ledger_entry(
                owner,
                current.id,
                LedgerUpdate(
                    version=current.version,
                    amount=update_amount,
                    currency=update_data[0],
                    description=update_data[1],
                ),
            )
            return f"✅ Ledger entry <b>#{row.public_id}</b> updated."

        await self._domain_reply(message, operation)

    async def _v2_delete_ledger(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deleteledger",
            "ledger entry",
            lambda service, owner, record_id: service.delete_ledger_entry(
                owner, service.get_ledger_entry_by_public_id(owner, record_id).id
            ),
        )

    async def _v2_create_goal(self, message: TelegramMessage) -> None:
        body = self._command_body(message)
        if not body:
            await self._usage(message, "/goal goal title")
            return
        data = GoalCreate(
            title=body,
            idempotency_key=self._telegram_idempotency(message, "goal"),
        )
        await self._domain_reply(
            message,
            lambda service, owner: (lambda row: f"✅ Goal <b>#{row.id}</b> created.")(
                service.create_goal(owner, data)
            ),
        )

    async def _v2_list_goals(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            rows = service.list_goals(owner, limit=20)
            if not rows:
                return "No goals yet. Use <code>/goal ...</code>."
            return "<b>Goals</b>\n" + "\n".join(
                f"• <b>#{row.id}</b> [{row.status}] "
                f"{escape(row.title[:100])} ({row.current_value}"
                f"{' / ' + str(row.target_value) if row.target_value is not None else ''}"
                f"{' ' + escape(row.unit) if row.unit else ''})"
                for row in rows
            )

        await self._domain_reply(message, operation)

    async def _v2_edit_goal(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=2)
        if len(parts) != 3 or not parts[1].isdigit():
            await self._usage(message, "/editgoal ID replacement title")
            return
        await self._update_goal_command(
            message,
            int(parts[1]),
            lambda version: GoalUpdate(version=version, title=parts[2]),
            "updated",
        )

    async def _v2_progress_goal(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split()
        if len(parts) != 3 or not parts[1].isdigit():
            await self._usage(message, "/goalprogress ID CURRENT_VALUE")
            return
        try:
            value = Decimal(parts[2])
        except InvalidOperation:
            await self._usage(message, "/goalprogress ID CURRENT_VALUE")
            return
        await self._update_goal_command(
            message,
            int(parts[1]),
            lambda version: GoalUpdate(
                version=version,
                current_value=value,
            ),
            "progress updated",
        )

    async def _v2_complete_goal(self, message: TelegramMessage) -> None:
        await self._goal_status_command(message, "completed")

    async def _v2_pause_goal(self, message: TelegramMessage) -> None:
        await self._goal_status_command(message, "paused")

    async def _goal_status_command(
        self,
        message: TelegramMessage,
        goal_status: str,
    ) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(message, f"{message.text.split()[0]} GOAL_ID")
            return
        await self._update_goal_command(
            message,
            record_id,
            lambda version: GoalUpdate(
                version=version,
                status=goal_status,
            ),
            goal_status,
        )

    async def _update_goal_command(
        self,
        message: TelegramMessage,
        record_id: int,
        update_factory,
        result_text: str,
    ) -> None:
        def operation(service, owner):
            current = service.get_goal(owner, record_id)
            row = service.update_goal(
                owner,
                record_id,
                update_factory(current.version),
            )
            return f"✅ Goal <b>#{row.id}</b> {result_text}."

        await self._domain_reply(message, operation)

    async def _v2_delete_goal(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deletegoal",
            "goal",
            lambda service, owner, record_id: service.delete_goal(owner, record_id),
        )

    async def _v2_create_reminder(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=5)
        if len(parts) != 6 or parts[1] not in {"once", "daily", "weekly"}:
            await self._usage(
                message,
                "/remind once|daily|weekly YYYY-MM-DD HH:MM TIMEZONE TITLE",
            )
            return
        try:
            start_at = datetime.fromisoformat(f"{parts[2]}T{parts[3]}")
            data = ReminderCreate(
                title=parts[5],
                schedule_type=parts[1],
                start_at_local=start_at,
                timezone=parts[4],
                weekday=(start_at.weekday() if parts[1] == "weekly" else None),
                idempotency_key=self._telegram_idempotency(message, "reminder"),
            )
        except Exception as exc:
            await self.telegram.send_message(
                message.chat.get("id"),
                f"❌ {escape(str(exc))}",
            )
            return
        await self._domain_reply(
            message,
            lambda service, owner: (
                lambda row: f"✅ Reminder <b>#{row.id}</b> scheduled."
            )(service.create_reminder(owner, data)),
        )

    async def _v2_list_reminders(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            rows = service.list_reminders(owner, limit=20)
            if not rows:
                return "No reminders yet."
            return "<b>Reminders</b>\n" + "\n".join(
                f"• <b>#{row.id}</b> [{'active' if row.enabled else 'paused'}] "
                f"{escape(row.title[:100])} — {row.next_run_at_utc}"
                for row in rows
            )

        await self._domain_reply(message, operation)

    async def _v2_edit_reminder(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split(maxsplit=5)
        if len(parts) != 6 or not parts[1].isdigit():
            await self._usage(
                message,
                "/editreminder ID YYYY-MM-DD HH:MM TIMEZONE TITLE",
            )
            return
        try:
            record_id = int(parts[1])
            start_at = datetime.fromisoformat(f"{parts[2]}T{parts[3]}")
        except ValueError:
            await self._usage(
                message,
                "/editreminder ID YYYY-MM-DD HH:MM TIMEZONE TITLE",
            )
            return

        def operation(service, owner):
            current = service.get_reminder(owner, record_id)
            row = service.update_reminder(
                owner,
                record_id,
                ReminderUpdate(
                    version=current.version,
                    title=parts[5],
                    start_at_local=start_at,
                    timezone=parts[4],
                    weekday=(
                        start_at.weekday()
                        if current.schedule_type == "weekly"
                        else None
                    ),
                ),
            )
            return f"✅ Reminder <b>#{row.id}</b> updated."

        await self._domain_reply(message, operation)

    async def _v2_pause_reminder(self, message: TelegramMessage) -> None:
        await self._reminder_enabled_command(message, False)

    async def _v2_resume_reminder(self, message: TelegramMessage) -> None:
        await self._reminder_enabled_command(message, True)

    async def _reminder_enabled_command(
        self,
        message: TelegramMessage,
        enabled: bool,
    ) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(
                message,
                "/pausereminder ID or /resumereminder ID",
            )
            return

        def operation(service, owner):
            current = service.get_reminder(owner, record_id)
            row = service.update_reminder(
                owner,
                record_id,
                ReminderUpdate(version=current.version, enabled=enabled),
            )
            state = "resumed" if enabled else "paused"
            return f"✅ Reminder <b>#{row.id}</b> {state}."

        await self._domain_reply(message, operation)

    async def _v2_delete_reminder(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deletereminder",
            "reminder",
            lambda service, owner, record_id: service.delete_reminder(owner, record_id),
        )

    async def _v2_delete_by_id(
        self,
        message: TelegramMessage,
        command: str,
        label: str,
        delete_operation,
    ) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(message, f"/{command} ID")
            return

        def operation(service, owner):
            delete_operation(service, owner, record_id)
            return f"✅ {label.title()} <b>#{record_id}</b> deleted."

        await self._domain_reply(message, operation)

    async def _v2_create_food(self, message: TelegramMessage) -> None:
        body = self._command_body(message)
        if not body:
            await self._usage(
                message,
                "/food 50 g paneer, 2 medium rotis",
            )
            return
        data = NutritionDraftCreate(
            original_text=body,
            timezone=settings.timezone,
            logged_at_local=datetime.fromtimestamp(message.date, timezone.utc),
            idempotency_key=self._telegram_idempotency(message, "food"),
        )

        def operation(service, owner):
            log = service.estimate_nutrition_draft(
                owner,
                data,
                get_nutrition_provider(settings.nutrition_provider),
            )
            if log.clarification_question:
                return (
                    (
                        f"❓ <b>Food draft #{log.public_id}</b>\n"
                        f"{escape(log.clarification_question)}\n\n"
                        f"Original entry preserved. Use "
                        f"<code>/savefoodnote {log.public_id}</code> to keep it "
                        "without estimates."
                    ),
                    log.status,
                    log.public_id,
                )
            lines = [
                f"• {escape(item.normalized_name)}: "
                f"{item.quantity_value} {escape(item.quantity_unit or '')}, "
                f"approximately {item.calories} kcal and "
                f"{item.protein_grams} g protein"
                for item in log.items
            ]
            assumptions = "\n".join(
                f"• {escape(value)}" for value in (log.visible_assumptions or [])
            )
            assumption_text = (
                f"\n\n<b>Visible assumptions</b>\n{assumptions}" if assumptions else ""
            )
            status_text = (
                "Saved automatically using your preference."
                if log.status == "confirmed"
                else "Tap Correct to count this meal, or Wrong to discard it."
            )
            return (
                (
                    f"<b>Food preview #{log.public_id}</b>\n"
                    + "\n".join(lines)
                    + f"\n\nApproximately {log.total_calories} kcal, "
                    f"{log.total_protein_grams} g protein."
                    + assumption_text
                    + f"\n\n{status_text}"
                ),
                log.status,
                log.public_id,
            )

        try:
            text, status, record_id = await asyncio.to_thread(
                self._run_domain,
                message,
                operation,
            )
            reply_markup = (
                {
                    "inline_keyboard": [
                        [
                            {
                                "text": "✅ Correct",
                                "callback_data": f"nutrition:confirm:{record_id}",
                            },
                            {
                                "text": "❌ Wrong",
                                "callback_data": f"nutrition:cancel:{record_id}",
                            },
                        ]
                    ]
                }
                if status == "draft"
                else None
            )
            await self.telegram.send_message(
                message.chat.get("id"),
                text,
                reply_markup=reply_markup,
            )
        except (DomainError, ValueError, InvalidOperation) as exc:
            await self.telegram.send_message(
                message.chat.get("id"),
                f"❌ {escape(str(exc))}",
            )
        except Exception:
            logger.exception("Food preview command failed")
            await self.telegram.send_message(
                message.chat.get("id"),
                "❌ I could not estimate that meal. Please try again.",
            )

    async def _v2_confirm_food(self, message: TelegramMessage) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(message, "/confirmfood FOOD_ID")
            return

        def operation(service, owner):
            current = service.get_nutrition_log_by_public_id(owner, record_id)
            log = service.confirm_nutrition_log(owner, current.id, current.version)
            return (
                f"✅ Food log <b>#{log.public_id}</b> confirmed at approximately "
                f"{log.total_calories} kcal and "
                f"{log.total_protein_grams} g protein."
            )

        await self._domain_reply(message, operation)

    async def _v2_save_unestimated_food(self, message: TelegramMessage) -> None:
        record_id = self._single_id(message)
        if record_id is None:
            await self._usage(message, "/savefoodnote FOOD_ID")
            return

        def operation(service, owner):
            current = service.get_nutrition_log_by_public_id(owner, record_id)
            log = service.save_unestimated_nutrition_log(
                owner, current.id, current.version
            )
            return (
                f"✅ Food note <b>#{log.public_id}</b> saved without nutrition "
                "estimates."
            )

        await self._domain_reply(message, operation)

    async def _v2_edit_food_item(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split()
        if len(parts) != 7 or not parts[1].isdigit() or not parts[2].isdigit():
            await self._usage(
                message,
                "/editfood FOOD_ID ITEM_ID QUANTITY UNIT CALORIES PROTEIN",
            )
            return
        try:
            log_id = int(parts[1])
            item_id = int(parts[2])
            quantity = Decimal(parts[3])
            calories = Decimal(parts[5])
            protein = Decimal(parts[6])
            unit = parts[4]
        except InvalidOperation:
            await self._usage(
                message,
                "/editfood FOOD_ID ITEM_ID QUANTITY UNIT CALORIES PROTEIN",
            )
            return

        def operation(service, owner):
            current = service.get_nutrition_log_by_public_id(owner, log_id)
            item = service.get_nutrition_item(owner, current.id, item_id)
            log = service.update_nutrition_item(
                owner,
                current.id,
                item_id,
                NutritionItemUpdate(
                    version=item.version,
                    quantity_value=quantity,
                    quantity_unit=unit,
                    calories=calories,
                    protein_grams=protein,
                ),
            )
            return (
                f"✅ Food log <b>#{log.public_id}</b> updated. New approximate "
                f"total: {log.total_calories} kcal, "
                f"{log.total_protein_grams} g protein."
            )

        await self._domain_reply(message, operation)

    async def _v2_delete_food(self, message: TelegramMessage) -> None:
        await self._v2_delete_by_id(
            message,
            "deletefood",
            "food log",
            lambda service, owner, record_id: service.delete_nutrition_log(
                owner, service.get_nutrition_log_by_public_id(owner, record_id).id
            ),
        )

    async def _v2_nutrition_summary(self, message: TelegramMessage) -> None:
        body = self._command_body(message)
        try:
            local_date = (
                date.fromisoformat(body)
                if body
                else datetime.now(ZoneInfo(settings.timezone)).date()
            )
        except ValueError:
            await self._usage(message, "/nutrition [YYYY-MM-DD]")
            return

        def operation(service, owner):
            self._consume_summary_quota(service, owner)
            summary = service.summarize_nutrition(owner, local_date, local_date)
            meals = service.list_nutrition_logs(
                owner,
                start_date=local_date,
                end_date=local_date,
                status="confirmed",
                limit=50,
            )
            target_lines = []
            if summary["calorie_target"] is not None:
                target_lines.append(f"Calorie target: {summary['calorie_target']} kcal")
            if summary["protein_target_grams"] is not None:
                target_lines.append(
                    f"Protein target: " f"{summary['protein_target_grams']} g"
                )
            targets = "\n" + "\n".join(target_lines) if target_lines else ""
            meal_lines = (
                "\n".join(
                    f"• {escape((row.meal_name or row.original_text)[:120])}: "
                    f"approximately {row.total_calories} kcal, "
                    f"{row.total_protein_grams} g protein"
                    for row in reversed(meals)
                )
                if meals
                else "No confirmed meals."
            )
            return (
                f"<b>Nutrition for {local_date}</b>\n"
                f"{meal_lines}\n\n"
                f"<b>Total:</b> approximately {summary['total_calories']} kcal, "
                f"{summary['total_protein_grams']} g protein\n"
                f"Confirmed meals: {summary['confirmed_meals']}\n"
                f"Unestimated food notes: {summary['unestimated_meals']}"
                f"{targets}"
            )

        await self._domain_reply(message, operation)

    async def _v2_nutrition_targets(self, message: TelegramMessage) -> None:
        parts = (message.text or "").split()
        if len(parts) not in {3, 5}:
            await self._usage(
                message,
                "/nutritiontargets CALORIES PROTEIN [CARBS FAT]",
            )
            return
        try:
            calories = Decimal(parts[1])
            protein = Decimal(parts[2])
            carbs = Decimal(parts[3]) if len(parts) == 5 else None
            fat = Decimal(parts[4]) if len(parts) == 5 else None
        except InvalidOperation:
            await self._usage(
                message,
                "/nutritiontargets CALORIES PROTEIN [CARBS FAT]",
            )
            return

        def operation(service, owner):
            preferences = service.get_nutrition_preferences(owner)
            updated = service.update_nutrition_preferences(
                owner,
                NutritionPreferenceUpdate(
                    version=preferences.version,
                    calorie_target=calories,
                    protein_target_grams=protein,
                    carbohydrate_target_grams=carbs,
                    fat_target_grams=fat,
                ),
            )
            return (
                "✅ Your own nutrition targets were saved: "
                f"{updated.calorie_target} kcal and "
                f"{updated.protein_target_grams} g protein."
            )

        await self._domain_reply(message, operation)

    async def _v2_today_summary(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            self._consume_summary_quota(service, owner)
            preferences = service.get_schedule_preferences(owner)
            local_date = datetime.now(ZoneInfo(preferences["timezone"])).date()
            work = service.list_work_logs(
                owner,
                start_date=local_date,
                end_date=local_date,
                limit=20,
            )
            ledger = service.summarize_ledger(
                owner,
                start_date=local_date,
                end_date=local_date,
            )
            nutrition = service.summarize_nutrition(
                owner,
                local_date,
                local_date,
            )
            work_text = (
                "No work logs"
                if not work
                else "; ".join(escape(row.original_text[:100]) for row in work)
            )
            money_text = (
                "No ledger entries"
                if not ledger
                else "; ".join(
                    f"{row['currency']}: expense {row['expense_minor']}, "
                    f"income {row['income_minor']} minor units"
                    for row in ledger
                )
            )
            return (
                f"<b>Today — {local_date}</b>\n"
                f"Work: {work_text}\n"
                f"Money: {money_text}\n"
                f"Nutrition: approximately {nutrition['total_calories']} kcal, "
                f"{nutrition['total_protein_grams']} g protein"
            )

        await self._domain_reply(message, operation)

    async def _v2_week_summary(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            self._consume_summary_quota(service, owner)
            preferences = service.get_schedule_preferences(owner)
            local_date = datetime.now(ZoneInfo(preferences["timezone"])).date()
            start = local_date - timedelta(days=local_date.weekday())
            work = service.list_work_logs(
                owner,
                start_date=start,
                end_date=local_date,
                limit=50,
            )
            if not work:
                return f"No work logs from {start} through {local_date}."
            return f"<b>This week — {start} to {local_date}</b>\n" + "\n".join(
                f"• {escape(row.original_text[:140])}" for row in work
            )

        await self._domain_reply(message, operation)

    async def _v2_spending_summary(self, message: TelegramMessage) -> None:
        def operation(service, owner):
            self._consume_summary_quota(service, owner)
            today = datetime.now(ZoneInfo(settings.timezone)).date()
            start = today.replace(day=1)
            totals = service.summarize_ledger(
                owner,
                start_date=start,
                end_date=today,
            )
            if not totals:
                return "No ledger entries this month."
            return f"<b>This month — {start} to {today}</b>\n" + "\n".join(
                f"{row['currency']}: expenses "
                f"{self._money_value(row['expense_minor'], row['currency'])}, "
                f"income {self._money_value(row['income_minor'], row['currency'])}"
                for row in totals
            )

        await self._domain_reply(message, operation)

    async def _v2_settings_link(self, message: TelegramMessage) -> None:
        await self.telegram.send_message(
            message.chat.get("id"),
            "Open the authenticated Telegram Mini App to edit settings."
            + (
                f"\n{escape(settings.telegram_mini_app_url)}"
                if settings.telegram_mini_app_url
                else ""
            ),
        )

    async def _v2_vault_link(self, message: TelegramMessage) -> None:
        if not settings.vault_enabled:
            await self.telegram.send_message(
                message.chat.get("id"),
                "The encrypted private facts vault is not enabled on this deployment.",
            )
            return
        url = settings.telegram_mini_app_url
        reply_markup = (
            {
                "inline_keyboard": [
                    [{"text": "Open private vault", "web_app": {"url": url}}]
                ]
            }
            if url.startswith("https://")
            else None
        )
        await self.telegram.send_message(
            message.chat.get("id"),
            "Open the recently authenticated Mini App and choose Vault. "
            "You can also ask for an item by its label; I show a masked match "
            "and require a separate reveal tap. Secret values are never sent "
            "to the AI, and revealed chat messages are auto-deleted.",
            reply_markup=reply_markup,
        )

    async def _v2_export_link(self, message: TelegramMessage) -> None:
        await self.telegram.send_message(
            message.chat.get("id"),
            "Open the Mini App's Export data screen for a private JSON or "
            "CSV ZIP download."
            + (
                f"\n{escape(settings.telegram_mini_app_url)}"
                if settings.telegram_mini_app_url
                else ""
            ),
        )

    async def _v2_delete_account_link(self, message: TelegramMessage) -> None:
        await self.telegram.send_message(
            message.chat.get("id"),
            "Account deletion requires recent Telegram authentication, the "
            "exact confirmation phrase, acknowledgement, and final "
            "confirmation in the Mini App."
            + (
                f"\n{escape(settings.telegram_mini_app_url)}"
                if settings.telegram_mini_app_url
                else ""
            ),
        )

    async def _usage(self, message: TelegramMessage, value: str) -> None:
        await self.telegram.send_message(
            message.chat.get("id"),
            f"Usage: <code>{escape(value)}</code>",
        )

    @staticmethod
    def _single_id(message: TelegramMessage) -> int | None:
        parts = (message.text or "").split()
        if len(parts) != 2 or not parts[1].isdigit():
            return None
        return int(parts[1])
