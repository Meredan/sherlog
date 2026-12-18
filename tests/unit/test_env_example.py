"""Gate 1: .env.example lists every setting, and git ignores .env."""

import re
from pathlib import Path

import pytest

from sherlog.config import Settings

pytestmark = [pytest.mark.p1]

REPO = Path(__file__).resolve().parents[2]
ENV_EXAMPLE = REPO / ".env.example"


def assigned_names() -> list[str]:
    return re.findall(r"^([A-Z][A-Z0-9_]*)=", ENV_EXAMPLE.read_text(encoding="utf-8"), flags=re.MULTILINE)


@pytest.mark.parametrize("name", sorted(Settings.model_fields))
def test_every_setting_is_listed(name):
    assert name.upper() in assigned_names()


def test_only_settings_variables_are_listed():
    names = assigned_names()
    assert "SHERLOG_ENV_FILE" not in names
    assert sorted(names) == sorted(field.upper() for field in Settings.model_fields)


def test_values_in_example_are_the_defaults():
    assert Settings(_env_file=ENV_EXAMPLE) == Settings(_env_file=None)


def test_dotenv_is_ignored_by_git():
    lines = [line.strip() for line in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()]
    assert ".env" in lines
