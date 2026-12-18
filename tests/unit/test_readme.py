"""Gate 8: README headings and the commands a new person runs."""

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.p8]

REPO = Path(__file__).resolve().parents[2]
README = REPO / "README.md"

HEADINGS = (
    "Setup",
    "Run",
    "Demo",
    "How it works",
    "Limits",
    "Swap the LLM",
    "Tests",
)

COMMANDS = (
    "uv sync",
    "python -m sherlog serve",
    "uv run pytest",
    "scripts/eval.py",
    "python -m fleet",
)


def _headings(text: str) -> set[str]:
    return {match.group(1).strip() for match in re.finditer(r"^#{1,6}\s+(.+?)\s*$", text, flags=re.MULTILINE)}


def test_readme_has_the_gate_8_headings():
    headings = _headings(README.read_text(encoding="utf-8"))
    missing = [title for title in HEADINGS if title not in headings]
    assert missing == []


def test_readme_has_the_gate_8_commands():
    text = README.read_text(encoding="utf-8")
    missing = [command for command in COMMANDS if command not in text]
    assert missing == []
