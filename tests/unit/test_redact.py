"""Gate 3: redact() after research.md R9."""

from pathlib import Path

import pytest

from sherlog.redact import redact

pytestmark = [pytest.mark.p3]

ROOT = Path(__file__).resolve().parents[2]
MARK = "[REDACTED]"

# Built from pieces so the repo does not contain a string that looks like a live key.
XAI_KEY = "xai-" + "Zq9Lm2Xv7Rt4Kp8Wn3Bc6Hd1Fg5Js0Ya"
SK_KEY = "sk-" + "Zq9Lm2Xv7Rt4Kp8Wn3Bc6Hd1Fg5Js0Ya"
AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
JWT = ".".join(
    [
        "eyJhbGciOiJIUzI1NiJ9",
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    ]
)

KEY_NAMES = [
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "api_key",
    "api-key",
    "apikey",
    "access_key",
    "access-key",
    "accesskey",
]


def test_password_keeps_the_key_name():
    assert redact("password=hunter2") == "password=[REDACTED]"


@pytest.mark.parametrize("key", KEY_NAMES)
@pytest.mark.parametrize("separator", ["=", ": "])
def test_each_key_name_keeps_the_name_and_drops_the_value(key, separator):
    result = redact(f"connect failed, {key}{separator}Sup3rValue99")
    assert "Sup3rValue99" not in result
    assert key in result
    assert MARK in result


@pytest.mark.parametrize(
    "line",
    [
        "PASSWORD=Sup3rValue99",
        "Password: Sup3rValue99",
        "API_KEY=Sup3rValue99",
        "spring.datasource.password=Sup3rValue99",
        "DB_PASSWORD=Sup3rValue99",
        "client_secret=Sup3rValue99",
        "GET /callback?token=Sup3rValue99&page=2",
        '{"password": "Sup3rValue99", "user": "ada"}',
        "password = Sup3rValue99",
    ],
)
def test_common_spellings_lose_the_value(line):
    result = redact(line)
    assert "Sup3rValue99" not in result
    assert MARK in result


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("Authorization: Bearer abc123DEF456ghi789", "abc123DEF456ghi789"),
        ("Authorization: Basic dXNlcjpodW50ZXIy", "dXNlcjpodW50ZXIy"),
        ("outgoing header Bearer abc123DEF456ghi789 rejected", "abc123DEF456ghi789"),
    ],
)
def test_authorization_and_bearer(line, secret):
    result = redact(line)
    assert secret not in result
    assert MARK in result
    assert "Authorization" in result or "Bearer" in result


@pytest.mark.parametrize(
    ("url", "user_pass", "rest"),
    [
        ("jdbc:postgresql://admin:S3cretPw@db.local:5432/shop", "admin:S3cretPw", "db.local:5432/shop"),
        ("https://deploy:S3cretPw@git.example.com/repo.git", "deploy:S3cretPw", "git.example.com/repo.git"),
        ("redis://worker:S3cretPw@cache:6379/0", "worker:S3cretPw", "cache:6379/0"),
    ],
)
def test_only_the_userinfo_of_a_url_is_replaced(url, user_pass, rest):
    result = redact(f"cannot connect to {url} (timeout)")
    assert user_pass not in result
    assert "S3cretPw" not in result
    assert rest in result
    assert MARK in result


@pytest.mark.parametrize("secret", [AWS_KEY, XAI_KEY, SK_KEY, JWT], ids=["aws", "xai", "sk", "jwt"])
def test_bare_keys_are_replaced(secret):
    result = redact(f"request signed with {secret} was rejected")
    assert secret not in result
    assert MARK in result
    assert result.startswith("request signed with ")
    assert result.endswith(" was rejected")


@pytest.mark.parametrize(
    "line",
    [
        "\tat com.example.security.JwtTokenFilter.doFilter(JwtTokenFilter.java:42)",
        "c.e.security.JwtTokenFilter : filter registered",
        "the token has expired, please log in again",
        "refresh token rotation finished",
        "Password reset requested by customer 3",
        "Authorization failed for user ada",
        "Bearer authentication failed",
        "2026-12-18 13:39:51,193 INFO  [research-agent] step=2 tool=web_search",
        "GET http://localhost:8081/inventory/A-100 returned 500",
        "url=jdbc:h2:mem:shopflow user=SA",
        "commit 3f786850e387550fdab836ed7e6dc881de23001b deployed",
    ],
)
def test_harmless_lines_stay_unchanged(line):
    assert redact(line) == line


def test_sample_logs_stay_unchanged():
    logs = [path for path in (ROOT / "samples" / "logs").glob("*.log") if path.stat().st_size]
    assert logs
    for path in logs:
        text = path.read_text(encoding="utf-8")
        assert redact(text) == text


def test_only_the_secret_line_changes():
    text = "line one\nuser=ada password=hunter2\n\tat com.example.Main.main(Main.java:3)\n"
    assert redact(text) == "line one\nuser=ada password=[REDACTED]\n\tat com.example.Main.main(Main.java:3)\n"


def test_redact_is_idempotent():
    text = "\n".join(
        [
            "password=hunter2",
            "secret: Sup3rValue99",
            "Authorization: Bearer abc123DEF456ghi789",
            "jdbc:postgresql://admin:S3cretPw@db:5432/shop",
            f"keys {AWS_KEY} {XAI_KEY} {SK_KEY} {JWT}",
            f"token={JWT}",
        ]
    )
    once = redact(text)
    assert redact(once) == once
    for secret in (
        "hunter2",
        "Sup3rValue99",
        "abc123DEF456ghi789",
        "S3cretPw",
        AWS_KEY,
        XAI_KEY,
        SK_KEY,
        JWT,
    ):
        assert secret not in once


def test_empty_text():
    assert redact("") == ""
