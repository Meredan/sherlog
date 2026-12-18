import logging
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
LOGGER_NAMES = ("fleet.db", "research-agent", "scraper-agent", "support-agent")

_handlers: list[logging.Handler] = []


def log_path() -> Path:
    raw = os.environ.get("FLEET_LOG_FILE", "logs/fleet.log")
    path = Path(raw)
    if not path.is_absolute():
        path = REPO_ROOT / path
    return path


def setup_logging() -> None:
    global _handlers
    logging.addLevelName(logging.WARNING, "WARN")
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)-5s [%(name)s] %(message)s")
    file_handler = logging.FileHandler(path, encoding="utf-8")
    stream_handler = logging.StreamHandler()
    file_handler.setFormatter(formatter)
    stream_handler.setFormatter(formatter)
    for name in LOGGER_NAMES:
        logging.getLogger(name).handlers.clear()
    for handler in _handlers:
        handler.close()
    _handlers = [file_handler, stream_handler]
    for name in LOGGER_NAMES:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        logger.addHandler(file_handler)
        logger.addHandler(stream_handler)
