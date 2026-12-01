"""Edits, status changes, goal progress, and settings updates."""

from __future__ import annotations

from datetime import time
from decimal import Decimal
from html import escape


from assistant.schemas import (
    RecordGoalProgressAction,
    SetRecordStatusAction,
    UpdateRecordAction,
    UpdateSettingsAction,
)
from domain.errors import DomainError
from domain.schemas import (
    GoalUpdate,
    LedgerUpdate,
    NoteUpdate,
    ReminderUpdate,
    SchedulePreferenceUpdate,
    WorkLogUpdate,
)
from domain.services import DomainServices
from assistant.types import (
    AssistantReply,
)


class MutationMixin:
    def _update_record(
        self,
        service: DomainServices,
        owner_id: int,
        action: UpdateRecordAction,
    ) -> AssistantReply:
        """Map the shared update fields onto the right versioned domain update."""
        record_id = action.selector.record_id
        if action.record_type == "work_log":
            current = service.get_work_log(owner_id, record_id)
            row = service.update_work_log(
                owner_id,
                record_id,
                WorkLogUpdate(
                    version=current.version,
                    **self._present(
                        original_text=action.text,
                        category=action.category,
                        tags=action.tags,
                    ),
                ),
            )
            summary = self._clip(row.original_text)
        elif action.record_type == "note":
            current = service.get_note(owner_id, record_id)
            row = service.update_note(
                owner_id,
                record_id,
                NoteUpdate(
                    version=current.version,
                    **self._present(
                        title=action.title,
                        body=action.text,
                        tags=action.tags,
                    ),
                ),
            )
            summary = self._clip(row.title or row.body)
        elif action.record_type == "ledger_entry":
            current = service.get_ledger_entry(owner_id, record_id)
            row = service.update_ledger_entry(
                owner_id,
                record_id,
                LedgerUpdate(
                    version=current.version,
                    **self._present(
                        amount=action.amount,
                        currency=action.currency,
                        description=action.text,
                        category=action.category,
                    ),
                ),
            )
            summary = (
                f"{row.direction} {row.currency} "
                f"{self._major_amount(row.amount_minor, row.currency)} — "
                f"{self._clip(row.description, 90)}"
            )
        elif action.record_type == "reminder":
            current = service.get_reminder(owner_id, record_id)
            row = service.update_reminder(
                owner_id,
                record_id,
                ReminderUpdate(
                    version=current.version,
                    **self._present(
                        title=action.title,
                        description=action.text,
                        start_at_local=action.start_at_local,
                        timezone=action.timezone,
                    ),
                ),
            )
            summary = self._clip(row.title)
        elif action.record_type == "goal":
            current = service.get_goal(owner_id, record_id)
            row = service.update_goal(
                owner_id,
                record_id,
                GoalUpdate(
                    version=current.version,
                    **self._present(
                        title=action.title,
                        description=action.text,
                        target_value=action.target_value,
                        unit=action.unit,
                    ),
                ),
            )
            summary = self._clip(row.title)
        else:
            raise DomainError(
                "A food log's estimate is edited item by item in the Mini App."
            )
        return AssistantReply(
            f"Updated: {summary}",
            "completed",
            action.record_type,
            record_id,
        )

    @staticmethod
    def _present(**values) -> dict:
        """Drop unset fields so a versioned update only touches what changed."""
        return {key: value for key, value in values.items() if value is not None}

    def _set_record_status(
        self,
        service: DomainServices,
        owner_id: int,
        action: SetRecordStatusAction,
    ) -> AssistantReply:
        record_id = action.selector.record_id
        status = action.status
        if action.record_type == "goal":
            if status not in {"active", "paused", "completed"}:
                raise DomainError("A goal can be active, paused, or completed.")
            current = service.get_goal(owner_id, record_id)
            row = service.update_goal(
                owner_id,
                record_id,
                GoalUpdate(version=current.version, status=status),
            )
            return AssistantReply(
                f'Goal "{self._clip(row.title, 80)}" is now {status}.',
                "completed",
                "goal",
                record_id,
            )
        if action.record_type == "reminder":
            if status not in {"enabled", "active", "disabled", "paused"}:
                raise DomainError("A reminder can be paused or resumed.")
            enabled = status in {"enabled", "active"}
            current = service.get_reminder(owner_id, record_id)
            row = service.update_reminder(
                owner_id,
                record_id,
                ReminderUpdate(version=current.version, enabled=enabled),
            )
            return AssistantReply(
                f'Reminder "{self._clip(row.title, 80)}" is now '
                f"{'active' if enabled else 'paused'}.",
                "completed",
                "reminder",
                record_id,
            )
        if action.record_type == "note":
            if status not in {"pinned", "unpinned"}:
                raise DomainError("A note can be pinned or unpinned.")
            current = service.get_note(owner_id, record_id)
            row = service.update_note(
                owner_id,
                record_id,
                NoteUpdate(version=current.version, pinned=status == "pinned"),
            )
            return AssistantReply(
                f'Note "{self._clip(row.title or row.body, 80)}" is now {status}.',
                "completed",
                "note",
                record_id,
            )
        if status != "confirmed":
            raise DomainError("A food draft can only be confirmed.")
        current = service.get_nutrition_log(owner_id, record_id)
        row = service.confirm_nutrition_log(owner_id, record_id, current.version)
        return AssistantReply(
            f"Confirmed {self._clip(row.meal_name or row.original_text, 80)}: "
            f"approximately {row.total_calories} kcal, "
            f"{row.total_protein_grams} g protein.",
            "completed",
            "nutrition_log",
            record_id,
        )

    def _record_goal_progress(
        self,
        service: DomainServices,
        owner_id: int,
        action: RecordGoalProgressAction,
    ) -> AssistantReply:
        record_id = action.selector.record_id
        current = service.get_goal(owner_id, record_id)
        updated_value = (
            action.value
            if action.mode == "set"
            else Decimal(current.current_value) + action.value
        )
        row = service.update_goal(
            owner_id,
            record_id,
            GoalUpdate(version=current.version, current_value=updated_value),
        )
        target = (
            f" of {row.target_value} {row.unit or ''}".rstrip()
            if row.target_value is not None
            else ""
        )
        return AssistantReply(
            f'"{self._clip(row.title, 80)}" is now at ' f"{row.current_value}{target}.",
            "completed",
            "goal",
            record_id,
        )

    def _update_settings(
        self,
        service: DomainServices,
        owner_id: int,
        action: UpdateSettingsAction,
    ) -> AssistantReply:
        current = service.get_schedule_preferences(owner_id)
        digest_time = current["sunday_digest_time"]
        if isinstance(digest_time, str):
            digest_time = time.fromisoformat(digest_time)
        if action.sunday_digest_time is not None:
            digest_time = time.fromisoformat(f"{action.sunday_digest_time}:00")
        updated = service.update_schedule_preferences(
            owner_id,
            SchedulePreferenceUpdate(
                preference_version=current["preference_version"],
                digest_version=current["digest_version"],
                timezone=action.timezone or current["timezone"],
                sunday_digest_enabled=(
                    current["sunday_digest_enabled"]
                    if action.sunday_digest_enabled is None
                    else action.sunday_digest_enabled
                ),
                sunday_digest_time=digest_time,
            ),
        )
        return AssistantReply(
            f"Settings updated. Timezone {escape(updated['timezone'])}, "
            f"Sunday summary "
            f"{'on' if updated['sunday_digest_enabled'] else 'off'} at "
            f"{updated['sunday_digest_time']}.",
            "completed",
        )
