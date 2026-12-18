"""Gate 4: step limit, plain text, invalid report, and the run timeout."""

import asyncio
import time
from pathlib import Path

import pytest
from openai import AsyncOpenAI

from tests.integration.test_loop_scenarios import make_incident

pytestmark = [pytest.mark.p4]

REPO = Path(__file__).resolve().parents[2]
LOGS = REPO / "tests" / "fixtures" / "logs"
FORCE = "You have reached the limit. Submit your report now with what you have."
NAMED_SUBMIT = {"type": "function", "function": {"name": "submit_report"}}
# Odd, so the two calls in one loop-script answer cross MAX_STEPS in the middle.
LIMIT_STEPS = 5


def _client(settings) -> AsyncOpenAI:
    """No SDK retries: request counts and the timeout budget stay exact."""
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "missing",
        timeout=30,
        max_retries=0,
    )


async def run(settings, incident):
    from sherlog.agent.loop import run_analysis

    steps = []
    client = _client(settings)
    try:
        report = await run_analysis(
            incident,
            settings=settings,
            client=client,
            on_step=lambda step: steps.append(step.model_copy()),
        )
    finally:
        await client.close()
    return report, steps


def tool_contents(requests: list[dict]) -> list[str]:
    return [
        message.get("content") or ""
        for body in requests
        for message in body["messages"]
        if message.get("role") == "tool"
    ]


async def test_loop_stops_at_max_steps_then_forces_a_report(settings_tmp, fake_llm):
    settings = settings_tmp.model_copy(update={"max_steps": LIMIT_STEPS})
    incident = make_incident(settings, LOGS / "fake-loop.log")
    report, steps = await run(settings, incident)

    running = [step for step in steps if step.status == "running"]
    assert [step.index for step in running] == list(range(1, LIMIT_STEPS + 1))
    assert [step.tool for step in running] == ["search_logs"] * LIMIT_STEPS
    assert [step.status for step in steps if step.status != "running"] == ["ok"] * LIMIT_STEPS
    assert report.incomplete is True
    assert report.no_failure_found is True

    requests = fake_llm.requests()
    forced = requests[-1]
    assert forced["tool_choice"] == NAMED_SUBMIT
    assert any(message.get("content") == FORCE for message in forced["messages"])
    # The call past MAX_STEPS is answered and not executed.
    limit_hits = [text for text in tool_contents(requests) if "step limit reached" in text]
    assert limit_hits == ["ERROR: step limit reached"]
    assert all(step.tool == "search_logs" for step in steps)


async def test_plaintext_gets_one_reminder_then_a_report(settings_tmp, fake_llm):
    incident = make_incident(settings_tmp, LOGS / "fake-plaintext.log")
    report, steps = await run(settings_tmp, incident)

    assert steps == []
    assert report.incomplete is False
    assert report.no_failure_found is True
    requests = fake_llm.requests()
    assert len(requests) == 2
    second = requests[1]["messages"]
    users = [message for message in second if message["role"] == "user"]
    assistants = [message for message in second if message["role"] == "assistant"]
    assert len(users) == 2
    assert "Incident:" in users[0]["content"]
    assert "submit_report" in users[1]["content"]
    assert len(assistants) == 1
    assert assistants[0].get("content") == "I think everything looks fine."
    assert not assistants[0].get("tool_calls")


async def test_invalid_report_is_retried_once_then_accepted(settings_tmp, fake_llm):
    incident = make_incident(settings_tmp, LOGS / "fake-badjson.log")
    report, steps = await run(settings_tmp, incident)

    assert steps == []
    assert report.incomplete is False
    assert report.no_failure_found is True
    requests = fake_llm.requests()
    assert len(requests) == 2
    replies = [message for message in requests[1]["messages"] if message.get("role") == "tool"]
    assert len(replies) == 1
    assert replies[0]["content"].startswith("ERROR: invalid report:")
    assert replies[0]["content"].endswith(", call submit_report again")


async def test_slow_model_times_out_within_the_budget(settings_tmp):
    from sherlog.agent.loop import AnalysisError, run_analysis

    settings = settings_tmp.model_copy(
        update={"llm_timeout_s": 1, "run_timeout_s": 1, "force_finish_extra_s": 1}
    )
    incident = make_incident(settings, LOGS / "fake-slow.log")
    started = time.monotonic()
    client = _client(settings)
    try:
        with pytest.raises(AnalysisError, match="analysis timed out") as caught:
            await asyncio.wait_for(
                run_analysis(incident, settings=settings, client=client, on_step=lambda _step: None),
                timeout=4,
            )
    finally:
        await client.close()
    elapsed = time.monotonic() - started
    message = str(caught.value)
    assert "analysis timed out" in message
    assert "Traceback" not in message
    assert elapsed < 4
    assert elapsed <= settings.run_timeout_s + settings.force_finish_extra_s + 1
