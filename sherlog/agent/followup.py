"""Follow-up answers and the text read out on a call (FR-019).

``spoken_summary`` does not call the model. A voice answer is clipped after the model replies.
"""

import json
import re
from datetime import UTC, datetime
from typing import Literal

import openai

from sherlog.agent.loop import AnalysisError, _llm_error
from sherlog.agent.prompts import followup_system_prompt, followup_user_message
from sherlog.config import Settings
from sherlog.models import Incident, Report, Turn
from sherlog.redact import redact

Style = Literal["text", "voice"]
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)")
_URL = re.compile(r"https?://\S+")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
# A trailing sentence period stays outside the match, so clipping can still see it.
_PATH = re.compile(r"(?<![\w.-])(?:[\w.-]+/)+[\w.-]*[A-Za-z0-9]")


def clip_words(text: str, max_words: int = 80) -> str:
    """At most ``max_words`` words, cut back to the previous sentence when one fits."""
    flat = " ".join(text.split())
    words = flat.split()
    if len(words) <= max_words:
        return flat
    prefix = " ".join(words[:max_words])
    ends = list(_SENTENCE_END.finditer(prefix))
    if not ends:
        return prefix
    return prefix[: ends[-1].end()]


def _spoken_name(match: re.Match[str]) -> str:
    name = match.group(0).split("/")[-1]
    if "." in name:
        name = name.rsplit(".", 1)[0]
    return name or "file"


def speakable(text: str) -> str:
    """Remove markdown, backticks and paths. A path becomes the file name without its suffix."""
    text = _URL.sub(" ", text)
    text = text.replace("`", "")
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"(?m)^#{1,6}\s*", "", text)
    text = text.replace("**", "").replace("__", "").replace("*", "")
    text = _PATH.sub(_spoken_name, text)

    def token(word: str) -> str:
        if "/" not in word:
            return word
        name = word.strip("()[]{}<>\"',;:").split("/")[-1]
        if "." in name:
            name = name.rsplit(".", 1)[0]
        return name or "file"

    return " ".join(token(word) for word in text.split())


def _first_sentence(text: str) -> str:
    flat = " ".join(text.split())
    match = _SENTENCE_END.search(flat)
    if match is None:
        return flat
    return flat[: match.end()]


def spoken_summary(report: Report) -> str:
    """One short briefing from the report. No model call. At most 60 words."""
    summary = " ".join(report.summary.split())
    cause = " ".join(report.root_cause.description.split())
    fix = ""
    if report.fix is not None and report.fix.explanation.strip():
        fix = _first_sentence(report.fix.explanation)
    text = (
        f"{summary} The root cause is {cause} Suggested fix: {fix} Confidence is {report.confidence}."
    )
    return clip_words(speakable(text), 60)


def _report_json(report: Report) -> str:
    """The report for the model, without the diff (it is long and is not needed to answer)."""
    payload = report.model_dump(mode="json")
    fix = payload.get("fix")
    if isinstance(fix, dict):
        fix.pop("diff", None)
    return json.dumps(payload, ensure_ascii=False)


def _quotes(report: Report) -> str:
    return "\n\n".join(
        f"{item.file}:{item.start_line}-{item.end_line}\n{item.quote}" for item in report.evidence
    )


def record_turn(incident: Incident, question: str, answer: str, channel: Style) -> Turn:
    """Append one turn. The stored question is redacted so a secret does not sit in the incident."""
    turn = Turn(question=redact(question), answer=answer, channel=channel, at=datetime.now(UTC))
    incident.conversation.append(turn)
    return turn


async def _ask_openai(settings: Settings, client, messages: list[dict]) -> str:
    try:
        response = await client.chat.completions.create(model=settings.llm_model, messages=messages)
    except openai.OpenAIError as error:
        raise _llm_error(error, settings) from None
    if not response.choices:
        raise AnalysisError("LLM error: empty answer")
    text = response.choices[0].message.content or ""
    if not text.strip():
        raise AnalysisError("LLM error: empty answer")
    return text.strip()


async def ask(
    incident: Incident,
    question: str,
    *,
    style: Style,
    settings: Settings,
    client,
) -> str:
    """Answer from the report only. No tools. Voice answers are spoken and at most 80 words."""
    if incident.report is None:
        raise AnalysisError("no report yet")
    question = redact(question)
    history = [(turn.question, turn.answer) for turn in incident.conversation[-6:]]
    messages = [
        {"role": "system", "content": followup_system_prompt(style)},
        {
            "role": "user",
            "content": followup_user_message(
                _report_json(incident.report), _quotes(incident.report), history, question
            ),
        },
    ]
    if settings.llm_backend == "grok_cli":
        from sherlog.agent.grok_backend import grok_followup

        workspace = settings.data_dir / "runs" / incident.id
        workspace.mkdir(parents=True, exist_ok=True)
        text = await grok_followup(
            settings, workspace, question, report_json=_report_json(incident.report)
        )
    else:
        text = await _ask_openai(settings, client, messages)
    if style == "voice":
        return clip_words(speakable(text), 80)
    return text
