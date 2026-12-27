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

Where it sits in a call: `opening_line()` asks the model for the first thing Kal
says when someone picks up. That line is not a template. It is the goal, said the
way a person would say it, in the language the note was left in, and it goes to the
voice agent as the call's opening message, so the first thing the other side hears
was written by the 105B and not by string formatting. `next_move()` is the same
call with the transcript so far, which is what an IVR loop uses once there is one.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List

from . import languages
from .config import sarvam_api_key
from .state import Speaker

SARVAM_CHAT_URL = "https://api.sarvam.ai/v1/chat/completions"

# The conversational variant of the 105B is the one a phone line wants: it is
# post-trained for real-time dialogue and runs with reasoning off, so a turn comes
# back in a second instead of a thinking trace. The reasoning variant is kept for
# the moments a call needs thinking rather than talking, and it is told to skip the
# trace, because nobody on a phone waits while a model deliberates.
SARVAM_CHAT_MODEL = "sarvam-105b-conversations"
SARVAM_CHAT_MODEL_THINKING = "sarvam-105b"
KEY_HEADER = "api-subscription-key"

# Sarvam's introductory 105B pricing, per million tokens, from
# https://www.sarvam.ai/pricing. Only used to report what a call cost.
INR_PER_MILLION_INPUT = 10.0
INR_PER_MILLION_OUTPUT = 25.0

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
    input_tokens: int = 0
    output_tokens: int = 0
    raw: dict = field(default_factory=dict)

    def is_empty(self):
        return not self.text.strip()

    def cost_inr(self):
        """What this one turn cost, at Sarvam's published 105B prices."""
        return (
            self.input_tokens * INR_PER_MILLION_INPUT / 1000000.0
            + self.output_tokens * INR_PER_MILLION_OUTPUT / 1000000.0
        )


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


def build_messages(goal, state=None, language=None, system=None):
    """Turn the goal and the transcript so far into a chat request."""
    messages = [{"role": "system", "content": system or SYSTEM_PROMPT}]

    brief = "The call is about: %s" % goal
    if state is not None and state.target:
        brief += "\nYou are calling: %s" % state.target
    messages.append({"role": "system", "content": brief})

    if not language and system is None:
        # Nothing told Kal which language to speak, so the note decides: the model
        # reads the note and answers in it, in that language's own script rather
        # than in Roman letters, because the voice has to say it out loud. This is
        # for the line Kal speaks; a model asked for a list of points answers in the
        # language it was asked in, which is English.
        messages.append({
            "role": "system",
            "content": "Speak the language the request above is written in, and write it in that "
                       "language's own script, not in Roman letters. If the request is in English, "
                       "speak English.",
        })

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
    max_tokens=200,
    system=None,
    temperature=0.3,
):
    """Ask the 105B model what Kal should say next, in the caller's language."""
    key = api_key or sarvam_api_key()

    payload = {
        "model": model,
        "messages": build_messages(goal, state, language, system),
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if model == SARVAM_CHAT_MODEL_THINKING:
        # null, not "low": a reasoning trace on a live call is dead air.
        payload["reasoning_effort"] = None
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
        first = answer["choices"][0]
        choice = (first.get("message") or {}).get("content")
    except (KeyError, IndexError, TypeError, AttributeError):
        raise DialogueError("Sarvam 105B answered without a message: %r" % (answer,))

    if not (choice or "").strip():
        raise DialogueError(
            "Sarvam 105B answered with no words (finish_reason %s). A reasoning model that "
            "spends its whole budget thinking does this, which is why the call path asks for "
            "the conversations model." % first.get("finish_reason")
        )

    usage = answer.get("usage") or {}
    speaking, _ = languages.answer_language(language) if language else (None, False)
    return Reply(
        text=(choice or "").strip(),
        language=speaking.code if speaking else "",
        request_id=answer.get("request_id", ""),
        input_tokens=int(usage.get("prompt_tokens") or 0),
        output_tokens=int(usage.get("completion_tokens") or 0),
        raw=answer,
    )


def spoken_line(text):
    """One utterance, the way it would be said out loud.

    The model is asked for a single line and usually gives one. When it wraps the
    line in quotes or adds a second sentence on a new line, that is not something
    the voice should read out, so it is trimmed here rather than on the phone.
    """
    line = (text or "").strip()
    for quote in ('"', "'", "\u201c", "\u2018"):
        if line.startswith(quote):
            line = line[1:]
    for quote in ('"', "'", "\u201d", "\u2019"):
        if line.endswith(quote):
            line = line[:-1]
    line = line.split("\n")[0].strip()
    return line.strip()


def opening_line(goal, language=None, api_key=None, transport=None, timeout=60):
    """The first thing Kal says when the call is answered, in the caller's language."""
    reply = next_move(
        goal,
        state=None,
        language=language,
        api_key=api_key,
        transport=transport,
        timeout=timeout,
    )
    reply.text = spoken_line(reply.text)
    return reply


POINTS_SYSTEM = (
    "You read one phone note and take it apart for an assistant who will make the call. "
    "Reply with JSON only, no prose and no code fence, in this shape: "
    "{\"subject\": \"...\", \"reason\": \"...\", \"points\": [\"...\", \"...\"]}. "
    "subject is what the call is about, two to four words, as the person named it (broadband "
    "connection, electricity bill). reason is why they are calling, one short phrase in their "
    "own words. points is every point the person makes, one short English sentence each, in "
    "the order they said them: do not merge two different things into one point, because a "
    "fault, a bill that is wrong, a place, and a request to cancel or refund are separate "
    "points when the person said them separately. Keep money amounts, months, dates, place "
    "names and plan names exactly as they were said. Never drop a point, never summarise, "
    "never advise, and never add anything that is not in the note. The note may be in Hindi, "
    "Hinglish or any other language: write the subject, the reason and every point in English "
    "whatever language it came in: translate each point, do not copy the person's words, and "
    "keep names, amounts, months and places as they were said. The first point is the main "
    "complaint, and a point is never left out because another one sounds similar."
)

MAX_POINTS = 8


@dataclass
class Reading:
    """What the model took out of a note: its shape, and every point in it."""

    subject: str = ""
    reason: str = ""
    points: List[str] = field(default_factory=list)

    def is_empty(self):
        return not (self.subject or self.reason or self.points)


def parse_reading(text):
    """The subject, reason and points out of the model's answer, or nothing when it did not
    answer in JSON."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1:
        return Reading()
    try:
        payload = json.loads(raw[start:end + 1])
    except ValueError:
        return Reading()
    if not isinstance(payload, dict):
        return Reading()

    points = payload.get("points")
    cleaned = []
    if isinstance(points, list):
        for point in points:
            if not isinstance(point, str):
                continue
            line = point.strip(" -\u2022\t")
            if line and line not in cleaned:
                cleaned.append(line)
    return Reading(
        subject=str(payload.get("subject") or "").strip(),
        reason=str(payload.get("reason") or "").strip(),
        points=cleaned[:MAX_POINTS],
    )


def parse_points(text):
    """The points out of the model's answer, or none when it did not answer in JSON."""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1:
        return []
    try:
        payload = json.loads(raw[start:end + 1])
    except ValueError:
        return []
    points = payload.get("points") if isinstance(payload, dict) else None
    if not isinstance(points, list):
        return []
    cleaned = []
    for point in points:
        if not isinstance(point, str):
            continue
        line = point.strip(" -\u2022\t")
        if line and line not in cleaned:
            cleaned.append(line)
    return cleaned[:MAX_POINTS]


def read_reading(note, api_key=None, transport=None, timeout=60, language=None):
    """What the 105B makes of a note: its subject, its reason, and every point in it."""
    reply = next_move(
        note,
        api_key=api_key,
        transport=transport,
        timeout=timeout,
        language=language,
        max_tokens=500,
        system=POINTS_SYSTEM,
        temperature=0.0,
    )
    return parse_reading(reply.text)


def read_points(note, api_key=None, transport=None, timeout=60, language=None):
    """Every concrete point in a note, as short lines, from the 105B model."""
    return read_reading(
        note, api_key=api_key, transport=transport, timeout=timeout, language=language
    ).points
