"""Command line. ``python -m sherlog serve`` starts the API."""

import argparse

import uvicorn

from sherlog.config import get_settings
from sherlog.main import create_app


def main() -> None:
    parser = argparse.ArgumentParser(prog="sherlog")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("serve", help="Start the HTTP server")
    args = parser.parse_args()
    if args.command == "serve":
        settings = get_settings()
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
