"""Model-free capture through the real bot handler, including one-tap Undo."""

import pytest

from config import settings
from models import TelegramUpdate
from public_models import LedgerEntry, Reminder
from test_telegram_crud import bot_and_factory, telegram_message  # noqa: F401


@pytest.fixture
def indian_owner(monkeypatch):
    # New owners inherit the deployment timezone; production runs Asia/Kolkata.
    monkeypatch.setattr(settings, "timezone", "Asia/Kolkata")
    monkeypatch.setattr(settings, "ai_agent_enabled", False)


def _callback(data: str, message_id: int, text: str) -> TelegramUpdate:
    return TelegramUpdate.model_validate(
        {
            "update_id": 9_000 + message_id,
            "callback_query": {
                "id": f"cb-{message_id}",
                "from": {"id": 1001, "first_name": "Public"},
                "data": data,
                "message": {
                    "message_id": message_id,
                    "date": 1_760_000_000,
                    "chat": {"id": 9001, "type": "private"},
                    "text": text,
                },
            },
        }
    )


class _EditingClient:
    def __init__(self, inner):
        self.inner = inner
        self.edits = []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def edit_message_text(self, chat_id, message_id, text, **kwargs):
        self.edits.append((message_id, text, kwargs))
        return {"ok": True}


@pytest.mark.asyncio
async def test_expense_without_currency_uses_inr_and_can_be_undone(
    bot_and_factory, indian_owner  # noqa: F811
):
    bot, factory = bot_and_factory
    bot.telegram = _EditingClient(bot.telegram)
    await bot._handle_bounded_text(telegram_message("chai 40 rs", 71), 7001)
    await bot._handle_bounded_text(telegram_message("spent 200 on uber", 72), 7002)

    with factory() as session:
        rows = session.query(LedgerEntry).order_by(LedgerEntry.public_id).all()
        assert [(r.amount_minor, r.currency, r.category) for r in rows] == [
            (4000, "INR", "food"),
            (20000, "INR", "travel"),
        ]
    reply = bot.telegram.inner.messages[-1]
    assert "₹200" in reply and "uber" in reply
    markup = bot.telegram.inner.message_options[-1]["reply_markup"]
    data = markup["inline_keyboard"][0][0]["callback_data"]
    assert data == f"undo:le:{rows[1].public_id}"

    await bot.handle_update(_callback(data, 500, reply))
    with factory() as session:
        assert session.query(LedgerEntry).count() == 1
    assert bot.telegram.inner.callback_answers[-1][1] == "Undone"
    assert "Undone" in bot.telegram.edits[-1][1]

    # A second tap is harmless.
    await bot.handle_update(_callback(data, 501, reply))
    assert bot.telegram.inner.callback_answers[-1][1] == "Already removed"


@pytest.mark.asyncio
async def test_relative_reminder_is_scheduled_without_ai(
    bot_and_factory, indian_owner  # noqa: F811
):
    bot, factory = bot_and_factory
    await bot._handle_bounded_text(
        telegram_message("remind me in 10 minutes to drink water", 73), 7003
    )
    with factory() as session:
        reminder = session.query(Reminder).one()
        assert reminder.title == "Drink water"
        assert reminder.timezone == "Asia/Kolkata"
        assert reminder.schedule_type == "once"
    assert "Reminder set" in bot.telegram.messages[-1]
    assert "today" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_undo_cannot_touch_another_users_record(
    bot_and_factory, indian_owner  # noqa: F811
):
    bot, factory = bot_and_factory
    await bot._handle_bounded_text(telegram_message("chai 40 rs", 74), 7004)
    with factory() as session:
        public_id = session.query(LedgerEntry).one().public_id

    intruder = _callback(f"undo:le:{public_id}", 502, "x")
    intruder.callback_query.from_user.id = 2002
    await bot.handle_update(intruder)
    with factory() as session:
        assert session.query(LedgerEntry).count() == 1


@pytest.mark.asyncio
async def test_greeting_is_answered_without_ai(
    bot_and_factory, indian_owner  # noqa: F811
):
    bot, _ = bot_and_factory
    await bot._handle_bounded_text(telegram_message("hello!", 75), 7005)
    assert "Hi Public" in bot.telegram.messages[-1]
