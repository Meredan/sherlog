"""Gate 1: settings from data-model.md, isolated from .env and the shell."""

from pathlib import Path

import pytest

from sherlog.config import Settings, get_settings

pytestmark = [pytest.mark.p1]

# Transcription of data-model.md → Settings (fleet defaults, PIVOT.md).
DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8000,
    "llm_base_url": "https://api.x.ai/v1",
    "llm_api_key": "",
    "llm_model": "",
    "llm_timeout_s": 60,
    "llm_backend": "openai",
    "grok_bin": "grok",
    "grok_home": "",
    "grok_model": "",
    "grok_extra_args": "--sandbox strict",
    "max_steps": 15,
    "run_timeout_s": 120,
    "force_finish_extra_s": 15,
    "log_dir": Path("./logs"),
    "watch_file": "fleet.log",
    "source_dir": Path("./fleet"),
    "source_exclude": "tests,__pycache__,.venv,.git",
    "app_package_hint": "fleet",
    "data_dir": Path("./data"),
    "samples_dir": Path("./samples"),
    "demo_service_url": "http://localhost:8081",
    "watch_poll_s": 1.0,
    "watch_silence_s": 1.5,
    "watch_debounce_s": 3.0,
    "watch_cooldown_s": 60,
    "mazed_enabled": False,
    "mazed_embed_html": "",
    "mazed_call_mode": "browser",
    "mazed_call_url": "",
    "mazed_call_headers": {},
    "mazed_call_cooldown_s": 60,
    "voice_token": "",
    "mazed_api_key": "",
    "mazed_api_url": "https://percept.mazed.ai",
    "livekit_url": "",
    "livekit_api_key": "",
    "livekit_api_secret": "",
    "sherlog_url": "http://127.0.0.1:8000",
}


@pytest.mark.parametrize("name", DEFAULTS)
def test_default_value(name):
    assert getattr(Settings(_env_file=None), name) == DEFAULTS[name]


def test_no_undocumented_settings():
    assert set(Settings.model_fields) == set(DEFAULTS)


def test_host_binds_to_loopback_by_default():
    assert Settings(_env_file=None).host == "127.0.0.1"


@pytest.mark.parametrize(
    ("variable", "raw", "name", "expected"),
    [
        ("HOST", "0.0.0.0", "host", "0.0.0.0"),
        ("PORT", "9001", "port", 9001),
        ("LLM_MODEL", "some-model", "llm_model", "some-model"),
        ("MAX_STEPS", "3", "max_steps", 3),
        ("WATCH_POLL_S", "0.25", "watch_poll_s", 0.25),
        ("LOG_DIR", "/somewhere/logs", "log_dir", Path("/somewhere/logs")),
        ("WATCH_FILE", "", "watch_file", ""),
        ("MAZED_ENABLED", "true", "mazed_enabled", True),
        ("MAZED_CALL_MODE", "off", "mazed_call_mode", "off"),
        ("MAZED_CALL_HEADERS", '{"X-Token": "a"}', "mazed_call_headers", {"X-Token": "a"}),
    ],
)
def test_environment_overrides_default(monkeypatch, variable, raw, name, expected):
    monkeypatch.setenv(variable, raw)
    assert getattr(Settings(_env_file=None), name) == expected


@pytest.mark.parametrize("raw", ["", "   "])
def test_empty_source_dir_means_no_source(monkeypatch, raw):
    monkeypatch.setenv("SOURCE_DIR", raw)
    assert Settings(_env_file=None).source_dir is None


def test_helper_properties():
    settings = Settings(_env_file=None)
    assert settings.watch_path == Path("./logs") / "fleet.log"
    assert settings.uploads_dir == Path("./data") / "uploads"
    assert settings.llm_configured is False

    quiet = settings.model_copy(update={"watch_file": "", "llm_api_key": "k", "llm_model": ""})
    assert quiet.watch_path is None
    assert quiet.llm_configured is False

    ready = settings.model_copy(update={"llm_api_key": "k", "llm_model": "m"})
    assert ready.llm_configured is True


def test_dotenv_in_working_directory_does_not_reach_settings_tmp(request, tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "MAZED_ENABLED=true\nLLM_API_KEY=from-dotenv\nLLM_BASE_URL=http://dotenv.invalid/v1\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    # Without the test shield this file would change the defaults.
    assert Settings().mazed_enabled is True

    settings = request.getfixturevalue("settings_tmp")
    fake = request.getfixturevalue("fake_llm")

    assert settings.mazed_enabled is False
    assert settings.llm_api_key == "test"
    assert settings.llm_base_url == fake.base_url
    copy = settings.model_copy(update={"max_steps": 3})
    assert copy.max_steps == 3
    assert copy.mazed_enabled is False


def test_get_settings_reads_dotenv_when_variable_is_unset(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("PORT=4321\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SHERLOG_ENV_FILE", raising=False)
    get_settings.cache_clear()
    assert get_settings().port == 4321


def test_get_settings_reads_file_named_by_sherlog_env_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("PORT=4321\n", encoding="utf-8")
    other = tmp_path / "other.env"
    other.write_text("PORT=5555\nMAZED_ENABLED=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SHERLOG_ENV_FILE", str(other))
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.port == 5555
    assert settings.mazed_enabled is True


def test_get_settings_with_empty_sherlog_env_file_reads_no_file(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("PORT=4321\nMAZED_ENABLED=true\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SHERLOG_ENV_FILE", "")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.port == 8000
    assert settings.mazed_enabled is False
