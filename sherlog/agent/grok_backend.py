"""Grok CLI backend (PIVOT.md → LLM über das Grok-Abo).

One workspace per run holds a redacted copy of the incident log and a filtered copy of the
source tree. The model runs as ``grok -p`` with ``streaming-json``. Tool events become
steps. The report JSON goes through ``build_report`` against the real files.

``HOME`` is always ``GROK_HOME``. The child receives only ``PATH``, ``LANG``, ``LC_ALL``,
``TERM``, and ``TZ`` besides that home. ``XDG_*`` is never passed. ``--no-auto-update`` is
not a flag in grok 1.0.112 and is never added. Reads outside the workspace are blocked by
``--sandbox strict`` (the default ``GROK_EXTRA_ARGS``), which is the only profile that did
so in the verification.
"""

import asyncio
import contextlib
import json
import os
import shlex
import shutil
import signal
import time
import uuid
from pathlib import Path

from pydantic import ValidationError

from sherlog.agent import prompts
from sherlog.agent.loop import INVALID_REPORT, TIMED_OUT, AnalysisError
from sherlog.agent.report import build_report
from sherlog.agent.tools.common import ToolContext
from sherlog.config import Settings
from sherlog.llm import CHECK_TIMEOUT_S
from sherlog.logparse import split_lines
from sherlog.models import Incident, Report, ReportIn, Step
from sherlog.redact import redact
from sherlog.sandbox import SandboxError, is_excluded, resolve_log

ARGS_MAX = 120
SUMMARY_MAX = 200
PREVIEW_MAX = 2000
_KILL_GRACE_S = 1.0
_RETRY_PROMPT = "Output only the report JSON now."
_FORCE_PROMPT = "Stop investigating. Output the report JSON now."
_UNREACHABLE = "LLM is not reachable at grok"
# One streaming-json line can carry a whole file. The default StreamReader cap is 64 KiB.
_STDOUT_LIMIT = 16 * 1024 * 1024


def prepare_workspace(settings: Settings, incident: Incident) -> Path:
    """``DATA_DIR/runs/<id>/`` with redacted ``logs/`` and filtered ``src/``."""
    root = Path(settings.data_dir) / "runs" / incident.id
    if root.exists():
        shutil.rmtree(root)
    logs = root / "logs"
    logs.mkdir(parents=True)
    _write_redacted_log(settings, incident, logs)
    if settings.source_dir is not None:
        _copy_source(settings, root / "src")
    return root


def _write_redacted_log(settings: Settings, incident: Incident, logs: Path) -> None:
    try:
        source = resolve_log(settings, incident.log_file)
        text = source.read_text(encoding="utf-8-sig", errors="replace")
    except (SandboxError, OSError, ValueError) as error:
        raise AnalysisError("analysis failed: incident log is not readable") from error
    lines = split_lines(text)
    body = "\n".join(redact(line) for line in lines)
    if text.endswith(("\n", "\r")):
        body += "\n"
    (logs / Path(incident.log_file).name).write_text(body, encoding="utf-8")


def _copy_source(settings: Settings, dest: Path) -> None:
    """Copy ``SOURCE_DIR`` without excluded directories, symlinks, or Markdown."""
    root = Path(settings.source_dir) if settings.source_dir is not None else None
    if root is None or not root.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not is_excluded(settings, current / name)]
        relative = current.relative_to(root)
        for name in filenames:
            if name.lower().endswith(".md"):
                continue
            src = current / name
            if src.is_symlink() or not src.is_file() or is_excluded(settings, src):
                continue
            target = dest / relative / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)


def _analysis_prompt(settings: Settings, incident: Incident) -> str:
    source = settings.source_dir is not None
    rules = prompts.system_prompt(settings.max_steps, source_available=source)
    rules = rules.replace(
        "Finish with submit_report. Do not answer in plain text.",
        "When the investigation is finished, output exactly one JSON object and no other text.",
    )
    log_name = Path(incident.log_file).name
    layout = (
        f"Workspace layout: the incident log is logs/{log_name} (already redacted). "
        "Source files are under src/. In the report, cite the log as "
        f"logs/{log_name} and each source file with the src/ prefix, for example src/agents/scraper.py. "
        "Do not read or write anything outside this workspace, and do not modify the files.\n\n"
        "The report is one JSON object with: summary, no_failure_found, symptom, "
        "root_cause (description, category one of code|config|resource|dependency|data|unknown, file, line), "
        "evidence (kind log|source, file, start_line, end_line, why), "
        "fix (explanation, edits of path, start_line, end_line, original, replacement) or null, "
        "confidence (high|medium|low), confidence_reason, open_questions. "
        "original is the exact current text of those lines, without a line-number prefix."
    )
    return f"{rules}\n\n{layout}\n\n{prompts.start_message(incident, source_available=source)}"


# ``--sandbox strict`` hides files outside the workspace. It does not hide the environment.
_CHILD_ENV_ALLOW = ("PATH", "LANG", "LC_ALL", "TERM", "TZ")


def _child_env(settings: Settings) -> dict[str, str] | None:
    """Environment for a grok child.

    Only ``PATH``, ``LANG``, ``LC_ALL``, ``TERM``, and ``TZ`` are copied.
    ``HOME`` is ``GROK_HOME``. Anything named ``XDG_*`` is dropped.
    """
    home = settings.grok_home.strip()
    if not home:
        return None
    env = {
        key: os.environ[key] for key in _CHILD_ENV_ALLOW if key in os.environ and not key.startswith("XDG_")
    }
    env["HOME"] = home
    for key in [key for key in env if key.startswith("XDG_")]:
        del env[key]
    return env


def _argv(
    settings: Settings,
    prompt: str,
    workspace: Path,
    *,
    session_id: str,
    resume: bool,
    output_format: str,
) -> list[str]:
    argv = [
        settings.grok_bin,
        "-p",
        prompt,
        "--cwd",
        str(workspace),
        "--output-format",
        output_format,
        "--always-approve",
    ]
    if resume:
        argv.extend(["--resume", session_id])
    else:
        argv.extend(["--session-id", session_id])
    if settings.grok_model.strip():
        argv.extend(["-m", settings.grok_model.strip()])
    extra = shlex.split(settings.grok_extra_args)
    if "--no-auto-update" in extra:
        extra = [part for part in extra if part != "--no-auto-update"]
    argv.extend(extra)
    return argv


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _args_summary(raw: object) -> str:
    if isinstance(raw, dict):
        parts = []
        for key, value in raw.items():
            shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            parts.append(f"{key}={shown}")
        text = " ".join(parts)
    elif raw is None:
        text = ""
    else:
        text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    return _short(redact(text), ARGS_MAX)


def _preview_text(event: dict) -> str:
    content = event.get("content")
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict):
                continue
            inner = item.get("content")
            if isinstance(inner, dict) and isinstance(inner.get("text"), str):
                return inner["text"]
            if isinstance(item.get("text"), str):
                return item["text"]
    raw = event.get("rawOutput")
    if isinstance(raw, str):
        return raw
    if raw is None:
        return ""
    try:
        return json.dumps(raw, ensure_ascii=False)[:500]
    except TypeError:
        return str(raw)[:500]


class _Steps:
    """Step indexes keep growing across the resume. The step limit is per process."""

    def __init__(self, on_step, max_steps: int | None) -> None:
        self._on_step = on_step
        self._max_steps = max_steps
        self._next = 1
        self._open: dict[str, tuple[Step, float]] = {}
        self.calls = 0
        self.text_parts: list[str] = []
        self.session_id: str | None = None
        self.stop: str | None = None

    def feed(self, line: str) -> None:
        if self.stop is not None:
            return
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind == "text" and isinstance(event.get("data"), str):
            self.text_parts.append(event["data"])
        elif kind == "tool_call":
            self._open_call(event)
        elif kind == "tool_call_update":
            self._update_call(event)
        elif kind == "end":
            session = event.get("sessionId")
            if isinstance(session, str) and session:
                self.session_id = session
        # thought, usage, available_commands, and anything unknown are ignored

    def _open_call(self, event: dict) -> None:
        call_id = str(event.get("toolCallId") or "")
        if not call_id or call_id in self._open:
            return
        self.calls += 1
        if self._max_steps is not None and self.calls > self._max_steps:
            self.stop = "steps"
            return
        tool = event.get("toolName") or event.get("title") or "tool"
        step = Step(
            index=self._next,
            tool=str(tool),
            args_summary=_args_summary(event.get("rawInput")),
            result_summary="",
            result_preview="",
            status="running",
        )
        self._next += 1
        self._open[call_id] = (step, time.monotonic())
        self._on_step(step)

    def _update_call(self, event: dict) -> None:
        status = event.get("status")
        if status in (None, "pending"):
            return
        call_id = str(event.get("toolCallId") or "")
        open_call = self._open.pop(call_id, None)
        if open_call is None:
            return
        running, started = open_call
        preview = redact(_preview_text(event))[:PREVIEW_MAX]
        finished = running.model_copy(
            update={
                "status": "ok" if status == "completed" else "error",
                "duration_ms": int((time.monotonic() - started) * 1000),
                "result_summary": _short(preview, SUMMARY_MAX),
                "result_preview": preview,
            }
        )
        self._on_step(finished)

    @property
    def text(self) -> str:
        return "".join(self.text_parts)


def _translate(path: str, workspace: Path, incident: Incident) -> str:
    text = path.strip().replace("\\", "/")
    if text.startswith("./"):
        text = text[2:]
    prefixes = []
    for base in (workspace, Path(os.path.abspath(workspace))):
        with contextlib.suppress(OSError):
            prefixes.append(base.resolve().as_posix().rstrip("/") + "/")
        prefixes.append(base.as_posix().rstrip("/") + "/")
    for prefix in prefixes:
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    log_name = Path(incident.log_file).name
    if text == f"logs/{log_name}" or (text.startswith("logs/") and Path(text).name == log_name):
        return incident.log_file
    if text.startswith("src/"):
        return text[4:]
    return text


def _translate_payload(data: dict, workspace: Path, incident: Incident) -> dict:
    root = data.get("root_cause")
    if isinstance(root, dict) and isinstance(root.get("file"), str):
        root["file"] = _translate(root["file"], workspace, incident)
    evidence = data.get("evidence")
    if isinstance(evidence, list):
        for item in evidence:
            if isinstance(item, dict) and isinstance(item.get("file"), str):
                item["file"] = _translate(item["file"], workspace, incident)
    fix = data.get("fix")
    if isinstance(fix, dict) and isinstance(fix.get("edits"), list):
        for edit in fix["edits"]:
            if isinstance(edit, dict) and isinstance(edit.get("path"), str):
                edit["path"] = _translate(edit["path"], workspace, incident)
    return data


def _parse_report(text: str, workspace: Path, incident: Incident) -> ReportIn | None:
    decoder = json.JSONDecoder()
    found: ReportIn | None = None
    index = 0
    while True:
        start = text.find("{", index)
        if start < 0:
            return found
        try:
            data, end = decoder.raw_decode(text[start:])
        except json.JSONDecodeError:
            index = start + 1
            continue
        index = start + end
        if not isinstance(data, dict):
            continue
        try:
            found = ReportIn.model_validate(_translate_payload(data, workspace, incident))
        except ValidationError:
            continue


async def _terminate(proc: asyncio.subprocess.Process) -> None:
    """SIGTERM the process group, then SIGKILL. A process that already exited is reaped quietly."""
    if proc.returncode is not None:
        return
    try:
        await asyncio.wait_for(proc.wait(), 0.1)
    except TimeoutError:
        pass
    else:
        return
    if proc.returncode is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()
        return
    try:
        await asyncio.wait_for(proc.wait(), _KILL_GRACE_S)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError):
            await proc.wait()


async def _spawn(argv: list[str], env: dict[str, str], workspace: Path) -> asyncio.subprocess.Process:
    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(workspace),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=_STDOUT_LIMIT,
        )
    except OSError as error:
        raise AnalysisError(_UNREACHABLE) from error


def _newline_still_pending(error: BaseException) -> bool:
    """Whether ``readline`` left the rest of an over-long line in the pipe.

    When the separator was already buffered, ``readline`` drops that line,
    including the newline, and then raises. Reading more would drop the next
    event. ``Separator is not found`` means the buffer was cleared and the
    remainder is still unread.
    """
    return "not found" in str(error)


async def _discard_until_newline(stream: asyncio.StreamReader, deadline: float) -> str:
    """Drop bytes through the next newline and no further. ``ok``, ``eof``, or ``timeout``."""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout"
        # StreamReader cannot unread. Drop only the buffered prefix, and stop at its newline.
        pending = stream._buffer
        if pending:
            index = pending.find(b"\n")
            take = len(pending) if index < 0 else index + 1
            del pending[:take]
            stream._maybe_resume_transport()
            if index >= 0:
                return "ok"
            continue
        try:
            one = await asyncio.wait_for(stream.read(1), remaining)
        except TimeoutError:
            return "timeout"
        if not one:
            return "eof"
        if one == b"\n":
            return "ok"


async def _read_stream(proc: asyncio.subprocess.Process, steps: _Steps, deadline: float) -> str:
    assert proc.stdout is not None
    while steps.stop is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout"
        try:
            line = await asyncio.wait_for(proc.stdout.readline(), remaining)
        except TimeoutError:
            return "timeout"
        except (ValueError, asyncio.LimitOverrunError) as error:
            # Still past the reader limit: an unknown event, never an internal error.
            if _newline_still_pending(error):
                outcome = await _discard_until_newline(proc.stdout, deadline)
                if outcome != "ok":
                    return outcome
            continue
        if not line:
            return "eof"
        steps.feed(line.decode("utf-8", "replace"))
    return steps.stop or "eof"


async def _invoke(
    settings: Settings,
    workspace: Path,
    prompt: str,
    *,
    session_id: str,
    resume: bool,
    deadline: float,
    max_steps: int | None,
    on_step,
    output_format: str = "streaming-json",
) -> _Steps:
    # Relative --cwd is resolved from the child's working directory. Pass an absolute path.
    workspace = Path(workspace).resolve()
    env = _child_env(settings)
    if env is None:
        raise AnalysisError(_UNREACHABLE)
    argv = _argv(
        settings, prompt, workspace, session_id=session_id, resume=resume, output_format=output_format
    )
    proc = await _spawn(argv, env, workspace)
    steps = _Steps(on_step, max_steps)
    try:
        steps.stop = await _read_stream(proc, steps, deadline)
    finally:
        await _terminate(proc)
    if steps.session_id is None:
        steps.session_id = session_id
    return steps


def _context(settings: Settings, incident: Incident) -> ToolContext:
    log_files = None if incident.origin in ("watch", "replay") else [incident.log_file]
    return ToolContext(settings=settings, log_files=log_files)


def _build(
    payload: ReportIn, settings: Settings, incident: Incident, started: float, *, incomplete: bool
) -> Report:
    model = settings.grok_model.strip() or "grok"
    return build_report(
        payload,
        settings=settings,
        ctx=_context(settings, incident),
        model=model,
        duration_ms=int((time.monotonic() - started) * 1000),
        incomplete=incomplete,
    )


async def run_grok_analysis(incident: Incident, *, settings: Settings, on_step) -> Report:
    """Run one investigation. Limits and the invalid-report retry each allow a single resume."""
    started = time.monotonic()
    workspace = prepare_workspace(settings, incident)
    session_id = str(uuid.uuid4())
    first = await _invoke(
        settings,
        workspace,
        _analysis_prompt(settings, incident),
        session_id=session_id,
        resume=False,
        deadline=started + settings.run_timeout_s,
        max_steps=settings.max_steps,
        on_step=on_step,
    )
    session_id = first.session_id or session_id
    if first.stop in ("timeout", "steps"):
        forced = await _invoke(
            settings,
            workspace,
            _FORCE_PROMPT,
            session_id=session_id,
            resume=True,
            deadline=time.monotonic() + settings.force_finish_extra_s,
            max_steps=None,
            on_step=on_step,
        )
        payload = _parse_report(forced.text, workspace, incident)
        if forced.stop == "timeout" or payload is None:
            raise AnalysisError(TIMED_OUT)
        return _build(payload, settings, incident, started, incomplete=True)

    payload = _parse_report(first.text, workspace, incident)
    if payload is None:
        retry = await _invoke(
            settings,
            workspace,
            _RETRY_PROMPT,
            session_id=session_id,
            resume=True,
            deadline=time.monotonic() + settings.llm_timeout_s,
            max_steps=settings.max_steps,
            on_step=on_step,
        )
        payload = _parse_report(retry.text, workspace, incident)
        if payload is None:
            raise AnalysisError(INVALID_REPORT)
    return _build(payload, settings, incident, started, incomplete=False)


async def grok_followup(settings: Settings, workspace: Path, question: str, *, report_json: str) -> str:
    """One follow-up in the same workspace. Phase 7 calls this. No tools, JSON output."""
    workspace = Path(workspace).resolve()
    prompt = (
        "Answer only from the report, do not use tools.\n\n"
        f"Report:\n{report_json}\n\nQuestion: {redact(question)}"
    )
    env = _child_env(settings)
    if env is None:
        raise AnalysisError(_UNREACHABLE)
    argv = _argv(
        settings,
        prompt,
        workspace,
        session_id=str(uuid.uuid4()),
        resume=False,
        output_format="json",
    )
    proc = await _spawn(argv, env, workspace)
    deadline = time.monotonic() + settings.llm_timeout_s
    try:
        assert proc.stdout is not None
        chunks: list[bytes] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AnalysisError(TIMED_OUT)
            try:
                chunk = await asyncio.wait_for(proc.stdout.read(65536), remaining)
            except TimeoutError as error:
                raise AnalysisError(TIMED_OUT) from error
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        await _terminate(proc)
    return _followup_text(b"".join(chunks).decode("utf-8", "replace"))


def _followup_text(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        parts = []
        for line in text.splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("type") == "text" and isinstance(event.get("data"), str):
                parts.append(event["data"])
        return "".join(parts) if parts else text
    found = _json_text(data)
    return found if found else text


def _json_text(data: object) -> str:
    if isinstance(data, str):
        return data
    if isinstance(data, dict):
        for key in ("text", "result", "message", "output", "content", "data"):
            if key not in data or data[key] in (None, ""):
                continue
            found = _json_text(data[key])
            if found:
                return found
        return ""
    if isinstance(data, list):
        parts = []
        for item in data:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("data"), str):
                parts.append(item["data"])
            else:
                found = _json_text(item)
                if found:
                    parts.append(found)
        return "".join(parts)
    return ""


async def check_grok(settings: Settings) -> dict:
    """``grok version`` then ``grok models``. A failure leaves the pill not reachable and does not raise."""
    result = {
        "configured": bool(settings.grok_bin),
        "model": settings.grok_model.strip() or "grok",
        "reachable": False,
        "model_known": False,
    }
    if not settings.grok_bin or _child_env(settings) is None:
        return result
    code, _output = await _capture(settings, [settings.grok_bin, "version"])
    if code != 0:
        return result
    result["reachable"] = True
    code, output = await _capture(settings, [settings.grok_bin, "models"])
    if code != 0:
        return result
    model = settings.grok_model.strip()
    result["model_known"] = True if not model else model in output
    return result


async def _capture(settings: Settings, argv: list[str]) -> tuple[int, str]:
    env = _child_env(settings)
    if env is None:
        return 1, ""
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
            limit=_STDOUT_LIMIT,
        )
    except OSError:
        return 1, ""
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), CHECK_TIMEOUT_S)
    except TimeoutError:
        await _terminate(proc)
        return 1, ""
    return proc.returncode or 0, out.decode("utf-8", "replace")
