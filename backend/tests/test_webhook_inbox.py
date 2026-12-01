"""The webhook inbox survives a restart mid-turn without losing the message."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from config import settings
from memory import INBOX_MAX_ATTEMPTS, INBOX_STALE_AFTER, MemoryManager
from public_models import ProcessedTelegramUpdate

UTC = timezone.utc


def _payload(update_id: int) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 7,
            "date": 1_760_000_000,
            "chat": {"id": 101, "type": "private"},
            "from": {"id": 101, "first_name": "Alice"},
            "text": "spent 40 on chai",
        },
    }


@pytest.fixture
def memory(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path / 'inbox.db'}")
    manager = MemoryManager()
    import memory as memory_module

    monkeypatch.setattr(memory_module, "memory_manager", manager)
    return manager


def _age(memory: MemoryManager, update_id: int, by: timedelta) -> None:
    with memory.get_session() as session:
        row = (
            session.query(ProcessedTelegramUpdate).filter_by(update_id=update_id).one()
        )
        row.received_at = datetime.now(UTC) - by


def test_payload_is_kept_only_while_processing(memory):
    assert memory.register_telegram_update(1, payload=_payload(1)) is True
    with memory.get_session() as session:
        assert session.query(ProcessedTelegramUpdate).one().payload["update_id"] == 1
    memory.mark_telegram_update(1, "completed")
    with memory.get_session() as session:
        row = session.query(ProcessedTelegramUpdate).one()
        assert row.status == "completed"
        assert row.payload is None


def test_fresh_updates_are_not_replayed(memory):
    memory.register_telegram_update(2, payload=_payload(2))
    assert memory.claim_stale_telegram_updates() == []


def test_stale_update_is_claimed_once_then_exhausted(memory):
    memory.register_telegram_update(3, payload=_payload(3))
    _age(memory, 3, INBOX_STALE_AFTER + timedelta(seconds=1))

    claimed = memory.claim_stale_telegram_updates()
    assert [update_id for update_id, _ in claimed] == [3]
    # The claim renews the lease, so an immediate second sweep skips it.
    assert memory.claim_stale_telegram_updates() == []

    for _ in range(INBOX_MAX_ATTEMPTS):
        _age(memory, 3, INBOX_STALE_AFTER + timedelta(seconds=1))
        memory.claim_stale_telegram_updates()
    with memory.get_session() as session:
        row = session.query(ProcessedTelegramUpdate).one()
        assert row.status == "failed"
        assert row.error_category == "replay_exhausted"
        assert row.payload is None


@pytest.mark.asyncio
async def test_replay_runs_the_bot_and_closes_the_receipt(memory, monkeypatch):
    import main

    handler = Mock()
    handler.handle_update = AsyncMock()
    monkeypatch.setattr(main, "get_bot_handler", lambda: handler)
    monkeypatch.setattr(main, "get_memory_manager", lambda: memory)
    monkeypatch.setattr(settings, "message_cleanup_enabled", False)

    memory.register_telegram_update(4, payload=_payload(4))
    _age(memory, 4, INBOX_STALE_AFTER + timedelta(seconds=1))

    assert await main.replay_interrupted_updates() == 1
    handler.handle_update.assert_awaited_once()
    replayed = handler.handle_update.await_args.args[0]
    assert replayed.message.text == "spent 40 on chai"
    with memory.get_session() as session:
        row = session.query(ProcessedTelegramUpdate).one()
        assert row.status == "completed"
        assert row.payload is None
