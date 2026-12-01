"""Encrypted vault capture and confirm-to-reveal retrieval."""

from __future__ import annotations

import base64
from difflib import SequenceMatcher
from html import escape
import re
import uuid


from assistant.schemas import (
    RetrievePrivateFactAction,
)
from public_models import (
    AgentPendingAction,
    AgentRun,
    PrivateFact,
    PrivateFactAudit,
)
from config import settings
from vault_crypto import VaultCipher, VaultConfigurationError, VaultDecryptionError
from vault_policy import VaultFactInput, mask_private_fact
from assistant.types import (
    ActorContext,
    AssistantReply,
)


class VaultMixin:
    @staticmethod
    def _looks_like_vault_save(text: str) -> bool:
        """Detect voice requests that could place sensitive material in the vault."""
        normalized = " ".join(text.casefold().split())
        save_request = re.search(
            r"\b(?:save|store|add|put|keep|remember|record)\b",
            normalized,
        )
        sensitive_target = re.search(
            r"\b(?:vault|credential|password|passcode|pin|api\s*key|secret|"
            r"access\s*token|bank\s*account|account\s*number|ifsc|aadhaar|"
            r"social\s*security)\b",
            normalized,
        )
        return bool(save_request and sensitive_target)

    @staticmethod
    def _parse_vault_capture(text: str) -> VaultFactInput | None:
        """Parse an explicit vault save locally so its value never reaches the LLM."""
        if not re.search(r"\bvault\b", text, re.IGNORECASE) or not re.search(
            r"\b(?:save|store|remember)\b", text, re.IGNORECASE
        ):
            return None

        body = text.strip().rstrip(" .")
        # Support natural lead-ins such as "I want to save..." as well as the
        # terse imperative form. Keeping this parser local means a typed secret
        # is encrypted without being sent through the intent model.
        body = re.sub(
            r"^(?:please\s+)?(?:(?:i\s+)?(?:want|need|would\s+like)\s+"
            r"(?:you\s+)?to\s+)?(?:save|store|remember)\s+",
            "",
            body,
            flags=re.IGNORECASE,
        )
        # "My GitHub password is ..., save this into my vault" is a common
        # dictation shape. Remove only the explicit trailing command, leaving
        # the label and value intact for the closed parser below.
        body = re.sub(
            r"[,.;:\s]+(?:please\s+)?(?:(?:i\s+)?(?:want|need|would\s+like)\s+"
            r"(?:you\s+)?to\s+)?(?:save|store|remember)\s+(?:this|it)\s+"
            r"(?:in|into|to)\s+(?:(?:my|the)\s+)?vault$",
            "",
            body,
            flags=re.IGNORECASE,
        )
        body = re.sub(
            r"^(?:this\s+)?(?:in|into|to)\s+(?:(?:my|the)\s+)?vault"
            r"(?:\s*[:,-]\s*|\s+)",
            "",
            body,
            flags=re.IGNORECASE,
        )
        body = re.sub(
            r"[,\s]+(?:in|into|to)\s+(?:(?:my|the)\s+)?vault$",
            "",
            body,
            flags=re.IGNORECASE,
        ).strip(" ,")
        body = re.sub(
            r"\s+(?:in|into|to)\s+(?:(?:my|the)\s+)?vault\s+as\s+",
            " as ",
            body,
            flags=re.IGNORECASE,
        )

        match = re.match(
            r"^(?:my\s+)?(?P<label>.+?)\s+(?:is|as|equals?)\s+(?P<value>.+)$",
            body,
            flags=re.IGNORECASE,
        )
        if match is None:
            match = re.match(
                r"^(?:my\s+)?(?P<label>.+?)\s*:\s*(?P<value>.+)$",
                body,
                flags=re.IGNORECASE,
            )
        if match is None:
            known_label = re.match(
                r"^(?:my\s+)?(?P<label>(?:mobile|phone|telephone|contact)\s+"
                r"(?:number|no\.?|num(?:ber)?\.?)|(?:bank\s+)?account\s+"
                r"(?:number|no\.?|num(?:ber)?\.?)|ifsc(?:\s+code)?|"
                r"(?:aadhaar|aadhar)\s+last\s+(?:four|4)|"
                r"(?:sixth|6th|semester|sem|college|university|academic|my)"
                r"[^,]*?(?:cgpa|gpa|score))[,\s:]+(?P<value>.+)$",
                body,
                flags=re.IGNORECASE,
            )
            match = known_label
        if match is None:
            raise ValueError(
                'say the label and value explicitly, for example "save my mobile '
                'number as 9876543210 in my vault"'
            )

        label = " ".join(match.group("label").split()).strip(" ,:")
        value = " ".join(match.group("value").split()).strip(" ,:")
        lowered = label.lower()
        if re.search(r"\b(?:mobile|phone|telephone|contact)\b", lowered):
            fact_type = "phone"
        elif "ifsc" in lowered:
            fact_type = "ifsc"
        elif "aadhaar" in lowered or "aadhar" in lowered:
            fact_type = "aadhaar_last4"
        elif "account" in lowered:
            fact_type = "bank_account"
        elif re.search(r"\b(?:cgpa|gpa|score)\b", lowered):
            fact_type = "academic_score"
        else:
            fact_type = "other_permitted"
        return VaultFactInput(
            fact_type=fact_type,
            label=label,
            value=value,
            notes=None,
        )

    def _prepare_private_fact_create(
        self,
        actor: ActorContext,
        text: str,
        update_id: int,
        idempotency_key: str,
        fact: VaultFactInput,
    ) -> AssistantReply:
        if not settings.vault_enabled:
            return AssistantReply(
                "The encrypted vault is not enabled on this deployment.",
                "rejected",
            )
        try:
            cipher = VaultCipher(settings.vault_encryption_keys)
        except VaultConfigurationError:
            return AssistantReply("The vault is not available right now.", "failed")

        owner_id, run_id, _ = self._start_run(
            actor,
            text,
            update_id,
            consume_ai_quota=False,
        )
        record_uuid = str(uuid.uuid4())
        encrypted = cipher.encrypt(
            {"value": fact.value, "notes": fact.notes},
            owner_id=owner_id,
            record_uuid=record_uuid,
            fact_type=fact.fact_type,
        )
        masked = mask_private_fact(fact.fact_type, fact.value)
        return self._pending(
            owner_id,
            run_id,
            idempotency_key,
            update_id,
            state="confirmation",
            action_type="create_private_fact",
            arguments={
                "kind": "create_private_fact_encrypted",
                "record_uuid": record_uuid,
                "fact_type": fact.fact_type,
                "label": fact.label,
                "masked_value": masked,
                "ciphertext": base64.b64encode(encrypted.ciphertext).decode("ascii"),
                "nonce": base64.b64encode(encrypted.nonce).decode("ascii"),
                "key_id": encrypted.key_id,
            },
            missing_fields=[],
            prompt=f"Save {fact.label} ({masked}) in your encrypted vault?",
            replace_existing=False,
        )

    def _confirm_private_fact_create(
        self,
        pending: AgentPendingAction,
    ) -> AssistantReply:
        values = pending.proposed_arguments
        try:
            record_uuid = str(uuid.UUID(str(values["record_uuid"])))
            fact_type = str(values["fact_type"])
            if fact_type not in {
                "aadhaar_last4",
                "phone",
                "bank_account",
                "ifsc",
                "academic_score",
                "other_permitted",
            }:
                raise ValueError
            label = str(values["label"])
            masked = str(values["masked_value"])
            key_id = str(values["key_id"])
            ciphertext = base64.b64decode(str(values["ciphertext"]), validate=True)
            nonce = base64.b64decode(str(values["nonce"]), validate=True)
            if not (label and len(label) <= 160 and masked and len(masked) <= 64):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            return AssistantReply(
                "The stored vault proposal is no longer valid.", "failed"
            )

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
                return AssistantReply("That vault save is already closed.", "completed")
            row = PrivateFact(
                owner_id=current.owner_id,
                record_uuid=record_uuid,
                fact_type=fact_type,
                label=label,
                masked_value=masked,
                ciphertext=ciphertext,
                nonce=nonce,
                key_id=key_id,
            )
            session.add(row)
            session.flush()
            session.add(
                PrivateFactAudit(
                    owner_id=current.owner_id,
                    record_uuid=record_uuid,
                    action="create",
                    channel="telegram",
                )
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
            record_id = row.id
        return AssistantReply(
            f"Saved {escape(label)} ({escape(masked)}) to your encrypted vault.",
            "completed",
            "private_fact",
            record_id,
        )

    def _prepare_private_fact_reveal(
        self,
        owner_id: int,
        run_id: int,
        idempotency_key: str,
        update_id: int,
        action: RetrievePrivateFactAction,
        *,
        replace_existing: bool,
    ) -> AssistantReply:
        needle = " ".join(action.label.split())[:160]
        with self.session_factory() as session:
            rows = (
                session.query(PrivateFact)
                .filter(
                    PrivateFact.owner_id == owner_id,
                )
                .order_by(PrivateFact.updated_at.desc())
                .limit(100)
                .all()
            )
            ranked = sorted(
                (
                    (self._vault_label_score(needle, row.label, row.fact_type), row)
                    for row in rows
                ),
                key=lambda item: item[0],
                reverse=True,
            )
            accepted = [item for item in ranked if item[0] >= 0.55]
            if accepted:
                best_score = accepted[0][0]
                accepted = [item for item in accepted if best_score - item[0] <= 0.08]
            matches = [(row.id, row.label, row.masked_value) for _, row in accepted[:5]]
        if not matches:
            return self._reject(
                owner_id,
                run_id,
                idempotency_key,
                action.kind,
                f'I could not find a vault item matching "{needle}". '
                "Check its label in the Mini App.",
            )
        if len(matches) > 1:
            labels = ", ".join(label for _, label, _ in matches)
            return self._reject(
                owner_id,
                run_id,
                idempotency_key,
                action.kind,
                f"I found several vault items: {labels}. Ask again using the "
                "exact label.",
            )
        record_id, label, masked = matches[0]
        return self._pending(
            owner_id,
            run_id,
            idempotency_key,
            update_id,
            state="confirmation",
            action_type=action.kind,
            arguments={
                "kind": "reveal_private_fact",
                "record_id": record_id,
                "label": label,
            },
            missing_fields=[],
            prompt=(
                f"Reveal {label} ({masked}) in this chat? The message will be "
                "auto-deleted."
            ),
            replace_existing=replace_existing,
        )

    @staticmethod
    def _normalized_reference(value: str) -> str:
        normalized = value.casefold().replace("a/c", " account ")
        tokens = re.findall(r"[a-z0-9]+", normalized)
        aliases = {
            "mobile": "phone",
            "cell": "phone",
            "telephone": "phone",
            "contact": "phone",
            "no": "number",
            "num": "number",
            "nbr": "number",
            "acct": "account",
            "sem": "semester",
            "sixth": "6",
            "6th": "6",
        }
        ignored = {"my", "the", "please", "show", "tell", "what", "is"}
        return " ".join(
            aliases.get(token, token) for token in tokens if token not in ignored
        )

    @classmethod
    def _vault_label_score(cls, needle: str, label: str, fact_type: str) -> float:
        wanted = cls._normalized_reference(needle)
        candidate = cls._normalized_reference(label)
        if not wanted or not candidate:
            return 0.0
        if wanted == candidate:
            return 1.0
        if wanted in candidate or candidate in wanted:
            return 0.92
        wanted_tokens = set(wanted.split())
        candidate_tokens = set(candidate.split())
        overlap = len(wanted_tokens & candidate_tokens) / max(
            len(wanted_tokens | candidate_tokens), 1
        )
        sequence = SequenceMatcher(None, wanted, candidate).ratio()
        type_aliases = {
            "phone": {"phone", "number"},
            "bank_account": {"bank", "account"},
            "ifsc": {"ifsc"},
            "academic_score": {"cgpa", "gpa", "score"},
            "aadhaar_last4": {"aadhaar", "aadhar"},
        }
        type_bonus = 0.2 if wanted_tokens & type_aliases.get(fact_type, set()) else 0
        return min(1.0, max(overlap, sequence * 0.75) + type_bonus)

    def _confirm_private_fact_reveal(
        self,
        pending: AgentPendingAction,
    ) -> AssistantReply:
        record_id = pending.proposed_arguments.get("record_id")
        if not isinstance(record_id, int) or record_id <= 0:
            return AssistantReply(
                "The stored vault request is no longer valid.", "failed"
            )
        try:
            cipher = VaultCipher(settings.vault_encryption_keys)
        except VaultConfigurationError:
            return AssistantReply("The vault is not available right now.", "failed")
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
                return AssistantReply(
                    "That vault request is already closed.", "completed"
                )
            row = (
                session.query(PrivateFact)
                .filter(
                    PrivateFact.id == record_id,
                    PrivateFact.owner_id == current.owner_id,
                )
                .one_or_none()
            )
            if row is None:
                return AssistantReply(
                    "That vault item is no longer available.", "failed"
                )
            try:
                payload = cipher.decrypt(
                    ciphertext=row.ciphertext,
                    nonce=row.nonce,
                    key_id=row.key_id,
                    owner_id=current.owner_id,
                    record_uuid=row.record_uuid,
                    fact_type=row.fact_type,
                )
            except VaultDecryptionError:
                return AssistantReply(
                    "I could not safely open that vault item.", "failed"
                )
            session.add(
                PrivateFactAudit(
                    owner_id=current.owner_id,
                    record_uuid=row.record_uuid,
                    action="reveal",
                    channel="telegram",
                )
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
            label = row.label
            value = str(payload.get("value", ""))
            notes = payload.get("notes")
            session.commit()
        text = f"{escape(label)}: <code>{escape(value)}</code>"
        if notes:
            text += f"\n{escape(str(notes))}"
        text += "\n\nFor privacy, this message will be auto-deleted."
        return AssistantReply(text, "completed", "private_fact", record_id)
