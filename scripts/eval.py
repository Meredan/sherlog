"""Evaluate the agent on the sample scenarios (testing.md → Eval, FR-024).

Exit 0 when every run passed, 1 when one failed, 2 when the evaluation cannot start.
"""

import argparse
import asyncio
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pydantic import TypeAdapter  # noqa: E402

from sherlog.config import Settings, get_settings  # noqa: E402
from sherlog.logparse import split_lines  # noqa: E402
from sherlog.models import Incident, Report, Scenario, new_incident_id  # noqa: E402

Analyze = Callable[[Scenario], Awaitable[tuple[Report, int]]]

EXCERPT_LEAD = 30
EXCERPT_MAX = 80


@dataclass
class Result:
    scenario_id: str
    run: int
    file: str | None = None
    category: str | None = None
    diff_ok: bool | None = None
    steps: int = 0
    seconds: float = 0.0
    failures: list[str] = field(default_factory=list)
    passed: bool = False


def check_report(report: Report, scenario: Scenario) -> list[str]:
    """Reasons the report fails the scenario. An empty list means it passed."""
    expected = scenario.expected
    cause = report.root_cause
    file = (cause.file if cause else None) or ""
    category = cause.category if cause else None
    failures = []
    if not file.endswith(expected.root_cause_file):
        failures.append(
            f"root_cause.file is {file or None!r}, expected it to end with {expected.root_cause_file!r}"
        )
    if category != expected.category:
        failures.append(f"category is {category!r}, expected {expected.category!r}")
    texts = [
        report.summary,
        cause.description if cause else None,
        report.fix.explanation if report.fix else None,
    ]
    haystack = " ".join(text or "" for text in texts).casefold()
    failures.extend(
        f"{word!r} is not mentioned in summary, root cause or fix explanation"
        for word in expected.must_mention
        if word.casefold() not in haystack
    )
    blamed = expected.must_not_blame
    if blamed and blamed.casefold() in file.casefold():
        failures.append(f"root_cause.file blames {blamed!r}")
    return failures


def check_diff(diff: str, source_dir: Path) -> bool:
    """``git apply --check`` in a temporary copy. ``source_dir`` is not modified."""
    if not diff or not Path(source_dir).is_dir():
        return False
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    with tempfile.TemporaryDirectory(prefix="sherlog-eval-") as tmp:
        copy = Path(tmp) / "source"
        shutil.copytree(
            source_dir, copy, symlinks=False, ignore=shutil.ignore_patterns(".git", "__pycache__")
        )
        subprocess.run(["git", "init", "-q"], cwd=copy, env=env, check=True, capture_output=True)
        applied = subprocess.run(
            ["git", "apply", "--check", "-"],
            cwd=copy,
            env=env,
            input=diff.encode("utf-8", errors="replace"),
            capture_output=True,
        )
    return applied.returncode == 0


async def evaluate(
    scenarios: list[Scenario], analyze: Analyze, *, source_dir: Path, runs: int = 1
) -> list[Result]:
    results = []
    for run in range(1, runs + 1):
        for scenario in scenarios:
            result = Result(scenario_id=scenario.id, run=run)
            started = time.monotonic()
            try:
                report, result.steps = await analyze(scenario)
                result.seconds = time.monotonic() - started
                if report.root_cause:
                    result.file = report.root_cause.file
                    result.category = report.root_cause.category
                result.failures = check_report(report, scenario)
                if report.fix and report.fix.diff:
                    result.diff_ok = check_diff(report.fix.diff, source_dir)
                    if not result.diff_ok:
                        result.failures.append("diff does not apply (git apply --check)")
            except Exception as error:
                result.seconds = result.seconds or time.monotonic() - started
                result.failures.append(f"analysis failed: {type(error).__name__}: {error}")
            result.passed = not result.failures
            results.append(result)
    return results


def _incident_from_sample(scenario: Scenario, settings: Settings) -> Incident:
    """The same shape as an upload (contracts/http-api.md)."""
    import sherlog.logparse as logparse
    from sherlog.redact import redact

    incident_id = new_incident_id()
    log_file = f"uploads/{incident_id}.log"
    target = settings.uploads_dir / f"{incident_id}.log"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ROOT / scenario.sample_log, target)

    lines = split_lines(target.read_text(encoding="utf-8", errors="replace"))
    events = logparse.parse_file(target, file=log_file, app_package=settings.app_package_hint)
    event = next((item for item in events if item.level in ("ERROR", "FATAL")), None)
    if event:
        start = max(1, event.start_line - EXCERPT_LEAD)
        end = min(event.end_line, start + EXCERPT_MAX - 1, len(lines) or 1)
    else:
        start, end = 1, max(1, min(len(lines), EXCERPT_MAX))
    excerpt = redact("\n".join(lines[start - 1 : end]))
    now = datetime.now(UTC)
    return Incident(
        id=incident_id,
        title=redact(logparse.title_for(event)) if event else "Log without errors",
        origin="sample",
        scenario_id=scenario.id,
        fingerprint=logparse.fingerprint(event) if event else hashlib.sha1(excerpt.encode()).hexdigest(),
        status="queued",
        log_file=log_file,
        excerpt=excerpt,
        excerpt_start_line=start,
        excerpt_end_line=end,
        first_seen=now,
        last_seen=now,
    )


def default_analyze(settings: Settings) -> Analyze:
    from sherlog.agent.loop import run_analysis
    from sherlog.llm import make_client

    async def analyze(scenario: Scenario) -> tuple[Report, int]:
        print(f"analyzing {scenario.id} ...", file=sys.stderr, flush=True)
        incident = _incident_from_sample(scenario, settings)
        seen: set[int] = set()
        if settings.llm_backend == "grok_cli":
            from sherlog.agent.grok_backend import run_grok_analysis

            report = await run_grok_analysis(
                incident, settings=settings, on_step=lambda step: seen.add(step.index)
            )
            return report, len(seen)
        client = make_client(settings)
        try:
            report = await run_analysis(
                incident, settings=settings, client=client, on_step=lambda step: seen.add(step.index)
            )
        finally:
            await client.close()
        return report, len(seen)

    return analyze


def _absolute(settings: Settings) -> Settings:
    names = ("source_dir", "samples_dir", "data_dir", "log_dir")
    update = {name: ROOT / getattr(settings, name) for name in names if getattr(settings, name) is not None}
    return settings.model_copy(update=update)


def _printable(value: object, secret: str) -> str:
    text = str(value)
    if secret:
        text = text.replace(secret, "[API KEY]")
    return "".join(char if char.isprintable() else " " for char in text)


def _print_results(results: list[Result], scenario_count: int, runs: int, secret: str) -> None:
    header = ["Scenario", "File", "Category", "Diff", "Steps", "Seconds", "Result"]
    diff_text = {None: "-", True: "ok", False: "broken"}
    rows = [
        [
            _printable(cell, secret)
            for cell in (
                result.scenario_id if runs == 1 else f"{result.scenario_id} #{result.run}",
                result.file or "-",
                result.category or "-",
                diff_text[result.diff_ok],
                result.steps,
                f"{result.seconds:.1f}",
                "PASS" if result.passed else "FAIL",
            )
        ]
        for result in results
    ]
    widths = [max(len(row[index]) for row in [header, *rows]) for index in range(len(header))]
    for row in [header, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip())

    failed = [result for result in results if not result.passed]
    if failed:
        print("\nFailures:")
        for result in failed:
            for reason in result.failures:
                print(_printable(f"  {result.scenario_id} #{result.run}: {reason}", secret))

    passed = sum(result.passed for result in results)
    print(f"\n{passed}/{len(results)} passed")
    if runs > 1:
        full = sum(
            all(result.passed for result in results if result.run == run) for run in range(1, runs + 1)
        )
        print(f"Runs with {scenario_count}/{scenario_count} passed: {full}/{runs}")


def _cannot_run(reason: str, secret: str = "") -> int:
    print(_printable(f"Cannot run the evaluation: {reason}", secret), file=sys.stderr)
    return 2


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def main(argv: list[str] | None = None, *, analyze: Analyze | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=_positive_int, default=1, help="repeat every scenario N times")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return int(stop.code or 0)

    try:
        settings = _absolute(get_settings())
    except Exception as error:
        return _cannot_run(f"invalid configuration ({type(error).__name__}), check .env")
    secret = settings.llm_api_key.strip()

    use_agent = analyze is None
    if use_agent:
        if not settings.llm_configured:
            return _cannot_run("LLM_API_KEY and LLM_MODEL must be set (see .env)")
        try:
            analyze = default_analyze(settings)
        except ImportError as error:
            return _cannot_run(f"the agent is not available yet: {error}", secret)

    scenarios_file = settings.samples_dir / "scenarios.json"
    try:
        scenarios = TypeAdapter(list[Scenario]).validate_json(scenarios_file.read_bytes())
    except (OSError, ValueError) as error:
        return _cannot_run(f"cannot load {scenarios_file}: {error}", secret)
    if not scenarios:
        return _cannot_run(f"no scenarios in {scenarios_file}", secret)

    source_dir = settings.source_dir
    if use_agent:
        if source_dir is None or not source_dir.is_dir():
            return _cannot_run("SOURCE_DIR is not set or not a directory", secret)
        missing = [
            scenario.sample_log for scenario in scenarios if not (ROOT / scenario.sample_log).is_file()
        ]
        if missing:
            return _cannot_run(f"sample logs are missing: {', '.join(missing)}", secret)
        if shutil.which("git") is None:
            return _cannot_run("git is not installed")

    source_dir = source_dir or ROOT / "fleet"
    results = asyncio.run(evaluate(scenarios, analyze, source_dir=source_dir, runs=args.runs))
    _print_results(results, len(scenarios), args.runs, secret)
    return 0 if all(result.passed for result in results) else 1


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main())
