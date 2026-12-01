"""Database engine, sessions, and small shared operational stores.

The module name is historical (it once held the v1 "memory" layer). It now
owns only infrastructure: the engine and session factory, Telegram update
receipts (the webhook inbox), and DB-backed rate-limit buckets.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Generator, Optional

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from config import settings
from public_models import ProcessedTelegramUpdate, PublicBase, RateLimitBucket

logger = logging.getLogger(__name__)

UTC = timezone.utc

# Receipts still "processing" after this long belong to a process that died
# mid-turn and are eligible for replay. It comfortably exceeds the longest
# legitimate turn (voice download + 90 s transcription + model call).
INBOX_STALE_AFTER = timedelta(minutes=5)
INBOX_MAX_ATTEMPTS = 3


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class MemoryManager:
    def __init__(self) -> None:
        db_url = settings.active_database_url
        self.is_postgres = db_url.startswith("postgresql")

        if self.is_postgres:
            self.engine = create_engine(
                db_url,
                pool_pre_ping=True,
                pool_recycle=300,
                pool_size=5,
                max_overflow=5,
                echo=settings.debug,
            )
        else:
            db_path = db_url.replace("sqlite:///", "")
            if db_path and db_path != ":memory:":
                Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self.engine = create_engine(
                db_url,
                connect_args={"check_same_thread": False, "timeout": 30},
                poolclass=StaticPool,
                echo=settings.debug,
            )
            with self.engine.connect() as conn:
                conn.execute(text("PRAGMA journal_mode=WAL"))
                conn.execute(text("PRAGMA synchronous=NORMAL"))
                conn.commit()

        # Disposable local/test databases are created directly; staging and
        # production schemas are owned by Alembic and must already be migrated.
        if settings.app_env in {"development", "test"}:
            PublicBase.metadata.create_all(bind=self.engine)
        elif "alembic_version" not in inspect(self.engine).get_table_names():
            raise RuntimeError(
                "Database is not migrated; run `python -m alembic upgrade head`"
            )
        self.SessionLocal = sessionmaker(
            autocommit=False, autoflush=False, bind=self.engine
        )

    @contextmanager
    def get_session(self) -> Generator[Session, None, None]:
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception as e:
            session.rollback()
            logger.error(
                "Database transaction failed",
                extra={"error_category": type(e).__name__},
            )
            raise
        finally:
            session.close()

    # ------------------------------------------------------------------
    # Telegram update inbox
    # ------------------------------------------------------------------
    def register_telegram_update(
        self,
        update_id: int,
        payload: Optional[dict[str, Any]] = None,
    ) -> bool:
        """Record an inbound update. Returns False for a duplicate delivery.

        The raw payload is stored until processing finishes so that a process
        restart mid-turn cannot silently lose the user's message; it is erased
        as soon as the update completes or permanently fails.
        """
        try:
            with self.get_session() as session:
                existing = (
                    session.query(ProcessedTelegramUpdate)
                    .filter(ProcessedTelegramUpdate.update_id == update_id)
                    .first()
                )
                if existing:
                    if existing.status == "failed":
                        existing.status = "processing"
                        existing.retry_count = (existing.retry_count or 0) + 1
                        existing.error_category = None
                        existing.completed_at = None
                        existing.received_at = datetime.now(UTC)
                        if payload is not None:
                            existing.payload = payload
                        return True
                    return False

                session.add(
                    ProcessedTelegramUpdate(
                        update_id=update_id,
                        status="processing",
                        payload=payload,
                        received_at=datetime.now(UTC),
                    )
                )
                session.flush()
                return True
        except IntegrityError:
            return False

    def mark_telegram_update(
        self,
        update_id: int,
        status: str,
        error_category: Optional[str] = None,
    ) -> None:
        if status not in {"completed", "failed"}:
            raise ValueError("Unsupported Telegram update status")

        with self.get_session() as session:
            record = (
                session.query(ProcessedTelegramUpdate)
                .filter(ProcessedTelegramUpdate.update_id == update_id)
                .first()
            )
            if not record:
                return
            record.status = status
            record.completed_at = datetime.now(UTC)
            record.payload = None
            record.error_category = (
                (error_category or "processing_error")[:64]
                if status == "failed"
                else None
            )

    def claim_stale_telegram_updates(
        self,
        *,
        now: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[tuple[int, dict[str, Any]]]:
        """Claim updates whose processing was interrupted, for replay.

        A claim bumps ``received_at`` (the lease) and ``retry_count``; updates
        that exhausted their attempts are closed as failed and their payload
        erased.
        """
        current = now or datetime.now(UTC)
        cutoff = current - INBOX_STALE_AFTER
        claimed: list[tuple[int, dict[str, Any]]] = []
        with self.get_session() as session:
            query = (
                session.query(ProcessedTelegramUpdate)
                .filter(
                    ProcessedTelegramUpdate.status == "processing",
                    ProcessedTelegramUpdate.payload.isnot(None),
                    ProcessedTelegramUpdate.received_at < cutoff,
                )
                .order_by(ProcessedTelegramUpdate.update_id)
                .limit(limit)
            )
            if self.is_postgres:
                query = query.with_for_update(skip_locked=True)
            for record in query.all():
                if (record.retry_count or 0) + 1 >= INBOX_MAX_ATTEMPTS:
                    record.status = "failed"
                    record.error_category = "replay_exhausted"
                    record.completed_at = current
                    record.payload = None
                    continue
                record.retry_count = (record.retry_count or 0) + 1
                record.received_at = current
                claimed.append((int(record.update_id), dict(record.payload)))
        return claimed

    # ------------------------------------------------------------------
    # Rate limits
    # ------------------------------------------------------------------
    def consume_rate_limit(
        self,
        subject_key: str,
        scope: str,
        *,
        limit: int,
        window_seconds: int,
        now: Optional[datetime] = None,
    ) -> bool:
        if limit <= 0 or window_seconds <= 0:
            raise ValueError("Rate-limit values must be positive")

        current = _utc(now) or datetime.now(UTC)
        epoch = int(current.timestamp())
        window_epoch = epoch - (epoch % window_seconds)
        window_start = datetime.fromtimestamp(window_epoch, UTC)
        subject = subject_key[:128]
        scope = scope[:64]

        def bucket_query(session: Session):
            return session.query(RateLimitBucket).filter(
                RateLimitBucket.subject_key == subject,
                RateLimitBucket.scope == scope,
                RateLimitBucket.window_start == window_start,
            )

        try:
            with self.get_session() as session:
                bucket = bucket_query(session).with_for_update().first()
                if bucket is None:
                    session.add(
                        RateLimitBucket(
                            subject_key=subject,
                            scope=scope,
                            window_start=window_start,
                            request_count=1,
                            updated_at=current,
                        )
                    )
                    session.flush()
                    return True

                if bucket.request_count >= limit:
                    return False
                bucket.request_count += 1
                bucket.updated_at = current
                return True
        except IntegrityError:
            # A concurrent insert won the unique key. Retry once against it.
            with self.get_session() as session:
                bucket = bucket_query(session).first()
                if bucket is None or bucket.request_count >= limit:
                    return False
                bucket.request_count += 1
                bucket.updated_at = current
                return True


memory_manager: Optional[MemoryManager] = None


def get_memory_manager() -> MemoryManager:
    global memory_manager
    if memory_manager is None:
        memory_manager = MemoryManager()
    return memory_manager
