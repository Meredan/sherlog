"""Remove secrets before text reaches the model or the UI (research.md R9).

Best effort. The key name stays (``password=hunter2`` becomes ``password=[REDACTED]``).
A blank before ``:`` is left alone, so a Spring line ``some.logger : message`` is not eaten.
"""

import re

PLACEHOLDER = "[REDACTED]"

_NAMES = r"password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key"
_QUOTED_VALUE = r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
_BARE_VALUE = r"\[REDACTED\]|[^\s,;&\"')\]]+"


def _replace_value(match: re.Match[str]) -> str:
    value = match["value"]
    if value == PLACEHOLDER:
        return match.group(0)
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        if value[1:-1] == PLACEHOLDER:
            return match.group(0)
        return f"{match['prefix']}{value[0]}{PLACEHOLDER}{value[-1]}"
    return f"{match['prefix']}{PLACEHOLDER}"


# "password": "hunter2"  (quotes around the key allow a blank before the colon)
_QUOTED_KEY = re.compile(
    rf"(?ix)(?P<prefix>(?P<q>[\"'])(?<![A-Za-z0-9])[A-Za-z0-9_.-]*?(?:{_NAMES})"
    rf"(?![A-Za-z0-9])(?P=q)[ \t]*:[ \t]*)(?P<value>{_QUOTED_VALUE}|\[REDACTED\])"
)

# password=hunter2, password: hunter2. No blank before ":" (see the module note).
_BARE_KEY = re.compile(
    rf"(?ix)(?P<prefix>(?<![A-Za-z0-9])[A-Za-z0-9_.-]*?(?:{_NAMES})(?![A-Za-z0-9])"
    rf"(?:[ \t]*=[ \t]*|:[ \t]*))(?P<value>{_QUOTED_VALUE}|{_BARE_VALUE})"
)

_AUTHORIZATION = re.compile(
    r"(?i)(?P<prefix>\bAuthorization[ \t]*:[ \t]*(?:Bearer|Basic|Token|ApiKey)[ \t]+)"
    r"(?P<value>\S+)"
)

# Not prose such as "Bearer authentication failed": a short all-letter word is left alone.
_BEARER = re.compile(
    r"(?i)(?P<prefix>\bBearer[ \t]+)(?!\[REDACTED\])"
    r"(?![A-Za-z]{1,19}(?![A-Za-z0-9_.~+/=-]))"
    r"(?P<value>[\w.~+/=-]{8,})"
)

_URL_USERINFO = re.compile(r"(?<=://)[^\s/?#@:]+:[^\s/?#@]+@")
_AWS_KEY = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_API_KEY = re.compile(r"(?<![\w-])(?:xai|sk)-[A-Za-z0-9_-]{8,}")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")


def _auth(match: re.Match[str]) -> str:
    if match["value"] == PLACEHOLDER:
        return match.group(0)
    return match["prefix"] + PLACEHOLDER


_RULES: list[tuple[re.Pattern[str], object]] = [
    (_QUOTED_KEY, _replace_value),
    (_AUTHORIZATION, _auth),
    (_BEARER, _auth),
    (_BARE_KEY, _replace_value),
    (_URL_USERINFO, f"{PLACEHOLDER}@"),
    (_AWS_KEY, PLACEHOLDER),
    (_API_KEY, PLACEHOLDER),
    (_JWT, PLACEHOLDER),
]


def redact(text: str) -> str:
    """Replace secrets with ``[REDACTED]``. Pure and idempotent."""
    for pattern, replacement in _RULES:
        text = pattern.sub(replacement, text)
    return text
