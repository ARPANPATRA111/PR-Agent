"""Security-boundary tests for the public Telegram application."""

import hashlib
import hmac
import json
import time
from urllib.parse import urlencode
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from auth import validate_telegram_init_data
from abuse_controls import InviteService
from config import settings
from memory import MemoryManager
from public_models import (
    ProcessedTelegramUpdate,
    PublicBase,
    RateLimitBucket,
    TelegramMessage,
)

TEST_BOT_TOKEN = "123456:test-telegram-token"
TEST_WEBHOOK_SECRET = "test_webhook_secret_0123456789"
TEST_SESSION_SECRET = "test-session-signing-secret-at-least-32-bytes"


def signed_init_data(
    telegram_id: int,
    *,
    auth_date: int | None = None,
    first_name: str = "Test",
) -> str:
    values = {
        "auth_date": str(auth_date or int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(
            {
                "id": telegram_id,
                "first_name": first_name,
                "username": f"user{telegram_id}",
            },
            separators=(",", ":"),
        ),
    }
    data_check_string = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret_key = hmac.new(
        b"WebAppData",
        TEST_BOT_TOKEN.encode(),
        hashlib.sha256,
    ).digest()
    values["hash"] = hmac.new(
        secret_key,
        data_check_string.encode(),
        hashlib.sha256,
    ).hexdigest()
    return urlencode(values)


@pytest.fixture
def secure_app(tmp_path, monkeypatch):
    monkeypatch.setattr(
        settings, "database_url", f"sqlite:///{tmp_path / 'security.db'}"
    )
    monkeypatch.setattr(settings, "telegram_bot_token", TEST_BOT_TOKEN)
    monkeypatch.setattr(settings, "telegram_integration_enabled", True)
    monkeypatch.setattr(settings, "telegram_webhook_secret", TEST_WEBHOOK_SECRET)
    monkeypatch.setattr(settings, "session_signing_secret", TEST_SESSION_SECRET)
    monkeypatch.setattr(settings, "telegram_auth_max_age_seconds", 300)
    monkeypatch.setattr(settings, "invite_only", False)

    memory = MemoryManager()
    PublicBase.metadata.create_all(memory.engine)
    import main
    import memory as memory_module

    monkeypatch.setattr(memory_module, "memory_manager", memory)

    bot_handler = Mock()
    bot_handler.handle_update = AsyncMock()
    monkeypatch.setattr(main, "get_memory_manager", lambda: memory)
    monkeypatch.setattr(main, "get_bot_handler", lambda: bot_handler)
    return main.app, memory, bot_handler


def login(app, telegram_id: int, name: str = "Test") -> tuple[TestClient, dict]:
    """Sign in through the real Mini App flow; returns a cookie client too."""
    client = TestClient(app)
    response = client.post(
        "/api/auth/telegram",
        json={"init_data": signed_init_data(telegram_id, first_name=name)},
    )
    assert response.status_code == 200, response.text
    return client, response.json()


def bearer_headers(app, telegram_id: int, name: str) -> dict[str, str]:
    _, body = login(app, telegram_id, name)
    return {"Authorization": f"Bearer {body['access_token']}"}


def test_public_readiness_is_minimal_and_not_cacheable(secure_app):
    app, _, _ = secure_app
    response = TestClient(app).get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}
    assert response.headers["cache-control"] == "no-store"


def test_telegram_init_data_accepts_valid_signature(monkeypatch):
    monkeypatch.setattr(settings, "telegram_bot_token", TEST_BOT_TOKEN)
    result = validate_telegram_init_data(signed_init_data(101))
    assert result["telegram_id"] == 101


@pytest.mark.parametrize("mutation", ["signature", "user", "expired"])
def test_telegram_init_data_rejects_tampering(monkeypatch, mutation):
    monkeypatch.setattr(settings, "telegram_bot_token", TEST_BOT_TOKEN)
    monkeypatch.setattr(settings, "telegram_auth_max_age_seconds", 300)
    data = signed_init_data(
        101,
        auth_date=int(time.time()) - 301 if mutation == "expired" else None,
    )
    if mutation == "signature":
        data = data[:-1] + ("0" if data[-1] != "0" else "1")
    elif mutation == "user":
        data = data.replace("%3A101%2C", "%3A999%2C")

    with pytest.raises(HTTPException) as exc:
        validate_telegram_init_data(data)
    assert exc.value.status_code == 401


def test_private_api_rejects_missing_auth(secure_app):
    app, _, _ = secure_app
    response = TestClient(app).get("/api/v2/notes")
    assert response.status_code == 401


def test_mini_app_auth_issues_http_only_session(secure_app):
    app, _, _ = secure_app
    client = TestClient(app)
    response = client.post(
        "/api/auth/telegram",
        json={"init_data": signed_init_data(101)},
    )

    assert response.status_code == 200
    assert response.json()["user"]["telegram_id"] == 101
    assert response.json()["access_token"]
    assert settings.session_cookie_name in response.cookies
    assert "HttpOnly" in response.headers["set-cookie"]
    assert response.headers["cache-control"] == "no-store"
    bearer = TestClient(app).get(
        "/api/v2/notes?limit=1",
        headers={"Authorization": f"Bearer {response.json()['access_token']}"},
    )
    assert bearer.status_code == 200

    valid = signed_init_data(102)
    forged = valid[:-1] + ("0" if valid[-1] != "0" else "1")
    assert (
        client.post(
            "/api/auth/telegram",
            json={"init_data": forged},
        ).status_code
        == 401
    )


def test_invite_only_auth_claims_once_and_denies_reuse(
    secure_app,
    monkeypatch,
):
    app, memory, _ = secure_app
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(settings, "invite_only", True)
    client = TestClient(app)
    denied = client.post(
        "/api/auth/telegram",
        json={"init_data": signed_init_data(151)},
    )
    assert denied.status_code == 403

    with memory.get_session() as session:
        _, code = InviteService(session).create()
    accepted = client.post(
        "/api/auth/telegram",
        json={
            "init_data": signed_init_data(151),
            "invite_code": code,
        },
    )
    assert accepted.status_code == 200, accepted.text
    reused = TestClient(app).post(
        "/api/auth/telegram",
        json={
            "init_data": signed_init_data(152),
            "invite_code": code,
        },
    )
    assert reused.status_code == 403


def test_internal_metrics_are_token_protected(secure_app, monkeypatch):
    app, _, _ = secure_app
    monkeypatch.setattr(
        settings,
        "internal_monitoring_token",
        "monitoring-token-with-at-least-24-chars",
    )
    client = TestClient(app)
    assert client.get("/internal/metrics").status_code == 401
    response = client.get(
        "/internal/metrics",
        headers={"Authorization": ("Bearer monitoring-token-with-at-least-24-chars")},
    )
    assert response.status_code == 200
    assert "deliveries" in response.json()
    assert "runtime_counters" in response.json()


def test_account_deletion_revokes_persisted_session(
    secure_app,
    monkeypatch,
):
    app, memory, _ = secure_app
    import memory as memory_module

    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(memory_module, "memory_manager", memory)
    client = TestClient(app)
    login = client.post(
        "/api/auth/telegram",
        json={"init_data": signed_init_data(303)},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]

    deleted = client.request(
        "DELETE",
        "/api/v2/account",
        headers={"X-CSRF-Token": csrf},
        json={
            "confirmation": "DELETE MY ACCOUNT",
            "acknowledge": True,
        },
    )
    assert deleted.status_code == 204
    assert client.get("/api/v2/schedule-preferences").status_code == 401


def test_logout_revokes_persisted_session(secure_app, monkeypatch):
    app, memory, _ = secure_app
    import memory as memory_module

    monkeypatch.setattr(settings, "public_v2_enabled", True)
    monkeypatch.setattr(memory_module, "memory_manager", memory)
    client = TestClient(app)
    login = client.post(
        "/api/auth/telegram",
        json={"init_data": signed_init_data(304)},
    )
    assert login.status_code == 200
    csrf = login.json()["csrf_token"]
    session_token = client.cookies.get(settings.session_cookie_name)
    assert session_token

    logout = client.post(
        "/api/auth/logout",
        headers={"X-CSRF-Token": csrf},
    )
    assert logout.status_code == 200
    assert (
        TestClient(app)
        .get(
            "/api/v2/schedule-preferences",
            headers={"Authorization": f"Bearer {session_token}"},
        )
        .status_code
        == 401
    )


def test_server_identity_overrides_arbitrary_telegram_id(secure_app):
    app, _, _ = secure_app
    bob = bearer_headers(app, 202, "Bob")
    client = TestClient(app)
    created = client.post("/api/v2/notes", headers=bob, json={"body": "Bob only"})
    assert created.status_code == 201
    alice = bearer_headers(app, 101, "Alice")

    for query in ("?telegram_id=202", "?owner_id=2", ""):
        response = client.get(f"/api/v2/notes{query}", headers=alice)
        assert response.status_code == 200
        assert response.json() == []


def test_tenant_cannot_read_edit_or_delete_another_users_note(secure_app):
    app, _, _ = secure_app
    client = TestClient(app)
    bob = bearer_headers(app, 202, "Bob")
    note_id = client.post(
        "/api/v2/notes", headers=bob, json={"body": "Bob's private note"}
    ).json()["id"]
    alice = bearer_headers(app, 101, "Alice")

    assert client.get(f"/api/v2/notes/{note_id}", headers=alice).status_code == 404
    assert (
        client.patch(
            f"/api/v2/notes/{note_id}",
            headers=alice,
            json={"body": "tampered", "version": 1},
        ).status_code
        == 404
    )
    assert client.delete(f"/api/v2/notes/{note_id}", headers=alice).status_code == 404
    kept = client.get(f"/api/v2/notes/{note_id}", headers=bob)
    assert kept.status_code == 200
    assert kept.json()["body"] == "Bob's private note"


def test_cookie_mutation_requires_csrf(secure_app):
    app, _, _ = secure_app
    client, body = login(app, 101, "Alice")
    assert settings.session_cookie_name in client.cookies

    rejected = client.post("/api/v2/notes", json={"body": "Changed"})
    accepted = client.post(
        "/api/v2/notes",
        headers={"X-CSRF-Token": body["csrf_token"]},
        json={"body": "Changed"},
    )
    assert rejected.status_code == 403
    assert accepted.status_code == 201


def test_webhook_secret_and_duplicate_update(secure_app):
    app, _, bot_handler = secure_app
    client = TestClient(app)
    update = {
        "update_id": 5001,
        "message": {
            "message_id": 1,
            "date": int(time.time()),
            "chat": {"id": 101, "type": "private"},
            "from": {"id": 101, "first_name": "Alice"},
            "text": "hello",
        },
    }

    assert client.post("/webhook", json=update).status_code == 401
    assert (
        client.post(
            "/webhook",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        ).status_code
        == 401
    )

    first = client.post(
        "/webhook",
        json=update,
        headers={"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
    )
    duplicate = client.post(
        "/webhook",
        json=update,
        headers={"X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET},
    )
    assert first.status_code == 200
    assert first.json()["duplicate"] is False
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True
    bot_handler.handle_update.assert_awaited_once()


def test_webhook_bookkeeping_uses_public_migrated_tables():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    ProcessedTelegramUpdate.__table__.create(engine)
    RateLimitBucket.__table__.create(engine)
    memory = MemoryManager.__new__(MemoryManager)
    memory.engine = engine
    memory.SessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    assert memory.register_telegram_update(7001) is True
    assert memory.register_telegram_update(7001) is False
    memory.mark_telegram_update(7001, "completed")
    assert (
        memory.consume_rate_limit(
            "telegram:101",
            "telegram_webhook",
            limit=1,
            window_seconds=60,
        )
        is True
    )
    assert (
        memory.consume_rate_limit(
            "telegram:101",
            "telegram_webhook",
            limit=1,
            window_seconds=60,
        )
        is False
    )

    engine.dispose()


def test_processed_webhook_queues_identifier_only_cleanup(
    secure_app,
    monkeypatch,
):
    app, memory, bot_handler = secure_app
    monkeypatch.setattr(settings, "message_cleanup_enabled", True)
    monkeypatch.setattr(settings, "message_cleanup_delay_seconds", 0)
    update = {
        "update_id": 5002,
        "message": {
            "message_id": 44,
            "date": int(time.time()),
            "chat": {"id": 101, "type": "private"},
            "from": {"id": 101, "first_name": "Alice"},
            "text": "private message body is not retained",
        },
    }
    response = TestClient(app).post(
        "/webhook",
        headers={
            "X-Telegram-Bot-Api-Secret-Token": TEST_WEBHOOK_SECRET,
        },
        json=update,
    )
    assert response.status_code == 200
    bot_handler.handle_update.assert_awaited_once()
    with memory.get_session() as session:
        cleanup = session.query(TelegramMessage).one()
        assert cleanup.telegram_message_id == 44
        assert cleanup.cleanup_status == "pending"
        assert not hasattr(cleanup, "content")
        assert not hasattr(cleanup, "text")


def test_public_control_routes_are_absent(secure_app):
    app, _, _ = secure_app
    client = TestClient(app)
    headers = bearer_headers(app, 101, "Alice")
    for method, path in [
        ("post", "/webhook/set"),
        ("get", "/webhook/info"),
        ("delete", "/webhook/delete"),
        ("post", "/api/admin/nudge"),
        ("post", "/api/auth/request-code"),
        ("post", "/api/auth/verify"),
    ]:
        assert client.request(method, path, headers=headers).status_code == 404


def test_public_v2_retires_legacy_reports_and_unbounded_agent(
    secure_app,
    monkeypatch,
):
    app, _, _ = secure_app
    monkeypatch.setattr(settings, "public_v2_enabled", True)
    headers = bearer_headers(app, 101, "Alice")
    client = TestClient(app)
    for method, path in [
        ("get", "/api/posts"),
        ("get", "/api/posted-reports"),
        ("post", "/api/generate"),
        ("get", "/api/summaries"),
        ("get", "/api/agent/analyze"),
        ("get", "/api/agent/insight"),
        ("get", "/api/search"),
        ("get", "/api/settings"),
        ("get", "/api/auth/me"),
    ]:
        assert client.request(method, path, headers=headers).status_code == 404
