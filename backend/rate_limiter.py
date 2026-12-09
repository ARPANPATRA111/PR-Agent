"""Per-client HTTP rate limiting and real client address resolution.

Render terminates TLS at its edge (Cloudflare) and forwards the request from
an internal proxy, so ``request.client.host`` is the proxy's address and is
shared by every user. ``client_ip`` reads the address the edge observed:

1. ``True-Client-IP`` / ``CF-Connecting-IP`` are set by Cloudflare and
   overwrite anything the client sent, so they cannot be spoofed through it.
2. ``X-Forwarded-For`` is only a fallback. Render appends to it rather than
   replacing it, so its left-most entry is client-controlled; it is used only
   when the Cloudflare headers are absent.
3. The socket peer is the last resort (local development, tests).

Only the health endpoints use the in-memory limiter. The Telegram webhook is
authenticated by its secret token and limited per Telegram account in the
database, and the private API is limited per signed-in user.
"""

from __future__ import annotations

import ipaddress
import logging

from fastapi import Request
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded

from config import settings
from observability import runtime_metrics

logger = logging.getLogger(__name__)

EDGE_CLIENT_HEADERS = ("true-client-ip", "cf-connecting-ip")
_reported_sources: set[str] = set()


def _valid_ip(value: str) -> str | None:
    candidate = value.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def _record_source(source: str) -> None:
    runtime_metrics.increment(f"client_ip_source_{source}")
    if source not in _reported_sources:
        # Logged once per process so operators can confirm which header the
        # platform actually supplies. The address itself is never logged.
        _reported_sources.add(source)
        logger.info("client_ip_source", extra={"client_ip_source": source})


def client_ip(request: Request) -> str:
    """Return the best available address of the end client."""
    if settings.trust_proxy_headers:
        for header in EDGE_CLIENT_HEADERS:
            address = _valid_ip(request.headers.get(header, ""))
            if address:
                _record_source(header.replace("-", "_"))
                return address
        forwarded = request.headers.get("x-forwarded-for", "")
        for entry in forwarded.split(","):
            address = _valid_ip(entry)
            if address:
                _record_source("x_forwarded_for")
                return address
    _record_source("socket")
    return request.client.host if request.client else "unknown"


limiter = Limiter(
    key_func=client_ip,
    storage_uri="memory://",
    strategy="fixed-window",
    headers_enabled=True,
)

HEALTH_LIMIT = "120/minute"


async def rate_limit_exceeded_handler(
    request: Request, exc: RateLimitExceeded
) -> JSONResponse:
    runtime_metrics.increment("http_ip_rate_limit_rejections")
    logger.warning(
        "ip_rate_limit_exceeded",
        extra={"path": request.url.path, "limit": str(exc.detail)},
    )
    return JSONResponse(
        status_code=429,
        content={
            "error": "rate_limit_exceeded",
            "message": "Too many requests. Please slow down.",
        },
        headers={"Retry-After": "60"},
    )


def setup_rate_limiting(app) -> None:
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
