"""Gate 1: fake LLM (testing.md → Fake-LLM)."""

import json

import httpx
import pytest
from openai import AsyncOpenAI

from sherlog.models import ReportIn
from tests.fake_llm.server import SCRIPTS_DIR, ScriptError, create_fake_app, resolve_report, select_script

pytestmark = [pytest.mark.p1]

START = [
    {"role": "system", "content": "You are Sherlog, an investigator for server failures."},
    {
        "role": "user",
        "content": "Incident: Something unexpected\nLog file: fleet.log\n"
        "Excerpt (lines 1–1):\n     1| ERROR something unexpected\nSource code available: no",
    },
]
TOOLS = [
    {
        "type": "function",
        "function": {"name": name, "description": name, "parameters": {"type": "object", "properties": {}}},
    }
    for name in ("list_log_files", "submit_report")
]
FORCE_REPORT = {"type": "function", "function": {"name": "submit_report"}}


def request_body(messages: list[dict], **extra) -> dict:
    return {"model": "fake-sherlog", "messages": messages, "tools": TOOLS} | extra


def complete(base_url: str, body: dict) -> dict:
    response = httpx.post(base_url + "/chat/completions", json=body, timeout=10)
    assert response.status_code == 200, response.text
    return response.json()


def single_tool_call(completion: dict) -> tuple[dict, str, str]:
    choice = completion["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert "usage" in completion
    message = choice["message"]
    assert message["role"] == "assistant"
    assert len(message["tool_calls"]) == 1
    call = message["tool_calls"][0]
    assert call["type"] == "function"
    assert call["id"]
    return message, call["function"]["name"], call["function"]["arguments"]


def assert_no_failure_report(arguments: str) -> None:
    report = ReportIn.model_validate(json.loads(arguments))
    assert report.no_failure_found is True


def test_models_endpoint(fake_llm):
    response = httpx.get(fake_llm.base_url + "/models")
    assert response.status_code == 200
    payload = response.json()
    assert payload["object"] == "list"
    assert [(item["id"], item["object"]) for item in payload["data"]] == [("fake-sherlog", "model")]


def test_default_script_lists_log_files_then_submits_report(fake_llm):
    message, name, _ = single_tool_call(complete(fake_llm.base_url, request_body(START)))
    assert name == "list_log_files"

    history = START + [
        message,
        {"role": "tool", "tool_call_id": message["tool_calls"][0]["id"], "content": "fleet.log"},
    ]
    _, name, arguments = single_tool_call(complete(fake_llm.base_url, request_body(history)))
    assert name == "submit_report"
    assert_no_failure_report(arguments)


def test_forced_tool_choice_returns_report_immediately(fake_llm):
    body = request_body(START, tool_choice=FORCE_REPORT)
    _, name, arguments = single_tool_call(complete(fake_llm.base_url, body))
    assert name == "submit_report"
    assert_no_failure_report(arguments)


def test_missing_scenario_script_falls_back_to_default(fake_llm):
    """FAKE:SLOW selects slow. That file does not exist, so the answer is default.json."""
    messages = [
        {"role": "system", "content": "You are Sherlog."},
        {"role": "user", "content": "Incident: FAKE:SLOW\nLog file: fleet.log\n"},
    ]
    assert select_script(messages) == "slow"
    assert not (SCRIPTS_DIR / "slow.json").is_file()
    _, name, _ = single_tool_call(complete(fake_llm.base_url, request_body(messages)))
    assert name == "list_log_files"


def test_marker_error_status(fake_llm):
    messages = [*START, {"role": "user", "content": "FAKE:ERROR401"}]
    response = httpx.post(fake_llm.base_url + "/chat/completions", json=request_body(messages), timeout=10)
    assert response.status_code == 401
    assert response.json()["error"]["message"] == "Incorrect API key"

    messages = [*START, {"role": "user", "content": "FAKE:ERROR429"}]
    response = httpx.post(fake_llm.base_url + "/chat/completions", json=request_body(messages), timeout=10)
    assert response.status_code == 429


def test_requests_are_recorded_and_can_be_cleared(fake_llm):
    assert fake_llm.requests() == []
    first = request_body(START)
    second = request_body(START, tool_choice=FORCE_REPORT)
    complete(fake_llm.base_url, first)
    complete(fake_llm.base_url, second)

    assert fake_llm.requests() == [first, second]

    fake_llm.clear()
    assert fake_llm.requests() == []


async def test_openai_client_understands_in_process_app(fake_llm):
    """The app works without a server, and the OpenAI SDK accepts its responses."""
    transport = httpx.ASGITransport(app=create_fake_app())
    async with httpx.AsyncClient(transport=transport) as http_client:
        client = AsyncOpenAI(
            base_url="http://fake/v1", api_key="test", http_client=http_client, max_retries=0
        )
        models = await client.models.list()
        completion = await client.chat.completions.create(model="fake-sherlog", messages=START, tools=TOOLS)

    assert [model.id for model in models.data] == ["fake-sherlog"]
    calls = completion.choices[0].message.tool_calls
    assert [call.function.name for call in calls] == ["list_log_files"]


def test_find_and_find_in_log_become_line_numbers(tmp_path, monkeypatch):
    source = tmp_path / "fleet"
    (source / "tools").mkdir(parents=True)
    anchor = 'return customer["address"]["city"]'
    (source / "tools" / "crm.py").write_text(
        f"def shipping_city(customer):\n    {anchor}\n",
        encoding="utf-8",
    )
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "fleet.log").write_text("INFO start\nERROR TypeError: missing\n", encoding="utf-8")
    uploads = tmp_path / "data" / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "inc_1.log").write_text("WARN before\nERROR uploaded\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_SOURCE_DIR", str(source))
    monkeypatch.setenv("FAKE_LOG_DIR", str(logs))
    monkeypatch.setenv("FAKE_DATA_DIR", str(tmp_path / "data"))

    resolved = resolve_report(
        {
            "evidence": [
                {"kind": "source", "file": "tools/crm.py", "find": anchor, "why": "anchor"},
                {"kind": "log", "find_in_log": "ERROR TypeError: missing", "why": "the error"},
            ],
            "fix": {
                "explanation": "guard",
                "edits": [{"path": "tools/crm.py", "find": anchor, "replacement": "    return None"}],
            },
            "root_cause": {
                "description": "missing address",
                "category": "code",
                "file": "tools/crm.py",
                "find": anchor,
            },
        },
        "fleet.log",
    )
    upload_resolved = resolve_report(
        {"evidence": [{"kind": "log", "find_in_log": "ERROR uploaded", "why": "upload"}]},
        "uploads/inc_1.log",
    )

    assert resolved["evidence"][0]["start_line"] == 2
    assert resolved["evidence"][0]["end_line"] == 2
    assert "find" not in resolved["evidence"][0]
    assert resolved["evidence"][1] == {
        "kind": "log",
        "file": "fleet.log",
        "start_line": 2,
        "end_line": 2,
        "why": "the error",
    }
    edit = resolved["fix"]["edits"][0]
    assert edit["start_line"] == 2
    assert edit["end_line"] == 2
    assert edit["original"] == f"    {anchor}"
    assert "find" not in edit
    assert resolved["root_cause"]["line"] == 2
    assert upload_resolved["evidence"][0]["file"] == "uploads/inc_1.log"
    assert upload_resolved["evidence"][0]["start_line"] == 2


def test_missing_find_names_file_and_text(tmp_path, monkeypatch):
    source = tmp_path / "fleet"
    source.mkdir()
    (source / "missing.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.setenv("FAKE_SOURCE_DIR", str(source))
    with pytest.raises(ScriptError, match=r"missing\.py") as caught:
        resolve_report(
            {"fix": {"edits": [{"path": "missing.py", "find": "NOT_IN_FILE", "replacement": "x"}]}},
            None,
        )
    assert "NOT_IN_FILE" in str(caught.value)
