"""Snooze and Done buttons on delivered reminders."""

from datetime import datetime, timedelta, timezone

import pytest

from config import settings
from domain.schemas import ReminderCreate
from domain.services import DomainServices
from durable_worker import reminder_markup
from models import TelegramUpdate
from public_models import Reminder
from test_fast_capture_bot import _EditingClient
from test_telegram_crud import bot_and_factory, telegram_message  # noqa: F401


@pytest.fixture(autouse=True)
def indian_owner(monkeypatch):
    monkeypatch.setattr(settings, "timezone", "Asia/Kolkata")
    monkeypatch.setattr(settings, "ai_agent_enabled", False)


def _tap(data: str, message_id: int, user_id: int = 1001) -> TelegramUpdate:
    return TelegramUpdate.model_validate(
        {
            "update_id": 20_000 + message_id,
            "callback_query": {
                "id": f"cb-{message_id}",
                "from": {"id": user_id, "first_name": "Public"},
                "data": data,
                "message": {
                    "message_id": message_id,
                    "date": 1_760_000_000,
                    "chat": {"id": 9001, "type": "private"},
                    "text": "⏰ Reminder\nDrink water",
                },
            },
        }
    )


def test_delivered_reminders_carry_snooze_and_done_buttons():
    row = reminder_markup(42)["inline_keyboard"][0]
    assert [button["callback_data"] for button in row] == [
        "rem:snooze:42:10",
        "rem:snooze:42:60",
        "rem:done:42",
    ]
    assert all(len(button["callback_data"]) <= 64 for button in row)


@pytest.mark.asyncio
async def test_snoozing_a_delivered_one_time_reminder_reschedules_it(
    bot_and_factory,  # noqa: F811
):
    bot, factory = bot_and_factory
    bot.telegram = _EditingClient(bot.telegram)
    await bot._handle_bounded_text(
        telegram_message("remind me in 5 minutes to drink water", 30), 3000
    )
    with factory() as session:
        reminder = session.query(Reminder).one()
        reminder.enabled = False  # what delivery does to a one-time reminder
        session.commit()
        reminder_id = reminder.id

    before = datetime.now(timezone.utc)
    await bot.handle_update(_tap(f"rem:snooze:{reminder_id}:10", 31))
    with factory() as session:
        reminder = session.query(Reminder).one()
        assert reminder.enabled is True
        due = reminder.next_run_at_utc.replace(tzinfo=timezone.utc)
        assert before + timedelta(minutes=9) <= due <= before + timedelta(minutes=11)
    assert bot.telegram.inner.callback_answers[-1][1].startswith("Snoozed to")
    message_id, text, options = bot.telegram.edits[-1]
    assert message_id == 31 and "Snoozed until" in text
    assert options["reply_markup"] == {"inline_keyboard": []}


@pytest.mark.asyncio
async def test_snoozing_a_recurring_reminder_leaves_its_schedule_alone(
    bot_and_factory,  # noqa: F811
):
    bot, factory = bot_and_factory
    bot.telegram = _EditingClient(bot.telegram)
    with factory() as session:
        service = DomainServices(session)
        owner = service.ensure_owner(telegram_id=1001, first_name="Public")
        daily = service.create_reminder(
            owner.id,
            ReminderCreate(
                title="Stretch",
                schedule_type="daily",
                start_at_local=datetime(2030, 1, 1, 9, 0),
                timezone="Asia/Kolkata",
            ),
        )
        session.commit()
        daily_id, daily_next = daily.id, daily.next_run_at_utc

    await bot.handle_update(_tap(f"rem:snooze:{daily_id}:60", 32))
    await bot.handle_update(_tap(f"rem:snooze:{daily_id}:60", 32))  # double tap
    with factory() as session:
        rows = session.query(Reminder).order_by(Reminder.id).all()
        assert len(rows) == 2
        # SQLite returns naive datetimes; compare the instant.
        assert rows[0].next_run_at_utc.replace(tzinfo=None) == daily_next.replace(
            tzinfo=None
        )
        assert (rows[1].title, rows[1].schedule_type) == ("Stretch", "once")


@pytest.mark.asyncio
async def test_done_and_foreign_taps(bot_and_factory):  # noqa: F811
    bot, factory = bot_and_factory
    bot.telegram = _EditingClient(bot.telegram)
    await bot._handle_bounded_text(
        telegram_message("remind me in 5 minutes to call mom", 33), 3001
    )
    with factory() as session:
        reminder_id = session.query(Reminder).one().id

    await bot.handle_update(_tap(f"rem:done:{reminder_id}", 34))
    assert "✅ Done." in bot.telegram.edits[-1][1]

    await bot.handle_update(_tap(f"rem:snooze:{reminder_id}:10", 35, user_id=2002))
    assert bot.telegram.inner.callback_answers[-1][1] == (
        "This reminder no longer exists."
    )
    await bot.handle_update(_tap(f"rem:snooze:{reminder_id}:999", 36))
    assert bot.telegram.inner.callback_answers[-1][1] == (
        "This action is no longer available."
    )
