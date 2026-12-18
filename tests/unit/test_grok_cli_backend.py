"""Gate 4: the grok_cli backend against a fake grok executable (PIVOT.md)."""

import json
from pathlib import Path

import pytest

from sherlog.agent.grok_backend import (
    PREVIEW_MAX,
    SUMMARY_MAX,
    _child_env,
    check_grok,
    grok_followup,
    run_grok_analysis,
)
from sherlog.config import Settings
from sherlog.ingest import create_incident
from sherlog.llm import check

pytestmark = [pytest.mark.p4]

FAKE_GROK = """\
#!/usr/bin/env python3
import json
import os
import signal
import sys
import time

def _control():
    path = os.path.join(os.path.dirname(os.path.realpath(sys.argv[0])), "grok-fake.json")
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


_control_data = _control()
record = _control_data["record"]
signal_path = _control_data["signal"]


def note(payload):
    with open(record, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\\n")


def on_term(signum, frame):
    with open(signal_path, "a", encoding="utf-8") as handle:
        handle.write("SIGTERM\\n")
    raise SystemExit(0)


signal.signal(signal.SIGTERM, on_term)
note({"argv": sys.argv, "home": os.environ.get("HOME", "")})

args = sys.argv[1:]
if args[:1] == ["version"]:
    print("grok 1.0.112")
    raise SystemExit(0)
if args[:1] == ["models"]:
    print("grok-4.7")
    raise SystemExit(0)


def emit(obj):
    print(json.dumps(obj), flush=True)


if "--output-format" in args and args[args.index("--output-format") + 1] == "json":
    print(json.dumps({"text": "the connection was leaked"}))
    raise SystemExit(0)

session = "missing"
if "--session-id" in args:
    session = args[args.index("--session-id") + 1]
elif "--resume" in args:
    session = args[args.index("--resume") + 1]

mode = _control_data.get("mode", "ok")
resume = "--resume" in args
if mode == "limit" and not resume:
    count = int(_control_data.get("calls", "3"))
    for number in range(count):
        call_id = f"call-{number}"
        emit(
            {
                "type": "tool_call",
                "toolCallId": call_id,
                "toolName": "read_file",
                "status": "pending",
                "rawInput": {"target_file": "src/agents/scraper.py"},
            }
        )
        emit({"type": "tool_call_update", "toolCallId": call_id, "status": None})
        emit(
            {
                "type": "tool_call_update",
                "toolCallId": call_id,
                "status": "completed",
                "content": [{"type": "content", "content": {"type": "text", "text": "line\\n"}}],
                "rawOutput": None,
            }
        )
    time.sleep(30)
    raise SystemExit(0)

if mode == "invalid" and not resume:
    emit({"type": "text", "data": "no report yet"})
    emit({"type": "end", "stopReason": "end_turn", "sessionId": session})
    raise SystemExit(0)

if mode == "long" and not resume:
    emit(
        {
            "type": "tool_call",
            "toolCallId": "call-long",
            "toolName": "read_file",
            "status": "pending",
            "rawInput": {"target_file": "src/agents/scraper.py"},
        }
    )
    blob = "long-file " + ("x" * (200 * 1024))
    emit(
        {
            "type": "tool_call_update",
            "toolCallId": "call-long",
            "status": "completed",
            "content": [{"type": "content", "content": {"type": "text", "text": blob}}],
            "rawOutput": {"type": "ReadFile"},
        }
    )

emit({"type": "thought", "data": "Looking"})
emit({"type": "available_commands", "tools": []})
emit({"type": "usage", "usage": {"input_tokens": 1}})
emit({"type": "mystery", "data": 1})
print("not-json", flush=True)
emit(
    {
        "type": "tool_call",
        "toolCallId": "call-read",
        "toolName": "read_file",
        "status": "pending",
        "rawInput": {"target_file": "src/agents/scraper.py"},
    }
)
emit({"type": "tool_call_update", "toolCallId": "call-read", "status": None})
emit(
    {
        "type": "tool_call_update",
        "toolCallId": "call-read",
        "status": "completed",
        "content": [{"type": "content", "content": {"type": "text", "text": "1→def save_results():\\n"}}],
        "rawOutput": {"type": "ReadFile"},
    }
)
report = open(_control_data["report"], encoding="utf-8").read()
emit({"type": "text", "data": "```json\\n" + report + "\\n```"})
emit({"type": "end", "stopReason": "end_turn", "sessionId": session, "cwd": "/tmp"})
"""


def _records(path: Path) -> list[dict]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [json.loads(line) for line in lines]


def _install_fake(tmp_path: Path, mode: str) -> tuple[Path, Path, Path, dict[str, str]]:
    script = tmp_path / "grok"
    script.write_text(FAKE_GROK, encoding="utf-8")
    script.chmod(0o755)
    record = tmp_path / "record.jsonl"
    signal_path = tmp_path / "signals.txt"
    record.write_text("", encoding="utf-8")
    signal_path.write_text("", encoding="utf-8")
    control = {
        "record": str(record),
        "signal": str(signal_path),
        "mode": mode,
        "report": str(tmp_path / "report.json"),
        "calls": "3",
    }
    (tmp_path / "grok-fake.json").write_text(json.dumps(control), encoding="utf-8")
    env = {
        "GROK_FAKE_RECORD": control["record"],
        "GROK_FAKE_SIGNAL": control["signal"],
        "GROK_FAKE_MODE": mode,
        "GROK_FAKE_REPORT": control["report"],
        "GROK_FAKE_CALLS": control["calls"],
    }
    return script, record, signal_path, env


def _settings(tmp_path: Path, script: Path, **overrides) -> Settings:
    source = tmp_path / "fleet"
    (source / "agents").mkdir(parents=True)
    (source / "agents" / "scraper.py").write_text(
        "def save_results():\n    conn = pool.acquire()\n", encoding="utf-8"
    )
    (source / "agents" / "notes.md").write_text("password=hunter2\n", encoding="utf-8")
    (source / "tests").mkdir()
    (source / "tests" / "test_bug.py").write_text("def test_leak():\n    assert False\n", encoding="utf-8")
    (source / "README.md").write_text("# fleet\npassword=hunter2\n", encoding="utf-8")
    (tmp_path / "logs").mkdir()
    home = tmp_path / "grok-home"
    home.mkdir()
    values = {
        "llm_backend": "grok_cli",
        "grok_bin": str(script),
        "grok_home": str(home),
        "grok_extra_args": "--sandbox strict",
        "source_dir": source,
        "log_dir": tmp_path / "logs",
        "data_dir": tmp_path / "data",
        "max_steps": 4,
        "run_timeout_s": 5,
        "force_finish_extra_s": 3,
        "llm_timeout_s": 5,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _report_payload(incident_log_name: str) -> dict:
    return {
        "summary": "The scraper holds a connection.",
        "no_failure_found": False,
        "symptom": "The pool is exhausted.",
        "root_cause": {
            "description": "save_results acquires a connection and never returns it.",
            "category": "code",
            "file": "src/agents/scraper.py",
            "line": 2,
        },
        "evidence": [
            {
                "kind": "log",
                "file": f"logs/{incident_log_name}",
                "start_line": 1,
                "end_line": 1,
                "why": "The line carries a secret and the error context.",
            },
            {
                "kind": "source",
                "file": "src/agents/scraper.py",
                "start_line": 2,
                "end_line": 2,
                "why": "This acquire is not closed.",
            },
        ],
        "fix": {
            "explanation": "Return the connection to the pool.",
            "edits": [
                {
                    "path": "src/agents/scraper.py",
                    "start_line": 2,
                    "end_line": 2,
                    "original": "    conn = pool.acquire()",
                    "replacement": "    with pool.connection() as conn:",
                }
            ],
        },
        "confidence": "high",
        "confidence_reason": "The acquire is in the frame from the log.",
        "open_questions": [],
    }


def _incident(settings: Settings):
    content = (
        "2026-12-18 13:41:29,221 WARN  [fleet.db] password=hunter2\n"
        "2026-12-18 13:41:31,221 ERROR [scraper-agent] Inventory lookup failed\n"
    )
    return create_incident(settings, content.encode(), origin="upload")


def _assert_argv(invocations: list[dict], home: str) -> None:
    assert invocations
    for invocation in invocations:
        argv = invocation["argv"]
        assert invocation["home"] == home
        assert "--sandbox" in argv
        assert "strict" in argv
        assert "--no-auto-update" not in argv


async def test_steps_report_and_workspace(tmp_path, monkeypatch):
    script, record, _signal_path, env = _install_fake(tmp_path, "ok")
    monkeypatch.setenv("GROK_FAKE_RECORD", env["GROK_FAKE_RECORD"])
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script)
    incident = _incident(settings)
    (tmp_path / "report.json").write_text(
        json.dumps(_report_payload(Path(incident.log_file).name)), encoding="utf-8"
    )
    steps = []
    report = await run_grok_analysis(incident, settings=settings, on_step=steps.append)

    assert [step.status for step in steps] == ["running", "ok"]
    assert steps[0].tool == "read_file"
    assert steps[0].result_summary == ""
    assert steps[1].status == "ok"
    assert report.model == "grok"
    assert report.incomplete is False
    assert report.root_cause.file == "agents/scraper.py"
    assert any("conn = pool.acquire()" in item.quote for item in report.evidence)
    assert any("[REDACTED]" in item.quote and "hunter2" not in item.quote for item in report.evidence)
    assert report.fix is not None and report.fix.diff is not None
    assert "a/agents/scraper.py" in report.fix.diff
    assert "pool.connection()" in report.fix.diff

    workspace = settings.data_dir / "runs" / incident.id
    names = {path.name for path in workspace.rglob("*")}
    assert "scraper.py" in names
    assert "README.md" not in names
    assert "test_bug.py" not in names
    assert "notes.md" not in names
    assert not any(path.is_dir() and path.name == "tests" for path in workspace.rglob("*"))
    copied = (workspace / "logs" / Path(incident.log_file).name).read_text(encoding="utf-8")
    assert "hunter2" not in copied
    assert "password=[REDACTED]" in copied
    for path in workspace.rglob("*"):
        if path.is_file():
            assert "hunter2" not in path.read_text(encoding="utf-8", errors="replace")

    invocations = _records(record)
    _assert_argv(invocations, str(tmp_path / "grok-home"))
    assert len(invocations) == 1
    argv = invocations[0]["argv"]
    assert "--output-format" in argv and "streaming-json" in argv
    assert "--session-id" in argv
    assert "--cwd" in argv
    assert str(workspace.resolve()) in argv


async def test_long_tool_update_line_finishes_with_a_short_preview(tmp_path, monkeypatch):
    script, _record, _signal_path, env = _install_fake(tmp_path, "long")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script)
    incident = _incident(settings)
    (tmp_path / "report.json").write_text(
        json.dumps(_report_payload(Path(incident.log_file).name)), encoding="utf-8"
    )
    steps = []
    report = await run_grok_analysis(incident, settings=settings, on_step=steps.append)

    assert [step.status for step in steps] == ["running", "ok", "running", "ok"]
    assert steps[1].tool == "read_file"
    assert steps[1].result_preview.startswith("long-file ")
    assert len(steps[1].result_preview) == PREVIEW_MAX
    assert len(steps[1].result_preview) < 200 * 1024
    assert len(steps[1].result_summary) <= SUMMARY_MAX
    assert "def save_results" in steps[3].result_preview
    assert report.incomplete is False
    assert report.root_cause.file == "agents/scraper.py"


async def test_step_limit_sends_sigterm_and_one_resume(tmp_path, monkeypatch):
    script, record, signal_path, env = _install_fake(tmp_path, "limit")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script, max_steps=2)
    incident = _incident(settings)
    (tmp_path / "report.json").write_text(
        json.dumps(_report_payload(Path(incident.log_file).name)), encoding="utf-8"
    )
    report = await run_grok_analysis(incident, settings=settings, on_step=lambda _step: None)

    assert signal_path.read_text(encoding="utf-8").strip() == "SIGTERM"
    assert report.incomplete is True
    assert report.root_cause.file == "agents/scraper.py"
    invocations = _records(record)
    assert len(invocations) == 2
    assert "--resume" not in invocations[0]["argv"]
    assert "--resume" in invocations[1]["argv"]
    assert "Stop investigating. Output the report JSON now." in invocations[1]["argv"]
    _assert_argv(invocations, str(tmp_path / "grok-home"))


async def test_invalid_json_retries_once(tmp_path, monkeypatch):
    script, record, signal_path, env = _install_fake(tmp_path, "invalid")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script)
    incident = _incident(settings)
    (tmp_path / "report.json").write_text(
        json.dumps(_report_payload(Path(incident.log_file).name)), encoding="utf-8"
    )
    report = await run_grok_analysis(incident, settings=settings, on_step=lambda _step: None)

    assert report.incomplete is False
    assert report.root_cause.file == "agents/scraper.py"
    invocations = _records(record)
    assert len(invocations) == 2
    assert "--resume" in invocations[1]["argv"]
    assert "Output only the report JSON now." in invocations[1]["argv"]
    assert "Stop investigating" not in " ".join(invocations[1]["argv"])
    assert signal_path.read_text(encoding="utf-8") == ""
    _assert_argv(invocations, str(tmp_path / "grok-home"))


async def test_health_check_uses_version_and_models(tmp_path, monkeypatch):
    script, record, _signal_path, env = _install_fake(tmp_path, "ok")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script, grok_model="")
    result = await check(settings)
    assert result == {"configured": True, "model": "grok", "reachable": True, "model_known": True}
    direct = await check_grok(settings.model_copy(update={"grok_model": "grok-4.7"}))
    assert direct["model_known"] is True
    missing = await check_grok(settings.model_copy(update={"grok_model": "missing-model"}))
    assert missing["reachable"] is True
    assert missing["model_known"] is False
    invocations = _records(record)
    commands = [item["argv"][1] for item in invocations]
    assert commands.count("version") == 3
    assert commands.count("models") == 3
    for item in invocations:
        assert item["home"] == str(tmp_path / "grok-home")
        assert "--no-auto-update" not in item["argv"]


async def test_followup_uses_json_and_forbids_tools(tmp_path, monkeypatch):
    script, record, _signal_path, env = _install_fake(tmp_path, "ok")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = _settings(tmp_path, script)
    workspace = tmp_path / "data" / "runs" / "inc_test"
    workspace.mkdir(parents=True)
    answer = await grok_followup(settings, workspace, "Why did it fail?", report_json='{"summary":"leak"}')
    assert answer == "the connection was leaked"
    invocation = _records(record)[0]
    assert invocation["home"] == str(tmp_path / "grok-home")
    prompt = invocation["argv"][invocation["argv"].index("-p") + 1]
    assert prompt.startswith("Answer only from the report, do not use tools.")
    assert "json" in invocation["argv"]
    assert "--sandbox" in invocation["argv"] and "strict" in invocation["argv"]
    assert "--no-auto-update" not in invocation["argv"]


def test_openai_backend_stays_unconfigured_without_a_key():
    settings = Settings(_env_file=None)
    assert settings.llm_backend == "openai"
    assert settings.llm_configured is False
    ready = settings.model_copy(update={"llm_backend": "grok_cli", "llm_api_key": "", "llm_model": ""})
    assert ready.llm_configured is True


def test_child_env_is_a_whitelist(tmp_path, monkeypatch):
    script, _record, _signal_path, _env = _install_fake(tmp_path, "ok")
    monkeypatch.setenv("MAZED_API_KEY", "secret")
    monkeypatch.setenv("LLM_API_KEY", "secret")
    monkeypatch.setenv("LIVEKIT_API_KEY", "secret")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg-data"))
    settings = _settings(tmp_path, script)
    env = _child_env(settings)
    assert env is not None
    assert env["HOME"] == str(tmp_path / "grok-home")
    assert "MAZED_API_KEY" not in env
    assert "LLM_API_KEY" not in env
    assert "LIVEKIT_API_KEY" not in env
    assert "secret" not in env.values()
    assert not any(key.startswith("XDG_") for key in env)
    assert set(env) <= {"PATH", "LANG", "LC_ALL", "TERM", "TZ", "HOME"}
