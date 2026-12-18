"""Gate 7: spoken summary and word clipping (FR-019)."""

from datetime import UTC, datetime

import pytest

from sherlog.agent.followup import clip_words, speakable, spoken_summary
from sherlog.models import Evidence, ProposedFix, Report, RootCause

pytestmark = [pytest.mark.p7]


def _report() -> Report:
    return Report(
        summary="See `agents/scraper.py` for the leak.",
        symptom="Inventory calls time out.",
        root_cause=RootCause(
            description="A connection is taken and never returned.",
            category="code",
            file="agents/scraper.py",
            line=40,
        ),
        evidence=[
            Evidence(
                kind="source",
                file="agents/scraper.py",
                start_line=40,
                end_line=40,
                why="The connection is not closed.",
                quote="conn = pool.acquire()",
            )
        ],
        fix=ProposedFix(
            explanation="Close the connection after each call. Raising the pool size would only hide it.",
        ),
        confidence="high",
        confidence_reason="The log shows the leak before the timeout.",
        model="fake",
        duration_ms=10,
        created_at=datetime(2026, 12, 18, tzinfo=UTC),
    )


def test_spoken_summary_is_short_plain_speech():
    text = spoken_summary(_report())
    assert len(text.split()) <= 60
    assert text[-1] in ".!?"
    assert "`" not in text
    assert "/" not in text
    assert "scraper" in text
    assert "The root cause is" in text
    assert "Suggested fix:" in text
    assert "Confidence is high." in text


def test_clip_words_stops_on_a_sentence_boundary():
    sentence = " ".join(f"w{index}" for index in range(9)) + "."
    text = " ".join([sentence] * 11) + " tail."
    assert len(text.split()) == 100
    clipped = clip_words(text, 80)
    assert len(clipped.split()) <= 80
    assert clipped.endswith(".")
    assert text.startswith(clipped)
    assert "tail." not in clipped


def test_clip_words_keeps_a_short_text():
    assert clip_words("The pool is exhausted.", 80) == "The pool is exhausted."


def test_speakable_drops_markdown_and_paths():
    spoken = speakable("See **`fleet/tools/crm.py`** and [docs](https://example.com/a/b.md) now.")
    assert "`" not in spoken
    assert "/" not in spoken
    assert "*" not in spoken
    assert "crm" in spoken
    assert "docs" in spoken
