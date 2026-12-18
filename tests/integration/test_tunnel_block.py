"""Gate 3: tunnel block (FR-029). /api/stream is called only as raw ASGI, and only to see the 403."""

import asyncio
import json

import pytest

pytestmark = [pytest.mark.p3]

DETAIL = {"detail": "only the voice API is available through the tunnel"}

TUNNEL_HEADERS = [
    {"X-Forwarded-For": "203.0.113.7"},
    {"Cf-Connecting-Ip": "203.0.113.7"},
    {"Ngrok-Trace-Id": "abc123"},
    {"X-Forwarded-Host": "demo.trycloudflare.com"},
    {"Forwarded": "for=203.0.113.7"},
    {"Cf-Ray": "8f1a2b3c4d5e6f70-VIE"},
]
HEADER_IDS = [next(iter(header)) for header in TUNNEL_HEADERS]


class _NotBlocked(Exception):
    pass


async def _call(app, path: str, headers: dict, method: str = "GET") -> tuple[int, bytes]:
    """Call the app as ASGI. Any status other than 403 aborts at the status line, so a stream cannot hang."""
    status: list[int] = []
    body = bytearray()
    delivered = False

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test")]
        + [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }

    async def receive():
        nonlocal delivered
        if delivered:
            await asyncio.Event().wait()
        delivered = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status.append(message["status"])
            if message["status"] != 403:
                raise _NotBlocked
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))

    try:
        await asyncio.wait_for(app(scope, receive, send), 3)
    except Exception:
        if not status or status[0] == 403:
            raise
    return status[0], bytes(body)


@pytest.mark.parametrize("header", TUNNEL_HEADERS, ids=HEADER_IDS)
@pytest.mark.parametrize("path", ["/", "/api/health", "/api/config", "/api/stream"])
async def test_tunneled_requests_are_blocked(app_client, header, path):
    status, body = await _call(app_client.app, path, header)
    assert status == 403
    assert json.loads(body) == DETAIL


@pytest.mark.parametrize("header", TUNNEL_HEADERS, ids=HEADER_IDS)
async def test_a_voice_path_is_not_blocked(app_client, header):
    response = await app_client.get("/api/voice/latest", headers=header)
    assert response.status_code == 404


async def test_dot_segments_cannot_escape_the_voice_prefix(app_client):
    header = {"X-Forwarded-For": "203.0.113.7"}
    for path in ("/api/voice/../../index.html", "/api/voice/%2e%2e/%2e%2e/index.html"):
        status, body = await _call(app_client.app, path, header)
        assert status == 403, path
        assert json.loads(body) == DETAIL


async def test_without_tunnel_headers_nothing_changes(app_client):
    assert (await app_client.get("/api/health")).status_code == 200
    assert (await app_client.get("/api/config")).status_code == 200
    assert (await app_client.get("/")).status_code == 200


async def test_ordinary_headers_are_not_a_tunnel(app_client):
    headers = {"X-Requested-With": "XMLHttpRequest", "X-Sherlog-Token": "x", "User-Agent": "ngrok-lookalike"}
    assert (await app_client.get("/api/health", headers=headers)).status_code == 200
