"""Read-only log tools: list_log_files, log_overview, search_logs, read_log."""

from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath

from sherlog.agent.tools.common import (
    ToolContext,
    ToolError,
    ToolOutput,
    read_lines,
    read_window,
    search,
    shorten,
)
from sherlog.logparse import is_entry_start, parse_file, parse_lines
from sherlog.models import LogEvent
from sherlog.sandbox import NOT_FOUND, SandboxError, resolve_log

READ_LOG_SPAN = 200
LIST_MAX = 100
TOP_EXCEPTIONS = 10
BEFORE_ERROR = timedelta(minutes=5)
BEFORE_GROUPS = 15
GROUP_LINES = 8
MESSAGE_MAX = 160
LEVELS = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
ERROR_LEVELS = ("ERROR", "FATAL")


def _allowed_names(ctx: ToolContext) -> list[str]:
    if ctx.log_files is not None:
        return [PurePosixPath(name).as_posix() for name in ctx.log_files]
    try:
        entries = sorted(Path(ctx.settings.log_dir).iterdir(), key=lambda path: path.name)
    except OSError:
        return []
    return [path.name for path in entries if not path.name.startswith(".") and path.is_file()]


def _available(ctx: ToolContext) -> list[tuple[str, Path]]:
    """Log files this run may see. Anything the sandbox rejects is left out."""
    files = []
    for name in _allowed_names(ctx):
        try:
            files.append((name, resolve_log(ctx.settings, name)))
        except SandboxError:
            continue
    return files


def _resolve(ctx: ToolContext, file: str) -> tuple[str, Path]:
    path = resolve_log(ctx.settings, file)  # escapes get their own reason, before the allow-list
    name = PurePosixPath(file).as_posix()
    if ctx.log_files is None:
        listed = len(PurePosixPath(name).parts) == 1
    else:
        listed = name in _allowed_names(ctx)
    if not listed:
        raise ToolError(NOT_FOUND)
    return name, path


def _clock(timestamp: datetime | None) -> str:
    return timestamp.isoformat(sep=" ", timespec="milliseconds") if timestamp else "-"


def _span(events: list[LogEvent]) -> str:
    times = [event.timestamp for event in events if event.timestamp]
    return f"{_clock(times[0])} .. {_clock(times[-1])}" if times else "no timestamps"


def list_log_files(ctx: ToolContext) -> ToolOutput:
    files = _available(ctx)
    rows = []
    for name, path in files[:LIST_MAX]:
        count = len(read_lines(path))
        span = _span(parse_file(path, file=name, app_package=ctx.settings.app_package_hint))
        rows.append(f"{name}  {path.stat().st_size} bytes, {count} lines, {span}")
    if len(files) > LIST_MAX:
        rows.append(f"({len(files) - LIST_MAX} more files not shown)")
    summary = f"{len(files)} log file{'s' if len(files) != 1 else ''}"
    return ToolOutput(text="\n".join(rows) or "no log files", summary=summary)


def _before_last_error(events: list[LogEvent]) -> list[str]:
    """WARN and ERROR in the five minutes before the last ERROR, with their line numbers."""
    last = next((i for i in range(len(events) - 1, -1, -1) if events[i].level in ERROR_LEVELS), None)
    if last is None:
        return ["No ERROR in this file."]
    error = events[last]
    head = f"Last ERROR at line {error.start_line}."
    if error.timestamp is None:
        return [head + " It has no timestamp, so the time before it is unknown."]
    end = error.timestamp.replace(tzinfo=None)
    earlier = [
        event
        for event in events[:last]
        if event.level in ("WARN", *ERROR_LEVELS)
        and event.timestamp
        and timedelta(0) <= end - event.timestamp.replace(tzinfo=None) <= BEFORE_ERROR
    ]
    counts = Counter(event.level for event in earlier)
    found = ", ".join(f"{level} {counts[level]}" for level in ("WARN", "ERROR", "FATAL") if counts[level])
    out = [head, f"In the 5 minutes before it: {found or 'no WARN or ERROR'}"]
    groups: dict[tuple[str, str], list[LogEvent]] = {}
    for event in earlier:
        key = "".join("#" if char.isdigit() else char for char in event.message[:MESSAGE_MAX])
        groups.setdefault((event.level or "", key), []).append(event)
    ordered = list(groups.values())
    if len(ordered) > BEFORE_GROUPS:
        out.append(f"  ({len(ordered) - BEFORE_GROUPS} older message groups not shown)")
    for group in ordered[-BEFORE_GROUPS:]:
        numbers = ", ".join(str(event.start_line) for event in group[:GROUP_LINES])
        if len(group) > GROUP_LINES:
            numbers += f", … (last {group[-1].start_line})"
        label = "line" if len(group) == 1 else "lines"
        out.append(f"  {group[0].level} {label} {numbers}: {shorten(group[0].message, MESSAGE_MAX)}")
    return out


def log_overview(ctx: ToolContext, file: str) -> ToolOutput:
    name, path = _resolve(ctx, file)
    events = parse_file(path, file=name, app_package=ctx.settings.app_package_hint)
    levels = Counter(event.level for event in events if event.level)
    exceptions: dict[str, list[int]] = {}
    for event in events:
        if event.exception_class:
            exceptions.setdefault(event.exception_class, []).append(event.start_line)
    out = [
        f"{name}: {len(events)} entries, {_span(events)}",
        "Levels: " + (", ".join(f"{level} {levels[level]}" for level in LEVELS if levels[level]) or "none"),
        "Exceptions (count, first and last line of the log entry):",
    ]
    top = sorted(exceptions.items(), key=lambda item: -len(item[1]))[:TOP_EXCEPTIONS]
    out += [f"  {cls}: {len(at)}x, first line {at[0]}, last line {at[-1]}" for cls, at in top]
    if not top:
        out.append("  none")
    out += _before_last_error(events)
    errors = levels["ERROR"] + levels["FATAL"]
    return ToolOutput(
        text="\n".join(out),
        summary=f"{len(events)} entries, {errors} ERROR, {levels['WARN']} WARN",
    )


def _level_filter(level: str) -> Callable[[], Callable[[str], bool]]:
    """Stack lines keep the level of the entry they belong to."""

    def build() -> Callable[[str], bool]:
        current: str | None = None

        def accepts(line: str) -> bool:
            nonlocal current
            if is_entry_start(line):
                current = parse_lines([line[:500]], file="")[0].level
            return current == level

        return accepts

    return build


async def search_logs(
    ctx: ToolContext,
    pattern: str,
    file: str | None = None,
    level: str | None = None,
    max_results: int = 30,
) -> ToolOutput:
    files = [_resolve(ctx, file)] if file else _available(ctx)
    line_filter = None
    if level:
        wanted = level.strip().upper()
        wanted = "WARN" if wanted == "WARNING" else wanted
        if wanted not in LEVELS:
            raise ToolError(f"invalid level, use one of {', '.join(LEVELS)}")
        line_filter = _level_filter(wanted)
    return await search(files, pattern, max_results, line_filter)


def read_log(ctx: ToolContext, file: str, start_line: int, end_line: int) -> ToolOutput:
    name, path = _resolve(ctx, file)
    return read_window(path, name, start_line, end_line, READ_LOG_SPAN)
