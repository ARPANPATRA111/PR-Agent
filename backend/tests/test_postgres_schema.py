"""PostgreSQL-only schema semantics."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from assistant import ActorContext, BoundedAssistant
from config import normalize_database_url
from domain.schemas import ReminderCreate, WorkLogCreate
from domain.services import DomainServices
from durable_worker import DurableDeliveryStore
from nutrition.providers import get_nutrition_provider
from privacy import PrivacyService
from public_models import (
    AccountDeletionAudit,
    ApplicationSession,
    PublicUser,
    Reminder,
    ReminderDelivery,
    WorkLog,
)

POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")
if POSTGRES_TEST_URL:
    POSTGRES_TEST_URL = normalize_database_url(POSTGRES_TEST_URL)
pytestmark = pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="POSTGRES_TEST_URL is required for PostgreSQL integration tests",
)


class _StaticIntentProvider:
    provider_name = "postgres-regression"
    model_name = "static"

    def classify(self, _text, *, context=None):
        return {
            "confidence": 0.99,
            "actions": [
                {
                    "kind": "create_ledger_entry",
                    "direction": "expense",
                    "amount": "250",
                    "currency": "INR",
                    "description": "team lunch",
                },
                {
                    "kind": "create_nutrition_log",
                    "text": "50 g paneer",
                    "meal_name": "Lunch",
                    "timezone": "UTC",
                },
                {
                    "kind": "query",
                    "query_type": "spending",
                    "timezone": "UTC",
                },
            ],
        }


def test_00_postgres_legacy_upgrade_preserves_rows():
    backend_dir = Path(__file__).resolve().parents[1]
    subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "base"],
        cwd=backend_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(text("""
                CREATE TABLE IF NOT EXISTS users (
                    id SERIAL PRIMARY KEY,
                    telegram_id BIGINT NOT NULL UNIQUE,
                    username VARCHAR(255),
                    first_name VARCHAR(255) NOT NULL,
                    last_name VARCHAR(255),
                    created_at TIMESTAMP,
                    last_active TIMESTAMP,
                    streak INTEGER,
                    total_entries INTEGER,
                    preferences JSON
                )
                """))
        connection.execute(text("""
                CREATE TABLE IF NOT EXISTS raw_entries (
                    id SERIAL PRIMARY KEY,
                    telegram_id BIGINT NOT NULL,
                    telegram_message_id BIGINT NOT NULL,
                    timestamp TIMESTAMP,
                    audio_file_id VARCHAR(255),
                    audio_duration INTEGER,
                    transcript TEXT
                )
                """))
        connection.execute(text("DELETE FROM users WHERE telegram_id = 123456789"))
        connection.execute(text("""
                INSERT INTO users (telegram_id, first_name, preferences)
                VALUES (123456789, 'Legacy', '{}')
                """))

    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=backend_dir,
        check=True,
        capture_output=True,
        text=True,
    )
    with engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT COUNT(*) FROM users WHERE telegram_id = 123456789")
            ).scalar_one()
            == 1
        )
        tables = set(inspect(connection).get_table_names())
        # Empty legacy tables are dropped; populated ones are preserved.
        assert "raw_entries" not in tables
        assert {
            "users",
            "app_users",
            "agent_runs",
            "agent_actions",
            "agent_pending_actions",
        } <= set(inspect(connection).get_table_names())


def test_01_postgres_application_tables_enable_row_level_security():
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    with engine.connect() as connection:
        rows = connection.execute(text("""
                SELECT tablename, rowsecurity FROM pg_tables
                WHERE schemaname = 'public' AND tableowner = current_user
                """)).all()
    assert rows
    assert [name for name, secured in rows if not secured] == []


def test_postgres_precision_timezone_constraints_and_indexes():
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    telegram_id = 9_876_543_210
    logged_at = datetime(2026, 7, 31, 5, 30, tzinfo=timezone.utc)

    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM app_users WHERE telegram_id = :telegram_id"),
            {"telegram_id": telegram_id},
        )
        owner_id = connection.execute(
            text("""
                INSERT INTO app_users (telegram_id, first_name)
                VALUES (:telegram_id, 'Migration Test')
                RETURNING id
                """),
            {"telegram_id": telegram_id},
        ).scalar_one()
        connection.execute(
            text("""
                INSERT INTO ledger_entries (
                    owner_id, public_id, direction, amount_minor, currency, description,
                    transaction_at_utc, user_local_date, timezone,
                    capture_source, idempotency_key
                ) VALUES (
                    :owner_id, 1, 'expense', 12550, 'INR', 'Dinner',
                    :logged_at, DATE '2026-07-31', 'Asia/Kolkata',
                    'test', 'postgres-ledger-1'
                )
                """),
            {"owner_id": owner_id, "logged_at": logged_at},
        )
        nutrition_id = connection.execute(
            text("""
                INSERT INTO nutrition_logs (
                    owner_id, public_id, logged_at_utc, user_local_date, timezone,
                    original_text, total_calories, total_protein_grams,
                    estimation_source, overall_confidence
                ) VALUES (
                    :owner_id, 1, :logged_at, DATE '2026-07-31', 'Asia/Kolkata',
                    '50 g paneer', 132.50, 9.375, 'test', 0.8750
                )
                RETURNING id
                """),
            {"owner_id": owner_id, "logged_at": logged_at},
        ).scalar_one()
        connection.execute(
            text("""
                INSERT INTO nutrition_items (
                    nutrition_log_id, owner_id, original_item_text,
                    normalized_name, quantity_value, quantity_unit, calories,
                    protein_grams, estimation_source, confidence
                ) VALUES (
                    :nutrition_id, :owner_id, '50 g paneer', 'paneer',
                    50.000, 'g', 132.50, 9.375, 'test', 0.8750
                )
                """),
            {"nutrition_id": nutrition_id, "owner_id": owner_id},
        )

        row = connection.execute(
            text("""
                SELECT total_calories, total_protein_grams, logged_at_utc,
                       timezone
                FROM nutrition_logs
                WHERE id = :nutrition_id
                """),
            {"nutrition_id": nutrition_id},
        ).one()
        assert row.total_calories == Decimal("132.50")
        assert row.total_protein_grams == Decimal("9.375")
        assert row.logged_at_utc.tzinfo is not None
        assert row.logged_at_utc.astimezone(timezone.utc) == logged_at
        assert row.timezone == "Asia/Kolkata"

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text("""
                    INSERT INTO ledger_entries (
                        owner_id, public_id, direction, amount_minor, currency,
                        description, transaction_at_utc, user_local_date,
                        timezone, capture_source, idempotency_key
                    ) VALUES (
                        :owner_id, 2, 'expense', 1, 'INR', 'Duplicate', NOW(),
                        CURRENT_DATE, 'UTC', 'test', 'postgres-ledger-1'
                    )
                    """),
                {"owner_id": owner_id},
            )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(text("""
                    INSERT INTO ledger_entries (
                        owner_id, public_id, direction, amount_minor, currency,
                        description, transaction_at_utc, user_local_date,
                        timezone, capture_source
                    ) VALUES (
                        -1, 1, 'expense', 1, 'INR', 'No owner', NOW(),
                        CURRENT_DATE, 'UTC', 'test'
                    )
                    """))

    inspector = inspect(engine)
    for table_name in (
        "work_logs",
        "notes",
        "reminders",
        "ledger_entries",
        "nutrition_logs",
        "tracked_goals",
    ):
        assert any(
            index["column_names"][0] == "owner_id"
            for index in inspector.get_indexes(table_name)
            if index["column_names"]
        )


def test_postgres_multi_intent_resumes_after_food_confirmation():
    """The durable confirmation queue must use PostgreSQL-valid SQL."""
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    actor = ActorContext(telegram_id=9_876_543_219, first_name="Queue Test")
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM app_users WHERE telegram_id = :telegram_id"),
            {"telegram_id": actor.telegram_id},
        )

    assistant = BoundedAssistant(
        factory,
        _StaticIntentProvider(),
        get_nutrition_provider("reference"),
    )
    review = assistant.handle(
        actor,
        "Log lunch expense, log paneer, then show spending this week",
        update_id=9_001,
        review_required=True,
        source="voice",
    )
    first_stage = assistant.confirm(actor, review.pending_id)
    assert first_stage.status == "nutrition_confirmation"

    final = assistant.confirm(actor, review.pending_id)

    assert final.status == "completed"
    assert "ledger summary" in final.text.lower()
    engine.dispose()


def test_two_postgres_workers_claim_one_occurrence():
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    telegram_id = 9_876_543_211
    now = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(days=1)
    with factory() as session:
        session.execute(
            text("DELETE FROM app_users WHERE telegram_id = :telegram_id"),
            {"telegram_id": telegram_id},
        )
        owner = DomainServices(session).ensure_owner(
            telegram_id=telegram_id,
            first_name="Worker Test",
        )
        reminder = DomainServices(session).create_reminder(
            owner.id,
            ReminderCreate(
                title="One delivery",
                schedule_type="once",
                start_at_local=(now + timedelta(days=1)).replace(tzinfo=None),
                timezone="UTC",
                idempotency_key="postgres-worker-reminder",
            ),
        )
        session.commit()
        reminder.next_run_at_utc = now
        session.commit()
        owner_id = owner.id

    stores = [
        DurableDeliveryStore(factory, batch_size=1),
        DurableDeliveryStore(factory, batch_size=1),
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda store: store.claim_reminders(now), stores))
    assert sum(len(result) for result in results) == 1

    with factory() as session:
        assert (
            session.query(ReminderDelivery)
            .join(Reminder)
            .filter(Reminder.owner_id == owner_id)
            .count()
            == 1
        )
        owner = DomainServices(session).get_owner_by_telegram_id(telegram_id)
        session.delete(owner)
        session.commit()
    engine.dispose()


def test_postgres_account_deletion_cascades_and_is_idempotent():
    engine = create_engine(POSTGRES_TEST_URL, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    telegram_id = 9_876_543_212
    audit_secret = "postgres-test-audit-secret-at-least-32-characters"
    with factory() as session:
        session.execute(
            text("DELETE FROM app_users WHERE telegram_id = :telegram_id"),
            {"telegram_id": telegram_id},
        )
        owner = DomainServices(session).ensure_owner(
            telegram_id=telegram_id,
            first_name="Privacy Test",
        )
        DomainServices(session).create_work_log(
            owner.id,
            WorkLogCreate(
                original_text="private work",
                idempotency_key="postgres-privacy-work",
            ),
        )
        session.add(
            ApplicationSession(
                id="postgres-privacy-session",
                owner_id=owner.id,
                token_hash="c" * 64,
                expires_at_utc=datetime(2026, 8, 1, 11, tzinfo=timezone.utc),
            )
        )
        session.commit()
        owner_id = owner.id

    with factory() as session:
        privacy = PrivacyService(session)
        assert privacy.delete_account(
            owner_id,
            telegram_id,
            audit_secret=audit_secret,
        )
        session.commit()

    with factory() as session:
        assert session.get(PublicUser, owner_id) is None
        assert session.query(WorkLog).filter(WorkLog.owner_id == owner_id).count() == 0
        assert (
            session.query(ApplicationSession)
            .filter(ApplicationSession.owner_id == owner_id)
            .count()
            == 0
        )
        assert session.query(AccountDeletionAudit).count() >= 1
        assert (
            PrivacyService(session).delete_account(
                owner_id,
                telegram_id,
                audit_secret=audit_secret,
            )
            is False
        )
    engine.dispose()
