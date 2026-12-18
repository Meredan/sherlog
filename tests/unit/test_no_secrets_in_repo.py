"""Gate 8: no live-looking provider keys in versioned files."""

import re
import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.p8]

REPO = Path(__file__).resolve().parents[2]
_SHAPES = (
    re.compile(r"xai-[A-Za-z0-9]{20,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
)


def _versioned_files() -> list[Path]:
    """Paths Git tracks. ``git ls-files`` is the list of versioned files."""
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO,
        check=True,
        capture_output=True,
    )
    names = [name for name in completed.stdout.decode("utf-8").split("\0") if name]
    return [REPO / name for name in names]


def test_versioned_files_have_no_provider_key_shapes():
    hits: list[str] = []
    for path in _versioned_files():
        if not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        text = data.decode("utf-8", errors="replace")
        for pattern in _SHAPES:
            if pattern.search(text):
                hits.append(f"{path.relative_to(REPO)} matches {pattern.pattern}")
    assert hits == []
