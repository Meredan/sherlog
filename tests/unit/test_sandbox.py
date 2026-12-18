"""Gate 3: sandbox path checks, in the order from guides/phase-3.md."""

from pathlib import Path

import pytest

from sherlog.config import Settings
from sherlog.sandbox import SandboxError, is_excluded, resolve, resolve_log, resolve_source

pytestmark = [pytest.mark.p3]

OUTSIDE = "path outside allowed roots"
EXCLUDED = "path excluded"
NOT_FOUND = "file not found"
BAD_TYPE = "file type not allowed"
INVALID = "invalid path"

BUG_TEST = "tests/test_pool_exhaustion_bug.py"
SERVICE = "agents/scraper.py"


def _write(path: Path, text: str = "x\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def world(tmp_path) -> Settings:
    logs = tmp_path / "logs"
    source = tmp_path / "source"
    data = tmp_path / "data"
    _write(logs / "app.log")
    _write(logs / "archive" / "old.log")
    _write(data / "uploads" / "inc_0123abcd.log")
    _write(data / "incidents.json", "[]")
    _write(tmp_path / "outside" / "secret.log", "secret\n")
    _write(tmp_path / "outside" / "Secret.py", "secret\n")
    _write(tmp_path / "logs-evil" / "x.log")
    for rel in (
        SERVICE,
        BUG_TEST,
        "tools/crm.py",
        "config/agents.toml",
        "notes.txt",
        "tuning.cfg",
        "app.ini",
        "README.md",
        "docs/notes.md",
        "Makefile",
        "app.log",
        ".git/config",
        "__pycache__/mod.pyc",
        ".venv/lib/site.py",
        "testing/helper.py",
    ):
        _write(source / rel)
    (source / "folder.py").mkdir()
    return Settings(
        _env_file=None,
        log_dir=logs,
        data_dir=data,
        source_dir=source,
        source_exclude="tests,__pycache__,.venv,.git",
    )


def _rejects(reason: str, call):
    with pytest.raises(SandboxError) as info:
        call()
    assert str(info.value) == reason


@pytest.mark.parametrize("rel", ["app.log", "archive/old.log"])
def test_log_in_root_and_subfolder(world, rel):
    assert resolve_log(world, rel) == (world.log_dir / rel).resolve()


def test_uploads_prefix_maps_to_the_data_dir(world):
    expected = (world.data_dir / "uploads" / "inc_0123abcd.log").resolve()
    assert resolve_log(world, "uploads/inc_0123abcd.log") == expected


@pytest.mark.parametrize(
    "rel", [SERVICE, "tools/crm.py", "config/agents.toml", "notes.txt", "testing/helper.py"]
)
def test_allowed_source_files(world, rel):
    assert resolve_source(world, rel) == (world.source_dir / rel).resolve()


def test_dotdot_that_stays_inside_is_allowed(world):
    assert resolve_log(world, "archive/../app.log") == (world.log_dir / "app.log").resolve()


def test_symlink_inside_the_root_is_allowed(world):
    (world.log_dir / "current.log").symlink_to(world.log_dir / "app.log")
    assert resolve_log(world, "current.log") == (world.log_dir / "app.log").resolve()


@pytest.mark.parametrize("rel", ["", "   ", "app.log\0", "\0", "app\0.log"])
def test_empty_and_null_byte_are_invalid(world, rel):
    _rejects(INVALID, lambda: resolve(world.log_dir, rel))
    _rejects(INVALID, lambda: resolve_log(world, rel))
    _rejects(INVALID, lambda: resolve_source(world, rel))


@pytest.mark.parametrize(
    "rel",
    [
        "../outside/secret.log",
        "archive/../../outside/secret.log",
        "../outside/does-not-exist.log",
        "../logs-evil/x.log",
        "/etc/passwd",
        "/etc/does-not-exist",
        "C:/Windows/win.ini",
        "C:\\Windows\\win.ini",
    ],
)
def test_paths_outside_the_root_are_rejected_before_existence(world, rel):
    _rejects(OUTSIDE, lambda: resolve_log(world, rel))
    _rejects(OUTSIDE, lambda: resolve(world.log_dir, rel))


def test_an_absolute_path_into_the_root_is_still_rejected(world):
    _rejects(OUTSIDE, lambda: resolve_log(world, str((world.log_dir / "app.log").resolve())))
    _rejects(OUTSIDE, lambda: resolve_source(world, str((world.source_dir / SERVICE).resolve())))


def test_symlink_to_a_file_outside_is_rejected(world, tmp_path):
    (world.log_dir / "link.log").symlink_to(tmp_path / "outside" / "secret.log")
    (world.source_dir / "Link.py").symlink_to(tmp_path / "outside" / "Secret.py")
    _rejects(OUTSIDE, lambda: resolve_log(world, "link.log"))
    _rejects(OUTSIDE, lambda: resolve_source(world, "Link.py"))


def test_symlinked_folder_to_outside_is_rejected(world, tmp_path):
    (world.log_dir / "ext").symlink_to(tmp_path / "outside", target_is_directory=True)
    (world.source_dir / "ext").symlink_to(tmp_path / "outside", target_is_directory=True)
    _rejects(OUTSIDE, lambda: resolve_log(world, "ext/secret.log"))
    _rejects(OUTSIDE, lambda: resolve_source(world, "ext/Secret.py"))
    _rejects(OUTSIDE, lambda: resolve_log(world, "ext/nothing.log"))


@pytest.mark.parametrize("rel", ["uploads/../incidents.json", "uploads/../../outside/secret.log"])
def test_uploads_cannot_be_left(world, rel):
    _rejects(OUTSIDE, lambda: resolve_log(world, rel))


def test_symlink_in_uploads_to_outside_is_rejected(world, tmp_path):
    (world.data_dir / "uploads" / "link.log").symlink_to(tmp_path / "outside" / "secret.log")
    _rejects(OUTSIDE, lambda: resolve_log(world, "uploads/link.log"))


@pytest.mark.parametrize("rel", ["README.md", "docs/notes.md", "Makefile", "app.log", "missing.md"])
def test_disallowed_source_suffixes(world, rel):
    _rejects(BAD_TYPE, lambda: resolve_source(world, rel))


def test_suffix_filter_accepts_a_leading_dot(world):
    _rejects(BAD_TYPE, lambda: resolve(world.source_dir, "README.md", allowed_suffixes={"py", ".py"}))


@pytest.mark.parametrize("rel", ["nothing.log", "archive/nothing.log", "archive", "uploads/nothing.log"])
def test_missing_logs_and_directories_are_not_found(world, rel):
    _rejects(NOT_FOUND, lambda: resolve_log(world, rel))


@pytest.mark.parametrize("rel", ["agents/Nothing.py", "folder.py"])
def test_missing_source_and_a_directory_are_not_found(world, rel):
    _rejects(NOT_FOUND, lambda: resolve_source(world, rel))


@pytest.mark.parametrize(
    "rel",
    [
        BUG_TEST,
        "./" + BUG_TEST,
        "agents/../tests/test_pool_exhaustion_bug.py",
        "tests//test_pool_exhaustion_bug.py",
        ".git/config",
        "__pycache__/mod.pyc",
        ".venv/lib/site.py",
        "tests/DoesNotExist.py",
        "tests/README.md",
    ],
)
def test_excluded_folders_win_over_the_suffix_and_over_missing_files(world, rel):
    _rejects(EXCLUDED, lambda: resolve_source(world, rel))


def test_a_symlink_into_an_excluded_folder_is_blocked(world):
    (world.source_dir / "agents" / "Innocent.py").symlink_to(world.source_dir / BUG_TEST)
    _rejects(EXCLUDED, lambda: resolve_source(world, "agents/Innocent.py"))


def test_source_exclude_is_split_on_commas(world):
    custom = world.model_copy(update={"source_exclude": " testing , docs "})
    _rejects(EXCLUDED, lambda: resolve_source(custom, "testing/helper.py"))
    _rejects(EXCLUDED, lambda: resolve_source(custom, "docs/notes.md"))
    assert resolve_source(custom, BUG_TEST) == (world.source_dir / BUG_TEST).resolve()


def test_is_excluded_compares_path_parts(world):
    root = world.source_dir.resolve()
    assert is_excluded(world, root / BUG_TEST) is True
    assert is_excluded(world, root / SERVICE) is False
    assert is_excluded(world, root / "testing" / "helper.py") is False


def test_no_source_dir_is_outside(world):
    closed = world.model_copy(update={"source_dir": None})
    _rejects(OUTSIDE, lambda: resolve_source(closed, SERVICE))
    assert is_excluded(closed, world.source_dir / SERVICE) is True
