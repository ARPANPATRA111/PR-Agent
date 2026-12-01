"""Provider adapters that can only return untrusted intent proposals."""

from __future__ import annotations

import json
import logging
from copy import deepcopy
from typing import Any, Protocol

import groq_chat
from assistant.prompt import PROMPT_VERSION, SYSTEM_PROMPT
from assistant.schemas import AgentBatchProposal
from config import settings
from groq_chat import ChainResult, model_chain
from groq_keys import GroqKeyPool, get_groq_key_pool

logger = logging.getLogger(__name__)


class IntentProvider(Protocol):
    provider_name: str
    model_name: str

    def classify(
        self,
        text: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]: ...


class ProviderUnavailable(RuntimeError):
    pass


def _strict_proposal_schema() -> dict[str, Any]:
    schema = deepcopy(AgentBatchProposal.model_json_schema())
    definitions = schema.get("$defs", {})

    def inline_references(node: Any) -> None:
        if isinstance(node, dict):
            reference = node.get("$ref")
            if isinstance(reference, str) and reference.startswith("#/$defs/"):
                name = reference.rsplit("/", 1)[-1]
                replacement = deepcopy(definitions[name])
                siblings = {key: value for key, value in node.items() if key != "$ref"}
                node.clear()
                node.update(replacement)
                node.update(siblings)
            for value in list(node.values()):
                inline_references(value)
        elif isinstance(node, list):
            for value in node:
                inline_references(value)

    inline_references(schema)
    schema.pop("$defs", None)

    def normalize(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            # `discriminator` is an OpenAPI extension, not JSON Schema, and its
            # mapping still points at the `$defs` block that inlining removed.
            # Strict decoders reject the dangling pointers; the `kind` const in
            # each `oneOf` branch already makes the union unambiguous.
            node.pop("discriminator", None)
            properties = node.get("properties")
            if isinstance(properties, dict):
                node["required"] = list(properties)
                node["additionalProperties"] = False
            elif node.get("type") == "object":
                node["additionalProperties"] = False
            for value in node.values():
                normalize(value)
        elif isinstance(node, list):
            for value in node:
                normalize(value)

    normalize(schema)
    return schema


class GroqIntentProvider:
    provider_name = "groq"

    def __init__(
        self,
        api_key: str,
        model_name: str,
        fallback_model_name: str | None = None,
        pool: GroqKeyPool | None = None,
        secondary_model_name: str | None = None,
    ):
        if not api_key and pool is None:
            raise ProviderUnavailable("Groq credential is not configured")
        self.pool = pool or GroqKeyPool([api_key])
        self.model_name = model_name
        self.models = model_chain(model_name, secondary_model_name, fallback_model_name)
        self.prompt_version = PROMPT_VERSION
        self.last_result: ChainResult | None = None

    def _client(self, api_key: str):
        return groq_chat._client(api_key)

    @staticmethod
    def build_messages(
        text: str, context: dict[str, Any] | None
    ) -> list[dict[str, str]]:
        context_text = (
            "\n" + json.dumps(context, ensure_ascii=False, separators=(",", ":"))
            if context
            else ""
        )
        return [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": f"<user_input>{text}</user_input>{context_text}",
            },
        ]

    def classify(
        self,
        text: str,
        *,
        context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            result = groq_chat.complete_json(
                self.build_messages(text, context),
                pool=self.pool,
                models=self.models,
                validate=lambda payload: AgentBatchProposal.model_validate(
                    payload
                ).model_dump(mode="json"),
                max_tokens=1200,
                purpose="Intent",
                client_factory=self._client,
            )
        except groq_chat.ChainExhausted as exc:
            raise ProviderUnavailable("Intent provider attempts failed") from exc
        self.last_result = result
        logger.info(
            "Intent classified",
            extra={
                "provider_model": result.model,
                "attempt": result.attempts,
                "stage_ms": result.latency_ms,
                "prompt_version": PROMPT_VERSION,
            },
        )
        return result.value


def get_intent_provider() -> IntentProvider:
    if not settings.ai_agent_enabled or settings.ai_provider == "disabled":
        raise ProviderUnavailable("The bounded assistant is disabled")
    if settings.ai_provider == "groq":
        try:
            pool = get_groq_key_pool()
        except ValueError as exc:
            raise ProviderUnavailable("Groq credential is not configured") from exc
        return GroqIntentProvider(
            settings.groq_api_key,
            settings.groq_model,
            settings.groq_fallback_model,
            pool=pool,
            secondary_model_name=settings.groq_secondary_model,
        )
    raise ProviderUnavailable("No supported intent provider is configured")
