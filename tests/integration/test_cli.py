"""Gate 4: ``python -m sherlog analyze`` against the fake LLM."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sherlog.models import Report

pytestmark = [pytest.mark.p4]

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples" / "logs"
LOGS = REPO / "tests" / "fixtures" / "logs"
KEY = "sk-sherlog-test-secret"
TOOLS = ["log_overview", "search_logs", "read_source"]


def _env(settings, **extra) -> dict[str, str]:
    """Clean environment. ``DATA_DIR`` is the directory the fake LLM reads as ``FAKE_DATA_DIR``."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "SHERLOG_ENV_FILE": "",
        "LLM_BASE_URL": settings.llm_base_url,
        "LLM_API_KEY": KEY,
        "LLM_MODEL": "fake-sherlog",
        "LLM_TIMEOUT_S": "30",
        "MAX_STEPS": "15",
        "RUN_TIMEOUT_S": "30",
        "FORCE_FINISH_EXTRA_S": "5",
        "DATA_DIR": str(settings.data_dir),
        "LOG_DIR": str(settings.log_dir),
        "SOURCE_DIR": str(REPO / "fleet"),
        "SAMPLES_DIR": str(REPO / "samples"),
        "WATCH_FILE": "",
    }
    env.update(extra)
    return env


def _analyze(settings, *args: str, **extra) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "sherlog", "analyze", *args],
        cwd=REPO,
        env=_env(settings, **extra),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_analyze_prints_a_report_and_one_line_per_step(settings_tmp):
    result = _analyze(settings_tmp, str(SAMPLES / "missing-address.log"))
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    assert KEY not in result.stdout and KEY not in result.stderr
    report = Report.model_validate(json.loads(result.stdout))
    assert report.root_cause.file == "tools/crm.py"
    assert report.fix and report.fix.diff and report.fix.diff.startswith("--- a/")

    lines = [line for line in result.stderr.splitlines() if line.strip()]
    position = 0
    for line in lines:
        if position < len(TOOLS) and TOOLS[position] in line:
            position += 1
    assert position == len(TOOLS)
    assert len(lines) in (len(TOOLS), 2 * len(TOOLS))

    uploads = list(settings_tmp.uploads_dir.glob("*.log"))
    assert len(uploads) == 1
    assert not (settings_tmp.data_dir / "incidents.json").exists()


def test_analyze_source_overrides_source_dir(settings_tmp, tmp_path):
    empty = tmp_path / "empty-src"
    empty.mkdir()
    result = _analyze(settings_tmp, str(SAMPLES / "missing-address.log"), "--source", str(empty))
    assert result.returncode == 0, result.stderr
    report = Report.model_validate(json.loads(result.stdout))
    assert report.root_cause.file == "tools/crm.py"
    assert "root cause file could not be verified" in report.open_questions
    assert report.fix is None or report.fix.diff is None


def test_analyze_exits_1_when_the_llm_rejects_the_key(settings_tmp):
    result = _analyze(settings_tmp, str(LOGS / "fake-error401.log"))
    assert result.returncode == 1
    assert "API key" in result.stderr
    assert "Traceback" not in result.stderr
    assert KEY not in result.stderr
    assert result.stdout.strip() == ""
    assert not (settings_tmp.data_dir / "incidents.json").exists()


def test_analyze_exits_2_when_the_log_is_missing(settings_tmp):
    missing = settings_tmp.data_dir / "no-such.log"
    result = _analyze(settings_tmp, str(missing))
    assert result.returncode == 2
    assert "invalid choice" not in result.stderr.lower()
    assert "not found" in result.stderr.lower()
    assert result.stdout.strip() == ""
