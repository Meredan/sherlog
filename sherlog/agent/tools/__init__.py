"""Tool registry: OpenAI schemas and ``dispatch``. Every tool only reads."""

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from sherlog.agent.tools import logs, source
from sherlog.agent.tools.common import UNTRUSTED_HEADER, ToolContext, ToolError, ToolOutput, clip
from sherlog.models import ReportIn
from sherlog.redact import redact
from sherlog.sandbox import SandboxError

__all__ = ["SUBMIT_REPORT", "ToolContext", "ToolResult", "dispatch", "tool_schemas"]

SUBMIT_REPORT = "submit_report"
ERROR_MAX = 300
SUMMARY_MAX = 200


@dataclass
class ToolResult:
    text: str  # what the model receives: header, redacted, clipped
    summary: str  # short form for Step.result_summary
    ok: bool


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _NoArgs(_Args):
    pass


class _LogOverview(_Args):
    file: str


class _SearchLogs(_Args):
    pattern: str = Field(description="regex, case-insensitive")
    file: str | None = None
    level: str | None = Field(default=None, description="e.g. WARN, ERROR")
    max_results: int | None = Field(default=None, description="default 30, max 100")


class _ReadLog(_Args):
    file: str
    start_line: int
    end_line: int = Field(description="at most 200 lines per call")


class _ListSourceFiles(_Args):
    glob: str | None = Field(default=None, description="e.g. **/*.py")


class _SearchCode(_Args):
    pattern: str = Field(description="regex, case-insensitive")
    glob: str | None = None
    max_results: int | None = Field(default=None, description="default 30, max 100")


class _ReadSource(_Args):
    path: str
    start_line: int | None = None
    end_line: int | None = Field(default=None, description="at most 250 lines per call")


@dataclass(frozen=True)
class _Tool:
    description: str
    args: type[_Args]
    run: Callable[..., ToolOutput]
    needs_source: bool = False


_TOOLS: dict[str, _Tool] = {
    "list_log_files": _Tool(
        "List log files with size, line count and time span.", _NoArgs, logs.list_log_files
    ),
    "log_overview": _Tool(
        "Level counts, top exceptions, and WARN/ERROR lines in the 5 minutes before the last ERROR.",
        _LogOverview,
        logs.log_overview,
    ),
    "search_logs": _Tool(
        "Search log lines. Without file, all visible log files.", _SearchLogs, logs.search_logs
    ),
    "read_log": _Tool("Read numbered lines of a log file.", _ReadLog, logs.read_log),
    "list_source_files": _Tool(
        "List source and config files. Tests and markdown are not included.",
        _ListSourceFiles,
        source.list_source_files,
        True,
    ),
    "search_code": _Tool("Search source and config files.", _SearchCode, source.search_code, True),
    "read_source": _Tool(
        "Read numbered lines of a source or config file.", _ReadSource, source.read_source, True
    ),
}

_DROPPED_KEYS = {
    "title",
    "default",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "pattern",
}


def _clean(node: object, defs: dict) -> object:
    """Inline ``$ref``, drop titles, defaults and numeric constraints, close every object."""
    if isinstance(node, list):
        return [_clean(item, defs) for item in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _clean(defs[node["$ref"].rsplit("/", 1)[-1]], defs)
    out = {}
    for key, value in node.items():
        if key == "properties":
            out[key] = {name: _clean(sub, defs) for name, sub in value.items()}
        elif key not in _DROPPED_KEYS and key != "$defs":
            out[key] = _clean(value, defs)
    if out.get("type") == "object":
        out["additionalProperties"] = False
    return out


def _schema(model: type[BaseModel]) -> dict:
    raw = model.model_json_schema()
    return _clean(raw, raw.get("$defs", {}))


def _parameters(model: type[_Args]) -> dict:
    """An optional argument is left out, so its ``null`` variant is not shown to the model."""
    schema = _schema(model)
    for prop in schema.get("properties", {}).values():
        if variants := prop.pop("anyOf", None):
            chosen = next((item for item in variants if item.get("type") != "null"), variants[0])
            prop.clear()
            prop.update(chosen)
    return schema


def _function(name: str, description: str, parameters: dict) -> dict:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def tool_schemas(ctx: ToolContext) -> list[dict]:
    """OpenAI tool format. Without ``SOURCE_DIR`` the source tools are absent."""
    has_source = ctx.settings.source_dir is not None
    schemas = [
        _function(name, tool.description, _parameters(tool.args))
        for name, tool in _TOOLS.items()
        if has_source or not tool.needs_source
    ]
    schemas.append(_function(SUBMIT_REPORT, "Submit the final report and end the run.", _schema(ReportIn)))
    return schemas


def _error(reason: str) -> ToolResult:
    detail = f"ERROR: {redact(reason)[:ERROR_MAX]}"
    text = clip(f"{UNTRUSTED_HEADER}\n{detail}")
    return ToolResult(text=text, summary=detail[:SUMMARY_MAX], ok=False)


def _finish(output: ToolOutput) -> ToolResult:
    text = clip(f"{UNTRUSTED_HEADER}\n{redact(output.text)}")
    return ToolResult(text=text, summary=redact(output.summary)[:SUMMARY_MAX], ok=True)


def _arguments(tool: _Tool, arguments_json: str) -> dict:
    raw = json.loads(arguments_json) if (arguments_json or "").strip() else {}
    if not isinstance(raw, dict):
        raise ToolError("invalid arguments: arguments must be a JSON object")
    return tool.args.model_validate(raw).model_dump(exclude_none=True)


def _failure(exc: Exception) -> ToolResult:
    if isinstance(exc, json.JSONDecodeError):
        return _error("invalid arguments: not valid JSON")
    if isinstance(exc, ValidationError):
        problems = "; ".join(
            f"{'.'.join(map(str, item['loc'])) or 'arguments'}: {item['msg']}" for item in exc.errors()
        )
        return _error(f"invalid arguments: {problems}")
    if isinstance(exc, ToolError | SandboxError):
        return _error(str(exc))
    if isinstance(exc, OSError):
        return _error("could not read file")
    return _error(f"tool failed ({type(exc).__name__})")


async def dispatch(ctx: ToolContext, name: str, arguments_json: str) -> ToolResult:
    """Run one tool call. ``submit_report`` is handled by the loop and never reaches here."""
    tool = _TOOLS.get(name)
    if tool is None or (tool.needs_source and ctx.settings.source_dir is None):
        return _error(f"unknown tool {name}")
    try:
        kwargs = _arguments(tool, arguments_json)
    except (json.JSONDecodeError, ValidationError, ToolError, SandboxError) as exc:
        return _failure(exc)
    try:
        if asyncio.iscoroutinefunction(tool.run):
            output = await tool.run(ctx, **kwargs)
        else:
            output = await asyncio.to_thread(tool.run, ctx, **kwargs)
        return _finish(output)
    except Exception as exc:
        return _failure(exc)
