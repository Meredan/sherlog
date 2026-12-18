"""Gate 4: LLM failures become one readable AnalysisError line."""

from pathlib import Path

import pytest
from openai import AsyncOpenAI

from tests.conftest import free_port
from tests.integration.test_loop_scenarios import make_incident

pytestmark = [pytest.mark.p4]

LOGS = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "logs"
KEY = "sk-sherlog-test-secret"


def _client(settings) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "missing",
        timeout=10,
        max_retries=0,
    )


async def _fail(settings, incident):
    from sherlog.agent.loop import AnalysisError, run_analysis

    client = _client(settings)
    try:
        with pytest.raises(AnalysisError) as caught:
            await run_analysis(incident, settings=settings, client=client, on_step=lambda _step: None)
    finally:
        await client.close()
    message = str(caught.value)
    assert "Traceback" not in message
    assert settings.llm_api_key not in message
    assert "\n" not in message
    return message


async def test_rejected_api_key(settings_tmp):
    settings = settings_tmp.model_copy(update={"llm_api_key": KEY})
    incident = make_incident(settings, LOGS / "fake-error401.log")
    message = await _fail(settings, incident)
    assert message == "LLM rejected the API key"


async def test_rate_limit(settings_tmp):
    settings = settings_tmp.model_copy(update={"llm_api_key": KEY})
    incident = make_incident(settings, LOGS / "fake-error429.log")
    message = await _fail(settings, incident)
    assert message == "LLM rate limit reached, try again in a minute"


async def test_llm_not_reachable(settings_tmp):
    settings = settings_tmp.model_copy(
        update={"llm_api_key": KEY, "llm_base_url": f"http://127.0.0.1:{free_port()}/v1"}
    )
    incident = make_incident(settings, LOGS / "fake-loop.log")
    message = await _fail(settings, incident)
    assert message == f"LLM is not reachable at {settings.llm_base_url}"
