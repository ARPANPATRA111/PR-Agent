import hashlib
import hmac
import json
import logging
import asyncio
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import (
    FastAPI,
    HTTPException,
    Request,
    Response,
    BackgroundTasks,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from auth import (
    AuthResponse,
    TelegramMiniAppAuthRequest,
    authenticate_request,
    create_session,
    persist_application_session,
    revoke_application_session,
    validate_telegram_init_data,
)
from config import settings
from models import TelegramUpdate
from memory import get_memory_manager
from bot import get_bot_handler
from logging_config import setup_logging
from api.public_v2 import router as public_v2_router
from api.private_vault import router as private_vault_router
from abuse_controls import BetaAccessRequired, InviteService
from domain.errors import DomainError
from domain.services import DomainServices
from telegram_cleanup import queue_telegram_message
from observability import operational_snapshot, runtime_metrics
from database_migrations import upgrade_database_schema

setup_logging()
logger = logging.getLogger(__name__)

# Telegram can deliver a voice note and a typed correction nearly together.
# Serialize work only within one account so its pending confirmation state
# stays ordered, while different users continue to run concurrently.
_telegram_user_locks: dict[int, asyncio.Lock] = {}
_telegram_user_lock_refs: dict[int, int] = {}
_telegram_user_lock_guard = asyncio.Lock()


@asynccontextmanager
async def telegram_user_turn(telegram_id: int | None):
    if telegram_id is None:
        yield
        return
    async with _telegram_user_lock_guard:
        lock = _telegram_user_locks.setdefault(telegram_id, asyncio.Lock())
        _telegram_user_lock_refs[telegram_id] = (
            _telegram_user_lock_refs.get(telegram_id, 0) + 1
        )
    try:
        async with lock:
            yield
    finally:
        async with _telegram_user_lock_guard:
            remaining = _telegram_user_lock_refs[telegram_id] - 1
            if remaining == 0:
                _telegram_user_lock_refs.pop(telegram_id, None)
                if _telegram_user_locks.get(telegram_id) is lock:
                    _telegram_user_locks.pop(telegram_id, None)
            else:
                _telegram_user_lock_refs[telegram_id] = remaining


if settings.sentry_dsn:
    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        send_default_pii=False,
        traces_sample_rate=0.05,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting PR-Agent Public Edition")
    inline_staging_loop = None
    inline_staging_task = None
    keep_alive_loop = None
    keep_alive_task = None
    inbox_stop = asyncio.Event()
    inbox_task = None
    app.state.inline_staging_loop = None
    app.state.telegram_delivery_status = "disabled"
    app.state.keep_alive_status = "disabled"
    try:
        # The tracked Docker entrypoint already migrates first. Keep this
        # second, idempotent guard because hosted Docker services can retain a
        # dashboard-level command that bypasses the image's default command.
        # Without it, new code can appear healthy while callbacks fail against
        # the previous schema.
        if settings.app_env in {"staging", "production"}:
            logger.info("Verifying database migrations before accepting traffic")
            await asyncio.to_thread(upgrade_database_schema)
            logger.info("Database migration check completed")

        get_memory_manager()
        logger.info("Database session factory initialized")

        if (
            settings.inline_staging_worker_enabled
            and settings.telegram_integration_enabled
        ):
            from inline_staging_worker import build_inline_staging_loop

            inline_staging_loop = build_inline_staging_loop()
            app.state.inline_staging_loop = inline_staging_loop
            inline_staging_task = asyncio.create_task(
                inline_staging_loop.run_forever(),
                name="inline-staging-delivery",
            )
            logger.warning("Free hosting uses best-effort inline delivery")
            app.state.telegram_delivery_status = "running"
        elif settings.inline_staging_worker_enabled:
            app.state.telegram_delivery_status = "awaiting_telegram"
            logger.info(
                "Telegram integration is disabled; pending delivery records "
                "remain unclaimed until activation"
            )
        else:
            logger.info("Scheduled delivery runs in the standalone durable worker")

        if settings.public_v2_enabled and settings.telegram_integration_enabled:
            # Best effort: a failure here must never stop the API from serving.
            try:
                from bot import get_bot_handler

                await get_bot_handler().telegram.set_my_commands()
                logger.info("Telegram command menu published")
            except Exception:
                logger.warning("Could not publish the Telegram command menu")

        if settings.telegram_integration_enabled:
            inbox_task = asyncio.create_task(
                run_inbox_replay_loop(inbox_stop),
                name="telegram-inbox-replay",
            )

        if settings.keep_alive_enabled:
            from keep_alive import KeepAliveUnavailable, build_keep_alive_loop

            try:
                keep_alive_loop = build_keep_alive_loop()
            except KeepAliveUnavailable as exc:
                app.state.keep_alive_status = "misconfigured"
                logger.warning("Keep-alive self-ping unavailable: %s", exc)
            else:
                keep_alive_task = asyncio.create_task(
                    keep_alive_loop.run_forever(),
                    name="keep-alive-self-ping",
                )
                app.state.keep_alive_status = "running"

        logger.info(
            f"Bot token configured: {'Yes' if settings.telegram_bot_token else 'No'}"
        )
        logger.info(
            f"Groq API key configured: {'Yes' if settings.groq_api_key else 'No'}"
        )
        logger.info(f"Whisper model: {settings.whisper_model}")
        logger.info(f"Timezone: {settings.timezone}")

    except Exception:
        logger.exception("Application startup failed")
        raise

    logger.info("PR-Agent Public Edition started successfully")

    try:
        yield
    finally:
        logger.info("Shutting down PR-Agent Public Edition")

        if inline_staging_loop is not None and inline_staging_task is not None:
            await inline_staging_loop.stop()
            await inline_staging_task
            app.state.inline_staging_loop = None

        inbox_stop.set()
        if inbox_task is not None:
            await inbox_task

        if keep_alive_loop is not None and keep_alive_task is not None:
            await keep_alive_loop.stop()
            await keep_alive_task
            app.state.keep_alive_status = "stopped"

        logger.info("Shutdown complete")


def request_inline_staging_sweep() -> None:
    loop = getattr(app.state, "inline_staging_loop", None)
    if loop is not None:
        loop.request_sweep()


app = FastAPI(
    title="PR-Agent Public Edition",
    description="Invite-only multi-user Telegram tracking assistant",
    version="2.0.0-security-preview",
    lifespan=lifespan,
    # Interactive schemas are useful locally, but they unnecessarily publish
    # the complete private API surface on an internet-facing deployment.
    docs_url="/docs" if settings.app_env in {"development", "test"} else None,
    redoc_url="/redoc" if settings.app_env in {"development", "test"} else None,
    openapi_url=(
        "/openapi.json" if settings.app_env in {"development", "test"} else None
    ),
)

from rate_limiter import setup_rate_limiting, limiter, RATE_LIMITS

setup_rate_limiting(app)

app.include_router(public_v2_router)
app.include_router(private_vault_router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS", "PATCH"],
    allow_headers=["Content-Type", "Authorization", "X-CSRF-Token"],
    expose_headers=["X-Request-ID"],
)

PUBLIC_API_PATHS = {
    "/api/health",
    "/api/auth/telegram",
}

REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,128}$")


@app.middleware("http")
async def request_context(request: Request, call_next):
    supplied = request.headers.get("X-Request-ID", "")
    request_id = (
        supplied if REQUEST_ID_PATTERN.fullmatch(supplied) else uuid.uuid4().hex
    )
    request.state.request_id = request_id
    started = time.perf_counter()
    response = await call_next(request)
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "http_request",
        extra={
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "latency_ms": latency_ms,
        },
    )
    runtime_metrics.increment(f"http_status_{response.status_code}")
    return response


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), geolocation=(), microphone=()"
    if request.url.path.startswith("/api/") or request.url.path in {
        "/ready",
        "/health",
        "/internal/metrics",
    }:
        response.headers["Cache-Control"] = "no-store"
    if settings.session_cookie_secure:
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
    return response


@app.middleware("http")
async def enforce_private_api_identity(request: Request, call_next):
    path = request.url.path.rstrip("/") or "/"
    if (
        path.startswith("/api/")
        and not path.startswith("/api/v2/")
        and path
        not in {
            "/api/health",
            "/api/auth/telegram",
            "/api/auth/logout",
        }
    ):
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    if (
        request.method == "OPTIONS"
        or not path.startswith("/api/")
        or path in PUBLIC_API_PATHS
    ):
        return await call_next(request)

    try:
        current_user = authenticate_request(request)
        request.state.current_user = current_user

        memory = get_memory_manager()
        allowed = memory.consume_rate_limit(
            subject_key=f"user:{current_user.user_id}",
            scope="private_api",
            limit=settings.per_user_requests_per_minute,
            window_seconds=60,
        )
        if not allowed:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded"},
            )
    except HTTPException as exc:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
        )
    except Exception:
        logger.exception("Private API security middleware failed")
        return JSONResponse(
            status_code=503,
            content={"detail": "Authentication service unavailable"},
        )

    response = await call_next(request)
    if response.status_code < 500:
        request_inline_staging_sweep()
    return response


@app.get("/", tags=["Health"])
@limiter.limit(RATE_LIMITS["health"])
async def root(request: Request, response: Response):
    return {
        "status": "healthy",
        "service": "PR-Agent Public Edition",
        "version": "2.0.0",
        "timestamp": datetime.utcnow().isoformat(),
    }


@app.head("/", tags=["Health"])
@app.head("/health", tags=["Health"])
@limiter.limit(RATE_LIMITS["health"])
async def keep_alive_check(request: Request, response: Response):
    """Lightweight liveness endpoint for platform health checks."""
    return Response(status_code=200)


@app.get("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
@limiter.limit(RATE_LIMITS["health"])
async def health_check(request: Request, response: Response):
    return {
        "status": "healthy",
        "service": "pr-agent-api",
        "version": "2.0.0",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/ready", tags=["Health"])
async def readiness_check():
    from sqlalchemy import text

    memory = get_memory_manager()
    session = memory.SessionLocal()
    try:
        session.execute(text("SELECT 1"))
    except Exception:
        runtime_metrics.increment("readiness_failures")
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "database": "unavailable"},
        )
    finally:
        session.close()
    # Platform probes need only a binary answer. Configuration, migration and
    # provider details belong in authenticated operational tooling, not in a
    # public fingerprinting endpoint.
    return {"status": "ready"}


@app.get("/internal/metrics", tags=["Operations"])
def internal_metrics(request: Request):
    configured = settings.internal_monitoring_token
    if not configured:
        raise HTTPException(status_code=404, detail="Not found")
    supplied = request.headers.get("Authorization", "")
    expected = f"Bearer {configured}"
    if not hmac.compare_digest(supplied, expected):
        runtime_metrics.increment("monitoring_auth_rejections")
        raise HTTPException(status_code=401, detail="Unauthorized")
    memory = get_memory_manager()
    with memory.get_session() as session:
        return operational_snapshot(
            session,
            stale_after_seconds=settings.worker_heartbeat_stale_seconds,
        )


async def process_telegram_update(update: TelegramUpdate) -> None:
    """Run one update end to end and close its inbox receipt."""
    memory = get_memory_manager()
    try:
        if (
            settings.message_cleanup_enabled
            and update.message
            and update.message.from_user
        ):

            def ensure_cleanup_owner() -> None:
                with memory.get_session() as session:
                    DomainServices(session).ensure_owner(
                        telegram_id=update.message.from_user.id,
                        first_name=update.message.from_user.first_name,
                        last_name=update.message.from_user.last_name,
                        username=update.message.from_user.username,
                    )

            await asyncio.to_thread(ensure_cleanup_owner)
        update_user_id = None
        if update.message and update.message.from_user:
            update_user_id = update.message.from_user.id
        elif update.callback_query:
            update_user_id = update.callback_query.from_user.id
        async with telegram_user_turn(update_user_id):
            await get_bot_handler().handle_update(update)
        if (
            settings.message_cleanup_enabled
            and update.message
            and update.message.from_user
        ):

            def queue_inbound_cleanup() -> None:
                now = datetime.now(timezone.utc)
                with memory.get_session() as session:
                    queue_telegram_message(
                        session,
                        telegram_id=update.message.from_user.id,
                        chat_id=update.message.chat.get("id"),
                        message_id=update.message.message_id,
                        direction="inbound",
                        purpose="processed_input",
                        processed_at=now,
                        delete_after=now
                        + timedelta(seconds=(settings.message_cleanup_delay_seconds)),
                    )

            await asyncio.to_thread(queue_inbound_cleanup)
        await asyncio.to_thread(
            memory.mark_telegram_update, update.update_id, "completed"
        )
        request_inline_staging_sweep()
    except Exception as exc:
        await asyncio.to_thread(
            memory.mark_telegram_update,
            update.update_id,
            "failed",
            type(exc).__name__,
        )
        logger.exception(
            "Telegram update processing failed",
            extra={"update_id": update.update_id},
        )


async def replay_interrupted_updates() -> int:
    """Re-run updates whose processing was cut off by a restart or crash.

    Assistant turns and slash commands are idempotent per update_id, so a
    replay cannot double-save a record that was already committed.
    """
    memory = get_memory_manager()
    claimed = await asyncio.to_thread(memory.claim_stale_telegram_updates)
    for update_id, payload in claimed:
        try:
            update = TelegramUpdate(**payload)
        except Exception:
            await asyncio.to_thread(
                memory.mark_telegram_update, update_id, "failed", "invalid_payload"
            )
            continue
        runtime_metrics.increment("telegram_updates_replayed")
        logger.warning(
            "Replaying interrupted Telegram update", extra={"update_id": update_id}
        )
        await process_telegram_update(update)
    return len(claimed)


async def run_inbox_replay_loop(
    stop: asyncio.Event, interval_seconds: float = 60
) -> None:
    while not stop.is_set():
        try:
            await replay_interrupted_updates()
        except Exception:
            logger.exception("Telegram inbox replay sweep failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            pass


@app.post("/webhook", tags=["Telegram"])
@limiter.limit(RATE_LIMITS["webhook"])
async def telegram_webhook(
    request: Request, response: Response, background_tasks: BackgroundTasks
):
    if not settings.telegram_integration_enabled:
        raise HTTPException(
            status_code=503,
            detail="Telegram integration is disabled",
        )
    configured_secret = settings.telegram_webhook_secret
    if not configured_secret:
        raise HTTPException(
            status_code=503,
            detail="Telegram webhook is not configured",
        )

    provided_secret = request.headers.get(
        "X-Telegram-Bot-Api-Secret-Token",
        "",
    )
    if not provided_secret or not hmac.compare_digest(
        provided_secret,
        configured_secret,
    ):
        runtime_metrics.increment("telegram_auth_rejections")
        raise HTTPException(
            status_code=401,
            detail="Invalid Telegram webhook secret",
        )

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > settings.max_webhook_body_bytes:
                raise HTTPException(status_code=413, detail="Webhook body too large")
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail="Invalid content length",
            ) from exc

    try:
        raw_body = await request.body()
        if len(raw_body) > settings.max_webhook_body_bytes:
            raise HTTPException(status_code=413, detail="Webhook body too large")
        data = json.loads(raw_body)
        update = TelegramUpdate(**data)

        if update.message and update.message.from_user:
            request.state.telegram_user_id = update.message.from_user.id
            subject = f"telegram:{update.message.from_user.id}"
        elif update.callback_query:
            request.state.telegram_user_id = update.callback_query.from_user.id
            subject = f"telegram:{update.callback_query.from_user.id}"
        else:
            subject = "telegram:unknown"

        memory = get_memory_manager()
        if not memory.register_telegram_update(update.update_id, payload=data):
            runtime_metrics.increment("telegram_duplicate_updates")
            return JSONResponse(content={"ok": True, "duplicate": True})

        if not memory.consume_rate_limit(
            subject_key=subject,
            scope="telegram_webhook",
            limit=settings.per_user_requests_per_minute,
            window_seconds=60,
        ):
            runtime_metrics.increment("telegram_rate_limit_rejections")
            memory.mark_telegram_update(
                update.update_id,
                "failed",
                "rate_limited",
            )
            raise HTTPException(status_code=429, detail="Rate limit exceeded")

        background_tasks.add_task(process_telegram_update, update)
        return JSONResponse(content={"ok": True, "duplicate": False})
    except HTTPException:
        raise
    except (json.JSONDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid Telegram update")
    except Exception as e:
        logger.exception("Webhook request failed")
        raise HTTPException(status_code=500, detail="Webhook processing failed") from e


@app.post(
    "/api/auth/telegram",
    response_model=AuthResponse,
    tags=["Authentication"],
)
def authenticate_telegram_mini_app(
    payload: TelegramMiniAppAuthRequest,
    request: Request,
    response: Response,
):
    if not settings.telegram_integration_enabled:
        raise HTTPException(
            status_code=503,
            detail="Telegram integration is disabled",
        )
    memory = get_memory_manager()
    remote_address = request.client.host if request.client else "unknown"
    subject_hash = hashlib.sha256(remote_address.encode("utf-8")).hexdigest()[:32]
    if not memory.consume_rate_limit(
        subject_key=f"auth_ip:{subject_hash}",
        scope="mini_app_auth",
        limit=10,
        window_seconds=60,
    ):
        raise HTTPException(status_code=429, detail="Rate limit exceeded")

    telegram_user = validate_telegram_init_data(payload.init_data)
    with memory.get_session() as session:
        owner = DomainServices(session).ensure_owner(
            telegram_id=telegram_user["telegram_id"],
            first_name=telegram_user["first_name"],
            last_name=telegram_user["last_name"],
            username=telegram_user["username"],
        )
        invites = InviteService(session)
        invite_claimed = False
        if payload.invite_code:
            invites.claim(owner.id, payload.invite_code)
            invite_claimed = True
        if (
            settings.public_v2_enabled
            and settings.invite_only
            and not invite_claimed
            and not invites.has_access(owner.id)
        ):
            raise BetaAccessRequired()
        owner_id = owner.id
        auth_user = {
            "id": owner.id,
            "telegram_id": owner.telegram_id,
            "username": owner.username,
            "first_name": owner.first_name,
        }

    session_token, csrf_token = create_session(
        user_id=owner_id,
        telegram_id=telegram_user["telegram_id"],
        username=telegram_user["username"],
    )
    with memory.get_session() as session:
        persist_application_session(
            session,
            session_token,
            owner_id=owner_id,
        )
    same_site = "none" if settings.session_cookie_secure else "lax"
    response.set_cookie(
        key=settings.session_cookie_name,
        value=session_token,
        max_age=settings.session_max_age_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=same_site,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=settings.session_max_age_seconds,
        httponly=False,
        secure=settings.session_cookie_secure,
        samesite=same_site,
        path="/",
    )

    return AuthResponse(
        success=True,
        message="Authentication successful",
        access_token=session_token,
        csrf_token=csrf_token,
        expires_in=settings.session_max_age_seconds,
        user=auth_user,
    )


@app.post("/api/auth/logout", tags=["Authentication"])
async def logout(request: Request, response: Response):
    authorization = request.headers.get("Authorization", "")
    bearer_token = (
        authorization[7:].strip()
        if authorization.lower().startswith("bearer ")
        else None
    )
    token = request.cookies.get(settings.session_cookie_name) or bearer_token
    if token:
        memory = get_memory_manager()
        with memory.get_session() as session:
            revoke_application_session(session, token)
    response.delete_cookie(
        settings.session_cookie_name,
        path="/",
        secure=settings.session_cookie_secure,
    )
    response.delete_cookie(
        settings.csrf_cookie_name,
        path="/",
        secure=settings.session_cookie_secure,
    )
    return {"success": True}


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError):
    del request
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.public_message},
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error(
        "Unhandled application exception",
        extra={"error_category": type(exc).__name__},
    )
    runtime_metrics.increment("unhandled_exceptions")

    return JSONResponse(
        status_code=500,
        content={
            "error": "Internal server error",
            "detail": str(exc) if settings.debug else "An unexpected error occurred",
        },
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=settings.debug)
