"""Speech to text through Sarvam's Saaras model.

Kal hears two kinds of speech: the request the user leaves as a voice note, and
the IVR and the human on the other end of the phone. Both arrive as audio and
both need the same thing, words on a page, so both come through here.

The network call is isolated behind a transport function so the parsing and the
error handling can be tested without an API key and without uploading audio.

No language is sent, so Saaras detects the language of the audio and returns it as
a BCP-47 code. That code is what decides the language of the answer and of the
reminder Kal speaks back, so it is kept on the transcription instead of thrown away.
"""

import json
import mimetypes
import os
import re
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from .config import sarvam_api_key

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_STT_MODEL = "saaras:v3"
KEY_HEADER = "api-subscription-key"

_WORD = re.compile(r"\S+")
_EDGE = " \t\n\r,.;:!?-\u0964\u0965"


def _word(word):
    """A word with its punctuation and case flattened, for comparing repeats."""
    return word.strip(_EDGE).lower()


def trim_repeated_opening(text, min_words=4, max_words=40):
    """Drop a tail that repeats the opening of the same transcript.

    A recording that runs past the end of its audio, or a phone line that loops its
    first second, comes back with the first few words spoken again at the end. The
    repeat is not new information, but it lands in the goal and in the list of what
    Kal heard as if the person had said it twice, so it is cut where it starts.

    Only a tail that matches the opening word for word is removed, and only when at
    least min_words words repeat, so a note that happens to end the way it began in
    one or two words is left alone.
    """
    if not text:
        return text
    tokens = list(_WORD.finditer(text))
    words = [_word(token.group()) for token in tokens]
    count = len(words)
    if count < min_words * 2:
        return text
    for size in range(min(count // 2, max_words), min_words - 1, -1):
        if words[-size:] == words[:size]:
            trimmed = text[: tokens[count - size].start()].rstrip(_EDGE)
            if trimmed:
                return trimmed
    return text


class SpeechError(RuntimeError):
    """Speech to text failed, with a message worth showing a person."""


@dataclass
class Transcription:
    """What Saaras heard."""

    text: str
    language: str = ""
    language_probability: float = 0.0
    request_id: str = ""
    raw: dict = field(default_factory=dict)

    def is_empty(self):
        return not self.text.strip()


def _multipart(fields, file_field, file_path):
    """Build a multipart/form-data body with the standard library only."""
    boundary = "----kal" + uuid.uuid4().hex
    lines = []
    for name, value in fields.items():
        lines.append("--" + boundary)
        lines.append('Content-Disposition: form-data; name="%s"' % name)
        lines.append("")
        lines.append(str(value))
    filename = os.path.basename(file_path)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    with open(file_path, "rb") as handle:
        payload = handle.read()
    lines.append("--" + boundary)
    lines.append(
        'Content-Disposition: form-data; name="%s"; filename="%s"' % (file_field, filename)
    )
    lines.append("Content-Type: " + content_type)
    lines.append("")
    head = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    tail = ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    return head + payload + tail, "multipart/form-data; boundary=" + boundary


def _urllib_transport(url, headers, body, content_type, timeout):
    """The real network call. Returns (status, parsed JSON or text)."""
    request = urllib.request.Request(url, data=body, method="POST")
    for name, value in headers.items():
        request.add_header(name, value)
    request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
            return response.status, _parse(raw)
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        return error.code, _parse(raw)
    except urllib.error.URLError as error:
        raise SpeechError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def transcribe(
    audio_path,
    api_key=None,
    model=SARVAM_STT_MODEL,
    language_code=None,
    mode=None,
    transport=None,
    timeout=60,
):
    """Transcribe one audio file with Saaras.

    mode says how Saaras returns the words: "transcribe" for the native
    script, "translit" for Latin Hinglish, "translate" for English.

    Raises ConfigError when no key is configured, SpeechError when Sarvam
    answers with an error or the file cannot be read.
    """
    if not audio_path:
        raise SpeechError("no audio file given")
    if not os.path.isfile(audio_path):
        raise SpeechError("audio file not found: " + str(audio_path))

    key = api_key or sarvam_api_key()

    fields = {"model": model}
    if language_code:
        fields["language_code"] = language_code
    if mode:
        fields["mode"] = mode

    body, content_type = _multipart(fields, "file", audio_path)
    headers = {KEY_HEADER: key}
    send = transport or _urllib_transport

    status, payload = send(SARVAM_STT_URL, headers, body, content_type, timeout)

    if status is None or status >= 400:
        message = ""
        if isinstance(payload, dict):
            message = (
                payload.get("message")
                or payload.get("error")
                or payload.get("detail")
                or payload.get("raw")
                or ""
            )
        raise SpeechError(
            "Sarvam speech to text failed with status %s: %s" % (status, message or payload)
        )

    if not isinstance(payload, dict):
        raise SpeechError("Sarvam returned something unexpected: %r" % (payload,))

    text = payload.get("transcript") or payload.get("text") or ""
    return Transcription(
        text=trim_repeated_opening(text),
        language=payload.get("language_code") or payload.get("language") or "",
        language_probability=_probability(payload),
        request_id=payload.get("request_id") or "",
        raw=payload,
    )


def _probability(payload):
    """How sure Saaras was about the language, as a float between 0 and 1.

    Sarvam only sends it when no language was asked for, which is how Kal calls it,
    but an older response without the field must not break a transcription.
    """
    value = payload.get("language_probability")
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0
