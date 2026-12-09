"""Bounded assistant orchestration over tenant-scoped domain operations."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from html import escape
import json
import re
from typing import Callable
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy.orm import Session

from abuse_controls import GlobalQuotaExceeded, QuotaExceeded, QuotaService
from assistant.context import build_owner_context, build_time_context
from fast_paths import guess_category, parse_explicit_note
from assistant.providers import IntentProvider
from assistant.schemas import (
    READ_ONLY_ACTIONS,
    AgentProposal,
    ClarificationAction,
    CreateGoalAction,
    CreateLedgerAction,
    CreateNoteAction,
    CreateNutritionAction,
    CreateReminderAction,
    CreateWorkLogAction,
    DeleteManyRecordsAction,
    DeleteRecordAction,
    ListRecordsAction,
    QueryAction,
    RetrievePrivateFactAction,
    RecordGoalProgressAction,
    SetRecordStatusAction,
    SmalltalkAction,
    UnsupportedAction,
    UpdateRecordAction,
    UpdateSettingsAction,
)
from domain.budgets import budget_warning_for
from domain.errors import DomainError, RecordNotFound
from domain.schemas import (
    EstimatedNutritionItem,
    GoalCreate,
    LedgerCreate,
    NoteCreate,
    NutritionDraftCreate,
    NutritionManualSave,
    ReminderCreate,
    WorkLogCreate,
)
from domain.services import DomainServices
from nutrition.providers import NutritionEstimationProvider
from public_models import (
    AgentAction,
    AgentPendingAction,
    AgentRun,
    LedgerEntry,
    Note,
    NutritionLog,
    PublicUser,
    Reminder,
    TrackedGoal,
    WorkLog,
)

from assistant.types import (  # noqa: E402,F401 - re-exported
    CAPABILITY_HINT,
    OPEN_PENDING_STATES,
    UTC,
    ActorContext,
    AssistantReply,
)
from assistant.mutations import MutationMixin  # noqa: E402
from assistant.references import ReferenceMixin  # noqa: E402
from assistant.retrieval import RetrievalMixin  # noqa: E402
from assistant.vault import VaultMixin  # noqa: E402
from telegram_fast_capture import friendly_time, money  # noqa: E402

# Creates whose only risk is a wrong record, which one Undo tap removes.
AUTO_SAVE_ACTIONS = (
    CreateWorkLogAction,
    CreateNoteAction,
    CreateLedgerAction,
    CreateReminderAction,
)


def _clip(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class BoundedAssistant(VaultMixin, ReferenceMixin, MutationMixin, RetrievalMixin):
    """Validates untrusted model proposals before calling named tools."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        provider: IntentProvider,
        nutrition_provider: NutritionEstimationProvider,
        *,
        min_confidence: float = 0.8,
        pending_ttl_minutes: int = 30,
        max_input_length: int = 4000,
        daily_ai_limit: int = 25,
        daily_summary_limit: int = 30,
        global_daily_ai_limit: int = 0,
        clock: Callable[[], datetime] | None = None,
        auto_save_confidence: float = 0.9,
    ):
        self.session_factory = session_factory
        self.provider = provider
        self.nutrition_provider = nutrition_provider
        self.min_confidence = min_confidence
        self.pending_ttl_minutes = pending_ttl_minutes
        self.max_input_length = max_input_length
        self.daily_ai_limit = daily_ai_limit
        self.daily_summary_limit = daily_summary_limit
        # Zero disables the deployment-wide ceiling; a private deployment does
        # not need one, a public one does.
        self.global_daily_ai_limit = global_daily_ai_limit
        self.clock = clock or (lambda: datetime.now(UTC))
        self.auto_save_confidence = auto_save_confidence

    def handle(
        self,
        actor: ActorContext,
        text: str,
        *,
        update_id: int,
        review_required: bool = False,
        quota_reserved: bool = False,
        source: str = "text",
    ) -> AssistantReply:
        text = text.strip()
        if not text or len(text) > self.max_input_length:
            return AssistantReply(
                "Please send a shorter, non-empty request.",
                "rejected",
            )
        if self._is_direct_account_reset_request(text):
            return AssistantReply(
                "For safety, voice and ordinary chat can never erase your whole "
                "account. If you intend a permanent reset, type "
                "<code>/deleteaccount DELETE MY ACCOUNT</code> exactly; I will still "
                "ask for one final tap.",
                "rejected",
            )
        idempotency_key = f"agent:{actor.telegram_id}:{update_id}"
        existing = self._existing_reply(actor.telegram_id, idempotency_key)
        if existing is not None:
            return existing
        if source == "voice" and self._looks_like_vault_save(text):
            return AssistantReply(
                "For your security, credentials and other vault items cannot be "
                "saved from a voice message. Open the Mini App and add the item "
                "in Vault instead. You can still ask me by voice to retrieve an "
                "existing vault item.",
                "rejected",
            )
        try:
            vault_capture = self._parse_vault_capture(text)
        except (ValidationError, ValueError) as exc:
            if isinstance(exc, ValidationError):
                detail = str(exc.errors()[0].get("msg", "Invalid vault value"))
                detail = detail.removeprefix("Value error, ")
            else:
                detail = str(exc)
            return AssistantReply(
                f"I could not save that vault item: {escape(detail)}.",
                "rejected",
            )
        if vault_capture is not None:
            return self._prepare_private_fact_create(
                actor,
                text,
                update_id,
                idempotency_key,
                vault_capture,
            )
        explicit_note = parse_explicit_note(text)
        if explicit_note is not None:
            # "Create a note that says ..." is stored verbatim without asking
            # the model, so instruction-shaped note text can never be split
            # into extra actions.
            owner_id, run_id, _ = self._start_run(
                actor,
                text,
                update_id,
                consume_ai_quota=False,
            )
            return self._apply_proposal(
                owner_id,
                run_id,
                AgentProposal(
                    confidence=1,
                    action=CreateNoteAction(kind="create_note", body=explicit_note),
                ),
                update_id=update_id,
                idempotency_key=idempotency_key,
                review_required=review_required,
            )
        manual_nutrition = self._parse_manual_nutrition(text)
        if manual_nutrition is not None:
            owner_id, run_id, default_timezone = self._start_run(
                actor,
                text,
                update_id,
                consume_ai_quota=False,
            )
            proposal = AgentProposal(
                confidence=1,
                action=CreateNutritionAction(
                    kind="create_nutrition_log",
                    text=text,
                    meal_name=manual_nutrition["meal_name"],
                    timezone=default_timezone,
                    calories=manual_nutrition["calories"],
                    protein_grams=manual_nutrition["protein_grams"],
                ),
            )
            return self._apply_proposal(
                owner_id,
                run_id,
                proposal,
                update_id=update_id,
                idempotency_key=idempotency_key,
                review_required=review_required,
            )
        try:
            owner_id, run_id, default_timezone = self._start_run(
                actor,
                text,
                update_id,
                consume_ai_quota=not quota_reserved,
                provider_used=True,
            )
        except GlobalQuotaExceeded:
            return AssistantReply(
                "I am at capacity right now and cannot interpret new requests "
                "today. Slash commands still work, and this resets at midnight "
                "UTC.",
                "rejected",
            )
        except QuotaExceeded:
            return AssistantReply(
                "Your daily assistant limit has been reached. "
                "Deterministic slash commands still work.",
                "rejected",
            )
        context = self._model_context(owner_id, default_timezone)
        try:
            raw = self.provider.classify(text, context=context)
            proposal = AgentProposal.model_validate(raw)
            proposal = self._apply_context_defaults(proposal, default_timezone)
            proposal = self._normalize_contextual_queries(
                proposal,
                text,
                default_timezone,
            )
        except ValidationError:
            self._fail_run(run_id, "invalid_provider_schema")
            return AssistantReply(
                "I did not understand that confidently enough to act, so nothing "
                "was saved. Please try once more in a short sentence.",
                "failed",
            )
        except Exception:
            self._fail_run(run_id, "provider_failure")
            return AssistantReply(
                "I could not interpret that message just now, so nothing was saved. "
                "Please resend it, or use /help for a direct command.",
                "failed",
            )
        return self._apply_proposal(
            owner_id,
            run_id,
            proposal,
            update_id=update_id,
            idempotency_key=idempotency_key,
            review_required=review_required,
        )

    def _owner_timezone(self, owner_id: int) -> str:
        with self.session_factory() as session:
            return DomainServices(session).get_schedule_preferences(owner_id)[
                "timezone"
            ]

    def _model_context(self, owner_id: int, default_timezone: str) -> dict:
        """Precomputed dates and a compact owner profile for the model."""
        now = self.clock()
        context: dict = {"time": build_time_context(now, default_timezone)}
        try:
            with self.session_factory() as session:
                profile = build_owner_context(
                    session,
                    owner_id,
                    now_utc=now,
                    timezone_name=default_timezone,
                )
        except Exception:
            # The profile only improves accuracy; never fail a turn over it.
            profile = {}
        if profile:
            context["profile"] = profile
        return context

    @staticmethod
    def _apply_context_defaults(
        proposal: AgentProposal, default_timezone: str
    ) -> AgentProposal:
        """Fill fields the model may omit with the owner's own defaults.

        Several actions default their timezone to UTC in the schema; an omitted
        timezone must mean the user's timezone, not UTC.
        """
        rewritten = []
        for action in proposal.proposed_actions:
            if (
                "timezone" in type(action).model_fields
                and "timezone" not in action.model_fields_set
                and getattr(action, "timezone", None) in (None, "UTC")
            ):
                action = action.model_copy(update={"timezone": default_timezone})
            rewritten.append(action)
        return proposal.model_copy(
            update={
                "action": rewritten[0] if proposal.action is not None else None,
                "actions": rewritten if proposal.actions is not None else None,
            }
        )

    def _normalize_contextual_queries(
        self,
        proposal: AgentProposal,
        text: str,
        default_timezone: str,
    ) -> AgentProposal:
        """Make explicit time/ranking words authoritative over model omissions."""
        normalized = " ".join(text.casefold().split())
        rewritten = []
        for action in proposal.proposed_actions:
            if not isinstance(action, (QueryAction, ListRecordsAction)):
                rewritten.append(action)
                continue
            updates = {}
            try:
                zone = ZoneInfo(action.timezone or default_timezone)
            except Exception:
                zone = ZoneInfo(default_timezone)
                updates["timezone"] = default_timezone
            today = self.clock().astimezone(zone).date()
            rolling = re.search(
                r"\b(?:last|past|previous)\s+(?P<hours>\d{1,4})\s*hours?\b",
                normalized,
            )
            if isinstance(action, QueryAction) and rolling:
                hours = min(int(rolling.group("hours")), 8_760)
                if action.query_type in {
                    "work",
                    "notes",
                    "nutrition",
                    "nutrition_advice",
                }:
                    updates.update(
                        lookback_hours=hours,
                        start_date=None,
                        end_date=None,
                    )
            if "last week" in normalized:
                current_week_start = today - timedelta(days=today.weekday())
                updates.update(
                    start_date=current_week_start - timedelta(days=7),
                    end_date=current_week_start - timedelta(days=1),
                )
                if isinstance(action, QueryAction) and action.query_type in {
                    "today",
                    "week",
                }:
                    updates["query_type"] = "work"
            elif "this week" in normalized:
                updates.update(
                    start_date=today - timedelta(days=today.weekday()),
                    end_date=today,
                )
            if "last month" in normalized:
                previous_end = today.replace(day=1) - timedelta(days=1)
                updates.update(
                    start_date=previous_end.replace(day=1),
                    end_date=previous_end,
                )
            elif "this month" in normalized:
                updates.update(start_date=today.replace(day=1), end_date=today)
            elif "yesterday" in normalized:
                yesterday = today - timedelta(days=1)
                updates.update(start_date=yesterday, end_date=yesterday)
            if (
                isinstance(action, QueryAction)
                and action.query_type == "nutrition"
                and re.search(
                    r"\b(?:suggest|recommend|advice|improve|better|change)\b",
                    normalized,
                )
            ):
                updates["query_type"] = "nutrition_advice"
            if (
                isinstance(action, QueryAction)
                and action.query_type == "spending"
                and action.ranking is None
            ):
                if re.search(r"\b(?:most|highest|maximum)\b", normalized):
                    updates["ranking"] = "highest"
                elif re.search(r"\b(?:least|lowest|minimum)\b", normalized):
                    updates["ranking"] = "lowest"
            if (
                isinstance(action, QueryAction)
                and action.query_type == "spending"
                and action.search is None
            ):
                match = re.search(
                    r"\b(?:spend|spent)\s+on\s+(?P<search>.+?)\s+"
                    r"(?:this|last)\s+month\b",
                    normalized,
                )
                if match:
                    updates["search"] = match.group("search").strip(' ,.?"')[:200]
            rewritten.append(action.model_copy(update=updates) if updates else action)
        return proposal.model_copy(
            update={
                "action": rewritten[0] if proposal.action is not None else None,
                "actions": rewritten if proposal.actions is not None else None,
            }
        )

    @staticmethod
    def _is_direct_account_reset_request(text: str) -> bool:
        """Recognise a direct reset request without scanning quoted note data."""
        normalized = " ".join(text.casefold().split())
        if re.match(
            r"^(?:create|save|write|remember|add|make)\b.*\b(?:note|log)\b",
            normalized,
        ):
            return False
        return bool(
            re.match(
                r"^(?:please\s+)?(?:i\s+(?:want|need|would\s+like)\s+"
                r"(?:you\s+)?to\s+)?(?:reset|delete|erase|remove)\b",
                normalized,
            )
            and re.search(
                r"\b(?:account|everything|all\s+(?:of\s+)?(?:my\s+)?data|"
                r"all\s+(?:of\s+)?(?:my\s+)?records)\b",
                normalized,
            )
        )

    @staticmethod
    def _parse_manual_nutrition(text: str) -> dict[str, Decimal | str] | None:
        """Extract exact whole-meal macros the user explicitly supplied."""
        if not re.search(
            r"^\s*(?:i\s+)?(?:ate|had|consumed)\b|^\s*(?:log|add|record)\b.*\bfood\b",
            text,
            re.IGNORECASE,
        ):
            return None
        calorie_match = re.search(
            r"(?P<value>\d+(?:\.\d+)?)\s*(?:kcal|calories?|cals?)\b",
            text,
            re.IGNORECASE,
        )
        protein_match = re.search(
            r"(?P<value>\d+(?:\.\d+)?)\s*(?:g|grams?)?\s*(?:of\s+)?protein\b",
            text,
            re.IGNORECASE,
        ) or re.search(
            r"\bprotein\s*(?P<value>\d+(?:\.\d+)?)\s*(?:g|grams?)?\b",
            text,
            re.IGNORECASE,
        )
        if calorie_match is None or protein_match is None:
            return None
        cleaned = re.sub(
            r"\b\d+(?:\.\d+)?\s*(?:kcal|calories?|cals?)\b",
            " ",
            text,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\b\d+(?:\.\d+)?\s*(?:g|grams?)?\s*(?:of\s+)?protein\b|"
            r"\bprotein\s*\d+(?:\.\d+)?\s*(?:g|grams?)?\b",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"^\s*(?:i\s+)?(?:ate|had|consumed)\s+",
            "",
            cleaned,
            flags=re.IGNORECASE,
        )
        cleaned = re.sub(
            r"\b(?:with|and|containing|which has|that has)\b",
            " ",
            cleaned,
            flags=re.IGNORECASE,
        )
        meal_name = " ".join(cleaned.strip(" ,.;:-").split()) or "User-described meal"
        return {
            "meal_name": meal_name[:128],
            "calories": Decimal(calorie_match.group("value")),
            "protein_grams": Decimal(protein_match.group("value")),
        }

    # Two questions is generous for a bounded tracker. Anything beyond that is
    # a provider that cannot converge, not a user who is being unclear.
    MAX_CLARIFICATION_ROUNDS = 2

    def _abandon_clarification(self, pending: AgentPendingAction) -> AssistantReply:
        """Close a question loop and hand the user a concrete way forward."""
        with self.session_factory() as session:
            current = session.get(AgentPendingAction, pending.id)
            if current is not None and current.state == "clarification":
                current.state = "cancelled"
                current.resolved_at_utc = self.clock()
                session.commit()
        return AssistantReply(
            "I could not work that one out, so I have stopped asking and saved "
            "nothing. Try saying it as one complete sentence — for example "
            '"add an expense of 200 rupees for lunch" or "show my notes".',
            "cancelled",
        )

    def _open_pending_id(self, telegram_id: int, state: str) -> int | None:
        """Return the caller's newest unexpired pending item in ``state``."""
        with self.session_factory() as session:
            pending = (
                session.query(AgentPendingAction)
                .join(PublicUser, PublicUser.id == AgentPendingAction.owner_id)
                .filter(
                    PublicUser.telegram_id == telegram_id,
                    AgentPendingAction.state == state,
                )
                .order_by(AgentPendingAction.id.desc())
                .first()
            )
            if pending is None:
                return None
            expires = pending.expires_at_utc
            if expires.tzinfo is None:
                expires = expires.replace(tzinfo=UTC)
            return pending.id if expires > self.clock() else None

    def open_clarification_id(self, telegram_id: int) -> int | None:
        """Return the caller's newest unanswered question, if one is waiting.

        This lets a spoken or typed reply continue the conversation naturally
        instead of requiring the user to quote a command and a pending id.
        """
        return self._open_pending_id(telegram_id, "clarification")

    def open_confirmation_id(self, telegram_id: int) -> int | None:
        """Return a review that can be confirmed by an explicit chat reply."""
        return self._open_pending_id(telegram_id, "confirmation")

    def answer_clarification(
        self,
        actor: ActorContext,
        pending_id: int,
        answer: str,
        *,
        quota_reserved: bool = False,
    ) -> AssistantReply:
        pending = self._load_pending(actor.telegram_id, pending_id)
        if pending is None:
            return AssistantReply("Pending action not found.", "rejected")
        if pending.state != "clarification":
            return AssistantReply(
                "That action is not waiting for clarification.",
                "rejected",
            )
        if self._expire_if_needed(pending):
            return AssistantReply("That clarification has expired.", "expired")
        # Each unanswered round increments the version. Past the cap the
        # assistant is not converging, and asking again would loop forever
        # while burning provider calls on every turn.
        if pending.version > self.MAX_CLARIFICATION_ROUNDS:
            return self._abandon_clarification(pending)
        default_timezone = self._owner_timezone(pending.owner_id)
        context = self._model_context(pending.owner_id, default_timezone)
        context["pending"] = {
            "intended_kind": pending.action_type,
            "known_arguments": pending.proposed_arguments,
            "missing_fields": pending.missing_fields,
            "clarification_question": pending.prompt,
            "clarification_round": pending.version,
            "final_round": pending.version >= self.MAX_CLARIFICATION_ROUNDS,
        }
        if not quota_reserved:
            try:
                self._consume_ai_quota(pending.owner_id)
            except GlobalQuotaExceeded:
                return AssistantReply(
                    "I am at capacity right now and cannot interpret new requests "
                    "today. Slash commands still work, and this resets at midnight "
                    "UTC.",
                    "rejected",
                    pending_id=pending_id,
                )
            except QuotaExceeded:
                return AssistantReply(
                    "Your daily assistant limit has been reached.",
                    "rejected",
                    pending_id=pending_id,
                )
        try:
            proposal = AgentProposal.model_validate(
                self.provider.classify(answer.strip(), context=context)
            )
            proposal = self._apply_context_defaults(proposal, default_timezone)
        except ValidationError:
            return AssistantReply(
                "I did not understand that answer confidently enough. "
                "Nothing was saved.",
                "failed",
                pending_id=pending_id,
            )
        except Exception:
            return AssistantReply(
                "I could not interpret that answer just now. Please send it once more.",
                "failed",
                pending_id=pending_id,
            )
        with self.session_factory() as session:
            current = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.id == pending_id,
                    AgentPendingAction.owner_id == pending.owner_id,
                    AgentPendingAction.state == "clarification",
                )
                .one_or_none()
            )
            if current is None:
                return AssistantReply("Pending action not found.", "rejected")
            # The provider returns the batch shape, so the single-action field
            # is empty here. Read through the accessor that handles both.
            follow_up = next(
                (
                    action
                    for action in proposal.proposed_actions
                    if isinstance(action, ClarificationAction)
                ),
                None,
            )
            if follow_up is not None:
                if current.version >= self.MAX_CLARIFICATION_ROUNDS:
                    session.expunge(current)
                    return self._abandon_clarification(current)
                current.action_type = follow_up.intended_kind
                current.proposed_arguments = follow_up.known_arguments
                current.missing_fields = follow_up.missing_fields
                current.prompt = follow_up.question
                current.version += 1
                session.commit()
                return AssistantReply(
                    escape(follow_up.question),
                    "clarification",
                    pending_id=current.id,
                )
            run_id = current.run_id
            owner_id = current.owner_id
            update_id = current.original_update_id
            idempotency_key = current.idempotency_key
        reply = self._apply_proposal(
            owner_id,
            run_id,
            proposal,
            update_id=update_id,
            idempotency_key=idempotency_key,
            replace_existing=True,
        )
        if reply.status in {"completed", "rejected"}:
            with self.session_factory() as session:
                current = session.get(AgentPendingAction, pending_id)
                if current and current.state == "clarification":
                    current.state = (
                        "executed" if reply.status == "completed" else "cancelled"
                    )
                    current.resolved_at_utc = self.clock()
                    session.commit()
        return reply

    def confirm(
        self,
        actor: ActorContext,
        pending_id: int,
    ) -> AssistantReply:
        pending = self._load_pending(actor.telegram_id, pending_id)
        if pending is None:
            return AssistantReply("Pending action not found.", "rejected")
        if pending.state == "executed":
            return AssistantReply("That action was already completed.", "completed")
        if pending.state != "confirmation":
            return AssistantReply(
                "That action is not waiting for confirmation.",
                "rejected",
            )
        if self._expire_if_needed(pending):
            return AssistantReply("That confirmation has expired.", "expired")
        if pending.proposed_arguments.get("kind") == "batch_continuation":
            return self._resume_batch(pending, confirm_nutrition=True)
        if pending.proposed_arguments.get("kind") == "batch":
            return self._confirm_batch(pending)
        if pending.proposed_arguments.get("kind") == "delete_many_snapshot":
            return self._confirm_delete_many(pending)
        if pending.proposed_arguments.get("kind") == "reveal_private_fact":
            return self._confirm_private_fact_reveal(pending)
        if pending.proposed_arguments.get("kind") == "create_private_fact_encrypted":
            return self._confirm_private_fact_create(pending)
        try:
            proposal = AgentProposal.model_validate(
                {
                    "confidence": 1,
                    "action": pending.proposed_arguments,
                }
            )
        except ValidationError:
            return AssistantReply("The stored proposal is no longer valid.", "failed")
        if not isinstance(proposal.action, DeleteRecordAction):
            return AssistantReply("Unsupported confirmation action.", "rejected")
        with self.session_factory() as session:
            current = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.id == pending_id,
                    AgentPendingAction.owner_id == pending.owner_id,
                    AgentPendingAction.state == "confirmation",
                )
                .with_for_update()
                .one_or_none()
            )
            if current is None:
                return AssistantReply("Pending action not found.", "rejected")
            service = DomainServices(session)
            try:
                self._delete_record(
                    service,
                    current.owner_id,
                    proposal.action,
                )
            except RecordNotFound:
                current.state = "executed"
                current.resolved_at_utc = self.clock()
                self._update_action(
                    session,
                    current.owner_id,
                    current.idempotency_key,
                    status="executed",
                )
                session.commit()
                return AssistantReply(
                    "The record was already absent.",
                    "completed",
                )
            current.state = "executed"
            current.resolved_at_utc = self.clock()
            self._update_action(
                session,
                current.owner_id,
                current.idempotency_key,
                status="executed",
            )
            run = session.get(AgentRun, current.run_id)
            if run:
                run.status = "completed"
                run.completed_at_utc = self.clock()
            session.commit()
            return AssistantReply(
                f"{proposal.action.record_type.replace('_', ' ').title()} " "deleted.",
                "completed",
                proposal.action.record_type,
                proposal.action.record_id,
            )

    def _confirm_batch(self, pending: AgentPendingAction) -> AssistantReply:
        raw_actions = pending.proposed_arguments.get("actions")
        if not isinstance(raw_actions, list) or not raw_actions:
            return AssistantReply("The stored review is no longer valid.", "failed")
        try:
            actions = [
                AgentProposal.model_validate(
                    {"confidence": 1, "action": raw_action}
                ).proposed_actions[0]
                for raw_action in raw_actions
            ]
        except ValidationError:
            return AssistantReply("The stored review is no longer valid.", "failed")
        if any(
            isinstance(action, (ClarificationAction, UnsupportedAction))
            for action in actions
        ):
            return AssistantReply("The stored review cannot be executed.", "failed")

        try:
            with self.session_factory() as session:
                current = (
                    session.query(AgentPendingAction)
                    .filter(
                        AgentPendingAction.id == pending.id,
                        AgentPendingAction.owner_id == pending.owner_id,
                        AgentPendingAction.state == "confirmation",
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if current is None:
                    return AssistantReply("That review is already closed.", "completed")
                return self._execute_batch_segment(
                    session,
                    current,
                    actions,
                    start_index=1,
                    leading_results=[],
                )
        except (DomainError, ValueError) as exc:
            return AssistantReply(escape(str(exc)), "failed", pending_id=pending.id)

    def _resume_batch(
        self,
        pending: AgentPendingAction,
        *,
        confirm_nutrition: bool,
    ) -> AssistantReply:
        """Resolve the current food preview, then resume the ordered intent queue."""
        stored = pending.proposed_arguments or {}
        nutrition_id = stored.get("nutrition_record_id")
        raw_actions = stored.get("remaining_actions")
        next_index = stored.get("next_index")
        if (
            not isinstance(nutrition_id, int)
            or nutrition_id <= 0
            or not isinstance(raw_actions, list)
            or not isinstance(next_index, int)
            or next_index <= 0
        ):
            return AssistantReply(
                "The stored continuation is no longer valid.", "failed"
            )
        try:
            actions = [
                AgentProposal.model_validate(
                    {"confidence": 1, "action": raw_action}
                ).proposed_actions[0]
                for raw_action in raw_actions
            ]
        except ValidationError:
            return AssistantReply(
                "The stored continuation is no longer valid.", "failed"
            )

        try:
            with self.session_factory() as session:
                current = (
                    session.query(AgentPendingAction)
                    .filter(
                        AgentPendingAction.id == pending.id,
                        AgentPendingAction.owner_id == pending.owner_id,
                        AgentPendingAction.state == "confirmation",
                    )
                    .with_for_update()
                    .one_or_none()
                )
                if current is None:
                    return AssistantReply("That review is already closed.", "completed")
                # Re-read after taking the lock so a duplicate button tap cannot
                # confirm an older preview after the queue has already advanced.
                current_values = current.proposed_arguments or {}
                if (
                    current_values.get("kind") != "batch_continuation"
                    or current_values.get("nutrition_record_id") != nutrition_id
                ):
                    return AssistantReply(
                        "That food review is already closed.", "completed"
                    )
                service = DomainServices(session)
                row = service.get_nutrition_log(current.owner_id, nutrition_id)
                if confirm_nutrition:
                    row = service.confirm_nutrition_log(
                        current.owner_id,
                        row.id,
                        row.version,
                    )
                    result = (
                        f"Food log #{row.public_id} confirmed: approximately "
                        f"{row.total_calories} kcal and "
                        f"{row.total_protein_grams} g protein."
                    )
                else:
                    public_id = row.public_id
                    if row.status == "draft":
                        service.delete_nutrition_log(current.owner_id, row.id)
                    result = (
                        f"Food preview #{public_id} discarded. Nothing was counted."
                    )
                return self._execute_batch_segment(
                    session,
                    current,
                    actions,
                    start_index=next_index,
                    leading_results=[result],
                )
        except (DomainError, RecordNotFound, ValueError) as exc:
            return AssistantReply(escape(str(exc)), "failed", pending_id=pending.id)

    def _execute_batch_segment(
        self,
        session: Session,
        current: AgentPendingAction,
        actions: list,
        *,
        start_index: int,
        leading_results: list[str],
    ) -> AssistantReply:
        """Execute in order, durably pausing at the next nutrition review."""
        service = DomainServices(session)
        results = list(leading_results)
        for offset, action in enumerate(actions):
            index = start_index + offset
            if isinstance(action, DeleteRecordAction):
                noun = action.record_type.replace("_", " ").title()
                try:
                    self._delete_record(service, current.owner_id, action)
                    results.append(f"{noun} deleted.")
                except RecordNotFound:
                    results.append(f"{noun} was already absent.")
                continue
            reply = self._execute_tool(
                service,
                current.owner_id,
                f"{current.idempotency_key}:{index}",
                action,
            )
            if reply.status == "nutrition_confirmation":
                current.proposed_arguments = {
                    "kind": "batch_continuation",
                    "nutrition_record_id": reply.record_id,
                    "next_index": index + 1,
                    "remaining_actions": [
                        remaining.model_dump(mode="json")
                        for remaining in actions[offset + 1 :]
                    ],
                }
                current.prompt = "A food preview is waiting for Correct or Wrong."
                current.version += 1
                run = session.get(AgentRun, current.run_id)
                if run:
                    run.status = "confirmation"
                    run.completed_at_utc = self.clock()
                session.commit()
                prefix = (
                    "Completed so far:\n" + "\n".join(results) + "\n\n"
                    if results
                    else ""
                )
                return AssistantReply(
                    prefix + reply.text,
                    "nutrition_confirmation",
                    "nutrition_log",
                    reply.record_id,
                    public_id=reply.public_id,
                    pending_id=current.id,
                )
            results.append(reply.text)

        current.state = "executed"
        current.resolved_at_utc = self.clock()
        self._update_action(
            session,
            current.owner_id,
            current.idempotency_key,
            status="executed",
        )
        run = session.get(AgentRun, current.run_id)
        if run:
            run.status = "completed"
            run.completed_at_utc = self.clock()
        session.commit()
        return AssistantReply(
            "Completed:\n" + "\n\n".join(results) if results else "Completed.",
            "completed",
        )

    def confirm_nutrition_preview(
        self,
        actor: ActorContext,
        record_id: int,
    ) -> AssistantReply:
        """Confirm one draft, scoped only to the Telegram account that tapped."""
        with self.session_factory() as session:
            service = DomainServices(session)
            try:
                owner = service.get_owner_by_telegram_id(actor.telegram_id)
                current = service.get_nutrition_log_by_public_id(owner.id, record_id)
                if current.status == "confirmed":
                    return AssistantReply(
                        "That meal was already confirmed.",
                        "completed",
                        "nutrition_log",
                        current.id,
                        public_id=current.public_id,
                    )
                row = service.confirm_nutrition_log(
                    owner.id,
                    current.id,
                    current.version,
                )
            except RecordNotFound:
                return AssistantReply(
                    "That food preview is not available for this account.",
                    "rejected",
                )
            session.commit()
            return AssistantReply(
                f"Food log #{row.public_id} confirmed: approximately "
                f"{row.total_calories} kcal and "
                f"{row.total_protein_grams} g protein.",
                "completed",
                "nutrition_log",
                row.id,
                public_id=row.public_id,
            )

    def cancel_nutrition_preview(
        self,
        actor: ActorContext,
        record_id: int,
    ) -> AssistantReply:
        """Discard an owned draft so a Wrong tap leaves no nutrition record."""
        with self.session_factory() as session:
            service = DomainServices(session)
            try:
                owner = service.get_owner_by_telegram_id(actor.telegram_id)
                current = service.get_nutrition_log_by_public_id(owner.id, record_id)
                if current.status != "draft":
                    return AssistantReply(
                        "Only an unconfirmed food preview can be discarded.",
                        "rejected",
                    )
                service.delete_nutrition_log(owner.id, current.id)
            except RecordNotFound:
                return AssistantReply(
                    "That food preview is not available for this account.",
                    "rejected",
                )
            session.commit()
        return AssistantReply(
            "Food preview discarded. Nothing was counted.",
            "cancelled",
        )

    def cancel(self, actor: ActorContext, pending_id: int) -> AssistantReply:
        pending = self._load_pending(actor.telegram_id, pending_id)
        if pending is None:
            return AssistantReply("Pending action not found.", "rejected")
        if pending.proposed_arguments.get("kind") == "batch_continuation":
            return self._resume_batch(pending, confirm_nutrition=False)
        with self.session_factory() as session:
            current = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.id == pending_id,
                    AgentPendingAction.owner_id == pending.owner_id,
                    AgentPendingAction.state.in_(OPEN_PENDING_STATES),
                )
                .one_or_none()
            )
            if current is None:
                return AssistantReply("That action is already closed.", "completed")
            current.state = "cancelled"
            current.resolved_at_utc = self.clock()
            self._update_action(
                session,
                current.owner_id,
                current.idempotency_key,
                status="cancelled",
            )
            session.commit()
        return AssistantReply("Pending action cancelled.", "cancelled")

    def _start_run(
        self,
        actor: ActorContext,
        text: str,
        update_id: int,
        *,
        consume_ai_quota: bool = True,
        provider_used: bool | None = None,
    ) -> tuple[int, int, str]:
        if provider_used is None:
            provider_used = consume_ai_quota
        with self.session_factory() as session:
            service = DomainServices(session)
            owner = service.ensure_owner(
                telegram_id=actor.telegram_id,
                first_name=actor.first_name,
                last_name=actor.last_name,
                username=actor.username,
            )
            if consume_ai_quota:
                quotas = QuotaService(session)
                quotas.require(
                    owner.id,
                    "ai_classifications",
                    limit=self.daily_ai_limit,
                )
                if self.global_daily_ai_limit > 0:
                    quotas.require_global(
                        "ai_classifications",
                        limit=self.global_daily_ai_limit,
                    )
            default_timezone = service.get_schedule_preferences(owner.id)["timezone"]
            run = AgentRun(
                owner_id=owner.id,
                provider=(self.provider.provider_name if provider_used else "local"),
                model=(self.provider.model_name[:128] if provider_used else "vault"),
                input_hash=sha256(text.encode("utf-8")).hexdigest(),
                original_update_id=update_id,
            )
            session.add(run)
            session.commit()
            return owner.id, run.id, default_timezone

    def _consume_ai_quota(self, owner_id: int) -> None:
        with self.session_factory() as session:
            quotas = QuotaService(session)
            quotas.require(
                owner_id,
                "ai_classifications",
                limit=self.daily_ai_limit,
            )
            if self.global_daily_ai_limit > 0:
                quotas.require_global(
                    "ai_classifications",
                    limit=self.global_daily_ai_limit,
                )
            session.commit()

    def _apply_proposal(
        self,
        owner_id: int,
        run_id: int,
        proposal: AgentProposal,
        *,
        update_id: int,
        idempotency_key: str,
        replace_existing: bool = False,
        review_required: bool = False,
    ) -> AssistantReply:
        actions = proposal.proposed_actions
        unsupported = next(
            (action for action in actions if isinstance(action, UnsupportedAction)),
            None,
        )
        if unsupported is not None:
            # Teach the capability surface at the moment of failure. This is
            # where a user actually wonders what the bot can do, and it means
            # discovering features never requires reading a command list.
            return self._reject(
                owner_id,
                run_id,
                idempotency_key,
                unsupported.kind,
                unsupported.reason + "\n\n" + CAPABILITY_HINT,
            )
        clarification = next(
            (action for action in actions if isinstance(action, ClarificationAction)),
            None,
        )
        if clarification is not None:
            return self._pending(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                state="clarification",
                action_type=clarification.intended_kind,
                arguments=clarification.known_arguments,
                missing_fields=clarification.missing_fields,
                prompt=clarification.question,
                replace_existing=replace_existing,
            )
        if any(isinstance(action, DeleteManyRecordsAction) for action in actions):
            if len(actions) != 1:
                return self._reject(
                    owner_id,
                    run_id,
                    idempotency_key,
                    "delete_many_records",
                    "Please ask for a bulk deletion on its own so I can show "
                    "one clear review.",
                )
            return self._prepare_delete_many(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                actions[0],
                replace_existing=replace_existing,
            )
        if any(isinstance(action, RetrievePrivateFactAction) for action in actions):
            if len(actions) != 1:
                return self._reject(
                    owner_id,
                    run_id,
                    idempotency_key,
                    "retrieve_private_fact",
                    "Please ask for one vault item at a time.",
                )
            return self._prepare_private_fact_reveal(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                actions[0],
                replace_existing=replace_existing,
            )
        # A spoken deletion names a record the way a person would. Resolve that
        # to a concrete row before anything is reviewed or stored, so every
        # later stage works with an unambiguous, owner-verified target.
        actions, early_reply = self._resolve_deletions(
            owner_id,
            run_id,
            idempotency_key,
            update_id,
            actions,
            replace_existing=replace_existing,
        )
        if early_reply is not None:
            return early_reply

        # A nutrition preview is itself the review surface: it contains the
        # interpreted food, item estimates, totals, and assumptions. Creating
        # the draft here avoids a confusing review followed by a second
        # /confirmfood step. Drafts never count toward daily totals.
        if len(actions) == 1 and isinstance(actions[0], CreateNutritionAction):
            return self._execute(
                owner_id,
                run_id,
                idempotency_key,
                actions[0],
                replace_existing=replace_existing,
            )

        # Reading owned records or answering conversationally cannot change
        # anything, so neither the review step nor the confidence floor applies.
        # Both exist to protect writes, and applying them here only forces a
        # button tap between the user and an answer they already asked for.
        read_only = all(isinstance(action, READ_ONLY_ACTIONS) for action in actions)
        uncertain = proposal.confidence < self.min_confidence

        # A single, confidently understood capture is saved straight away and
        # answered with an Undo button: one tap fewer for the most common voice
        # notes. Edits, deletions, batches, and anything less certain are still
        # shown for review first.
        if (
            review_required
            and len(actions) == 1
            and isinstance(actions[0], AUTO_SAVE_ACTIONS)
            and proposal.confidence >= self.auto_save_confidence
        ):
            review_required = False

        if uncertain and not read_only and not review_required:
            arguments = (
                actions[0].model_dump(mode="json")
                if len(actions) == 1
                else {
                    "kind": "batch",
                    "actions": [action.model_dump(mode="json") for action in actions],
                }
            )
            return self._pending(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                state="clarification",
                action_type=(actions[0].kind if len(actions) == 1 else "batch"),
                arguments=arguments,
                missing_fields=["intent_confirmation"],
                prompt=(
                    "I am not confident enough to act. Please restate the request "
                    "with the exact details I should save."
                ),
                replace_existing=replace_existing,
            )
        if not read_only and (review_required or len(actions) > 1):
            # A reviewed request that the provider was unsure about still goes
            # to the user rather than to a dead end: nothing is saved until the
            # proposal is read and confirmed, so showing it is safe and is far
            # more useful than discarding a usable transcript.
            return self._pending(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                state="confirmation",
                action_type="batch",
                arguments={
                    "kind": "batch",
                    "actions": [action.model_dump(mode="json") for action in actions],
                },
                missing_fields=[],
                prompt=self._review_prompt(
                    actions,
                    owner_id=owner_id,
                    uncertain=uncertain,
                ),
                replace_existing=replace_existing,
            )
        if len(actions) > 1:
            return self._execute_read_only_batch(
                owner_id,
                run_id,
                idempotency_key,
                actions,
                replace_existing=replace_existing,
            )
        action = actions[0]
        if isinstance(action, DeleteRecordAction):
            return self._pending(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                state="confirmation",
                action_type=action.kind,
                arguments=action.model_dump(mode="json"),
                missing_fields=[],
                prompt=self._delete_prompt(owner_id, action),
                replace_existing=replace_existing,
            )
        return self._execute(
            owner_id,
            run_id,
            idempotency_key,
            action,
            replace_existing=replace_existing,
        )

    BULK_DELETE_LIMIT = 2000

    @staticmethod
    def _record_model(record_type: str):
        return {
            "work_log": WorkLog,
            "note": Note,
            "reminder": Reminder,
            "ledger_entry": LedgerEntry,
            "nutrition_log": NutritionLog,
            "goal": TrackedGoal,
        }[record_type]

    MAX_DELETE_CHOICES = 5

    def choose(
        self,
        actor: ActorContext,
        pending_id: int,
        record_id: int,
    ) -> AssistantReply:
        """Accept one of the offered deletion candidates, then ask to confirm."""
        pending = self._load_pending(actor.telegram_id, pending_id)
        if pending is None:
            return AssistantReply("Pending action not found.", "rejected")
        if pending.state != "disambiguation":
            return AssistantReply(
                "That action is not waiting for a choice.",
                "rejected",
            )
        if self._expire_if_needed(pending):
            return AssistantReply("That choice has expired.", "expired")
        stored = pending.proposed_arguments or {}
        candidates = stored.get("candidates") or []
        # The tapped value arrives from the client, so it is only honoured when
        # it matches a candidate this server offered for this pending action.
        chosen = next(
            (
                candidate
                for candidate in candidates
                if int(candidate.get("record_id", 0)) == record_id
            ),
            None,
        )
        if chosen is None:
            return AssistantReply("That choice is no longer available.", "rejected")
        try:
            original = AgentProposal.model_validate(
                {"confidence": 1, "action": stored.get("pending_action")}
            ).proposed_actions[0]
        except ValidationError:
            return AssistantReply("That choice is no longer valid.", "failed")
        resolved = self._with_resolved_id(original, record_id)
        label = self._clip(chosen.get("label"), 160)
        with self.session_factory() as session:
            current = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.id == pending_id,
                    AgentPendingAction.owner_id == pending.owner_id,
                    AgentPendingAction.state == "disambiguation",
                )
                .one_or_none()
            )
            if current is None:
                return AssistantReply("That action is already closed.", "completed")
            current.state = "confirmation"
            current.action_type = resolved.kind
            # Stored in the batch shape so confirmation runs the same execution
            # path as every other reviewed action.
            current.proposed_arguments = {
                "kind": "batch",
                "actions": [resolved.model_dump(mode="json")],
            }
            current.missing_fields = []
            current.prompt = (
                f"{self._review_prompt([resolved], owner_id=pending.owner_id)}"
                f"\n\nSelected: {label}"
            )
            current.version += 1
            session.commit()
            prompt = current.prompt
        return AssistantReply(escape(prompt), "confirmation", pending_id=pending_id)

    def _review_prompt(
        self,
        actions,
        *,
        owner_id: int,
        uncertain: bool = False,
    ) -> str:
        def short(value, limit: int = 180) -> str:
            normalized = " ".join(str(value).split())
            return (
                normalized
                if len(normalized) <= limit
                else normalized[: limit - 1] + "…"
            )

        lines = [
            (
                "I am not fully sure I understood this. Here is my best reading — "
                "nothing has been saved yet:"
                if uncertain
                else "I understood the following. No changes have been made yet:"
            )
        ]
        for index, action in enumerate(actions, start=1):
            if isinstance(action, CreateWorkLogAction):
                details = []
                if action.category:
                    details.append(f"category {short(action.category, 64)}")
                if action.tags:
                    details.append(
                        "tags " + ", ".join(short(tag, 32) for tag in action.tags)
                    )
                suffix = f" ({'; '.join(details)})" if details else ""
                summary = f"Work log — {short(action.text)}{suffix}"
            elif isinstance(action, CreateNoteAction):
                title = f"{short(action.title, 80)}: " if action.title else ""
                tags = (
                    " (tags " + ", ".join(short(tag, 32) for tag in action.tags) + ")"
                    if action.tags
                    else ""
                )
                summary = f"Note — {title}{short(action.body)}{tags}"
            elif isinstance(action, CreateLedgerAction):
                summary = (
                    f"{action.direction.title()} — {action.amount} "
                    f"{action.currency} for {short(action.description)}"
                )
            elif isinstance(action, CreateReminderAction):
                summary = (
                    f"Reminder — {short(action.title)} at "
                    f"{action.start_at_local.isoformat()} ({action.timezone})"
                )
            elif isinstance(action, CreateNutritionAction):
                summary = f"Food log — {short(action.text)}"
            elif isinstance(action, CreateGoalAction):
                details = []
                if action.target_value is not None:
                    details.append(
                        f"target {action.target_value}"
                        f"{' ' + short(action.unit, 32) if action.unit else ''}"
                    )
                if action.description:
                    details.append(f"description {short(action.description, 100)}")
                suffix = f" ({'; '.join(details)})" if details else ""
                summary = f"Goal — {short(action.title)}{suffix}"
            elif isinstance(action, QueryAction):
                summary = f"Read {action.query_type} summary"
            elif isinstance(action, ListRecordsAction):
                summary = f"List {action.record_type.replace('_', ' ')} records"
            elif isinstance(action, SmalltalkAction):
                summary = f"Reply — {short(action.answer)}"
            elif isinstance(action, UpdateRecordAction):
                changed = ", ".join(
                    name
                    for name, value in (
                        ("title", action.title),
                        ("text", action.text),
                        ("category", action.category),
                        ("tags", action.tags),
                        ("amount", action.amount),
                        ("currency", action.currency),
                        ("target", action.target_value),
                        ("unit", action.unit),
                        ("time", action.start_at_local),
                    )
                    if value is not None
                )
                summary = f"Update {action.record_type.replace('_', ' ')} — {changed}"
            elif isinstance(action, SetRecordStatusAction):
                summary = (
                    f"Mark {action.record_type.replace('_', ' ')} as "
                    f"{action.status}"
                )
            elif isinstance(action, RecordGoalProgressAction):
                verb = "Set" if action.mode == "set" else "Add"
                summary = f"{verb} goal progress — {action.value}"
            elif isinstance(action, UpdateSettingsAction):
                summary = "Change settings — " + ", ".join(
                    name
                    for name, value in (
                        ("timezone", action.timezone),
                        ("Sunday summary", action.sunday_digest_enabled),
                        ("summary time", action.sunday_digest_time),
                    )
                    if value is not None
                )
            elif isinstance(action, DeleteRecordAction):
                summary = self._delete_prompt(owner_id, action).rstrip(".?")
            else:
                summary = "Unsupported action"
            lines.append(f"{index}. {summary}")
        lines.append("Is this correct?")
        return "\n".join(lines)[:1000]

    def _execute(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        action,
        *,
        replace_existing: bool,
    ) -> AssistantReply:
        with self.session_factory() as session:
            record = (
                session.query(AgentAction)
                .filter(
                    AgentAction.owner_id == owner_id,
                    AgentAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if record is None:
                record = AgentAction(
                    run_id=run_id,
                    owner_id=owner_id,
                    action_type=action.kind,
                    status="proposed",
                    idempotency_key=idempotency_key,
                    argument_fields=sorted(action.model_dump().keys()),
                )
                session.add(record)
                session.flush()
            elif not replace_existing:
                return AssistantReply("That update was already processed.", "completed")
            service = DomainServices(session)
            try:
                reply = self._execute_tool(
                    service,
                    owner_id,
                    idempotency_key,
                    action,
                )
            except (DomainError, ValueError) as exc:
                record.status = "failed"
                record.safe_error_category = type(exc).__name__
                run = session.get(AgentRun, run_id)
                if run:
                    run.status = "failed"
                    run.safe_error_category = type(exc).__name__
                    run.completed_at_utc = self.clock()
                session.commit()
                return AssistantReply(escape(str(exc)), "failed")
            record.status = "executed"
            record.record_type = reply.record_type
            record.record_id = reply.record_id
            record.completed_at_utc = self.clock()
            run = session.get(AgentRun, run_id)
            if run:
                run.status = "completed"
                run.completed_at_utc = self.clock()
            session.commit()
            return reply

    def _execute_read_only_batch(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        actions,
        *,
        replace_existing: bool,
    ) -> AssistantReply:
        """Answer several read-only intentions in one turn without a review."""
        with self.session_factory() as session:
            record = (
                session.query(AgentAction)
                .filter(
                    AgentAction.owner_id == owner_id,
                    AgentAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if record is None:
                record = AgentAction(
                    run_id=run_id,
                    owner_id=owner_id,
                    action_type="batch",
                    status="proposed",
                    idempotency_key=idempotency_key,
                    argument_fields=[],
                )
                session.add(record)
                session.flush()
            elif not replace_existing:
                return AssistantReply("That update was already processed.", "completed")
            service = DomainServices(session)
            sections: list[str] = []
            try:
                for index, action in enumerate(actions, start=1):
                    reply = self._execute_tool(
                        service,
                        owner_id,
                        f"{idempotency_key}:{index}",
                        action,
                    )
                    sections.append(reply.text)
            except (DomainError, ValueError) as exc:
                record.status = "failed"
                record.safe_error_category = type(exc).__name__
                run = session.get(AgentRun, run_id)
                if run:
                    run.status = "failed"
                    run.safe_error_category = type(exc).__name__
                    run.completed_at_utc = self.clock()
                session.commit()
                return AssistantReply(escape(str(exc)), "failed")
            record.status = "executed"
            record.completed_at_utc = self.clock()
            run = session.get(AgentRun, run_id)
            if run:
                run.status = "completed"
                run.completed_at_utc = self.clock()
            session.commit()
        return AssistantReply("\n\n".join(sections), "completed")

    def _execute_tool(
        self,
        service: DomainServices,
        owner_id: int,
        idempotency_key: str,
        action,
    ) -> AssistantReply:
        if isinstance(action, (CreateWorkLogAction, CreateLedgerAction)):
            owner_timezone = service.get_schedule_preferences(owner_id)["timezone"]
        if isinstance(action, CreateWorkLogAction):
            row = service.create_work_log(
                owner_id,
                WorkLogCreate(
                    original_text=action.text,
                    category=action.category,
                    tags=action.tags,
                    timezone=owner_timezone,
                    capture_source="telegram_text",
                    idempotency_key=idempotency_key,
                ),
            )
            return AssistantReply(
                f"📝 Logged: {escape(_clip(action.text, 160))}",
                "completed",
                "work_log",
                row.id,
                public_id=row.public_id,
                undoable=True,
            )
        if isinstance(action, CreateNoteAction):
            row = service.create_note(
                owner_id,
                NoteCreate(
                    title=action.title,
                    body=action.body,
                    tags=action.tags,
                    capture_source="telegram_text",
                    idempotency_key=idempotency_key,
                ),
            )
            return AssistantReply(
                f"🗒 Note saved: {escape(_clip(action.title or action.body, 160))}",
                "completed",
                "note",
                row.id,
                public_id=row.public_id,
                undoable=True,
            )
        if isinstance(action, CreateLedgerAction):
            row = service.create_ledger_entry(
                owner_id,
                LedgerCreate(
                    direction=action.direction,
                    amount=action.amount,
                    currency=action.currency,
                    description=action.description,
                    category=action.category or guess_category(action.description),
                    timezone=owner_timezone,
                    capture_source="telegram_text",
                    idempotency_key=idempotency_key,
                ),
            )
            icon, label = (
                ("💸", "Expense") if action.direction == "expense" else ("💰", "Income")
            )
            category = f" · {escape(row.category)}" if row.category else ""
            warning = budget_warning_for(service.session, row)
            return AssistantReply(
                f"{icon} {label} saved: <b>{money(action.amount, row.currency)}</b> "
                f"· {escape(_clip(action.description, 80))}{category}{warning}",
                "completed",
                "ledger_entry",
                row.id,
                public_id=row.public_id,
                undoable=True,
            )
        if isinstance(action, CreateReminderAction):
            row = service.create_reminder(
                owner_id,
                ReminderCreate(
                    title=action.title,
                    schedule_type=action.schedule_type,
                    start_at_local=action.start_at_local,
                    timezone=action.timezone,
                    weekday=action.weekday,
                    idempotency_key=idempotency_key,
                ),
            )
            local_now = self.clock().astimezone(ZoneInfo(action.timezone))
            when = friendly_time(
                action.start_at_local.replace(tzinfo=None),
                local_now.replace(tzinfo=None),
            )
            repeat = {"daily": " · every day", "weekly": " · every week"}.get(
                action.schedule_type, ""
            )
            return AssistantReply(
                f"⏰ Reminder set: <b>{escape(action.title)}</b>\n🗓 {when}{repeat}",
                "completed",
                "reminder",
                row.id,
                undoable=True,
            )
        if isinstance(action, CreateNutritionAction):
            draft_data = NutritionDraftCreate(
                original_text=action.text,
                meal_name=action.meal_name,
                timezone=action.timezone,
                idempotency_key=idempotency_key,
            )
            if action.calories is not None and action.protein_grams is not None:
                row = service.create_nutrition_draft(owner_id, draft_data)
                assumption = "Calories and protein were entered by the user."
                row = service.apply_manual_nutrition(
                    owner_id,
                    row.id,
                    NutritionManualSave(
                        version=row.version,
                        items=[
                            EstimatedNutritionItem(
                                original_item_text=action.text[:1000],
                                normalized_name=(
                                    action.meal_name or "User-described meal"
                                ),
                                quantity_value=Decimal("1"),
                                quantity_unit="serving",
                                portion_description="User-entered serving",
                                calories=action.calories,
                                protein_grams=action.protein_grams,
                                visible_assumptions=[assumption],
                                confidence=Decimal("1"),
                            )
                        ],
                        visible_assumptions=[assumption],
                    ),
                    confirm=False,
                )
            else:
                row = service.estimate_nutrition_draft(
                    owner_id,
                    draft_data,
                    self.nutrition_provider,
                )
            if row.clarification_question:
                text = (
                    f"Food draft #{row.public_id} saved. "
                    f"{escape(row.clarification_question)}"
                )
            else:
                item_lines = "\n".join(
                    f"• {escape(item.normalized_name)}: "
                    f"{item.calories} kcal, {item.protein_grams} g protein"
                    for item in row.items
                )
                assumptions = "\n".join(
                    f"• {escape(value)}" for value in row.visible_assumptions
                )
                assumption_text = (
                    f"\n\n<b>Assumptions</b>\n{assumptions}" if assumptions else ""
                )
                text = (
                    f"<b>Food preview #{row.public_id}</b>\n"
                    f"You said: {escape(action.text)}\n\n"
                    f"{item_lines}\n\n"
                    f"Total: approximately {row.total_calories} kcal and "
                    f"{row.total_protein_grams} g protein."
                    f"{assumption_text}\n\n"
                    "Tap Correct to count this meal, or Wrong to discard it."
                )
            status = (
                "completed"
                if row.status == "confirmed" or row.clarification_question
                else "nutrition_confirmation"
            )
            return AssistantReply(
                text,
                status,
                "nutrition_log",
                row.id,
                public_id=row.public_id,
            )
        if isinstance(action, CreateGoalAction):
            row = service.create_goal(
                owner_id,
                GoalCreate(
                    title=action.title,
                    description=action.description,
                    target_value=action.target_value,
                    unit=action.unit,
                    idempotency_key=idempotency_key,
                ),
            )
            target = (
                f" · target {self._display_decimal(action.target_value)}"
                f"{' ' + escape(action.unit) if action.unit else ''}"
                if action.target_value is not None
                else ""
            )
            return AssistantReply(
                f"🎯 Goal created: <b>{escape(action.title)}</b>{target}",
                "completed",
                "goal",
                row.id,
            )
        if isinstance(action, QueryAction):
            return AssistantReply(
                self._query(service, owner_id, action),
                "completed",
            )
        if isinstance(action, ListRecordsAction):
            return AssistantReply(
                self._list_records(service, owner_id, action),
                "completed",
            )
        if isinstance(action, SmalltalkAction):
            return AssistantReply(escape(action.answer), "completed")
        if isinstance(action, UpdateRecordAction):
            return self._update_record(service, owner_id, action)
        if isinstance(action, SetRecordStatusAction):
            return self._set_record_status(service, owner_id, action)
        if isinstance(action, RecordGoalProgressAction):
            return self._record_goal_progress(service, owner_id, action)
        if isinstance(action, UpdateSettingsAction):
            return self._update_settings(service, owner_id, action)
        raise DomainError("The proposed action is not an allowed tool.")

    def _pending(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        update_id: int,
        *,
        state: str,
        action_type: str,
        arguments: dict,
        missing_fields: list[str],
        prompt: str,
        replace_existing: bool,
        options: tuple[tuple[int, str], ...] = (),
    ) -> AssistantReply:
        with self.session_factory() as session:
            action = (
                session.query(AgentAction)
                .filter(
                    AgentAction.owner_id == owner_id,
                    AgentAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if action is None:
                action = AgentAction(
                    run_id=run_id,
                    owner_id=owner_id,
                    action_type=action_type,
                    status=(
                        "confirmation_required"
                        if state == "confirmation"
                        else "clarification"
                    ),
                    idempotency_key=idempotency_key,
                    argument_fields=sorted(arguments.keys()),
                )
                session.add(action)
            elif replace_existing:
                action.action_type = action_type
                action.status = (
                    "confirmation_required"
                    if state == "confirmation"
                    else "clarification"
                )
                action.argument_fields = sorted(arguments.keys())
            pending = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.owner_id == owner_id,
                    AgentPendingAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if pending is None:
                pending = AgentPendingAction(
                    owner_id=owner_id,
                    run_id=run_id,
                    action_type=action_type,
                    state=state,
                    proposed_arguments=json.loads(json.dumps(arguments, default=str)),
                    missing_fields=missing_fields,
                    prompt=prompt,
                    original_update_id=update_id,
                    idempotency_key=idempotency_key,
                    expires_at_utc=self.clock()
                    + timedelta(minutes=self.pending_ttl_minutes),
                )
                session.add(pending)
            else:
                pending.action_type = action_type
                pending.state = state
                pending.proposed_arguments = json.loads(
                    json.dumps(arguments, default=str)
                )
                pending.missing_fields = missing_fields
                pending.prompt = prompt
                pending.expires_at_utc = self.clock() + timedelta(
                    minutes=self.pending_ttl_minutes
                )
                pending.version += 1
            run = session.get(AgentRun, run_id)
            if run:
                run.status = state
                run.completed_at_utc = self.clock()
            session.commit()
            pending_id = pending.id
        # Every pending state is resolved by tapping a button or by simply
        # replying, so the prompt no longer quotes a command and an id back at
        # the user. The slash commands still work as a deterministic fallback.
        return AssistantReply(
            escape(prompt),
            state,
            pending_id=pending_id,
            options=options,
        )

    def _reject(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        action_type: str,
        reason: str,
    ) -> AssistantReply:
        with self.session_factory() as session:
            action = (
                session.query(AgentAction)
                .filter(
                    AgentAction.owner_id == owner_id,
                    AgentAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if action is None:
                action = AgentAction(
                    run_id=run_id,
                    owner_id=owner_id,
                    action_type=action_type,
                    status="rejected",
                    idempotency_key=idempotency_key,
                    argument_fields=[],
                )
                session.add(action)
            else:
                action.action_type = action_type
                action.status = "rejected"
                action.argument_fields = []
            run = session.get(AgentRun, run_id)
            if run:
                run.status = "rejected"
                run.completed_at_utc = self.clock()
            session.commit()
        return AssistantReply(escape(reason), "rejected")

    def _fail_run(self, run_id: int, category: str) -> None:
        with self.session_factory() as session:
            run = session.get(AgentRun, run_id)
            if run:
                run.status = "failed"
                run.safe_error_category = category
                run.completed_at_utc = self.clock()
                session.commit()

    def _existing_reply(
        self,
        telegram_id: int,
        idempotency_key: str,
    ) -> AssistantReply | None:
        with self.session_factory() as session:
            action = (
                session.query(AgentAction)
                .join(AgentRun, AgentRun.id == AgentAction.run_id)
                .join(PublicUser, PublicUser.id == AgentAction.owner_id)
                .filter(
                    AgentRun.owner_id == AgentAction.owner_id,
                    PublicUser.telegram_id == telegram_id,
                    AgentAction.idempotency_key == idempotency_key,
                )
                .one_or_none()
            )
            if action is None:
                return None
            pending = (
                session.query(AgentPendingAction)
                .filter(
                    AgentPendingAction.owner_id == action.owner_id,
                    AgentPendingAction.idempotency_key == idempotency_key,
                    AgentPendingAction.state.in_(OPEN_PENDING_STATES),
                )
                .one_or_none()
            )
            if pending:
                return AssistantReply(
                    escape(pending.prompt),
                    pending.state,
                    pending_id=pending.id,
                    options=self._stored_options(pending),
                )
            return AssistantReply(
                "That Telegram update was already processed.",
                action.status,
                action.record_type,
                action.record_id,
            )

    def _load_pending(
        self,
        telegram_id: int,
        pending_id: int,
    ) -> AgentPendingAction | None:
        with self.session_factory() as session:
            pending = (
                session.query(AgentPendingAction)
                .join(AgentRun, AgentRun.id == AgentPendingAction.run_id)
                .join(PublicUser, PublicUser.id == AgentPendingAction.owner_id)
                .filter(
                    AgentPendingAction.id == pending_id,
                    AgentRun.owner_id == AgentPendingAction.owner_id,
                    PublicUser.telegram_id == telegram_id,
                )
                .one_or_none()
            )
            if pending is None:
                return None
            session.expunge(pending)
            return pending

    def _expire_if_needed(self, pending: AgentPendingAction) -> bool:
        expires = pending.expires_at_utc
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        if expires > self.clock():
            return False
        with self.session_factory() as session:
            current = session.get(AgentPendingAction, pending.id)
            if current and current.state in OPEN_PENDING_STATES:
                current.state = "expired"
                current.resolved_at_utc = self.clock()
                session.commit()
        return True

    @staticmethod
    def _stored_options(pending: AgentPendingAction) -> tuple[tuple[int, str], ...]:
        """Rebuild the offered choices when a pending action is replayed."""
        if pending.state != "disambiguation":
            return ()
        candidates = (pending.proposed_arguments or {}).get("candidates") or []
        return tuple(
            (int(candidate["record_id"]), str(candidate.get("label", "")))
            for candidate in candidates
            if candidate.get("record_id")
        )

    @staticmethod
    def _update_action(
        session: Session,
        owner_id: int,
        idempotency_key: str,
        *,
        status: str,
        record_type: str | None = None,
        record_id: int | None = None,
    ) -> None:
        action = (
            session.query(AgentAction)
            .filter(
                AgentAction.owner_id == owner_id,
                AgentAction.idempotency_key == idempotency_key,
            )
            .one_or_none()
        )
        if action:
            action.status = status
            action.record_type = record_type or action.record_type
            action.record_id = record_id or action.record_id
            action.completed_at_utc = datetime.now(UTC)
