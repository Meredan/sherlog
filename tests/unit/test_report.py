"""Gate 4: build_report (plan.md agent loop step 6, data-model.md, guides/phase-4.md)."""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from sherlog.models import Report, ReportIn
from tests.fake_llm.server import load_script, resolve_report

pytestmark = [pytest.mark.p4]

REPO = Path(__file__).resolve().parents[2]
SAMPLES = REPO / "samples" / "logs"
CALC = "pkg/calc.py"
OTHER = "pkg/other.py"
CALC_TEXT = "".join(f"line {number}\n" for number in range(1, 61))
WITHHELD = "diff withheld because it contains a secret, apply the change manually"


def script_payload(name: str, log_file: str | None = None) -> ReportIn:
    return ReportIn.model_validate(resolve_report(load_script(name)["report"], log_file))


def line_of(path: Path, needle: str) -> int:
    lines = path.read_text(encoding="utf-8").split("\n")
    return next(number for number, line in enumerate(lines, 1) if needle in line)


def tree_hashes(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".git" not in path.relative_to(root).parts:
            result[path.relative_to(root).as_posix()] = hashlib.sha1(path.read_bytes()).hexdigest()
    return result


def git(cwd: Path, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess[bytes]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        input=None if stdin is None else stdin.encode("utf-8"),
        capture_output=True,
        timeout=30,
        check=False,
    )


def apply_diff(diff: str, tree: Path) -> None:
    assert git(tree, "init", "-q").returncode == 0
    check = git(tree, "apply", "--check", "-", stdin=diff)
    assert check.returncode == 0, check.stderr.decode() + "\n" + diff
    applied = git(tree, "apply", "-", stdin=diff)
    assert applied.returncode == 0, applied.stderr.decode()


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    (root / "pkg").mkdir(parents=True)
    (root / CALC).write_text(CALC_TEXT, encoding="utf-8")
    (root / OTHER).write_text("other = 1\n", encoding="utf-8")
    (root / "README.md").write_text("# hidden\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "hidden.py").write_text("hidden = True\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("outside-secret\n", encoding="utf-8")
    return root


@pytest.fixture
def settings(settings_tmp, source):
    shutil.copyfile(SAMPLES / "missing-address.log", settings_tmp.log_dir / "missing-address.log")
    return settings_tmp.model_copy(update={"source_dir": source})


def payload(*, evidence=None, edits=None, no_failure=False, file=CALC, confidence="high") -> ReportIn:
    if evidence is None:
        evidence = [cite("source", CALC, 3, 4)]
    return ReportIn.model_validate(
        {
            "summary": "Something broke.",
            "no_failure_found": no_failure,
            "symptom": "HTTP 500.",
            "root_cause": {"description": "Because.", "category": "code", "file": file, "line": 1},
            "evidence": evidence,
            "fix": None if edits is None else {"explanation": "Change it.", "edits": edits},
            "confidence": confidence,
            "confidence_reason": "Read the code.",
            "open_questions": [],
        }
    )


def cite(kind: str, file: str, start: int, end: int, why: str = "Because.") -> dict:
    return {"kind": kind, "file": file, "start_line": start, "end_line": end, "why": why}


def edit(start: int, end: int, original: str, replacement: str, path: str = CALC) -> dict:
    return {
        "path": path,
        "start_line": start,
        "end_line": end,
        "original": original,
        "replacement": replacement,
    }


def build(settings, report_in, *, incomplete=False) -> Report:
    from sherlog.agent.report import build_report
    from sherlog.agent.tools import ToolContext

    return build_report(
        report_in,
        settings=settings,
        ctx=ToolContext(settings),
        model="fake-sherlog",
        duration_ms=1234,
        incomplete=incomplete,
    )


def applied(report: Report, source, tmp_path) -> str:
    assert report.fix and report.fix.diff, report.fix
    target = tmp_path / "apply"
    shutil.copytree(source, target)
    apply_diff(report.fix.diff, target)
    return (target / CALC).read_text(encoding="utf-8")


# --- evidence ---------------------------------------------------------------------------------------------


def test_quote_comes_from_the_real_files_not_from_the_payload(settings, source):
    log_lines = (settings.log_dir / "missing-address.log").read_text(encoding="utf-8").split("\n")
    number = line_of(settings.log_dir / "missing-address.log", "TypeError:")
    anchor = line_of(source / CALC, "line 4")
    raw = payload(
        evidence=[cite("source", CALC, anchor, anchor), cite("log", "missing-address.log", number, number)]
    ).model_dump()
    for item in raw["evidence"]:
        item["quote"] = "invented by the model"
    report = build(settings, ReportIn.model_validate(raw))
    source_quote, log_quote = (item.quote for item in report.evidence)
    assert "line 4" in source_quote
    assert log_lines[number - 1].strip() in log_quote
    assert "invented" not in report.model_dump_json()


def test_quote_covers_exactly_the_cited_lines(settings):
    [item] = build(settings, payload(evidence=[cite("source", CALC, 10, 12)])).evidence
    assert [line.split("| ", 1)[-1] for line in item.quote.strip("\n").split("\n")] == [
        "line 10",
        "line 11",
        "line 12",
    ]


def test_quote_is_at_most_40_lines(settings):
    report = build(settings, payload(evidence=[cite("source", CALC, 1, 60), cite("source", CALC, 2, 2)]))
    assert all(len(item.quote.strip("\n").split("\n")) <= 40 for item in report.evidence)


def test_quote_is_redacted(settings):
    (settings.uploads_dir / "inc_a.log").write_text("ERROR password=hunter2\n", encoding="utf-8")
    report = build(settings, payload(evidence=[cite("log", "uploads/inc_a.log", 1, 1)]))
    assert "[REDACTED]" in report.evidence[0].quote
    assert "hunter2" not in report.model_dump_json()


def test_ghost_evidence_is_dropped(settings_tmp):
    ghost = script_payload("ghost")
    assert len(ghost.evidence) == 2
    report = build(settings_tmp, ghost)
    [item] = report.evidence
    assert item.start_line < 99990
    assert 'return customer["address"]["city"]' in item.quote


@pytest.mark.parametrize(
    "bad",
    [
        cite("source", "../outside.py", 1, 1),
        cite("source", "README.md", 1, 1),
        cite("source", "tests/hidden.py", 1, 1),
        cite("source", "pkg/missing.py", 1, 1),
        cite("source", CALC, 61, 62),
        cite("log", "/etc/hostname", 1, 1),
        cite("log", "missing.log", 1, 1),
    ],
)
def test_unverifiable_evidence_is_dropped(settings, bad):
    report = build(settings, payload(evidence=[bad, cite("source", CALC, 1, 1)]))
    assert [(item.file, item.start_line) for item in report.evidence] == [(CALC, 1)]
    assert "outside-secret" not in report.model_dump_json()
    assert "hidden = True" not in report.model_dump_json()


def test_no_evidence_left_lowers_confidence(settings):
    report = build(settings, payload(evidence=[cite("source", CALC, 99990, 99999)]))
    assert report.evidence == []
    assert report.confidence == "low"
    assert "evidence could not be verified" in report.confidence_reason
    assert "Read the code" in report.confidence_reason


def test_no_failure_found_without_evidence_keeps_confidence(settings):
    report = build(settings, payload(evidence=[], no_failure=True, confidence="medium", file=None))
    assert report.confidence == "medium"
    assert "could not be verified" not in report.confidence_reason


def test_server_fields(settings):
    report = build(settings, payload(), incomplete=True)
    assert (report.model, report.duration_ms, report.incomplete) == ("fake-sherlog", 1234, True)
    assert report.created_at.tzinfo is not None
    assert build(settings, payload()).incomplete is False
    assert report.fix is None


def test_unverifiable_root_cause_file_is_noted(settings):
    report = build(settings, payload(file="pkg/invented.py"))
    assert report.root_cause.file == "pkg/invented.py"
    assert any("root cause file could not be verified" in note for note in report.open_questions)


def test_existing_root_cause_file_has_no_note(settings):
    report = build(settings, payload())
    assert not any("could not be verified" in note for note in report.open_questions)


def test_quote_matches_read_log_when_a_line_contains_u2028(settings):
    """U+2028 stays inside the line, so the quote is the line read_log returned."""
    import json

    from sherlog.agent.tools import ToolContext, dispatch

    (settings.log_dir / "uni.log").write_text("keep\u2028inside\nvisible-target\n", encoding="utf-8")

    async def read():
        result = await dispatch(
            ToolContext(settings),
            "read_log",
            json.dumps({"file": "uni.log", "start_line": 2, "end_line": 2}),
        )
        assert result.ok, result.text
        return result.text

    window = __import__("asyncio").run(read())
    report = build(settings, payload(evidence=[cite("log", "uni.log", 2, 2)]))
    assert "visible-target" in window
    assert "visible-target" in report.evidence[0].quote
    assert "inside" not in report.evidence[0].quote
    assert "inside" not in window


# --- edits and diff ---------------------------------------------------------------------------------------


def test_valid_edit_gives_unified_diff_and_changes_nothing(settings, source, tmp_path):
    before = tree_hashes(source)
    report = build(settings, payload(edits=[edit(3, 3, "line 3", "line three")]))
    assert report.fix.diff.startswith(f"--- a/{CALC}\n")
    assert f"+++ b/{CALC}\n" in report.fix.diff
    assert "\n-line 3\n" in report.fix.diff and "\n+line three\n" in report.fix.diff
    assert tree_hashes(source) == before, "build_report must not modify the source"
    assert applied(report, source, tmp_path) == CALC_TEXT.replace("line 3\n", "line three\n")


def test_wrong_original_is_dropped_with_note(settings):
    report = build(settings, payload(edits=[edit(3, 3, "something else", "x")]))
    assert report.fix.diff is None
    assert report.fix.notes


def test_badedit_script(settings_tmp):
    report = build(settings_tmp, script_payload("badedit"))
    assert report.fix.diff is None
    assert report.fix.notes


def test_two_edits_in_one_file_one_diff_in_file_order(settings, source, tmp_path):
    edits = [edit(50, 50, "line 50", "fifty\nfifty b"), edit(5, 6, "line 5\nline 6", "five")]
    report = build(settings, payload(edits=edits))
    diff = report.fix.diff
    assert diff.count(f"--- a/{CALC}") == 1
    assert diff.index("+five") < diff.index("+fifty")
    expected = CALC_TEXT.replace("line 5\nline 6\n", "five\n").replace("line 50\n", "fifty\nfifty b\n")
    assert applied(report, source, tmp_path) == expected


def test_overlapping_edit_is_dropped_with_note(settings, source, tmp_path):
    edits = [
        edit(10, 12, "line 10\nline 11\nline 12", "first"),
        edit(12, 13, "line 12\nline 13", "second"),
    ]
    report = build(settings, payload(edits=edits))
    assert report.fix.notes
    assert "+second" not in report.fix.diff
    assert applied(report, source, tmp_path) == CALC_TEXT.replace("line 10\nline 11\nline 12\n", "first\n")


def test_one_bad_edit_does_not_drop_the_good_one(settings, source, tmp_path):
    edits = [edit(3, 3, "wrong", "bad"), edit(8, 8, "line 8", "eight")]
    report = build(settings, payload(edits=edits))
    assert report.fix.notes
    assert "+bad" not in report.fix.diff
    assert applied(report, source, tmp_path) == CALC_TEXT.replace("line 8\n", "eight\n")


def test_trailing_whitespace_is_ignored(settings, source, tmp_path):
    (source / CALC).write_text("a  \nb\t\nc\n", encoding="utf-8")
    report = build(settings, payload(evidence=[cite("source", CALC, 1, 1)], edits=[edit(2, 2, "b   ", "B")]))
    assert applied(report, source, tmp_path) == "a  \nB\nc\n"


def test_line_number_prefixes_in_original_are_removed(settings, source, tmp_path):
    original = "     3| line 3\n     4| line 4"
    report = build(settings, payload(edits=[edit(3, 4, original, "merged")]))
    assert applied(report, source, tmp_path) == CALC_TEXT.replace("line 3\nline 4\n", "merged\n")


@pytest.mark.parametrize("content", ["one\ntwo\nthree", "one\ntwo\nthree\n"])
@pytest.mark.parametrize("line, old", [(1, "one"), (3, "three")])
def test_diff_applies_with_and_without_final_newline(settings, source, tmp_path, content, line, old):
    (source / CALC).write_text(content, encoding="utf-8")
    report = build(
        settings, payload(evidence=[cite("source", CALC, 1, 1)], edits=[edit(line, line, old, "changed")])
    )
    result = applied(report, source, tmp_path)
    assert result.rstrip("\n") == content.rstrip("\n").replace(old, "changed")


def test_edits_in_two_files(settings, source, tmp_path):
    edits = [
        edit(3, 3, "line 3", "line three"),
        edit(1, 1, "other = 1", "other = 2", path=OTHER),
    ]
    report = build(settings, payload(edits=edits))
    assert f"--- a/{CALC}" in report.fix.diff
    assert f"--- a/{OTHER}" in report.fix.diff
    assert "line three" in applied(report, source, tmp_path)
    target = tmp_path / "apply"
    assert "other = 2" in (target / OTHER).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "path, original",
    [
        ("../outside.py", "outside-secret"),
        ("/etc/hostname", "x"),
        ("README.md", "# hidden"),
        ("tests/hidden.py", "hidden = True"),
        ("pkg/missing.py", "x"),
    ],
)
def test_edit_with_forbidden_path_is_dropped(settings, path, original):
    report = build(settings, payload(edits=[edit(1, 1, original, "x = 1", path=path)]))
    assert report.fix.diff is None
    assert report.fix.notes
    assert "outside-secret" not in report.model_dump_json()


@pytest.mark.parametrize("start, end", [(0, 0), (5, 4), (60, 61), (99990, 99990)])
def test_edit_outside_the_file_is_dropped(settings, start, end):
    report = build(settings, payload(edits=[edit(start, end, "line 60", "x")]))
    assert report.fix.diff is None
    assert report.fix.notes


def test_carriage_return_newlines_drop_the_edit(settings, source):
    (source / "pkg" / "cr.py").write_bytes(b"alpha\rbeta\r")
    report = build(
        settings,
        payload(
            evidence=[cite("source", CALC, 1, 1)], edits=[edit(1, 1, "alpha", "ALPHA", path="pkg/cr.py")]
        ),
    )
    assert report.fix.diff is None
    assert report.fix.notes


def test_diff_with_a_secret_is_withheld(settings, source):
    (source / "pkg" / "db.properties").write_text(
        "keep = 1\nspring.datasource.password=Sup3rSecret99\nchanged = 2\n",
        encoding="utf-8",
    )
    report = build(
        settings,
        payload(
            evidence=[cite("source", "pkg/db.properties", 1, 1)],
            edits=[edit(3, 3, "changed = 2", "changed = 3", path="pkg/db.properties")],
        ),
    )
    assert report.fix.diff is None
    assert any(WITHHELD in note for note in report.fix.notes)
    assert "Sup3rSecret99" not in report.model_dump_json()


def test_fix_without_edits_has_no_diff(settings):
    report = build(settings, payload(edits=[]))
    assert report.fix.explanation == "Change it."
    assert report.fix.diff is None


def test_edits_without_source_dir_give_no_diff(settings):
    bare = settings.model_copy(update={"source_dir": None})
    report = build(bare, payload(edits=[edit(3, 3, "line 3", "x")]))
    assert report.fix is None or report.fix.diff is None
