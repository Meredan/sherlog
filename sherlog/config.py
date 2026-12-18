"""Settings from the environment and an env file.

``get_settings()`` is the only place that picks the env file. Everything else
receives a ``Settings`` instance, so tests can point it at temporary directories.
"""

import json
import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_file_encoding="utf-8")

    host: str = "127.0.0.1"
    port: int = 8000
    llm_base_url: str = "https://api.x.ai/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_s: float = 60
    # openai keeps every gate on the fake LLM. grok_cli is the subscription CLI.
    llm_backend: str = "openai"
    grok_bin: str = "grok"
    grok_home: str = ""
    grok_model: str = ""
    grok_extra_args: str = "--sandbox strict"
    max_steps: int = 15
    run_timeout_s: float = 120
    force_finish_extra_s: float = 15
    log_dir: Path = Path("./logs")
    watch_file: str = "fleet.log"
    source_dir: Path | None = Path("./fleet")
    source_exclude: str = "tests,__pycache__,.venv,.git"
    app_package_hint: str = "fleet"
    data_dir: Path = Path("./data")
    samples_dir: Path = Path("./samples")
    demo_service_url: str = "http://localhost:8081"
    watch_poll_s: float = 1.0
    watch_silence_s: float = 1.5
    watch_debounce_s: float = 3.0
    watch_cooldown_s: float = 60
    mazed_enabled: bool = False
    mazed_embed_html: str = ""
    mazed_call_mode: str = "browser"
    mazed_call_url: str = ""
    mazed_call_headers: dict[str, str] = Field(default_factory=dict)
    mazed_call_cooldown_s: float = 60
    voice_token: str = ""
    mazed_api_key: str = ""
    mazed_api_url: str = "https://percept.mazed.ai"
    livekit_url: str = ""
    livekit_api_key: str = ""
    livekit_api_secret: str = ""
    sherlog_url: str = "http://127.0.0.1:8000"

    @field_validator("source_dir", mode="before")
    @classmethod
    def empty_source_dir_is_none(cls, value: object) -> object:
        # An empty SOURCE_DIR means "no source code", not the working directory.
        if value is None or (isinstance(value, str) and value.strip() == ""):
            return None
        return value

    @field_validator("mazed_call_headers", mode="before")
    @classmethod
    def headers_from_json(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if text == "":
            return {}
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("MAZED_CALL_HEADERS must be a JSON object")
        return parsed

    @property
    def watch_path(self) -> Path | None:
        if not self.watch_file:
            return None
        return self.log_dir / self.watch_file

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def llm_configured(self) -> bool:
        if self.llm_backend == "grok_cli":
            return bool(self.grok_bin)
        return bool(self.llm_api_key and self.llm_model)


@lru_cache
def get_settings() -> Settings:
    """Load settings. ``SHERLOG_ENV_FILE`` unset reads ``.env``; empty reads no file."""
    env_file = os.environ.get("SHERLOG_ENV_FILE", ".env")
    return Settings(_env_file=env_file or None)
