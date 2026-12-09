"""/feedback, operator /stats, and first-touch attribution from /start."""

from datetime import datetime, timedelta, timezone

import pytest

from config import settings
from domain.analytics import format_usage_report, usage_report
from public_models import PublicUser, UserFeedback
from test_telegram_crud import bot_and_factory, telegram_message  # noqa: F401


@pytest.fixture(autouse=True)
def quiet_start(monkeypatch):
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    monkeypatch.setattr(settings, "telegram_welcome_image_url", "")
    monkeypatch.setattr(settings, "frontend_base_url", "")


def _as(message, user_id: int):
    message.from_user.id = user_id
    return message


@pytest.mark.asyncio
async def test_feedback_is_saved_and_forwarded_to_operators(
    bot_and_factory, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(settings, "admin_telegram_ids", "777, not-a-number")
    bot, factory = bot_and_factory
    await bot._handle_command(telegram_message("/feedback", 1))
    assert "/feedback The reminder arrived late" in bot.telegram.messages[-1]

    await bot._handle_command(
        telegram_message("/feedback Please add <b>dark</b> mode", 2)
    )
    with factory() as session:
        assert session.query(UserFeedback).one().message == (
            "Please add <b>dark</b> mode"
        )
    forwarded = [
        text
        for chat_id, text in zip(bot.telegram.chat_ids, bot.telegram.messages)
        if chat_id == 777
    ]
    assert len(forwarded) == 1
    assert "&lt;b&gt;dark&lt;/b&gt;" in forwarded[0]


@pytest.mark.asyncio
async def test_feedback_is_rate_limited(bot_and_factory):  # noqa: F811
    bot, factory = bot_and_factory
    for index in range(12):
        await bot._handle_command(telegram_message(f"/feedback idea {index}", index))
    with factory() as session:
        assert session.query(UserFeedback).count() == 10
    assert "a lot of feedback today" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_stats_are_operator_only(bot_and_factory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "admin_telegram_ids", "1001")
    bot, _ = bot_and_factory
    await bot._handle_command(telegram_message("chai", 1))
    await bot._handle_command(_as(telegram_message("/stats", 2), 2002))
    assert "for the bot operator" in bot.telegram.messages[-1]
    assert "<code>2002</code>" in bot.telegram.messages[-1]
    assert "Users" not in bot.telegram.messages[-1]

    await bot._handle_command(telegram_message("/stats", 3))
    assert "PR-Agent usage" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_start_records_the_first_campaign_only(bot_and_factory):  # noqa: F811
    bot, factory = bot_and_factory
    await bot._handle_command(telegram_message("/start yt_s03", 1))
    assert "Times use <b>" in bot.telegram.messages[-1]
    assert "Undo" in bot.telegram.messages[-1]
    await bot._handle_command(telegram_message("/start yt_s07", 2))
    await bot._handle_command(_as(telegram_message("/start <script>", 3), 3003))
    with factory() as session:
        sources = {
            user.telegram_id: user.preferences["acquisition_source"]
            for user in session.query(PublicUser)
        }
    assert sources == {1001: "yt_s03", 3003: "direct"}


@pytest.mark.asyncio
async def test_existing_users_are_not_counted_as_new_arrivals(
    bot_and_factory,  # noqa: F811
):
    bot, factory = bot_and_factory
    await bot._handle_command(telegram_message("/notes", 1))
    with factory() as session:
        user = session.query(PublicUser).one()
        user.created_at = datetime.now(timezone.utc) - timedelta(days=40)
        session.commit()
    await bot._handle_command(telegram_message("/start yt_s01", 2))
    with factory() as session:
        prefs = session.query(PublicUser).one().preferences
    assert prefs["acquisition_source"] == "pre_tracking"


@pytest.mark.asyncio
async def test_usage_report_counts(bot_and_factory):  # noqa: F811
    bot, factory = bot_and_factory
    await bot._handle_command(telegram_message("/start yt_s01", 1))
    await bot._handle_command(telegram_message("/expense 50 INR chai", 2))
    await bot._handle_command(telegram_message("/feedback love it", 3))
    with factory() as session:
        report = usage_report(session)
    assert report["users_total"] == 1
    assert report["new_users"] == {"1d": 1, "7d": 1, "30d": 1}
    assert report["active_users"]["1d"] == 1
    assert report["records_7d"]["expenses_and_income"] == 1
    assert report["sources_30d"] == {"yt_s01": 1}
    assert report["recent_feedback"] == ["love it"]
    text = format_usage_report(report, global_ai_limit=20000)
    assert "yt_s01 1" in text and "love it" in text
