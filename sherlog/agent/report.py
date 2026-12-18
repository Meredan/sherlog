"""Turn a ``submit_report`` payload into a ``Report``.

Quotes are read from the real files. Every edit is compared with the current file, and the diff is built
here. Paths go through the sandbox again: they come from the model.
"""

import difflib
import re
from datetime import UTC, datetime
from pathlib import Path

from sherlog.agent.tools import ToolContext
from sherlog.config import Settings
from sherlog.logparse import split_lines
from sherlog.models import Edit, Evidence, EvidenceIn, ProposedFix, Report, ReportIn
from sherlog.redact import redact
from sherlog.sandbox import SandboxError, resolve_log, resolve_source

MAX_QUOTE_LINES = 40
NOT_VERIFIED = "evidence could not be verified"
ROOT_CAUSE_UNVERIFIED = "root cause file could not be verified"
SECRET_NOTE = "diff withheld because it contains a secret, apply the change manually"

# Models sometimes copy the "   123| " prefix from a tool result into ``original``.
_LINE_PREFIX = re.compile(r"^\s*\d+\| ?")
# git counts lines at ``\n`` only. A lone ``\r`` is rejected before we get here.
_GIT_LINES = re.compile(r"[^\n]*\n|[^\n]+$")
_LONE_CR = re.compile(r"\r(?!\n)")


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _allowed_log(file: str, ctx: ToolContext) -> str | None:
    """The incident's own log only. A bare file name of that log is accepted too."""
    if ctx.log_files is None or file in ctx.log_files:
        return file
    return next((name for name in ctx.log_files if Path(name).name == file), None)


def _verify_evidence(item: EvidenceIn, settings: Settings, ctx: ToolContext) -> Evidence | None:
    file = _allowed_log(item.file, ctx) if item.kind == "log" else item.file
    if file is None or item.end_line < item.start_line:
        return None
    try:
        path = resolve_log(settings, file) if item.kind == "log" else resolve_source(settings, file)
        lines = split_lines(_read_text(path))
    except (SandboxError, OSError, ValueError):
        return None
    start = item.start_line
    if start < 1 or start > len(lines):
        return None
    end = min(item.end_line, len(lines), start + MAX_QUOTE_LINES - 1)
    quote = redact("\n".join(lines[start - 1 : end]))
    return Evidence(
        kind=item.kind, file=file, start_line=start, end_line=end, quote=quote, why=redact(item.why)
    )


def _clean_original(original: str) -> list[str]:
    return [_LINE_PREFIX.sub("", line, count=1).rstrip() for line in split_lines(original)]


def _relative(settings: Settings, path: Path) -> str:
    root = Path(settings.source_dir).resolve()
    return path.resolve().relative_to(root).as_posix()


def _diff_text(rel: str, old: list[str], new: list[str]) -> str:
    """Unified diff that ``git apply`` accepts, including a file with no final newline."""
    chunks = []
    for line in difflib.unified_diff(old, new, fromfile=f"a/{rel}", tofile=f"b/{rel}", n=3):
        if line.endswith("\n"):
            chunks.append(line)
        else:
            chunks.append(f"{line}\n\\ No newline at end of file\n")
    return "".join(chunks)


def _apply(old: list[str], edits: list[Edit]) -> list[str]:
    new = list(old)
    for edit in sorted(edits, key=lambda item: item.start_line, reverse=True):
        replacement = split_lines(edit.replacement)
        newline = "\r\n" if old and old[0].endswith("\r\n") else "\n"
        replaced = [f"{line}{newline}" for line in replacement]
        touches_last = edit.end_line == len(old)
        if replaced and touches_last and old and not old[-1].endswith(("\n", "\r")):
            replaced[-1] = replaced[-1].rstrip("\r\n")
        new[edit.start_line - 1 : edit.end_line] = replaced
    return new


def _build_fix(edits: list[Edit], settings: Settings) -> tuple[list[Edit], str | None, list[str]]:
    notes: list[str] = []
    # real path -> (relative path, git lines, accepted (number, edit))
    files: dict[Path, tuple[str, list[str], list[tuple[int, Edit]]]] = {}

    for number, edit in enumerate(edits, start=1):
        try:
            path = resolve_source(settings, edit.path)
            with path.open(encoding="utf-8", errors="replace", newline="") as handle:
                text = handle.read()
        except SandboxError as error:
            notes.append(f"edit {number} dropped: {error}")
            continue
        except (OSError, ValueError):
            notes.append(f"edit {number} dropped: file could not be read")
            continue
        if _LONE_CR.search(text):
            notes.append(f"edit {number} dropped: file uses CR line endings")
            continue
        if path not in files:
            files[path] = (_relative(settings, path), _GIT_LINES.findall(text), [])
        _rel, lines, accepted = files[path]
        if edit.start_line < 1 or edit.end_line < edit.start_line or edit.end_line > len(lines):
            notes.append(
                f"edit {number} dropped: lines {edit.start_line}-{edit.end_line} are not in the file"
            )
            continue
        current = [line.rstrip("\r\n").rstrip() for line in lines[edit.start_line - 1 : edit.end_line]]
        if (_clean_original(edit.original) or [""]) != current:
            notes.append(f"edit {number} dropped: original text did not match")
            continue
        cleaned = edit.model_copy(update={"path": files[path][0], "original": "\n".join(current)})
        accepted.append((number, cleaned))

    kept: list[tuple[int, Edit]] = []
    diffs: list[str] = []
    for rel, lines, accepted in files.values():
        chosen: list[tuple[int, Edit]] = []
        ordered = sorted(accepted, key=lambda item: (item[1].start_line, item[0]))
        for number, edit in ordered:
            clash = next(
                (earlier for earlier, kept_edit in chosen if edit.start_line <= kept_edit.end_line), None
            )
            if clash is not None:
                notes.append(f"edit {number} dropped: overlaps edit {clash}")
                continue
            chosen.append((number, edit))
        if not chosen:
            continue
        new_lines = _apply(lines, [edit for _number, edit in chosen])
        diff = _diff_text(rel, lines, new_lines)
        if diff:
            diffs.append(diff)
            kept.extend(chosen)
        else:
            notes.extend(f"edit {number} dropped: it changes nothing" for number, _edit in chosen)

    kept.sort(key=lambda item: item[0])
    kept_edits = [edit for _number, edit in kept]
    diff_text = "".join(diffs) or None
    if diff_text is not None and redact(diff_text) != diff_text:
        notes.append(SECRET_NOTE)
        kept_edits = [
            edit.model_copy(
                update={"original": redact(edit.original), "replacement": redact(edit.replacement)}
            )
            for edit in kept_edits
        ]
        diff_text = None
    return kept_edits, diff_text, [redact(note) for note in notes]


def build_report(
    payload: ReportIn,
    *,
    settings: Settings,
    ctx: ToolContext,
    model: str,
    duration_ms: int,
    incomplete: bool,
) -> Report:
    evidence = [item for raw in payload.evidence if (item := _verify_evidence(raw, settings, ctx))]

    fix = None
    if payload.fix is not None:
        edits, diff, notes = _build_fix(payload.fix.edits, settings) if payload.fix.edits else ([], None, [])
        fix = ProposedFix(explanation=redact(payload.fix.explanation), edits=edits, diff=diff, notes=notes)

    open_questions = [redact(question) for question in payload.open_questions]
    root_cause = payload.root_cause.model_copy(update={"description": redact(payload.root_cause.description)})
    if root_cause.file:
        try:
            resolve_source(settings, root_cause.file)
        except SandboxError:
            open_questions.append(ROOT_CAUSE_UNVERIFIED)

    confidence = payload.confidence
    confidence_reason = redact(payload.confidence_reason).strip()
    if not evidence and not payload.no_failure_found:
        confidence = "low"
        reason = confidence_reason.rstrip(". ")
        confidence_reason = f"{reason}; {NOT_VERIFIED}." if reason else f"{NOT_VERIFIED}."

    return Report(
        summary=redact(payload.summary),
        no_failure_found=payload.no_failure_found,
        symptom=redact(payload.symptom),
        root_cause=root_cause,
        evidence=evidence,
        fix=fix,
        confidence=confidence,
        confidence_reason=confidence_reason,
        open_questions=open_questions,
        incomplete=incomplete,
        model=model,
        duration_ms=duration_ms,
        created_at=datetime.now(UTC),
    )
