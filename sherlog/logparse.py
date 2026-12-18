"""Turn log lines into ``LogEvent``s (data-model.md, PIVOT.md → Log-Parser).

Three entry shapes share one rule: a line matching ``YYYY-MM-DD`` plus a time starts
a new event. Everything else (traceback, ``Stack (most recent call last)``,
``Caused by``, Python chain markers, ``... 42 more``) stays with the event above it.

Each line is clipped to 2 000 characters before the first regex, and the Java frame
pattern is possessive, so a line of ``at a/a/a/...`` cannot stall the server.
"""

import hashlib
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from sherlog.models import LogEvent
from sherlog.redact import redact

TITLE_MAX = 80
MAX_LINE = 2000

LIBRARY_PREFIXES = (
    "java.",
    "jakarta.",
    "org.springframework.",
    "org.apache.",
    "com.zaxxer.",
    "jdk.",
    "sun.",
)

_FLEET_SKIP = frozenset({"fleet/db.py", "fleet/admin.py"})

_ENTRY_START = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
_HEADER = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}(?::?\d{2})?)?)"
    r"\s*(?P<rest>.*)$"
)
_LEVEL = re.compile(r"^(?P<level>TRACE|DEBUG|INFO|WARN|ERROR|FATAL)(?:\s+|$)(?P<rest>.*)$")
# Spring: "<pid> --- [block] [block] logger : message". Logger may contain "[" and "/".
_SPRING = re.compile(r"^\d+\s+---\s+(?:\[[^\]]*\]\s+)*(?P<logger>.*?)\s+:(?:\s(?P<message>.*))?$")
_PY_LOGGER = re.compile(r"^\[(?P<logger>[^\]]*)\](?:\s(?P<message>.*))?$")

# Simple name ends with Error / Exception / Throwable, or is exactly one of those words.
_CLASS = (
    r"(?:[A-Za-z_$][\w$]*\.)*"
    r"(?:[A-Z_$][\w$]*(?:Error|Exception|Throwable)|Exception|Error|Throwable)"
)
_CAUSED_BY = re.compile(rf"^Caused by:\s+(?P<cls>{_CLASS})(?::\s*(?P<message>.*))?$")
_EXC_LINE = re.compile(rf"^(?P<cls>{_CLASS})(?::\s*(?P<message>.*))?$")
_MESSAGE_CLASS = re.compile(rf"(?<![\w$.])(?P<cls>{_CLASS})(?![\w$.])")

_PY_FRAME = re.compile(r'^\s*File "(?P<path>[^"]+)", line \d+, in (?P<func>\S+)\s*$')
# Possessive quantifiers: ``at a/a/a/...`` must fail in linear time.
_JAVA_FRAME = re.compile(r"^\s+at\s+(?:[A-Za-z][\w.@-]*+/{1,2})*+(?P<method>[^\s(]+)(?P<location>\([^)]*\))")

_CHAIN_MARKERS = frozenset(
    {
        "The above exception was the direct cause of the following exception:",
        "During handling of the above exception, another exception occurred:",
    }
)

_LINE_BREAK = re.compile(r"\r\n|\r|\n")
_UUID = re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b")
_HEX = re.compile(r"\b[0-9a-fA-F]{8,}\b")
_DIGITS = re.compile(r"\d+")
_JAVA_LINE_NO = re.compile(r":\d+\)")


def split_lines(text: str) -> list[str]:
    """Split on ``\\r\\n``, ``\\r`` and ``\\n`` only. A break at the end adds no empty line.

    ``U+2028``, ``\\x0c`` and the other separators of ``str.splitlines`` stay inside the line.
    Parser, tools and the report all use this function.
    """
    if text == "":
        return []
    parts = _LINE_BREAK.split(text)
    if parts and parts[-1] == "" and text.endswith(("\n", "\r")):
        parts.pop()
    return parts


def is_entry_start(line: str) -> bool:
    return _ENTRY_START.match(line[:MAX_LINE]) is not None


def _clip(line: str) -> str:
    line = line.rstrip("\r\n")
    if len(line) > MAX_LINE:
        return line[:MAX_LINE]
    return line


def _parse_header(line: str) -> dict:
    header = _HEADER.match(line)
    if not header:
        return {"message": line.strip()}
    fields: dict = {}
    try:
        fields["timestamp"] = datetime.fromisoformat(header["ts"].replace(",", ".", 1))
    except ValueError:
        fields["timestamp"] = None
    rest = header["rest"]
    level = _LEVEL.match(rest)
    if level:
        fields["level"] = level["level"]
        rest = level["rest"]
    spring = _SPRING.match(rest) if rest[:1].isdigit() else None
    if spring:
        fields["logger"] = spring["logger"] or None
        fields["message"] = (spring["message"] or "").strip()
        return fields
    python_logger = _PY_LOGGER.match(rest)
    if python_logger:
        fields["logger"] = python_logger["logger"] or None
        fields["message"] = (python_logger["message"] or "").strip()
        return fields
    fields["message"] = rest.strip()
    return fields


def _chain_marker(line: str) -> bool:
    return line.strip() in _CHAIN_MARKERS


def _exc_in(lines: list[str]) -> re.Match[str] | None:
    found = None
    for line in lines:
        match = _EXC_LINE.match(line.strip())
        if match:
            found = match
    return found


def _exception_class(message: str, stack: list[str]) -> str | None:
    """Python chain: the first block is the cause. Java: the last ``Caused by``."""
    if any(_chain_marker(line) for line in stack):
        first: list[str] = []
        for line in stack:
            if _chain_marker(line):
                break
            first.append(line)
        found = _exc_in(first)
        if found:
            return found["cls"]
    causes = [match for line in stack if (match := _CAUSED_BY.match(line.strip()))]
    if causes:
        return causes[-1]["cls"]
    found = next((match for line in stack if (match := _EXC_LINE.match(line.strip()))), None)
    if found:
        return found["cls"]
    for marker in ("threw exception [", "root cause"):
        position = message.find(marker)
        if position < 0:
            continue
        start = position if marker.endswith("[") else 0
        named = _MESSAGE_CLASS.search(message, start)
        if named:
            return named["cls"]
    return None


def _fleet_frame(path: str, func: str) -> str | None:
    marker = "/fleet/"
    index = path.find(marker)
    if index >= 0:
        relative = path[index + 1 :]
    elif path.startswith("fleet/"):
        relative = path
    else:
        return None
    relative = relative.replace("\\", "/")
    if relative in _FLEET_SKIP:
        return None
    return f"{relative}:{func}"


def _java_frame(stack: list[str], app_package: str) -> str | None:
    frames = [match for line in stack if (match := _JAVA_FRAME.match(line))]
    chosen = None
    if app_package:
        chosen = next((frame for frame in frames if frame["method"].startswith(app_package)), None)
    if chosen is None:
        chosen = next((frame for frame in frames if not frame["method"].startswith(LIBRARY_PREFIXES)), None)
    if chosen is None:
        return None
    return chosen["method"] + chosen["location"]


def _app_frame(stack: list[str], app_package: str) -> str | None:
    """Python: first ``/fleet/`` frame outside ``db.py`` and ``admin.py``. Else the Java rule."""
    python_frames = [match for line in stack if (match := _PY_FRAME.match(line))]
    if python_frames:
        for frame in python_frames:
            chosen = _fleet_frame(frame["path"], frame["func"])
            if chosen:
                return chosen
        return None
    return _java_frame(stack, app_package)


def parse_lines(
    lines: Iterable[str], *, file: str, first_line_no: int = 1, app_package: str = ""
) -> list[LogEvent]:
    """Lines before the first timestamp form one event, without a time or a level."""
    events: list[LogEvent] = []
    head: str | None = None
    stack: list[str] = []
    start = first_line_no

    def flush() -> None:
        if head is None:
            return
        fields = _parse_header(head)
        trace = stack if is_entry_start(head) else [head, *stack]
        events.append(
            LogEvent(
                file=file,
                start_line=start,
                end_line=start + len(stack),
                stack=stack,
                exception_class=_exception_class(fields.get("message", ""), trace),
                app_frame=_app_frame(trace, app_package),
                **fields,
            )
        )

    for number, raw in enumerate(lines, first_line_no):
        line = _clip(raw)
        if head is None and not line.strip():
            continue
        if head is None or is_entry_start(line):
            flush()
            head, stack, start = line, [], number
        else:
            stack.append(line)
    flush()
    return events


def parse_file(path: Path, *, file: str, app_package: str = "") -> list[LogEvent]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_lines(split_lines(text), file=file, app_package=app_package)


def _normalize(message: str) -> str:
    for pattern in (_UUID, _HEX, _DIGITS):
        message = pattern.sub("#", message)
    return message


def fingerprint(event: LogEvent) -> str:
    """SHA-1 of class, frame (no line number) and logger, else of the normalized message.

    Times, ticket numbers and ``conn-<n>`` do not survive: they are not part of the
    class key, and in the message fallback digits, long hex and UUIDs become ``#``.
    """
    if event.exception_class and event.app_frame:
        frame = _JAVA_LINE_NO.sub(")", event.app_frame)
        logger_name = event.logger or ""
        key = f"{event.exception_class}|{frame}|{logger_name}"
    else:
        key = _normalize(event.message)
    return hashlib.sha1(key.encode("utf-8", errors="replace")).hexdigest()


def _exception_message(event: LogEvent) -> str:
    cls = event.exception_class or ""
    for line in event.stack:
        caused = _CAUSED_BY.match(line.strip())
        if caused and caused["cls"] == cls:
            return caused["message"] or ""
        plain = _EXC_LINE.match(line.strip())
        if plain and plain["cls"] == cls:
            return plain["message"] or ""
    if not cls:
        return ""
    for needle in (f"{cls}: ", f"{cls.rsplit('.', 1)[-1]}: "):
        _head, separator, rest = event.message.partition(needle)
        if separator:
            return rest.split("] with root cause")[0].removesuffix("]")
    return ""


def _shorten(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit < 2:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def title_for(event: LogEvent) -> str:
    """``TypeError: …`` in at most 80 characters. Secrets are redacted before the cut."""
    if event.exception_class:
        short_name = event.exception_class.rsplit(".", 1)[-1]
        detail = _exception_message(event).strip()
        title = f"{short_name}: {detail}" if detail else short_name
    else:
        title = event.message or "Log entry"
    title = redact(" ".join(title.split()))
    limit = TITLE_MAX
    short = _shorten(title, limit)
    while redact(short) != short and limit > 1:
        limit -= 1
        short = _shorten(title, limit)
    return short
