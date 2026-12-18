"""OpenAI-compatible fake LLM for tests.

Scripts are JSON files in ``scripts/``. Round n is ``rounds[n - 1]`` (round =
number of assistant messages + 1). After the last round the script submits
``report``. ``tool_choice`` forced to ``submit_report`` submits ``report``
immediately. A missing script file falls back to ``default``.

``find`` / ``find_in_log`` in a report become line numbers. ``FAKE_SOURCE_DIR``,
``FAKE_LOG_DIR`` and ``FAKE_DATA_DIR`` are read on every request.
``uploads/…`` is resolved under ``FAKE_DATA_DIR``; every other log file under
``FAKE_LOG_DIR``.
"""

import argparse
import asyncio
import json
import os
import re
from copy import deepcopy
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

SCRIPTS_DIR = Path(__file__).parent / "scripts"
MODEL_ID = "fake-sherlog"
SUBMIT = "submit_report"
SLOW_DELAY_S = 5.0

# First match wins, in the order of testing.md (Python titles, PIVOT.md).
FOLLOWUP_RULES = (
    ("MODE: FOLLOWUP voice", "followup_voice"),
    ("MODE: FOLLOWUP text", "followup_text"),
)
MARKER_RULES = (
    ("FAKE:LOOP", "loop"),
    ("FAKE:PLAINTEXT", "plaintext"),
    ("FAKE:BADJSON", "badjson"),
    ("FAKE:ERROR401", "error401"),
    ("FAKE:ERROR429", "error429"),
    ("FAKE:SLOW", "slow"),
    ("FAKE:ESCAPE", "escape"),
    ("FAKE:BADEDIT", "badedit"),
    ("FAKE:GHOSTEVIDENCE", "ghost"),
)
TITLE_RULES = (
    ("TypeError", "missing-address"),
    ("ValueError", "bad-config"),
    ("PoolTimeoutError", "pool-exhaustion"),
    ("connection pool exhausted", "pool-exhaustion"),
)
HTTP_ERRORS = {
    "error401": (401, "Incorrect API key"),
    "error429": (429, "Rate limit reached"),
}


class ScriptError(Exception):
    """The script or the fixture files do not match. The API answers HTTP 500."""


def message_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def labeled_value(messages: list[dict], label: str) -> str | None:
    """Value of ``<label>: …`` on its own line in the first user message."""
    start = next((message_text(message) for message in messages if message.get("role") == "user"), "")
    match = re.search(rf"^{re.escape(label)}:[ \t]*(.*?)[ \t]*$", start, re.MULTILINE)
    return match.group(1) if match else None


def select_script(messages: list[dict]) -> str:
    system = next((message_text(message) for message in messages if message.get("role") == "system"), "")
    for prefix, name in FOLLOWUP_RULES:
        if system.startswith(prefix):
            return name
    conversation = "\n".join(message_text(message) for message in messages)
    for marker, name in MARKER_RULES:
        if marker in conversation:
            return name
    title = labeled_value(messages, "Incident") or ""
    for needle, name in TITLE_RULES:
        if needle in title:
            return name
    return "default"


def load_script(name: str) -> dict:
    path = SCRIPTS_DIR / f"{name}.json"
    if not path.is_file():
        path = SCRIPTS_DIR / "default.json"
    return json.loads(path.read_text(encoding="utf-8"))


def forced_submit(body: dict) -> bool:
    choice = body.get("tool_choice")
    if isinstance(choice, dict):
        return choice.get("function", {}).get("name") == SUBMIT
    offered = [tool.get("function", {}).get("name") for tool in body.get("tools") or []]
    return choice == "required" and offered == [SUBMIT]


def env_dir(variable: str) -> Path:
    value = os.environ.get(variable)
    if not value:
        raise ScriptError(f"{variable} is not set")
    return Path(value)


def log_path(log_file: str) -> Path:
    root = "FAKE_DATA_DIR" if log_file.startswith("uploads/") else "FAKE_LOG_DIR"
    return env_dir(root) / log_file


def find_line(path: Path, needle: str) -> tuple[int, str]:
    """1-based line number. Prefer a line equal to ``needle`` ignoring indentation."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").split("\n")
    except OSError as error:
        raise ScriptError(f"cannot read {path.name} while searching for {needle}") from error
    wanted = needle.strip()
    for matches in (lambda line: line.strip() == wanted, lambda line: wanted in line):
        for number, line in enumerate(lines, start=1):
            if wanted and matches(line):
                return number, line.rstrip("\r")
    raise ScriptError(f"line not found in {path.name}: {needle}")


def resolve_report(report: dict, log_file: str | None) -> dict:
    """Replace ``find`` / ``find_in_log`` with line numbers. Returns a new dict."""
    report = deepcopy(report)
    for item in report.get("evidence") or []:
        if "find_in_log" in item:
            needle = item.pop("find_in_log")
            if not log_file:
                raise ScriptError(f"no 'Log file:' line while searching for {needle}")
            number, _line = find_line(log_path(log_file), needle)
            item.update(file=log_file, start_line=number, end_line=number)
        elif "find" in item:
            needle = item.pop("find")
            number, _line = find_line(env_dir("FAKE_SOURCE_DIR") / item["file"], needle)
            item.update(start_line=number, end_line=number)
    for edit in (report.get("fix") or {}).get("edits") or []:
        if "find" in edit:
            needle = edit.pop("find")
            number, line = find_line(env_dir("FAKE_SOURCE_DIR") / edit["path"], needle)
            edit.update(start_line=number, end_line=number)
            edit.setdefault("original", line)
    root_cause = report.get("root_cause") or {}
    if "find" in root_cause:
        needle = root_cause.pop("find")
        number, _line = find_line(env_dir("FAKE_SOURCE_DIR") / root_cause["file"], needle)
        root_cause["line"] = number
    return report


def call_arguments(call: dict, script: dict, log_file: str | None) -> str:
    if "arguments_raw" in call:
        return call["arguments_raw"]
    if call["name"] == SUBMIT and "arguments" not in call:
        if "report" not in script:
            raise ScriptError("script has no report to submit")
        return json.dumps(resolve_report(script["report"], log_file))
    values = {
        key: value.replace("{log_file}", log_file or "") if isinstance(value, str) else value
        for key, value in call.get("arguments", {}).items()
    }
    return json.dumps(values)


def assistant_message(script: dict, body: dict) -> dict:
    messages = body.get("messages") or []
    round_no = sum(1 for message in messages if message.get("role") == "assistant") + 1
    log_file = labeled_value(messages, "Log file")
    rounds = script.get("rounds") or []
    if forced_submit(body) and "report" in script:
        step = {"tool_calls": [{"name": SUBMIT}]}
    elif round_no <= len(rounds):
        step = rounds[round_no - 1]
    elif script.get("repeat_last") and rounds:
        step = rounds[-1]
    else:
        step = {"tool_calls": [{"name": SUBMIT}]}

    if "tool_calls" not in step:
        return {"role": "assistant", "content": step.get("content")}

    tool_calls = []
    for index, call in enumerate(step["tool_calls"]):
        tool_calls.append(
            {
                "id": f"call_{round_no}_{index}",
                "type": "function",
                "function": {"name": call["name"], "arguments": call_arguments(call, script, log_file)},
            }
        )
    return {"role": "assistant", "content": step.get("content"), "tool_calls": tool_calls}


def create_fake_app() -> FastAPI:
    app = FastAPI()
    received: list[dict] = []

    @app.get("/v1/models")
    async def models() -> dict:
        return {
            "object": "list",
            "data": [{"id": MODEL_ID, "object": "model", "created": 0, "owned_by": "sherlog"}],
        }

    @app.post("/v1/chat/completions")
    async def chat_completions(request: Request):
        body = await request.json()
        received.append(body)
        name = select_script(body.get("messages") or [])
        if name in HTTP_ERRORS:
            status, message = HTTP_ERRORS[name]
            return JSONResponse({"error": {"message": message}}, status_code=status)
        if name == "slow":
            await asyncio.sleep(SLOW_DELAY_S)
        try:
            message = assistant_message(load_script(name), body)
        except ScriptError as error:
            return JSONResponse(
                {"error": {"message": f"fake LLM, script '{name}': {error}"}}, status_code=500
            )
        return {
            "id": f"chatcmpl-fake-{len(received)}",
            "object": "chat.completion",
            "created": 0,
            "model": body.get("model") or MODEL_ID,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": "tool_calls" if message.get("tool_calls") else "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    @app.get("/_fake/requests")
    async def list_requests() -> list[dict]:
        return received

    @app.delete("/_fake/requests")
    async def clear_requests() -> dict:
        received.clear()
        return {"ok": True}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Fake LLM for tests")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    uvicorn.run(create_fake_app(), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
