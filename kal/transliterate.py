"""Typed notes: Roman letters in, the language's own script out.

Half the notes a person types are in Roman letters. "kal subah 7 baje broadband band
karo" is Hindi, but nothing downstream treats it as Hindi: the 105B model reads it as
English words and Bulbul would say it with an English voice. Sarvam's Transliterate
model turns it into Devanagari first, and the rest of the pipeline then has a real
Hindi line to work with.

Transliteration keeps the sound and changes the script, which is what a Romanised
note needs. It is not translation, and this module does not pretend it is.
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from . import languages
from .config import sarvam_api_key

SARVAM_TRANSLITERATE_URL = "https://api.sarvam.ai/transliterate"
KEY_HEADER = "api-subscription-key"
ROMAN = "en-IN"


class TransliterateError(RuntimeError):
    """The text could not be moved into the target script."""


@dataclass
class Transliteration:
    """One line, in the target script."""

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
        raise TransliterateError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def is_roman(text):
    """True when the text has no Indic script in it at all."""
    for character in text or "":
        if "\u0900" <= character <= "\u0d7f":
            return False
    return True


def needs_transliteration(text, language_code):
    """A typed note needs it when the words are Roman and the language is Indian."""
    if not text or not text.strip():
        return False
    language = languages.lookup(language_code)
    if language is None or language.code == "en-IN":
        return False
    return is_roman(text)


def build_payload(text, target_language_code, source_language_code=ROMAN, spoken_form=False):
    return {
        "input": text,
        "source_language_code": source_language_code,
        "target_language_code": target_language_code,
        "spoken_form": spoken_form,
    }


def to_native(
    text,
    language_code,
    api_key=None,
    source_language_code=ROMAN,
    spoken_form=False,
    transport=None,
    timeout=60,
):
    """Move a Romanised line into the script of the language it was written in."""
    if not text or not text.strip():
        raise TransliterateError("nothing to transliterate: the text is empty")

    target = languages.normalise(language_code)
    if not target:
        raise TransliterateError("unknown language: %s" % language_code)

    key = api_key or sarvam_api_key()
    body = json.dumps(build_payload(text, target, source_language_code, spoken_form)).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(
        SARVAM_TRANSLITERATE_URL,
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
        raise TransliterateError(
            "Sarvam Transliterate failed with status %s: %s" % (status, detail or answer)
        )

    if not isinstance(answer, dict):
        raise TransliterateError("Sarvam Transliterate returned something unexpected: %r" % (answer,))

    written = answer.get("transliterated_text") or ""
    if not written.strip():
        raise TransliterateError("Sarvam Transliterate returned no text")

    return Transliteration(
        text=written,
        source_language=answer.get("source_language_code") or source_language_code,
        target_language=target,
        request_id=answer.get("request_id", ""),
        raw=answer,
    )
