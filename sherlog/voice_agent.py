"""LiveKit voice agent. Mazed Percept-1 speaks; these tools call Sherlog.

Start with ``uv run python -m sherlog.voice_agent dev``. The HTTP helpers below do not import
LiveKit, so tests can call them with respx. ``livekit.plugins.mazed`` is imported only inside
``entrypoint``, after a job has started.
"""

import json
import logging
import os

import httpx

logger = logging.getLogger(__name__)

INSTRUCTIONS = (
    "You are Sherlog, the on-call engineer for an AI agent fleet. When the call starts, call "
    "get_latest_incident and brief the engineer in under 60 words. Answer questions with ask_sherlog. "
    "If asked, reset the fleet, re-run the analysis or send the patch with the matching tool. If the "
    "user shares their screen, use what you see to point at the report. Never invent details. Keep "
    "answers short."
)

_DEFAULT_URL = "http://127.0.0.1:8000"
_TIMEOUT_S = 20.0
# Mazed truncates tool results around 14 KB. Stay under 2 KB.
_MAX_BYTES = 2047

_VOICE_ENV = {
    "MAZED_API_KEY": "mazed_api_key",
    "MAZED_API_URL": "mazed_api_url",
    "LIVEKIT_URL": "livekit_url",
    "LIVEKIT_API_KEY": "livekit_api_key",
    "LIVEKIT_API_SECRET": "livekit_api_secret",
    "VOICE_TOKEN": "voice_token",
    "SHERLOG_URL": "sherlog_url",
}


class ToolError(Exception):
    """One short sentence the model can say. The plain tools raise this; the agent turns it into LiveKit's."""


def _base_url() -> str:
    value = os.environ.get("SHERLOG_URL", "").strip()
    return (value or _DEFAULT_URL).rstrip("/")


def _limit(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= _MAX_BYTES:
        return text
    note = " …"
    budget = _MAX_BYTES - len(note.encode("utf-8"))
    clipped = encoded[:budget].decode("utf-8", "ignore").rstrip()
    return clipped + note


def _useful(payload: object) -> str:
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, dict):
        return json.dumps(payload, ensure_ascii=False)
    for key in ("spoken_summary", "answer"):
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    url = payload.get("url")
    if isinstance(url, str) and url:
        return f"The patch is ready at {url}."
    if payload.get("ok") is True:
        return f"Done: {payload.get('action', 'request')}."
    if payload.get("ok") is False:
        reason = payload.get("reason")
        return reason if isinstance(reason, str) and reason else "The action did not complete."
    if payload.get("status") == "queued":
        return "The analysis is running again."
    return json.dumps(payload, ensure_ascii=False)


def _failure(status: int) -> ToolError:
    if status == 401:
        return ToolError("Sherlog rejected the voice token.")
    if status == 404:
        return ToolError("Sherlog has nothing for that request.")
    if status == 409:
        return ToolError("Sherlog has no report yet.")
    if status >= 500:
        return ToolError("Sherlog failed to answer.")
    return ToolError("Sherlog could not complete that request.")


async def _call(method: str, path: str, body: dict | None = None) -> str:
    """One request to Sherlog. Timeout 20 s. The string handed back is under 2 KB."""
    headers = {"X-Sherlog-Token": os.environ.get("VOICE_TOKEN", "")}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_S, trust_env=False) as client:
            response = await client.request(method, _base_url() + path, headers=headers, json=body)
    except httpx.TimeoutException:
        raise ToolError("Sherlog did not answer in time.") from None
    except httpx.HTTPError:
        raise ToolError("Sherlog is not reachable.") from None
    if response.status_code >= 400:
        raise _failure(response.status_code)
    try:
        payload: object = response.json()
    except (ValueError, UnicodeError):
        payload = response.text
    return _limit(_useful(payload))


async def get_latest_incident() -> str:
    """Spoken summary of the newest incident that has a report."""
    return await _call("GET", "/api/voice/latest")


async def ask_sherlog(question: str) -> str:
    """Ask Sherlog about the current incident and return the spoken answer."""
    return await _call("POST", "/api/voice/ask", {"question": question, "incident_id": None})


async def reset_fleet() -> str:
    """Reset the agent fleet, the same as the Reset button."""
    return await _call("POST", "/api/voice/action", {"action": "reset_fleet"})


async def rerun_analysis() -> str:
    """Run the analysis of the newest incident again."""
    return await _call("POST", "/api/voice/action", {"action": "rerun"})


async def send_patch() -> str:
    """Return the patch URL. Sherlog does not apply the change."""
    return await _call("POST", "/api/voice/action", {"action": "send_patch"})


def _export_voice_env() -> None:
    """Copy voice settings from the env file into the process so LiveKit and Percept can read them."""
    from sherlog.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    for key, attr in _VOICE_ENV.items():
        value = getattr(settings, attr)
        if value and not os.environ.get(key):
            os.environ[key] = str(value)


async def entrypoint(ctx) -> None:
    """One LiveKit job. Percept hears the room and calls the tools above."""
    from livekit.agents import Agent, AgentSession, function_tool
    from livekit.agents import ToolError as LiveToolError

    fetch_latest = get_latest_incident
    ask = ask_sherlog
    reset = reset_fleet
    rerun = rerun_analysis
    send = send_patch

    async def guard(awaitable):
        try:
            return await awaitable
        except ToolError as error:
            raise LiveToolError(str(error)) from None

    class SherlogAgent(Agent):
        def __init__(self) -> None:
            super().__init__(instructions=INSTRUCTIONS)

        @function_tool()
        async def get_latest_incident(self) -> str:
            """Read the latest incident and return a spoken summary of at most 60 words."""
            return await guard(fetch_latest())

        @function_tool()
        async def ask_sherlog(self, question: str) -> str:
            """Answer the engineer's question from the incident report."""
            return await guard(ask(question))

        @function_tool()
        async def reset_fleet(self) -> str:
            """Reset the agent fleet."""
            return await guard(reset())

        @function_tool()
        async def rerun_analysis(self) -> str:
            """Run the analysis of the newest incident again."""
            return await guard(rerun())

        @function_tool()
        async def send_patch(self) -> str:
            """Hand over the patch URL. Do not claim the code was changed."""
            return await guard(send())

    try:
        await ctx.connect()
    except Exception as error:
        logger.warning("voice agent could not join the room (%s)", type(error).__name__)
        return

    try:
        import livekit.plugins.mazed as mazed
    except ImportError:
        logger.error("livekit.plugins.mazed is not installed")
        return

    agent = SherlogAgent()
    for attempt in (1, 2):
        try:
            session = AgentSession(llm=mazed.realtime.RealtimeModel(voice="sophie"))
            await session.start(agent=agent, room=ctx.room)
            return
        except Exception as error:
            # 401 invalid_api_key and 429 concurrency_limit are logged once. 503 is tried once more.
            # Nothing here reaches the Sherlog server process.
            logger.warning("Percept session failed (%s)", type(error).__name__)
            if attempt == 1 and "503" in str(error):
                continue
            logger.error("voice agent stopped")
            return


def main() -> None:
    from livekit.agents import WorkerOptions, cli

    _export_voice_env()
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))


if __name__ == "__main__":
    main()
