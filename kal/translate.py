"""Translate a line with Sarvam's Translate model.

The note decides the language Kal argues in. The person decides the language the
reminder comes back in, and those are not always the same: argue in Tamil, hear the
reminder in Hindi. Bulbul reads whatever text it is given, it does not translate, so
the line has to be translated before it is spoken.

Sarvam exposes this as `POST /translate` with mayura:v1, which covers the same eleven
languages Kal speaks. Its source language can be "auto", so a line whose language is
already known does not need to be guessed at again.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import languages
from .config import sarvam_api_key

SARVAM_TRANSLATE_URL = "https://api.sarvam.ai/translate"
SARVAM_TRANSLATE_MODEL = "mayura:v1"
KEY_HEADER = "api-subscription-key"
AUTO = "auto"


class TranslateError(RuntimeError):
    """The line could not be translated, with a message worth showing a person."""


@dataclass
class Translation:
    """One line, in another language."""

    text: str
    source_language: str = ""
    target_language: str = ""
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
        raise TranslateError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def build_payload(text, target_language_code, source_language_code=AUTO, model=SARVAM_TRANSLATE_MODEL, mode="formal"):
    return {
        "input": text,
        "source_language_code": source_language_code,
        "target_language_code": target_language_code,
        "model": model,
        "mode": mode,
    }


def translate(
    text,
    target_language_code,
    source_language_code=AUTO,
    api_key=None,
    model=SARVAM_TRANSLATE_MODEL,
    mode="formal",
    transport=None,
    timeout=60,
):
    """Translate one line into a language Kal can speak.

    A target Bulbul cannot speak is refused here rather than translated and then
    found unspeakable: translating into a language with no voice would only produce
    a line Kal cannot say.
    """
    if not text or not text.strip():
        raise TranslateError("nothing to translate: the text is empty")

    target = languages.normalise(target_language_code)
    if not languages.speakable(target):
        raise TranslateError(
            "%s is not a language Kal can speak, so translating into it would produce a "
            "line with no voice. Bulbul covers ten Indian languages and English."
            % languages.describe(target_language_code)
        )

    source = AUTO
    if source_language_code and source_language_code != AUTO:
        source = languages.normalise(source_language_code)
        if not source:
            raise TranslateError("unknown source language: %s" % source_language_code)

    key = api_key or sarvam_api_key()
    payload = build_payload(text, target, source, model, mode)
    body = json.dumps(payload).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(
        SARVAM_TRANSLATE_URL,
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
        raise TranslateError("Sarvam Translate failed with status %s: %s" % (status, detail or answer))

    if not isinstance(answer, dict):
        raise TranslateError("Sarvam Translate returned something unexpected: %r" % (answer,))

    translated = answer.get("translated_text") or ""
    if not translated.strip():
        raise TranslateError("Sarvam Translate returned no text")

    return Translation(
        text=translated,
        source_language=answer.get("source_language_code") or source,
        target_language=target,
        request_id=answer.get("request_id", ""),
        raw=answer,
    )
