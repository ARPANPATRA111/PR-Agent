"""Resolving spoken references to owned records, and deletion flows."""

from __future__ import annotations

from difflib import SequenceMatcher


from assistant.schemas import (
    SELECTOR_ACTIONS,
    DeleteManyRecordsAction,
    DeleteRecordAction,
    RecordGoalProgressAction,
    SetRecordStatusAction,
)
from domain.errors import DomainError, RecordNotFound
from domain.services import DomainServices
from public_models import (
    AgentPendingAction,
    AgentRun,
)
from assistant.types import (
    AssistantReply,
)


class ReferenceMixin:
    @staticmethod
    def _reference_of(action) -> tuple[str, int | None, str | None, str | None] | None:
        """Extract (record_type, id, search, ordinal) from any record action."""
        if isinstance(action, DeleteRecordAction):
            return action.record_type, action.record_id, action.search, action.ordinal
        if isinstance(action, RecordGoalProgressAction):
            selector = action.selector
            return "goal", selector.record_id, selector.search, selector.ordinal
        if isinstance(action, SELECTOR_ACTIONS):
            selector = action.selector
            return (
                action.record_type,
                selector.record_id,
                selector.search,
                selector.ordinal,
            )
        return None

    @staticmethod
    def _with_resolved_id(action, record_id: int):
        if isinstance(action, DeleteRecordAction):
            return action.model_copy(update={"record_id": record_id})
        return action.model_copy(
            update={
                "selector": action.selector.model_copy(update={"record_id": record_id})
            }
        )

    def _resolve_deletions(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        update_id: int,
        actions: list,
        *,
        replace_existing: bool,
    ) -> tuple[list, AssistantReply | None]:
        """Replace spoken record references with concrete owned record ids."""
        resolved = []
        for action in actions:
            reference = self._reference_of(action)
            if reference is None:
                resolved.append(action)
                continue
            record_type, record_id, search, ordinal = reference
            if record_id:
                try:
                    with self.session_factory() as session:
                        internal_id = DomainServices(session).resolve_public_record_id(
                            owner_id,
                            record_type,
                            record_id,
                        )
                except RecordNotFound:
                    noun = record_type.replace("_", " ")
                    return actions, self._reject(
                        owner_id,
                        run_id,
                        idempotency_key,
                        action.kind,
                        f"I could not find {noun} #{record_id} in your account.",
                    )
                resolved.append(self._with_resolved_id(action, internal_id))
                continue
            with self.session_factory() as session:
                candidates = self._reference_candidates(
                    DomainServices(session),
                    owner_id,
                    record_type=record_type,
                    search=search,
                    ordinal=ordinal,
                )
            noun = record_type.replace("_", " ")
            if not candidates:
                return actions, self._reject(
                    owner_id,
                    run_id,
                    idempotency_key,
                    action.kind,
                    f"I could not find a {noun} matching that. "
                    f"Ask me to list your {noun} records and try again.",
                )
            if len(candidates) == 1 or ordinal is not None:
                record_id, _ = candidates[0]
                resolved.append(self._with_resolved_id(action, record_id))
                continue
            choices = candidates[: self.MAX_DELETE_CHOICES]
            verb = self._reference_verb(action)
            if len(actions) > 1:
                # Disambiguating one item inside a multi-intent request would
                # leave the rest of the batch in limbo, so ask instead.
                return actions, self._pending(
                    owner_id,
                    run_id,
                    idempotency_key,
                    update_id,
                    state="clarification",
                    action_type=action.kind,
                    arguments={},
                    missing_fields=["record_reference"],
                    prompt=(
                        f"Several {noun} records match that. Please send that "
                        f"one request on its own so I can show you the choices."
                    ),
                    replace_existing=replace_existing,
                )
            return actions, self._pending(
                owner_id,
                run_id,
                idempotency_key,
                update_id,
                state="disambiguation",
                action_type=action.kind,
                arguments={
                    "kind": "record_choice",
                    "record_type": record_type,
                    # The chosen id is merged back into this stored action, so
                    # the choice resumes the original intent rather than
                    # assuming the user was deleting something.
                    "pending_action": action.model_dump(mode="json"),
                    "candidates": [
                        {"record_id": record_id, "label": label}
                        for record_id, label in choices
                    ],
                },
                missing_fields=["record_reference"],
                prompt=f"Which {noun} should I {verb}?",
                replace_existing=replace_existing,
                options=tuple(choices),
            )
        return resolved, None

    @staticmethod
    def _reference_verb(action) -> str:
        if isinstance(action, DeleteRecordAction):
            return "delete"
        if isinstance(action, SetRecordStatusAction):
            return "update"
        if isinstance(action, RecordGoalProgressAction):
            return "record progress against"
        return "change"

    def _reference_candidates(
        self,
        service: DomainServices,
        owner_id: int,
        *,
        record_type: str,
        search: str | None,
        ordinal: str | None,
    ) -> list[tuple[int, str]]:
        """Return owner-scoped candidates for a spoken reference, newest first."""
        needle = (search or "").strip().lower()
        scan_limit = 100

        if record_type == "work_log":
            rows = service.list_work_logs(owner_id, search=search, limit=scan_limit)
            labels = [(row.id, row.original_text) for row in rows]
        elif record_type == "note":
            rows = service.list_notes(owner_id, search=search, limit=scan_limit)
            labels = [
                (
                    row.id,
                    (
                        f"{row.title} — {row.body}"
                        if row.title and row.title.strip() != row.body.strip()
                        else row.body
                    ),
                )
                for row in rows
            ]
        elif record_type == "ledger_entry":
            rows = service.list_ledger_entries(
                owner_id, search=search, limit=scan_limit
            )
            labels = [
                (
                    row.id,
                    f"{row.direction} {row.currency} "
                    f"{self._major_amount(row.amount_minor, row.currency)} — "
                    f"{row.description}",
                )
                for row in rows
            ]
        elif record_type == "reminder":
            rows = service.list_reminders(owner_id, limit=scan_limit)
            labels = [(row.id, row.title) for row in rows]
        elif record_type == "goal":
            rows = service.list_goals(owner_id, limit=scan_limit)
            labels = [(row.id, row.title) for row in rows]
        else:
            rows = service.list_nutrition_logs(owner_id, limit=scan_limit)
            labels = [(row.id, row.meal_name or row.original_text) for row in rows]

        # The domain layer filters what it can in SQL; the rest is matched here
        # so every record type accepts the same spoken reference.
        if needle and record_type in {"reminder", "goal", "nutrition_log"}:
            labels = [
                (record_id, label)
                for record_id, label in labels
                if needle in (label or "").lower()
            ]
        if needle and not labels:
            unfiltered = self._reference_candidates(
                service,
                owner_id,
                record_type=record_type,
                search=None,
                ordinal=None,
            )
            normalized_needle = self._normalized_reference(needle)
            wanted = set(normalized_needle.split())
            scored = []
            for record_id, label in unfiltered:
                normalized_label = self._normalized_reference(label)
                candidate = set(normalized_label.split())
                overlap = len(wanted & candidate) / max(len(wanted), 1)
                sequence = SequenceMatcher(
                    None,
                    normalized_needle,
                    normalized_label,
                ).ratio()
                score = max(overlap, sequence * 0.8)
                if score >= 0.5:
                    scored.append((score, record_id, label))
            scored.sort(key=lambda item: item[0], reverse=True)
            labels = [(record_id, label) for _, record_id, label in scored]
        if ordinal == "oldest":
            labels = list(reversed(labels))
        return [
            (record_id, " ".join((label or "").split())) for record_id, label in labels
        ]

    def _delete_prompt(self, owner_id: int, action: DeleteRecordAction) -> str:
        """Describe the target in the user's own words rather than by number."""
        noun = action.record_type.replace("_", " ")
        with self.session_factory() as session:
            service = DomainServices(session)
            getters = {
                "work_log": (service.get_work_log, lambda row: row.original_text),
                "note": (
                    service.get_note,
                    lambda row: (
                        f"{row.title} — {row.body}"
                        if row.title and row.title.strip() != row.body.strip()
                        else row.body
                    ),
                ),
                "reminder": (service.get_reminder, lambda row: row.title),
                "ledger_entry": (
                    service.get_ledger_entry,
                    lambda row: f"{row.direction} {row.currency} "
                    f"{self._major_amount(row.amount_minor, row.currency)} — "
                    f"{row.description}",
                ),
                "nutrition_log": (
                    service.get_nutrition_log,
                    lambda row: row.meal_name or row.original_text,
                ),
                "goal": (service.get_goal, lambda row: row.title),
            }
            getter, describe = getters[action.record_type]
            try:
                label = describe(getter(owner_id, action.record_id))
            except (RecordNotFound, DomainError):
                return f"Confirm deletion of {noun} #{action.record_id}."
        return f"Delete this {noun}? {self._clip(label, 160)}"

    def _prepare_delete_many(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        update_id: int,
        action: DeleteManyRecordsAction,
        *,
        replace_existing: bool,
    ) -> AssistantReply:
        model = self._record_model(action.record_type)
        with self.session_factory() as session:
            ids = [
                row[0]
                for row in session.query(model.id)
                .filter(model.owner_id == owner_id)
                .order_by(model.id.asc())
                .limit(self.BULK_DELETE_LIMIT + 1)
                .all()
            ]
        noun = action.record_type.replace("_", " ")
        if not ids:
            return self._reject(
                owner_id,
                run_id,
                idempotency_key,
                action.kind,
                f"You do not have any {noun} records to delete.",
            )
        if len(ids) > self.BULK_DELETE_LIMIT:
            return self._reject(
                owner_id,
                run_id,
                idempotency_key,
                action.kind,
                f"There are too many {noun} records for one safe chat action. "
                "Use the Mini App instead.",
            )
        return self._pending(
            owner_id,
            run_id,
            idempotency_key,
            update_id,
            state="confirmation",
            action_type=action.kind,
            arguments={
                "kind": "delete_many_snapshot",
                "record_type": action.record_type,
                "record_ids": ids,
            },
            missing_fields=[],
            prompt=(
                f"Delete all {len(ids)} {noun} record"
                f"{'s' if len(ids) != 1 else ''}? This cannot be undone."
            ),
            replace_existing=replace_existing,
        )

    def _confirm_delete_many(self, pending: AgentPendingAction) -> AssistantReply:
        stored = pending.proposed_arguments
        record_type = stored.get("record_type")
        record_ids = stored.get("record_ids")
        if (
            record_type
            not in {
                "work_log",
                "note",
                "reminder",
                "ledger_entry",
                "nutrition_log",
                "goal",
            }
            or not isinstance(record_ids, list)
            or not all(
                isinstance(record_id, int) and record_id > 0 for record_id in record_ids
            )
        ):
            return AssistantReply(
                "The stored deletion review is no longer valid.", "failed"
            )
        deleted = 0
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
                return AssistantReply("That deletion is already closed.", "completed")
            service = DomainServices(session)
            for record_id in record_ids:
                action = DeleteRecordAction(
                    kind="delete_record",
                    record_type=record_type,
                    record_id=record_id,
                )
                try:
                    self._delete_record(service, current.owner_id, action)
                    deleted += 1
                except RecordNotFound:
                    pass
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
        noun = record_type.replace("_", " ")
        return AssistantReply(
            f"Deleted {deleted} {noun} record{'s' if deleted != 1 else ''}.",
            "completed",
            record_type,
        )

    @staticmethod
    def _delete_record(
        service: DomainServices,
        owner_id: int,
        action: DeleteRecordAction,
    ) -> None:
        operations = {
            "work_log": service.delete_work_log,
            "note": service.delete_note,
            "reminder": service.delete_reminder,
            "ledger_entry": service.delete_ledger_entry,
            "nutrition_log": service.delete_nutrition_log,
            "goal": service.delete_goal,
        }
        operations[action.record_type](owner_id, action.record_id)
