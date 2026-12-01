"""Optional model-written insights appended to the weekly digest.

The deterministic digest is always sent; the model only adds two or three
short observations computed from the same snapshot. Any failure, slow
response, or unusable output silently falls back to the plain digest.
"""

from __future__ import annotations

import asyncio
import json
import logging
from html import escape
from typing import Any

import groq_chat
from config import settings
from groq_keys import get_groq_key_pool

logger = logging.getLogger(__name__)

NARRATOR_PROMPT = """You write the "insights" part of a friendly weekly summary \
for a personal tracker. You receive one JSON snapshot of the user's week. Amounts \
ending in _minor are in the currency's minor unit (paise for INR: divide by 100).
Return JSON only: {"insights": ["...", "..."]} with 2 or 3 insights, each under \
140 characters, warm and specific, in plain text (no markdown, no emojis at the \
start). Base every number strictly on the snapshot; never invent data. Useful \
angles: spend change vs previous_week_expense_minor (as a percentage), the largest \
expense category, work momentum, protein or meal logging consistency, one gentle \
suggestion for next week. If the week is nearly empty, encourage a small habit \
instead. Never give medical or financial advice beyond simple budgeting \
observations."""


def _validate(payload: Any) -> list[str]:
    insights = payload.get("insights") if isinstance(payload, dict) else None
    if not isinstance(insights, list):
        raise ValueError("insights missing")
    cleaned = [
        " ".join(str(item).split())[:160]
        for item in insights
        if isinstance(item, str) and item.strip()
    ]
    if not 1 <= len(cleaned) <= 3:
        raise ValueError("unexpected insight count")
    return cleaned


class GroqDigestNarrator:
    def __init__(self, timeout_seconds: float = 20):
        self.pool = get_groq_key_pool()
        self.models = groq_chat.default_model_chain()
        self.timeout_seconds = timeout_seconds

    def _insights(self, snapshot: dict) -> list[str]:
        result = groq_chat.complete_json(
            [
                {"role": "system", "content": NARRATOR_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(snapshot, separators=(",", ":"), default=str),
                },
            ],
            pool=self.pool,
            models=self.models,
            validate=_validate,
            max_tokens=700,
            purpose="Digest",
        )
        return result.value

    async def narrate(self, snapshot: dict, fallback: str) -> str:
        insights = await asyncio.wait_for(
            asyncio.to_thread(self._insights, snapshot),
            timeout=self.timeout_seconds,
        )
        lines = "\n".join(f"• {escape(item)}" for item in insights)
        return f"{fallback}\n\n✨ <b>Insights</b>\n{lines}"


def build_digest_narrator() -> GroqDigestNarrator | None:
    if not (
        settings.ai_agent_enabled
        and settings.ai_provider == "groq"
        and settings.digest_insights_enabled
    ):
        return None
    try:
        return GroqDigestNarrator()
    except Exception:
        logger.warning("Digest narrator unavailable; digests stay deterministic")
        return None
