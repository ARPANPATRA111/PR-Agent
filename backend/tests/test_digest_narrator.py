import pytest

import digest_narrator
from digest_narrator import GroqDigestNarrator, _validate
from groq_chat import ChainResult


def test_validate_accepts_two_or_three_insights_and_trims():
    assert _validate({"insights": ["  Food spend   fell 20%  ", "Great streak"]}) == [
        "Food spend fell 20%",
        "Great streak",
    ]


@pytest.mark.parametrize(
    "payload",
    [{}, {"insights": []}, {"insights": "text"}, {"insights": ["a", "b", "c", "d"]}],
)
def test_validate_rejects_unusable_output(payload):
    with pytest.raises(ValueError):
        _validate(payload)


@pytest.mark.asyncio
async def test_narrator_appends_escaped_insights(monkeypatch):
    def fake_complete_json(messages, **kwargs):
        assert '"work_count":3' in messages[1]["content"]
        return ChainResult(
            value=kwargs["validate"]({"insights": ["Spent <b>less</b> on food"]}),
            model="m",
            attempts=1,
            latency_ms=1,
            prompt_tokens=1,
            completion_tokens=1,
        )

    monkeypatch.setattr(digest_narrator.groq_chat, "complete_json", fake_complete_json)
    narrator = GroqDigestNarrator.__new__(GroqDigestNarrator)
    narrator.pool = None
    narrator.models = ["m"]
    narrator.timeout_seconds = 5
    message = await narrator.narrate({"work_count": 3}, "Weekly digest")
    assert message.startswith("Weekly digest")
    assert "✨ <b>Insights</b>" in message
    assert "&lt;b&gt;less&lt;/b&gt;" in message
