"""Shared value types and constants for the bounded assistant."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone

UTC = timezone.utc

# Pending states that are still awaiting the user. Anything else is resolved.
OPEN_PENDING_STATES = ("clarification", "confirmation", "disambiguation")

# Shown whenever a request falls outside the assistant, so the capability
# surface is learned in context rather than from a command list.
CAPABILITY_HINT = (
    "I can track work, notes, money, reminders, goals and meals. Try:\n"
    '• "spent 200 rupees on lunch"\n'
    '• "remind me to call Ravi tomorrow at 6 pm"\n'
    '• "show me all my notes"\n'
    '• "pause my water reminder"\n'
    '• "delete my note about the invoice"'
)


@dataclass(frozen=True)
class ActorContext:
    telegram_id: int
    first_name: str
    last_name: str | None = None
    username: str | None = None


@dataclass(frozen=True)
class AssistantReply:
    text: str
    status: str
    record_type: str | None = None
    # Private database key used only by backend audit/continuation logic.
    record_id: int | None = None
    # Stable owner-scoped id that may safely be shown or placed in callbacks.
    public_id: int | None = None
    pending_id: int | None = None
    # Candidate (record_id, label) pairs the caller should render as choices
    # when a spoken reference matched more than one record.
    options: tuple[tuple[int, str], ...] = ()
    # True only for a freshly created record that an Undo tap may delete.
    undoable: bool = False
