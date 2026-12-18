"""Path sandbox for the read-only tools (guides/phase-3.md).

Checks run in this order; the first match wins:

1. empty, whitespace only, or a null byte          -> "invalid path"
2. absolute, a drive letter, or not under the root -> "path outside allowed roots"
3. ``resolve_source`` only: a ``SOURCE_EXCLUDE`` folder -> "path excluded"
4. suffix not allowed                               -> "file type not allowed"
5. missing, or not a regular file                   -> "file not found"

Nothing outside the root is asked whether it exists, so the answer does not reveal that.
"""

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

from sherlog.config import Settings

INVALID_PATH = "invalid path"
OUTSIDE_ROOTS = "path outside allowed roots"
EXCLUDED = "path excluded"
TYPE_NOT_ALLOWED = "file type not allowed"
NOT_FOUND = "file not found"

# agent-tools.md plus the fleet suffixes from PIVOT.md. ``md`` is not allowed.
SOURCE_SUFFIXES: frozenset[str] = frozenset(
    {
        "java",
        "kt",
        "py",
        "js",
        "ts",
        "xml",
        "properties",
        "yml",
        "yaml",
        "json",
        "sql",
        "gradle",
        "toml",
        "txt",
        "cfg",
        "ini",
    }
)

UPLOADS_PREFIX = "uploads"


class SandboxError(Exception):
    """Path rejected. ``str(error)`` is the stable English reason."""


def _check_rel(rel: object) -> str:
    if not isinstance(rel, str) or not rel.strip() or "\x00" in rel:
        raise SandboxError(INVALID_PATH)
    windows = PureWindowsPath(rel)
    if PurePosixPath(rel).is_absolute() or windows.drive or windows.root:
        raise SandboxError(OUTSIDE_ROOTS)
    return rel


def _real(path: Path) -> Path:
    try:
        return path.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise SandboxError(OUTSIDE_ROOTS) from exc


def _contain(root: Path, rel: str) -> tuple[Path, Path]:
    """Resolve ``rel`` under ``root``. A step that leaves the root is rejected."""
    rel = _check_rel(rel)
    real_root = _real(Path(root))
    current = real_root
    for part in PurePosixPath(rel).parts:
        if part in ("", "."):
            continue
        current = current.parent if part == ".." else _real(current / part)
        if not current.is_relative_to(real_root):
            raise SandboxError(OUTSIDE_ROOTS)
    final = _real(real_root / rel)
    if final != current or not final.is_relative_to(real_root):
        raise SandboxError(OUTSIDE_ROOTS)
    return real_root, final


def _suffix_ok(path: Path, allowed: set[str] | frozenset[str] | None) -> bool:
    if allowed is None:
        return True
    normalized = {item.lower().lstrip(".") for item in allowed}
    suffix = path.suffix.lower().lstrip(".")
    return bool(suffix) and suffix in normalized


def _finish(lexical: Path, final: Path, allowed: set[str] | frozenset[str] | None) -> Path:
    if not (_suffix_ok(lexical, allowed) and _suffix_ok(final, allowed)):
        raise SandboxError(TYPE_NOT_ALLOWED)
    try:
        regular = final.is_file()
    except OSError:
        regular = False
    if not regular:
        raise SandboxError(NOT_FOUND)
    return final


def _lexical(real_root: Path, rel: str) -> Path:
    return Path(os.path.normpath(real_root / rel))


def resolve(root: Path, rel: str, *, allowed_suffixes: set[str] | None = None) -> Path:
    """Real path of the regular file ``rel`` under ``root``, or ``SandboxError``."""
    real_root, final = _contain(root, rel)
    return _finish(_lexical(real_root, rel), final, allowed_suffixes)


def resolve_log(settings: Settings, rel: str) -> Path:
    """``uploads/<name>`` lives in ``DATA_DIR/uploads``. Any other log lives in ``LOG_DIR``."""
    _check_rel(rel)
    parts = PurePosixPath(rel).parts
    if parts and parts[0] == UPLOADS_PREFIX:
        rest = "/".join(parts[1:]) or "."
        return resolve(settings.uploads_dir, rest)
    return resolve(settings.log_dir, rel)


def _exclude_prefixes(settings: Settings) -> list[tuple[str, ...]]:
    prefixes: list[tuple[str, ...]] = []
    for entry in settings.source_exclude.split(","):
        cleaned = entry.strip().replace("\\", "/")
        if not cleaned:
            continue
        parts = tuple(part.casefold() for part in PurePosixPath(cleaned).parts if part not in ("", ".", "/"))
        prefixes.append(parts)
    return prefixes


def _under_prefix(rel_parts: tuple[str, ...], prefixes: list[tuple[str, ...]]) -> bool:
    folded = tuple(part.casefold() for part in rel_parts)
    return any(not prefix or folded[: len(prefix)] == prefix for prefix in prefixes)


def is_excluded(settings: Settings, resolved: Path) -> bool:
    """True when ``resolved`` lies under a ``SOURCE_EXCLUDE`` folder, compared part by part.

    Both the normalized path and the real path are checked, so ``agents/../tests`` and a
    symlink cannot step around the list. A path outside ``SOURCE_DIR`` counts as excluded.
    """
    if settings.source_dir is None:
        return True
    try:
        real_root = Path(settings.source_dir).resolve()
        abs_root = Path(os.path.abspath(settings.source_dir))
        given = Path(os.path.normpath(os.path.abspath(resolved)))
        real = Path(resolved).resolve()
    except (OSError, RuntimeError, ValueError):
        return True
    prefixes = _exclude_prefixes(settings)
    checked = False
    for path, base in ((given, real_root), (given, abs_root), (real, real_root)):
        if path.is_relative_to(base):
            checked = True
            if _under_prefix(path.relative_to(base).parts, prefixes):
                return True
    return not checked


def resolve_source(settings: Settings, rel: str) -> Path:
    """Source file under ``SOURCE_DIR``. Allowed suffixes only, never an excluded folder."""
    _check_rel(rel)
    if settings.source_dir is None:
        raise SandboxError(OUTSIDE_ROOTS)
    real_root, final = _contain(settings.source_dir, rel)
    lexical = _lexical(real_root, rel)
    if is_excluded(settings, lexical) or is_excluded(settings, final):
        raise SandboxError(EXCLUDED)
    return _finish(lexical, final, SOURCE_SUFFIXES)
