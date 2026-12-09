from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import bot as bot_module
from bot import BotHandler
from assistant import AssistantReply
from config import settings
from models import TelegramMessage, TelegramUpdate
from public_models import (
    AccountDeletionAudit,
    LedgerEntry,
    Note,
    NutritionLog,
    PublicBase,
    PublicUser,
    RateLimitBucket,
    Reminder,
    TrackedGoal,
    WorkLog,
)


class FakeTelegramClient:
    def __init__(self):
        self.messages: list[str] = []
        self.chat_ids: list[int] = []
        self.message_options: list[dict] = []
        self.callback_answers: list[tuple[str, str | None]] = []
        self.photos: list[tuple[int, str, dict]] = []

    async def send_message(self, chat_id, text, **kwargs):
        self.chat_ids.append(chat_id)
        self.messages.append(text)
        self.message_options.append(kwargs)
        return {"ok": True}

    async def send_photo(self, chat_id, photo_url, **kwargs):
        self.photos.append((chat_id, photo_url, kwargs))
        return {"ok": True}

    async def send_typing_action(self, chat_id):
        del chat_id

    async def answer_callback_query(self, callback_query_id, text=None):
        self.callback_answers.append((callback_query_id, text))
        return {"ok": True}

    async def delete_message(self, chat_id, message_id):
        self.deleted_message = (chat_id, message_id)
        return {"ok": True, "result": True}


class FakeMemory:
    def __init__(self, factory):
        self.factory = factory

    @contextmanager
    def get_session(self):
        session = self.factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()


class FailingAgent:
    def __getattr__(self, name):
        raise AssertionError(f"AI provider must not be called: {name}")


def telegram_message(text: str, message_id: int = 1) -> TelegramMessage:
    return TelegramMessage.model_validate(
        {
            "message_id": message_id,
            "date": int(datetime.now(timezone.utc).timestamp()),
            "chat": {"id": 9001, "type": "private"},
            "from": {
                "id": 1001,
                "first_name": "Public",
                "username": "public_user",
            },
            "text": text,
        }
    )


def telegram_voice(message_id: int = 1) -> TelegramMessage:
    return TelegramMessage.model_validate(
        {
            "message_id": message_id,
            "date": int(datetime.now(timezone.utc).timestamp()),
            "chat": {"id": 9001, "type": "private"},
            "from": {
                "id": 1001,
                "first_name": "Public",
                "username": "public_user",
            },
            "voice": {
                "file_id": f"voice-{message_id}",
                "file_unique_id": f"unique-{message_id}",
                "duration": 10,
                "mime_type": "audio/ogg",
                "file_size": 4096,
            },
        }
    )


@pytest.mark.asyncio
async def test_public_update_does_not_require_legacy_user_table(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(settings, "invite_only", False)
    monkeypatch.setattr(settings, "message_cleanup_enabled", True)
    monkeypatch.setattr(
        settings,
        "telegram_welcome_image_url",
        "https://mini.example/pr-agent-welcome.png",
    )
    message = telegram_message("/start", 500)

    await bot.handle_update(
        TelegramUpdate(update_id=9001, message=message),
    )

    greeting = bot.telegram.messages[-1]
    assert "Hi Public" in greeting
    # Onboarding must lead with the voice-first gesture, not a command list.
    assert "microphone" in greeting.lower()
    assert "Pin this chat" in greeting
    assert bot.telegram.photos == [
        (
            9001,
            "https://mini.example/pr-agent-welcome.png",
            {"queue_cleanup": False},
        )
    ]
    assert bot.telegram.message_options[-1]["queue_cleanup"] is False

    await bot.handle_update(
        TelegramUpdate(update_id=9002, message=telegram_message("/start", 501)),
    )
    assert "Pin this chat" not in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_public_invite_gate_uses_public_owner_table(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(settings, "invite_only", True)
    message = telegram_message("/help", 501)

    await bot.handle_update(
        TelegramUpdate(update_id=9002, message=message),
    )

    assert "Beta access is required" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_voice_review_reply_uses_correct_and_wrong_buttons(bot_and_factory):
    bot, _ = bot_and_factory
    await bot._send_assistant_reply(
        9001,
        AssistantReply(
            "Review this action",
            "confirmation",
            pending_id=77,
        ),
    )

    keyboard = bot.telegram.message_options[-1]["reply_markup"]["inline_keyboard"]
    assert keyboard[0][0]["callback_data"] == "agent:confirm:77"
    assert keyboard[0][1]["callback_data"] == "agent:cancel:77"


@pytest.mark.asyncio
async def test_wrong_button_cancels_review_and_requests_new_voice(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(settings, "invite_only", False)

    class FakeAssistant:
        def cancel(self, actor, pending_id):
            assert actor.telegram_id == 1001
            assert pending_id == 77
            return AssistantReply("Pending action cancelled.", "cancelled")

    bot.bounded_assistant = FakeAssistant()
    update = TelegramUpdate.model_validate(
        {
            "update_id": 9100,
            "callback_query": {
                "id": "callback-1",
                "from": {
                    "id": 1001,
                    "first_name": "Public",
                    "username": "public_user",
                },
                "message": {
                    "message_id": 55,
                    "date": int(datetime.now(timezone.utc).timestamp()),
                    "chat": {"id": 9001, "type": "private"},
                    "text": "Review",
                },
                "data": "agent:cancel:77",
            },
        }
    )

    await bot.handle_update(update)

    assert bot.telegram.callback_answers[-1] == ("callback-1", "Cancelled")
    assert "Send a new voice note" in bot.telegram.messages[-1]
    assert bot.telegram.deleted_message == (9001, 55)


@pytest.mark.asyncio
async def test_hidden_reset_requires_phrase_and_final_owned_callback(
    bot_and_factory,
    monkeypatch,
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(settings, "invite_only", False)
    await bot._handle_command(telegram_message("/note Keep briefly", 70))

    await bot._handle_command(telegram_message("/deleteaccount", 71))
    assert "Nothing was deleted" in bot.telegram.messages[-1]
    with factory() as session:
        assert session.query(Note).count() == 1

    await bot._handle_command(telegram_message("/deleteaccount DELETE MY ACCOUNT", 72))
    keyboard = bot.telegram.message_options[-1]["reply_markup"]["inline_keyboard"]
    assert keyboard[0][0]["callback_data"] == "account:reset:1001"
    with factory() as session:
        assert session.query(PublicUser).count() == 1

    update = TelegramUpdate.model_validate(
        {
            "update_id": 9200,
            "callback_query": {
                "id": "account-reset-callback",
                "from": {
                    "id": 1001,
                    "first_name": "Public",
                    "username": "public_user",
                },
                "message": {
                    "message_id": 73,
                    "date": int(datetime.now(timezone.utc).timestamp()),
                    "chat": {"id": 9001, "type": "private"},
                    "text": "Permanently delete?",
                },
                "data": "account:reset:1001",
            },
        }
    )
    await bot.handle_update(update)

    with factory() as session:
        assert session.query(PublicUser).count() == 0
        assert session.query(Note).count() == 0
        assert session.query(AccountDeletionAudit).count() == 1


@pytest.fixture()
def bot_and_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(dbapi_connection, connection_record):
        del connection_record
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    PublicBase.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    bot = BotHandler.__new__(BotHandler)
    bot.telegram = FakeTelegramClient()
    bot.memory = FakeMemory(factory)
    bot.agent = FailingAgent()
    bot.bounded_assistant = None
    try:
        yield bot, factory
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_explicit_crud_commands_work_with_ai_provider_down(bot_and_factory):
    bot, factory = bot_and_factory
    future = datetime.now(timezone.utc) + timedelta(days=2)
    commands = [
        telegram_message("/log Completed deterministic CRUD", 1),
        telegram_message("/note Remember tenant isolation", 2),
        telegram_message("/expense 240.50 INR dinner", 3),
        telegram_message("/goal Ship public beta", 4),
        telegram_message(
            f"/remind once {future:%Y-%m-%d} {future:%H:%M} UTC Review beta",
            5,
        ),
    ]
    for command in commands:
        await bot._handle_command(command)

    session = factory()
    try:
        assert session.query(WorkLog).count() == 1
        assert session.query(Note).count() == 1
        assert session.query(LedgerEntry).one().amount_minor == 24050
        assert session.query(TrackedGoal).count() == 1
        assert session.query(Reminder).count() == 1
    finally:
        session.close()
    assert len(bot.telegram.messages) == len(commands)
    assert all("✅" in message for message in bot.telegram.messages)


@pytest.mark.asyncio
async def test_help_lists_only_the_enabled_public_command_surface(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "vault_enabled", False)

    await bot._cmd_help(telegram_message("/help", 49))

    help_text = bot.telegram.messages[-1]
    assert "/expense AMOUNT CURRENCY DESCRIPTION" in help_text
    assert "/remind once YYYY-MM-DD HH:MM TIMEZONE TEXT" in help_text
    assert f"{settings.per_user_daily_ai_limit}-request daily allowance" in help_text
    assert "about 40 hours" in help_text
    assert "voice is stopped before transcription" in help_text
    assert "Free staging availability" not in help_text
    assert "/vault" not in help_text
    for internal_command in (
        "/confirmfood",
        "/answeragent",
        "/confirmagent",
        "/cancelagent",
        "/resetmydata",
    ):
        assert internal_command not in help_text

    monkeypatch.setattr(settings, "vault_enabled", True)
    await bot._cmd_help(telegram_message("/help", 50))
    assert "/vault" in bot.telegram.messages[-1]


@pytest.mark.asyncio
async def test_telegram_menu_hides_the_vault_until_it_is_enabled(monkeypatch):
    client = bot_module.TelegramClient("test-token")
    published: list[list[dict[str, str]]] = []

    async def publish(method, endpoint, *, json=None, **kwargs):
        del method, kwargs
        assert endpoint == "setMyCommands"
        published.append((json or {})["commands"])
        return {"ok": True}

    monkeypatch.setattr(client, "_request_with_retry", publish)
    monkeypatch.setattr(settings, "vault_enabled", False)
    await client.set_my_commands()
    assert "vault" not in {item["command"] for item in published[-1]}

    monkeypatch.setattr(settings, "vault_enabled", True)
    await client.set_my_commands()
    assert "vault" in {item["command"] for item in published[-1]}


@pytest.mark.asyncio
async def test_plain_text_fails_closed_when_bounded_assistant_is_disabled(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    await bot._handle_bounded_text(
        telegram_message("Completed the login screen", 50),
        500,
    )
    assert "disabled" in bot.telegram.messages[-1].lower()


@pytest.mark.asyncio
async def test_explicit_typed_expense_works_without_ai(bot_and_factory, monkeypatch):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    await bot._handle_bounded_text(
        telegram_message("I spent 240.50 rupees on dinner", 52),
        502,
    )
    with factory() as session:
        row = session.query(LedgerEntry).one()
        assert row.amount_minor == 24050
        assert row.currency == "INR"
        assert row.description == "dinner"
    assert "saved" in bot.telegram.messages[-1].lower()


@pytest.mark.asyncio
async def test_typed_expense_never_invents_missing_currency(
    bot_and_factory, monkeypatch
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    await bot._handle_bounded_text(
        telegram_message("I spent 240 on dinner", 54),
        504,
    )
    with factory() as session:
        assert session.query(LedgerEntry).count() == 0
    assert "disabled" in bot.telegram.messages[-1].lower()


@pytest.mark.asyncio
async def test_common_typed_question_works_without_ai(bot_and_factory, monkeypatch):
    bot, _ = bot_and_factory
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    await bot._handle_bounded_text(
        telegram_message("How much protein did I eat today", 55),
        505,
    )
    assert "protein" in bot.telegram.messages[-1].lower()
    assert "disabled" not in bot.telegram.messages[-1].lower()


@pytest.mark.asyncio
async def test_explicit_typed_indian_meal_works_without_ai(
    bot_and_factory, monkeypatch
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "ai_agent_enabled", False)
    monkeypatch.setattr(settings, "nutrition_provider", "reference")
    await bot._handle_bounded_text(
        telegram_message("I ate one bowl masoor dal", 53),
        503,
    )
    with factory() as session:
        row = session.query(NutritionLog).one()
        assert row.total_protein_grams == Decimal("8.500")
    assert "food preview" in bot.telegram.messages[-1].lower()


@pytest.mark.asyncio
async def test_plain_text_uses_only_bounded_assistant_context(
    bot_and_factory,
    monkeypatch,
):
    bot, _ = bot_and_factory

    class FakeBoundedAssistant:
        def __init__(self):
            self.calls = []

        def open_clarification_id(self, telegram_id):
            return None

        def open_confirmation_id(self, telegram_id):
            return None

        def handle(self, actor, text, *, update_id, review_required=False):
            self.calls.append((actor, text, update_id))
            return AssistantReply("Safe action completed.", "completed")

    assistant = FakeBoundedAssistant()
    bot.bounded_assistant = assistant
    monkeypatch.setattr(settings, "ai_agent_enabled", True)
    await bot._handle_bounded_text(
        telegram_message("Completed the login screen", 51),
        501,
    )
    actor, text, update_id = assistant.calls[0]
    assert actor.telegram_id == 1001
    assert text == "Completed the login screen"
    assert update_id == 501
    assert bot.telegram.messages[-1] == "Safe action completed."


@pytest.mark.asyncio
async def test_daily_ai_limit_blocks_voice_before_transcription(
    bot_and_factory,
    monkeypatch,
):
    bot, factory = bot_and_factory
    transcriptions: list[str] = []

    class VoiceAssistant:
        def open_clarification_id(self, telegram_id):
            assert telegram_id == 1001
            return None

        def open_confirmation_id(self, telegram_id):
            assert telegram_id == 1001
            return None

        def handle(
            self,
            actor,
            text,
            *,
            update_id,
            review_required=False,
            quota_reserved=False,
        ):
            assert actor.telegram_id == 1001
            assert review_required is True
            assert quota_reserved is True
            return AssistantReply(f"Recorded {text}", "completed")

    async def transcribe(file_id, token):
        del token
        transcriptions.append(file_id)
        return "a voice note"

    bot.bounded_assistant = VoiceAssistant()
    monkeypatch.setattr(bot_module, "transcribe_telegram_voice", transcribe)
    monkeypatch.setattr(settings, "ai_agent_enabled", True)
    monkeypatch.setattr(settings, "quotas_enabled", True)
    monkeypatch.setattr(settings, "per_user_daily_ai_limit", 1)
    monkeypatch.setattr(settings, "global_daily_ai_limit", 0)

    await bot._handle_bounded_voice(telegram_voice(601), update_id=9601)
    await bot._handle_bounded_voice(telegram_voice(602), update_id=9602)

    assert transcriptions == ["voice-601"]
    assert "usage limit" in bot.telegram.messages[-1].lower()
    with factory() as session:
        buckets = {
            row.scope: row.request_count for row in session.query(RateLimitBucket)
        }
    assert buckets["ai_classifications"] == 1
    assert buckets["voice_units"] == 1


@pytest.mark.asyncio
async def test_spoken_yes_confirms_the_open_review_without_reclassification(
    bot_and_factory,
):
    bot, _ = bot_and_factory

    class ConfirmationAssistant:
        def open_clarification_id(self, telegram_id):
            assert telegram_id == 1001
            return None

        def open_confirmation_id(self, telegram_id):
            assert telegram_id == 1001
            return 77

        def confirm(self, actor, pending_id):
            assert actor.telegram_id == 1001
            assert pending_id == 77
            return AssistantReply("Reminder scheduled.", "completed")

        def handle(self, *args, **kwargs):
            raise AssertionError("an explicit confirmation must not be reclassified")

    bot.bounded_assistant = ConfirmationAssistant()
    reply = await bot._interpret(
        telegram_message(
            "Yeah, this is the right information. Please set the reminder.",
            510,
        ),
        "Yeah, this is the right information. Please set the reminder.",
        update_id=9510,
        review_required=True,
    )

    assert reply.status == "completed"
    assert reply.text == "Reminder scheduled."


@pytest.mark.asyncio
async def test_public_summary_is_deterministic_and_legacy_delete_is_absent(
    bot_and_factory,
    monkeypatch,
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    await bot._handle_command(telegram_message("/log Public-safe work", 60))
    await bot._handle_command(telegram_message("/summary", 61))
    assert "This week" in bot.telegram.messages[-1]
    await bot._handle_command(telegram_message("/delete 1", 62))
    assert "Unknown command" in bot.telegram.messages[-1]
    with factory() as session:
        assert session.query(WorkLog).count() == 1


@pytest.mark.asyncio
async def test_telegram_retry_is_idempotent_and_edit_delete_use_services(
    bot_and_factory,
):
    bot, factory = bot_and_factory
    create = telegram_message("/note First version", 20)
    await bot._handle_command(create)
    await bot._handle_command(create)
    await bot._handle_command(telegram_message("/editnote 1 Second version", 21))
    await bot._handle_command(telegram_message("/pin 1", 22))

    session = factory()
    try:
        note = session.query(Note).one()
        assert note.body == "Second version"
        assert note.pinned is True
        assert note.version == 3
    finally:
        session.close()

    await bot._handle_command(telegram_message("/deletenote 1", 23))
    session = factory()
    try:
        assert session.query(Note).count() == 0
    finally:
        session.close()


@pytest.mark.asyncio
async def test_command_output_escapes_user_html(bot_and_factory):
    bot, _ = bot_and_factory
    await bot._handle_command(telegram_message("/note <script>alert(1)</script>", 30))
    await bot._handle_command(telegram_message("/notes", 31))
    output = bot.telegram.messages[-1]
    assert "<script>" not in output
    assert "&lt;script&gt;" in output


@pytest.mark.asyncio
async def test_food_preview_confirm_edit_summary_and_delete(
    bot_and_factory,
    monkeypatch,
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "nutrition_provider", "reference")
    await bot._handle_command(
        telegram_message(
            "/food 50 g paneer and one glass of milk",
            40,
        )
    )
    assert "approximately" in bot.telegram.messages[-1].lower()
    keyboard = bot.telegram.message_options[-1]["reply_markup"]["inline_keyboard"]
    assert keyboard[0][0]["callback_data"] == "nutrition:confirm:1"
    assert keyboard[0][1]["callback_data"] == "nutrition:cancel:1"

    await bot._handle_command(telegram_message("/confirmfood 1", 41))
    await bot._handle_command(telegram_message("/editfood 1 1 100 g 300 20", 42))
    await bot._handle_command(telegram_message("/nutrition", 43))
    assert "approximately" in bot.telegram.messages[-1].lower()

    await bot._handle_command(telegram_message("/deletefood 1", 44))
    session = factory()
    try:
        assert session.query(NutritionLog).count() == 0
    finally:
        session.close()


@pytest.mark.asyncio
async def test_explicit_clarification_abandonment_starts_the_new_request(
    bot_and_factory,
):
    bot, _ = bot_and_factory

    class SwitchingAssistant:
        def __init__(self):
            self.cancelled = []
            self.handled = []

        def open_clarification_id(self, telegram_id):
            assert telegram_id == 1001
            return 81

        def cancel(self, actor, pending_id):
            self.cancelled.append((actor.telegram_id, pending_id))
            return AssistantReply("Cancelled", "cancelled")

        def handle(self, actor, text, *, update_id, review_required=False):
            self.handled.append((actor.telegram_id, text, update_id))
            return AssistantReply("Here are your notes.", "completed")

        def answer_clarification(self, *args, **kwargs):
            raise AssertionError("the abandoned clarification must not be answered")

    assistant = SwitchingAssistant()
    bot.bounded_assistant = assistant
    reply = await bot._interpret(
        telegram_message("Forget that and just show me all my notes", 46),
        "Forget that and just show me all my notes",
        update_id=9046,
    )

    assert reply.text == "Here are your notes."
    assert assistant.cancelled == [(1001, 81)]
    assert assistant.handled == [(1001, "show me all my notes", 9046)]


@pytest.mark.asyncio
async def test_food_provider_outage_preserves_original_draft(
    bot_and_factory,
    monkeypatch,
):
    bot, factory = bot_and_factory
    monkeypatch.setattr(settings, "nutrition_provider", "disabled")
    await bot._handle_command(telegram_message("/food 100 g paneer", 50))
    assert "original entry preserved" in bot.telegram.messages[-1].lower()
    session = factory()
    try:
        draft = session.query(NutritionLog).one()
        assert draft.original_text == "100 g paneer"
        assert draft.estimation_source == "provider_unavailable"
    finally:
        session.close()
