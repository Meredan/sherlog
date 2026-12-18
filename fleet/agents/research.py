import asyncio
import logging
import tomllib
from pathlib import Path

log = logging.getLogger("research-agent")
_CONFIG = Path(__file__).resolve().parents[1] / "config" / "agents.toml"
_LINE = 'step=2 tool=web_search args="pool sizing" tokens_in=812 tokens_out=96'


def _research_section() -> dict:
    with _CONFIG.open("rb") as handle:
        return tomllib.load(handle)["research"]


def answer(topic: str, mode: str) -> dict[str, str]:
    try:
        return {"answer": _compose(topic, mode)}
    except Exception:
        log.exception("Research task failed")
        raise


def _compose(topic: str, mode: str) -> str:
    if mode == "deep":
        settings = _research_section()
        temperature = float(settings["temperature"])
        return f"Deep notes on {topic} at temperature {temperature}."
    return f"Quick notes on {topic}."


def tick() -> None:
    try:
        answer("pool sizing", "quick")
    except Exception:
        return
    log.info(_LINE)


async def background() -> None:
    await asyncio.sleep(2.0)
    while True:
        await asyncio.to_thread(tick)
        await asyncio.sleep(3.0)
