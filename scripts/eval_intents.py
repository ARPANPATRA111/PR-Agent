"""Score the live intent model against assistant/evaluation_cases.json.

Every case runs with a fixed clock (2026-12-02 10:30 Asia/Kolkata) so date
expectations are stable. Each case may add a ``profile`` and
``expected_fields`` checked against the first proposed action.

Usage (from the repository root, with GROQ_API_KEY set):
    python scripts/eval_intents.py                 # all cases
    python scripts/eval_intents.py --only reminder --only expense
    python scripts/eval_intents.py --model openai/gpt-oss-20b
    python scripts/eval_intents.py --json report.json

The run is throttled to respect free-tier per-minute token budgets.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("PR_AGENT_IGNORE_ENV_FILE", "1")
os.environ.setdefault("DEBUG", "false")

from assistant.context import build_time_context  # noqa: E402
from assistant.prompt import PROMPT_VERSION  # noqa: E402
from assistant.providers import GroqIntentProvider, ProviderUnavailable  # noqa: E402
from assistant.schemas import AgentProposal  # noqa: E402

NOW = datetime(2026, 12, 2, 5, 0, tzinfo=timezone.utc)  # 10:30 in Asia/Kolkata
TIMEZONE = "Asia/Kolkata"
BASE_PROFILE = {"default_currency": "INR"}


def _kind_of(proposal: AgentProposal) -> str:
    actions = proposal.proposed_actions
    return actions[0].kind if len(actions) == 1 else "batch"


def _matches(expected, actual) -> bool:
    if isinstance(expected, (int, float)) and actual is not None:
        try:
            return Decimal(str(actual)) == Decimal(str(expected))
        except Exception:
            return False
    if isinstance(expected, str) and isinstance(actual, str):
        return actual.lower().startswith(expected.lower())
    return expected == actual


def _field_errors(proposal: AgentProposal, expected: dict) -> list[str]:
    action = proposal.proposed_actions[0].model_dump(mode="json")
    errors = []
    for key, value in expected.items():
        actual = action.get(key)
        if isinstance(actual, str) and key == "start_at_local":
            actual = actual[:16]
        if not _matches(value, actual):
            errors.append(f"{key}={actual!r} (want {value!r})")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--model", default=None, help="Evaluate a single model")
    parser.add_argument("--sleep", type=float, default=6.0)
    parser.add_argument("--json", dest="json_path")
    args = parser.parse_args()

    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        print("GROQ_API_KEY is required", file=sys.stderr)
        return 2
    cases = json.loads(
        (BACKEND / "assistant" / "evaluation_cases.json").read_text(encoding="utf-8")
    )
    if args.only:
        cases = [case for case in cases if case["name"] in set(args.only)]

    if args.model:
        provider = GroqIntentProvider(key, args.model)
    else:
        provider = GroqIntentProvider(
            key,
            "openai/gpt-oss-120b",
            "qwen/qwen3.8-27b",
            secondary_model_name="openai/gpt-oss-20b",
        )
    time_context = build_time_context(NOW, TIMEZONE)
    results = []
    per_kind = defaultdict(lambda: [0, 0])
    for index, case in enumerate(cases):
        profile = {**BASE_PROFILE, **case.get("profile", {})}
        context = {"time": time_context, "profile": profile}
        started = time.perf_counter()
        status, detail, kind, model, tokens = "fail", "", None, None, None
        try:
            raw = provider.classify(case["input"], context=context)
            proposal = AgentProposal.model_validate(raw)
            kind = _kind_of(proposal)
            model = provider.last_result.model if provider.last_result else None
            tokens = provider.last_result.prompt_tokens if provider.last_result else None
            if kind != case["expected_kind"]:
                detail = f"kind {kind} (want {case['expected_kind']})"
            elif case.get("expected_actions"):
                kinds = [a.kind for a in proposal.proposed_actions]
                detail = "" if kinds == case["expected_actions"] else f"actions {kinds}"
            if not detail and case.get("expected_fields"):
                detail = "; ".join(_field_errors(proposal, case["expected_fields"]))
            status = "pass" if not detail else "fail"
        except ProviderUnavailable as exc:
            detail = f"provider unavailable: {exc.__cause__!r}"[:160]
        except Exception as exc:  # validation or unexpected
            detail = f"{type(exc).__name__}: {exc}"[:160]
        elapsed = int((time.perf_counter() - started) * 1000)
        per_kind[case["expected_kind"]][0] += status == "pass"
        per_kind[case["expected_kind"]][1] += 1
        results.append(
            {
                "name": case["name"],
                "status": status,
                "detail": detail,
                "kind": kind,
                "model": model,
                "prompt_tokens": tokens,
                "latency_ms": elapsed,
            }
        )
        mark = "PASS" if status == "pass" else "FAIL"
        print(
            f"[{index + 1:>2}/{len(cases)}] {mark} {case['name']:<36} "
            f"{elapsed:>5} ms {model or '-':<22} {detail}",
            flush=True,
        )
        if index + 1 < len(cases):
            time.sleep(args.sleep)

    passed = sum(r["status"] == "pass" for r in results)
    print(f"\nPrompt {PROMPT_VERSION}: {passed}/{len(results)} passed")
    for kind, (ok, total) in sorted(per_kind.items()):
        print(f"  {kind:<24} {ok}/{total}")
    latencies = sorted(r["latency_ms"] for r in results)
    tokens = [r["prompt_tokens"] for r in results if r["prompt_tokens"]]
    if latencies:
        print(f"  median latency {latencies[len(latencies) // 2]} ms")
    if tokens:
        print(f"  mean prompt tokens {sum(tokens) // len(tokens)}")
    if args.json_path:
        Path(args.json_path).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
