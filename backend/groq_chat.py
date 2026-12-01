"""One JSON chat completion across a chain of Groq models and credentials.

Free-tier Groq budgets tokens per minute *per model*. Rather than retrying a
rate-limited model, a request moves straight to the next model in the chain,
so one busy minute degrades to a slightly different model instead of an
error. Responses are requested in JSON mode, any reasoning preamble is
stripped, and the caller's validator decides whether an answer is usable;
an unusable answer also moves on to the next model.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from threading import Lock
from typing import Any, Callable, Sequence, TypeVar

from groq import Groq

from config import settings
from groq_keys import GroqKeyPool, is_rate_limited

logger = logging.getLogger(__name__)

T = TypeVar("T")

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_clients: dict[str, Groq] = {}
_clients_lock = Lock()


class ChainExhausted(RuntimeError):
    """Every model and credential in the chain failed."""


@dataclass(frozen=True)
class ChainResult:
    value: Any
    model: str
    attempts: int
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None


def model_chain(*models: str | None) -> list[str]:
    """Ordered, de-duplicated, non-empty model names."""
    chain: list[str] = []
    for model in models:
        name = (model or "").strip()
        if name and name not in chain:
            chain.append(name)
    return chain


def default_model_chain() -> list[str]:
    return model_chain(
        settings.groq_model,
        settings.groq_secondary_model,
        settings.groq_fallback_model,
    )


def _client(api_key: str) -> Groq:
    with _clients_lock:
        client = _clients.get(api_key)
        if client is None:
            client = Groq(
                api_key=api_key,
                timeout=settings.groq_request_timeout_seconds,
                max_retries=0,
            )
            _clients[api_key] = client
        return client


def _safe_error_code(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        error = body.get("error", body)
        if isinstance(error, dict):
            code = error.get("code") or error.get("type")
            if code:
                return str(code)[:64]
    return type(exc).__name__[:64]


def parse_json_content(content: str | None) -> Any:
    text = _THINK_BLOCK.sub("", content or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{") :] if "{" in text else text
    return json.loads(text)


def complete_json(
    messages: list[dict[str, str]],
    *,
    pool: GroqKeyPool,
    models: Sequence[str],
    validate: Callable[[Any], T],
    max_tokens: int,
    purpose: str,
    client_factory: Callable[[str], Any] = _client,
) -> ChainResult:
    started = time.perf_counter()
    attempts = 0
    last_error: Exception | None = None
    for model in models:
        first_key = pool.acquire()
        for api_key in [first_key, *pool.alternatives(first_key)]:
            attempts += 1
            try:
                response = client_factory(api_key).chat.completions.create(
                    model=model,
                    messages=messages,
                    temperature=0,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                )
                value = validate(
                    parse_json_content(response.choices[0].message.content)
                )
                usage = getattr(response, "usage", None)
                result = ChainResult(
                    value=value,
                    model=model,
                    attempts=attempts,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    prompt_tokens=getattr(usage, "prompt_tokens", None),
                    completion_tokens=getattr(usage, "completion_tokens", None),
                )
                if attempts > 1:
                    logger.warning(
                        "Provider chain recovered",
                        extra={"attempt": attempts, "provider_model": model},
                    )
                return result
            except Exception as exc:
                last_error = exc
                rate_limited = is_rate_limited(exc)
                logger.warning(
                    f"{purpose} provider attempt failed",
                    extra={
                        "attempt": attempts,
                        "provider_model": model,
                        "provider_status_code": getattr(exc, "status_code", None),
                        "provider_error_code": _safe_error_code(exc),
                    },
                )
                if rate_limited:
                    pool.penalise(api_key)
                    # Another credential may have budget left for this model.
                    continue
                # Bad output, timeout, or server error: try the next model.
                break
    raise ChainExhausted(f"{purpose} provider chain exhausted") from last_error
