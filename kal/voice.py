"""Kal's own voice, through Sarvam's Bulbul model.

The other side of a phone call hears a voice, not text, so every line Kal
decides to say has to be spoken. Bulbul returns base64 audio in the response,
which this module decodes into bytes ready to be played down the line.
"""

import base64
import binascii
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .config import sarvam_api_key

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_TTS_MODEL = "bulbul:v3"
KEY_HEADER = "api-subscription-key"
DEFAULT_SPEAKER = "anushka"
DEFAULT_LANGUAGE = "hi-IN"


class VoiceError(RuntimeError):
    """Speech output failed, with a message worth showing a person."""


@dataclass
class Spoken:
    """One line, ready to play."""

    text: str
    audio: bytes
    mime_type: str = "audio/wav"
    request_id: str = ""
    raw: dict = field(default_factory=dict)

    def save(self, path):
        with open(path, "wb") as handle:
            handle.write(self.audio)
        return path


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
        raise VoiceError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def build_payload(text, language_code=DEFAULT_LANGUAGE, speaker=DEFAULT_SPEAKER, model=SARVAM_TTS_MODEL):
    return {
        "text": text,
        "target_language_code": language_code,
        "speaker": speaker,
        "model": model,
    }


def speak(
    text,
    api_key=None,
    language_code=DEFAULT_LANGUAGE,
    speaker=DEFAULT_SPEAKER,
    model=SARVAM_TTS_MODEL,
    transport=None,
    timeout=60,
):
    """Turn one line into audio with Bulbul."""
    if not text or not text.strip():
        raise VoiceError("nothing to say: the text is empty")

    key = api_key or sarvam_api_key()
    body = json.dumps(build_payload(text, language_code, speaker, model)).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(
        SARVAM_TTS_URL,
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
        raise VoiceError("Sarvam Bulbul failed with status %s: %s" % (status, detail or answer))

    if not isinstance(answer, dict):
        raise VoiceError("Sarvam Bulbul returned something unexpected: %r" % (answer,))

    chunks = answer.get("audios") or []
    if not chunks:
        single = answer.get("audio")
        chunks = [single] if single else []
    if not chunks:
        raise VoiceError("Sarvam Bulbul returned no audio")

    try:
        audio = b"".join(base64.b64decode(chunk) for chunk in chunks)
    except (binascii.Error, ValueError) as error:
        raise VoiceError("Sarvam Bulbul returned audio that would not decode: %s" % error)

    if not audio:
        raise VoiceError("Sarvam Bulbul returned empty audio")

    return Spoken(
        text=text,
        audio=audio,
        request_id=answer.get("request_id", ""),
        raw=answer,
    )
