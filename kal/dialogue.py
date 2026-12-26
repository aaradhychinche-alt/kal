"""The argument Kal has on the phone, driven by Sarvam's 105B model.

The goal parser works out what the caller wants. This module works out what to
say next: which IVR key to press, how to explain the case to a human, and when
to stop pushing and ask for the reference number.

Sarvam exposes the 105B model on an OpenAI-shaped chat endpoint, so the request
is the familiar messages list. The transport is injected so the tests can run
without a key.

The model is told which language the other side is speaking, because it answers in
whatever language it is asked in and an Indian-language call should not drift into
English halfway through. The 105B model covers the same ten Indian languages as
Bulbul, so a note in a language outside that set is answered in the fallback
language and the call report says so.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import languages
from .config import sarvam_api_key
from .state import Speaker

SARVAM_CHAT_URL = "https://api.sarvam.ai/v1/chat/completions"
SARVAM_CHAT_MODEL = "sarvam-105b"
KEY_HEADER = "api-subscription-key"

SYSTEM_PROMPT = (
    "You are Kal, an assistant making a phone call on someone else's behalf in India. "
    "You are polite, brief and firm. You speak the language the other side speaks, and you "
    "switch to Hindi or Hinglish when they do. You never invent account numbers, amounts or "
    "promises. Your job: state the goal, answer what is asked, refuse to be fobbed off with "
    "'call back later' more than once, and before the call ends ask for the reference number "
    "and repeat back what was agreed. Answer with one short utterance to say out loud, "
    "nothing else. No stage directions, no quotation marks, no explanation."
)


class DialogueError(RuntimeError):
    """The model could not be reached or answered with something unusable."""


@dataclass
class Reply:
    """What Kal should say next."""

    text: str
    language: str = ""
    request_id: str = ""
    raw: dict = field(default_factory=dict)

    def is_empty(self):
        return not self.text.strip()


def _urllib_transport(url, headers, body, content_type, timeout):
    request = urllib.request.Request(url, data=body, method="POST")
    for name, value in headers.items():
        request.add_header(name, value)
    request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _parse(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as error:
        return error.code, _parse(error.read().decode("utf-8", "replace"))
    except urllib.error.URLError as error:
        raise DialogueError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def build_messages(goal, state=None, language=None):
    """Turn the goal and the transcript so far into a chat request."""
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]

    brief = "The call is about: %s" % goal
    if state is not None and state.target:
        brief += "\nYou are calling: %s" % state.target
    messages.append({"role": "system", "content": brief})

    if language:
        speaking, fell_back = languages.answer_language(language)
        instruction = "The other side speaks %s. Say your next line in %s, written in its own script, not in English and not romanised." % (
            languages.describe(language),
            speaking.name,
        )
        if fell_back:
            instruction += " This language cannot be spoken by the voice, so keep the line short and in %s." % speaking.name
        messages.append({"role": "system", "content": instruction})

    if state is not None:
        for turn in state.turns:
            if turn.speaker == Speaker.KAL:
                messages.append({"role": "assistant", "content": turn.text})
            else:
                messages.append(
                    {"role": "user", "content": "[%s] %s" % (turn.speaker.value, turn.text)}
                )

    return messages


def next_move(
    goal,
    state=None,
    api_key=None,
    model=SARVAM_CHAT_MODEL,
    transport=None,
    timeout=60,
    language=None,
):
    """Ask the 105B model what Kal should say next, in the caller's language."""
    key = api_key or sarvam_api_key()

    payload = {
        "model": model,
        "messages": build_messages(goal, state, language),
        "temperature": 0.3,
        "max_tokens": 120,
    }
    body = json.dumps(payload).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(
        SARVAM_CHAT_URL,
        {KEY_HEADER: key},
        body,
        "application/json",
        timeout,
    )

    if status is None or status >= 400:
        detail = ""
        if isinstance(answer, dict):
            error = answer.get("error")
            if isinstance(error, dict):
                detail = error.get("message", "")
            detail = detail or answer.get("message") or answer.get("raw") or ""
        raise DialogueError(
            "Sarvam 105B failed with status %s: %s" % (status, detail or answer)
        )

    try:
        choice = answer["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise DialogueError("Sarvam 105B answered without a message: %r" % (answer,))

    speaking, _ = languages.answer_language(language) if language else (None, False)
    return Reply(
        text=(choice or "").strip(),
        language=speaking.code if speaking else "",
        request_id=answer.get("request_id", ""),
        raw=answer,
    )
