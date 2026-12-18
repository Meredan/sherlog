"""Gate 3: llm.make_client and llm.check (guides/phase-3.md)."""

import socket

import pytest

from sherlog.llm import check, make_client
from tests.conftest import free_port

pytestmark = [pytest.mark.p3]


async def test_check_against_the_fake_llm(settings_tmp):
    result = await check(settings_tmp)
    assert result == {"configured": True, "model": "fake-sherlog", "reachable": True, "model_known": True}


async def test_unknown_model_is_reachable_but_not_known(settings_tmp):
    result = await check(settings_tmp.model_copy(update={"llm_model": "does-not-exist"}))
    assert result == {"configured": True, "model": "does-not-exist", "reachable": True, "model_known": False}


@pytest.mark.parametrize("missing", ["llm_api_key", "llm_model"])
async def test_without_a_key_or_model_there_is_no_network_call(settings_tmp, missing):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        url = f"http://127.0.0.1:{listener.getsockname()[1]}/v1"
        result = await check(settings_tmp.model_copy(update={"llm_base_url": url, missing: ""}))
        assert result["configured"] is False
        assert result["reachable"] is False
        assert result["model_known"] is False
        with pytest.raises(BlockingIOError):
            listener.accept()


async def test_an_unreachable_endpoint_does_not_raise(settings_tmp):
    url = f"http://127.0.0.1:{free_port()}/v1"
    result = await check(settings_tmp.model_copy(update={"llm_base_url": url}))
    assert result["configured"] is True
    assert result["reachable"] is False
    assert result["model_known"] is False


async def test_make_client_uses_the_settings(settings_tmp):
    client = make_client(settings_tmp.model_copy(update={"llm_timeout_s": 7}))
    try:
        assert str(client.base_url).rstrip("/") == settings_tmp.llm_base_url.rstrip("/")
        assert client.api_key == "test"
        assert client.timeout == 7 or client.timeout == 7.0
        assert client.max_retries == 1
    finally:
        await client.close()


async def test_make_client_without_a_key_uses_a_placeholder(settings_tmp):
    client = make_client(settings_tmp.model_copy(update={"llm_api_key": ""}))
    try:
        assert client.api_key == "missing"
    finally:
        await client.close()
