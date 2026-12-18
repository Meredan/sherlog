"""OpenAI-compatible client and the startup reachability check (guides/phase-3.md)."""

from openai import AsyncOpenAI

from sherlog.config import Settings

CHECK_TIMEOUT_S = 5.0


def make_client(settings: Settings) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "missing",
        timeout=settings.llm_timeout_s,
        max_retries=1,
    )


async def check(settings: Settings) -> dict:
    """``configured``, ``model``, ``reachable``, ``model_known``. No network call without a key and a model.

    ``grok_cli`` asks the CLI instead. A failed check does not raise and does not block analyze.
    """
    if settings.llm_backend == "grok_cli":
        from sherlog.agent.grok_backend import check_grok

        return await check_grok(settings)
    result = {
        "configured": settings.llm_configured,
        "model": settings.llm_model,
        "reachable": False,
        "model_known": False,
    }
    if not settings.llm_configured:
        return result
    try:
        async with make_client(settings) as client:
            page = await client.with_options(timeout=CHECK_TIMEOUT_S, max_retries=0).models.list()
        result["model_known"] = any(model.id == settings.llm_model for model in page.data)
        result["reachable"] = True
    except Exception:
        result["reachable"] = False
        result["model_known"] = False
    return result
