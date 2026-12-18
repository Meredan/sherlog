"""Read-only source tools: list_source_files, search_code, read_source.

Every path goes through ``resolve_source``. ``SOURCE_EXCLUDE`` (the fleet's tests) and the
suffix list (no ``md``) apply to listing, search and reading.
"""

import os
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from sherlog.agent.tools.common import ToolContext, ToolError, ToolOutput, read_window, search
from sherlog.sandbox import SOURCE_SUFFIXES, SandboxError, is_excluded, resolve_source

READ_SOURCE_SPAN = 250
LIST_MAX = 300
GLOB_MAX = 200
GLOB_WILDCARDS_MAX = 10

_GLOB_TOKEN = re.compile(r"(\*\*/|\*\*|\*|\?)")
_GLOB_REGEX = {"**/": "(?:[^/]*/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}


def _glob_matcher(glob: str | None):
    """``*`` stays in one folder. ``**`` crosses folders. A glob without ``/`` matches the file name."""
    if not glob or glob in ("*", "**", "**/*"):
        return lambda rel: True
    glob = re.sub(r"\*{3,}", "**", glob.removeprefix("./"))
    glob = re.sub(r"(?:\*\*/){2,}", "**/", glob)
    parts = _GLOB_TOKEN.split(glob)
    if len(glob) > GLOB_MAX or len(parts) // 2 > GLOB_WILDCARDS_MAX:
        raise ToolError("invalid glob, simplify it")
    regex = re.compile("".join(_GLOB_REGEX.get(part) or re.escape(part) for part in parts))
    if "/" not in glob:
        return lambda rel: regex.fullmatch(PurePosixPath(rel).name) is not None
    return lambda rel: regex.fullmatch(rel) is not None


def _source_files(ctx: ToolContext, glob: str | None) -> Iterator[tuple[str, Path]]:
    """Readable source files matching ``glob``, as ``(relative path, real path)``, sorted."""
    matches = _glob_matcher(glob)
    if ctx.settings.source_dir is None:
        raise ToolError("no source code available")
    root = Path(ctx.settings.source_dir)
    names: list[str] = []
    for folder, dirs, files in os.walk(root):
        base = Path(folder)
        dirs[:] = [name for name in dirs if not is_excluded(ctx.settings, base / name)]
        for file in files:
            if Path(file).suffix.lower().lstrip(".") not in SOURCE_SUFFIXES:
                continue
            names.append((base / file).relative_to(root).as_posix())
    for rel in sorted(names):
        if not matches(rel):
            continue
        try:
            yield rel, resolve_source(ctx.settings, rel)
        except SandboxError:
            continue


def list_source_files(ctx: ToolContext, glob: str | None = None) -> ToolOutput:
    found = [rel for rel, _path in _source_files(ctx, glob)]
    shown = found[:LIST_MAX]
    if len(found) > LIST_MAX:
        shown.append(f"({len(found) - LIST_MAX} more files not shown, use a glob)")
    summary = f"{len(found)} file{'s' if len(found) != 1 else ''}"
    return ToolOutput(text="\n".join(shown) or "no files", summary=summary)


async def search_code(
    ctx: ToolContext, pattern: str, glob: str | None = None, max_results: int = 30
) -> ToolOutput:
    return await search(_source_files(ctx, glob), pattern, max_results)


def read_source(ctx: ToolContext, path: str, start_line: int = 1, end_line: int | None = None) -> ToolOutput:
    resolved = resolve_source(ctx.settings, path)
    return read_window(resolved, path, start_line, end_line, READ_SOURCE_SPAN)
