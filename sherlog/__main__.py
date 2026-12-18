"""Command line. ``serve`` starts the API. ``analyze`` prints one report as JSON."""

import argparse
import asyncio
import sys
from pathlib import Path

import uvicorn

from sherlog.agent.loop import AnalysisError
from sherlog.config import Settings, get_settings
from sherlog.ingest import create_incident
from sherlog.llm import make_client
from sherlog.main import create_app
from sherlog.models import Incident, Report, Step


def _print_step(step: Step) -> None:
    """One line per finished step. The running half of the pair stays off stderr."""
    if step.status == "running":
        return
    print(
        f"step {step.index}: {step.tool} {step.args_summary} -> {step.status}: {step.result_summary} "
        f"({step.duration_ms} ms)",
        file=sys.stderr,
        flush=True,
    )


async def _investigate(settings: Settings, incident: Incident) -> Report:
    if settings.llm_backend == "grok_cli":
        from sherlog.agent.grok_backend import run_grok_analysis

        return await run_grok_analysis(incident, settings=settings, on_step=_print_step)
    from sherlog.agent.loop import run_analysis

    async with make_client(settings) as client:
        return await run_analysis(incident, settings=settings, client=client, on_step=_print_step)


def _analyze(settings: Settings, log: Path) -> int:
    """Report as JSON on stdout. The incident is not stored."""
    if not log.is_file():
        print(f"log file not found: {log}", file=sys.stderr)
        return 2
    try:
        incident = create_incident(settings, log.read_bytes(), origin="upload")
        report = asyncio.run(_investigate(settings, incident))
    except AnalysisError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:
        print(f"analysis failed: internal error ({type(error).__name__})", file=sys.stderr)
        return 1
    print(report.model_dump_json(indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sherlog")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("serve", help="start the Sherlog web server")
    analyze = subcommands.add_parser("analyze", help="analyze one log file and print the report as JSON")
    analyze.add_argument("log", type=Path, help="log file to investigate")
    analyze.add_argument("--source", metavar="DIR", help="source directory, overrides SOURCE_DIR")
    args = parser.parse_args(argv)

    if args.command == "serve":
        settings = get_settings()
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port)
        return 0
    if args.command == "analyze":
        settings = get_settings()
        if args.source:
            settings = settings.model_copy(update={"source_dir": Path(args.source)})
        return _analyze(settings, args.log)
    return 2


if __name__ == "__main__":
    sys.exit(main())
