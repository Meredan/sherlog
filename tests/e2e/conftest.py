"""E2E harness: each test gets a fresh fake LLM and a fresh Sherlog (guides/phase-5.md)."""

import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import Page, expect

from tests.conftest import REPO, free_port


@dataclass
class Running:
    base_url: str
    fake_url: str
    log_dir: Path
    data_dir: Path


def _wait_http(url: str, proc: subprocess.Popen, log: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early ({proc.returncode}):\n{log.read_text()}")
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise RuntimeError(f"no answer from {url} within {timeout}s:\n{log.read_text()}")


@pytest.fixture
def start_sherlog(tmp_path):
    procs: list[subprocess.Popen] = []

    def spawn(name: str, args: list[str], env: dict[str, str]) -> tuple[subprocess.Popen, Path]:
        log = tmp_path / f"{name}-{len(procs)}.out"
        proc = subprocess.Popen(
            [sys.executable, *args], cwd=REPO, env=env, stdout=log.open("w"), stderr=subprocess.STDOUT
        )
        procs.append(proc)
        return proc, log

    def start(**overrides) -> Running:
        log_dir, data_dir = tmp_path / "logs", tmp_path / "data"
        log_dir.mkdir(exist_ok=True)
        (data_dir / "uploads").mkdir(parents=True, exist_ok=True)
        clean = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(tmp_path)),
            "SHERLOG_ENV_FILE": "",
        }

        fake_port = free_port()
        fake_env = {
            **clean,
            "FAKE_SOURCE_DIR": str(REPO / "fleet"),
            "FAKE_LOG_DIR": str(log_dir),
            "FAKE_DATA_DIR": str(data_dir),
        }
        proc, log = spawn("fake", ["-m", "tests.fake_llm.server", "--port", str(fake_port)], fake_env)
        fake_url = f"http://127.0.0.1:{fake_port}"
        _wait_http(fake_url + "/v1/models", proc, log)

        port = free_port()
        env = {
            **clean,
            "PORT": str(port),
            "LLM_BASE_URL": fake_url + "/v1",
            "LLM_API_KEY": "test",
            "LLM_MODEL": "fake-sherlog",
            "LLM_BACKEND": "openai",
            "LOG_DIR": str(log_dir),
            "DATA_DIR": str(data_dir),
            "WATCH_FILE": "fleet.log",
            "SOURCE_DIR": str(REPO / "fleet"),
            "SAMPLES_DIR": str(REPO / "samples"),
            "DEMO_SERVICE_URL": "http://127.0.0.1:9",
            "WATCH_POLL_S": "0.1",
            "WATCH_SILENCE_S": "0.2",
            "WATCH_DEBOUNCE_S": "0.3",
            "WATCH_COOLDOWN_S": "5",
        }
        env.update({key: str(value) for key, value in overrides.items()})
        proc, log = spawn("sherlog", ["-m", "sherlog", "serve"], env)
        base_url = f"http://127.0.0.1:{port}"
        _wait_http(base_url + "/api/health", proc, log)
        return Running(base_url, fake_url, log_dir, data_dir)

    yield start
    for proc in reversed(procs):
        proc.terminate()
    for proc in procs:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.fixture
def sherlog_server(start_sherlog) -> Running:
    return start_sherlog()


class PageErrors:
    """Console errors, page errors, failed requests, and responses with status >= 400."""

    def __init__(self, page: Page):
        self.entries: list[str] = []
        self._allowed: list[str] = []
        page.on("console", self._console)
        page.on("pageerror", lambda error: self.entries.append(f"pageerror: {error}"))
        page.on(
            "requestfailed",
            lambda request: self.entries.append(f"requestfailed: {request.url} {request.failure}"),
        )
        page.on("response", self._response)

    def _console(self, message) -> None:
        if message.type == "error":
            self.entries.append(f"console: {message.text} {message.location.get('url', '')}")

    def _response(self, response) -> None:
        if response.status >= 400:
            self.entries.append(f"response: {response.status} {response.url}")

    def allow(self, fragment: str) -> None:
        """A failure this test causes on purpose."""
        self._allowed.append(fragment)

    def unexpected(self) -> list[str]:
        return [entry for entry in self.entries if not any(fragment in entry for fragment in self._allowed)]


@pytest.fixture(autouse=True)
def page_errors(start_sherlog, page):
    """Checked at the end of every test. Depends on start_sherlog so it runs before those processes stop:
    closing the SSE stream on shutdown must not count as a page error."""
    collector = PageErrors(page)
    yield collector
    assert collector.unexpected() == [], "errors on the page"


class LLMGate:
    """Forwards chat calls to the fake LLM. After hold(), each call waits until the test releases it."""

    def __init__(self):
        self.upstream = ""
        self._condition = threading.Condition()
        self._open = True
        self._permits = 0
        gate = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _answer(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._answer(200, b'{"object": "list", "data": [{"id": "fake-sherlog", "object": "model"}]}')

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                gate._pass()
                response = httpx.post(
                    gate.upstream + self.path,
                    content=body,
                    headers={"Content-Type": "application/json"},
                    timeout=20,
                )
                self._answer(response.status_code, response.content)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.base_url = f"http://127.0.0.1:{self._server.server_port}/v1"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def hold(self) -> None:
        with self._condition:
            self._open, self._permits = False, 0

    def release_one(self) -> None:
        with self._condition:
            self._permits += 1
            self._condition.notify_all()

    def open(self) -> None:
        with self._condition:
            self._open = True
            self._condition.notify_all()

    def _pass(self) -> None:
        with self._condition:
            self._condition.wait_for(lambda: self._open or self._permits > 0, timeout=30)
            if not self._open and self._permits > 0:
                self._permits -= 1

    def close(self) -> None:
        self.open()
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def llm_gate():
    gate = LLMGate()
    yield gate
    gate.close()


@pytest.fixture
def gated_sherlog(start_sherlog, llm_gate) -> Running:
    server = start_sherlog(LLM_BASE_URL=llm_gate.base_url)
    llm_gate.upstream = server.fake_url
    return server


def open_page(page: Page, server: Running) -> None:
    # An open SSE stream never goes idle, so wait only for the document.
    page.goto(server.base_url + "/", wait_until="domcontentloaded")
    expect(page.get_by_test_id("pill-llm")).to_have_attribute("data-state", "ok", timeout=10_000)
    expect(page.get_by_test_id("sample-select").locator("option")).to_have_count(3)


def _open_dialog(page: Page, tab: str) -> None:
    page.get_by_test_id("new-analysis").click()
    page.get_by_test_id(tab).click()


def submit_sample(page: Page, label: str) -> None:
    _open_dialog(page, "tab-sample")
    page.get_by_test_id("sample-select").select_option(label=label)
    page.get_by_test_id("analyze").click()


def submit_paste(page: Page, text: str) -> None:
    _open_dialog(page, "tab-paste")
    page.get_by_test_id("paste-text").fill(text)
    page.get_by_test_id("analyze").click()


def submit_upload(page: Page, file) -> None:
    """file is a path or {"name", "mimeType", "buffer"}."""
    _open_dialog(page, "tab-upload")
    page.get_by_test_id("upload-file").set_input_files(file)
    page.get_by_test_id("analyze").click()
