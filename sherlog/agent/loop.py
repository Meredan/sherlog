"""The bounded tool loop (plan.md → Agenten-Schleife, guides/phase-4.md).

At most ``MAX_STEPS`` executed tool calls and ``RUN_TIMEOUT_S`` seconds. Either limit allows exactly one
forced ``submit_report``, which may use ``FORCE_FINISH_EXTRA_S`` on top. A run therefore never lasts longer
than ``RUN_TIMEOUT_S + FORCE_FINISH_EXTRA_S``. Failures leave as ``AnalysisError`` with a short English
message and no traceback.
"""

import asyncio
import json
import time
from collections.abc import Callable
from typing import Any

import openai
from openai import AsyncOpenAI
from pydantic import ValidationError

from sherlog.agent import prompts
from sherlog.agent.report import build_report
from sherlog.agent.tools import SUBMIT_REPORT, ToolContext, ToolResult, dispatch, tool_schemas
from sherlog.agent.tools.common import UNTRUSTED_HEADER
from sherlog.config import Settings
from sherlog.models import Incident, Report, ReportIn, Step
from sherlog.redact import redact

ARGS_SUMMARY_MAX = 120
RESULT_SUMMARY_MAX = 200
PREVIEW_MAX = 2000
ERROR_DETAIL_MAX = 120

STEP_LIMIT_REACHED = "ERROR: step limit reached"
NOT_EXECUTED = "ERROR: not executed, submit_report was called in the same answer"
TIMED_OUT = "analysis timed out"
INVALID_REPORT = "the model returned an invalid report"


class AnalysisError(Exception):
    """``str(error)`` is the readable English message stored on ``incident.error``."""


class _Timeout(Exception):
    pass


class _Rejected(Exception):
    """HTTP 400, used to notice a provider that rejects a named ``tool_choice``."""

    def __init__(self, error: openai.BadRequestError):
        super().__init__(str(error))
        self.error = error


def _short(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _args_summary(arguments: str) -> str:
    try:
        values = json.loads(arguments) if arguments.strip() else {}
    except (json.JSONDecodeError, AttributeError):
        values = None
    if isinstance(values, dict):
        parts = []
        for key, value in values.items():
            if isinstance(value, str) and (
                not value or any(char.isspace() for char in value) or key == "pattern"
            ):
                parts.append(f"{key}={json.dumps(value, ensure_ascii=False)}")
            else:
                shown = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                parts.append(f"{key}={shown}")
        text = " ".join(parts)
    else:
        text = str(arguments)
    return _short(redact(text), ARGS_SUMMARY_MAX)


def _preview(text: str) -> str:
    lines = text.split("\n", 1)
    body = lines[1] if lines[0] == UNTRUSTED_HEADER and len(lines) > 1 else text
    return redact(body)[:PREVIEW_MAX]


def _arguments(call: Any) -> str:
    raw = call.function.arguments
    if raw is None:
        return ""
    return raw if isinstance(raw, str) else json.dumps(raw)


def _assistant_message(message: Any, calls: list[tuple[str, str, str]]) -> dict:
    """The assistant turn sent back unchanged. Extra fields such as reasoning stay behind."""
    return {
        "role": "assistant",
        "content": message.content,
        "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}
            for call_id, name, arguments in calls
        ],
    }


def _tool_message(call_id: str, text: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": text}


def _parse_report(arguments: str) -> tuple[ReportIn | None, str]:
    try:
        data = json.loads(arguments)
    except (json.JSONDecodeError, TypeError):
        return None, "arguments are not valid JSON"
    if not isinstance(data, dict):
        return None, "arguments must be a JSON object"
    try:
        return ReportIn.model_validate(data), ""
    except ValidationError as error:
        problems = [
            f"{'.'.join(map(str, item['loc'])) or 'report'}: {item['msg']}" for item in error.errors()[:5]
        ]
        return None, "; ".join(problems)


def _llm_error(error: openai.OpenAIError, settings: Settings) -> AnalysisError:
    if isinstance(error, openai.AuthenticationError | openai.PermissionDeniedError):
        return AnalysisError("LLM rejected the API key")
    if isinstance(error, openai.RateLimitError):
        return AnalysisError("LLM rate limit reached, try again in a minute")
    if isinstance(error, openai.APIConnectionError):
        return AnalysisError(f"LLM is not reachable at {settings.llm_base_url}")
    if isinstance(error, openai.APIStatusError):
        detail = getattr(error, "message", "") or ""
        text = f"HTTP {error.status_code}" + (f" {detail}" if detail else "")
    else:
        text = type(error).__name__
    if settings.llm_api_key:
        text = text.replace(settings.llm_api_key, "[REDACTED]")
    return AnalysisError(f"LLM error: {_short(redact(text), ERROR_DETAIL_MAX)}")


class _Run:
    def __init__(
        self, incident: Incident, settings: Settings, client: AsyncOpenAI, on_step: Callable[[Step], None]
    ):
        self.settings = settings
        self.client = client
        self.on_step = on_step
        log_files = None if incident.origin in ("watch", "replay") else [incident.log_file]
        self.ctx = ToolContext(settings=settings, log_files=log_files)
        self.tools = tool_schemas(self.ctx)
        self.submit_only = [tool for tool in self.tools if tool["function"]["name"] == SUBMIT_REPORT]
        source = settings.source_dir is not None
        self.messages: list[dict] = [
            {"role": "system", "content": prompts.system_prompt(settings.max_steps, source_available=source)},
            {"role": "user", "content": prompts.start_message(incident, source_available=source)},
        ]
        self.started = time.monotonic()
        self.deadline = self.started + settings.run_timeout_s
        self.steps = 0
        self.reminded = False
        self.retried_report = False
        self.named_choice_rejected = False

    async def _create(self, *, tools: list[dict], tool_choice: Any, timeout: float) -> Any:
        if timeout <= 0:
            raise _Timeout
        try:
            response = await asyncio.wait_for(
                self.client.chat.completions.create(
                    model=self.settings.llm_model,
                    messages=self.messages,
                    tools=tools,
                    tool_choice=tool_choice,
                ),
                timeout,
            )
        except (TimeoutError, openai.APITimeoutError) as error:
            raise _Timeout from error
        except openai.BadRequestError as error:
            raise _Rejected(error) from error
        except openai.OpenAIError as error:
            raise _llm_error(error, self.settings) from error
        if not response.choices:
            raise AnalysisError("LLM error: empty answer")
        return response.choices[0].message

    async def _ask(self) -> Any:
        """A normal round. A timeout here means the run is over, or the model hung past its own limit."""
        remaining = self.deadline - time.monotonic()
        try:
            return await self._create(
                tools=self.tools,
                tool_choice="auto",
                timeout=min(self.settings.llm_timeout_s, remaining),
            )
        except _Rejected as rejected:
            raise _llm_error(rejected.error, self.settings) from rejected
        except _Timeout:
            if remaining <= self.settings.llm_timeout_s:
                return None
            limit = self.settings.llm_timeout_s
            raise AnalysisError(f"{TIMED_OUT} (the LLM did not answer within {limit:g} s)") from None

    async def _ask_forced(self, deadline: float) -> Any:
        named = {"type": "function", "function": {"name": SUBMIT_REPORT}}
        timeout = min(self.settings.llm_timeout_s, deadline - time.monotonic())
        if not self.named_choice_rejected:
            try:
                return await self._create(tools=self.tools, tool_choice=named, timeout=timeout)
            except _Rejected:
                self.named_choice_rejected = True
            timeout = min(self.settings.llm_timeout_s, deadline - time.monotonic())
        try:
            return await self._create(tools=self.submit_only, tool_choice="required", timeout=timeout)
        except _Rejected as rejected:
            raise _llm_error(rejected.error, self.settings) from rejected

    async def _execute(self, name: str, arguments: str) -> str:
        self.steps += 1
        running = Step(
            index=self.steps,
            tool=name,
            args_summary=_args_summary(arguments),
            result_summary="",
            result_preview="",
            status="running",
        )
        self.on_step(running)
        began = time.monotonic()
        try:
            result = await dispatch(self.ctx, name, arguments)
        except Exception as error:
            text = f"ERROR: tool failed ({type(error).__name__})"
            result = ToolResult(text=text, summary=text, ok=False)
        finished = running.model_copy(
            update={
                "status": "ok" if result.ok else "error",
                "duration_ms": int((time.monotonic() - began) * 1000),
                "result_summary": _short(redact(result.summary), RESULT_SUMMARY_MAX),
                "result_preview": _preview(result.text),
            }
        )
        self.on_step(finished)
        return result.text

    def _report(self, payload: ReportIn, *, incomplete: bool) -> Report:
        return build_report(
            payload,
            settings=self.settings,
            ctx=self.ctx,
            model=self.settings.llm_model,
            duration_ms=int((time.monotonic() - self.started) * 1000),
            incomplete=incomplete,
        )

    def _calls(self, message: Any) -> list[tuple[str, str, str]]:
        calls = []
        for number, call in enumerate(message.tool_calls or [], start=1):
            call_id = call.id or f"call_{len(self.messages)}_{number}"
            calls.append((call_id, call.function.name or "", _arguments(call)))
        return calls

    def _reject_report(
        self, message: Any, calls: list[tuple[str, str, str]], submit_id: str, reason: str
    ) -> None:
        self.messages.append(_assistant_message(message, calls))
        for call_id, _name, _arguments in calls:
            text = (
                f"ERROR: invalid report: {reason}, call submit_report again"
                if call_id == submit_id
                else NOT_EXECUTED
            )
            self.messages.append(_tool_message(call_id, text))

    async def run(self) -> Report:
        while True:
            if self.steps >= self.settings.max_steps or time.monotonic() >= self.deadline:
                return await self._force(limit=True)
            message = await self._ask()
            if message is None:
                return await self._force(limit=True)

            calls = self._calls(message)
            if not calls:
                self.messages.append({"role": "assistant", "content": message.content or ""})
                if self.reminded:
                    return await self._force(limit=False)
                self.reminded = True
                self.messages.append({"role": "user", "content": prompts.REMINDER})
                continue

            submit = next((call for call in calls if call[1] == SUBMIT_REPORT), None)
            if submit is not None:
                payload, reason = _parse_report(submit[2])
                if payload is not None:
                    return self._report(payload, incomplete=False)
                if self.retried_report:
                    raise AnalysisError(INVALID_REPORT)
                self.retried_report = True
                self._reject_report(message, calls, submit[0], reason)
                continue

            self.messages.append(_assistant_message(message, calls))
            for call_id, name, arguments in calls:
                if self.steps >= self.settings.max_steps:
                    text = STEP_LIMIT_REACHED
                else:
                    text = await self._execute(name, arguments)
                self.messages.append(_tool_message(call_id, text))

    async def _force(self, *, limit: bool) -> Report:
        """The one forced ``submit_report``. ``limit`` marks the report incomplete."""
        timed_out = time.monotonic() >= self.deadline
        deadline = self.deadline + self.settings.force_finish_extra_s
        self.messages.append({"role": "user", "content": prompts.FORCE_FINISH})
        attempts = 1 if (timed_out or self.retried_report) else 2
        for attempt in range(1, attempts + 1):
            try:
                message = await self._ask_forced(deadline)
            except _Timeout:
                raise AnalysisError(TIMED_OUT) from None
            calls = self._calls(message)
            submit = next((call for call in calls if call[1] == SUBMIT_REPORT), None)
            if submit is None:
                reason = "no submit_report call"
            else:
                payload, reason = _parse_report(submit[2])
                if payload is not None:
                    return self._report(payload, incomplete=limit)
            if attempt < attempts:
                self.retried_report = True
                if submit is None:
                    self.messages.append({"role": "assistant", "content": message.content or ""})
                    self.messages.append({"role": "user", "content": prompts.FORCE_FINISH})
                else:
                    self._reject_report(message, calls, submit[0], reason)
        raise AnalysisError(TIMED_OUT if timed_out else INVALID_REPORT)


async def run_analysis(
    incident: Incident, *, settings: Settings, client: AsyncOpenAI, on_step: Callable[[Step], None]
) -> Report:
    """Investigate one incident. Raises ``AnalysisError`` with a readable message."""
    return await _Run(incident, settings, client, on_step).run()
