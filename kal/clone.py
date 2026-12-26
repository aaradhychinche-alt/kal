"""An optional reminder voice: Sarvam's instant voice cloning.

The reminder normally comes back in one of Bulbul's stock voices. Voice cloning
lets a person record fifteen seconds of themselves once, and hear the reminder in
their own voice instead, which matters when the reminder is going to be forwarded to
a family member who is not going to read a message.

Two calls, both synchronous: create a saved voice from the reference clip, then
generate with that voice id. The clone is Beta, so this module never pretends it is
part of the main path: nothing here is called unless a voice id is asked for.
"""

import base64
import binascii
import json
import mimetypes
import os
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from . import languages
from .config import sarvam_api_key

SARVAM_CREATE_VOICE_URL = "https://api.sarvam.ai/voices/create"
SARVAM_CLONE_URL = "https://api.sarvam.ai/voices/clone"
KEY_HEADER = "api-subscription-key"
MIN_REFERENCE_SECONDS = 5


class CloneError(RuntimeError):
    """A voice could not be made or used, with a message worth showing a person."""


@dataclass
class ClonedVoice:
    """A saved voice, ready to be used by its id."""

    voice_id: str
    name: str = ""
    reference_text: str = ""
    language: str = ""
    raw: dict = field(default_factory=dict)


@dataclass
class SpokenAs:
    """One line, in the cloned voice."""

    text: str
    audio: bytes
    voice_id: str = ""
    raw: dict = field(default_factory=dict)

    def save(self, path):
        with open(path, "wb") as handle:
            handle.write(self.audio)
        return path


def _delete_transport(url, headers, timeout):
    """DELETE has no body, so it gets its own small transport."""
    request = urllib.request.Request(url, method="DELETE")
    for name, value in headers.items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _parse(response.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as error:
        return error.code, _parse(error.read().decode("utf-8", "replace"))
    except urllib.error.URLError as error:
        raise CloneError("could not reach Sarvam: %s" % error.reason)


def _multipart(fields, file_field, file_path):
    """Build a multipart body. A form with no file in it passes file_path=None."""
    boundary = "----kal" + uuid.uuid4().hex
    lines = []
    for name, value in fields.items():
        lines.append("--" + boundary)
        lines.append('Content-Disposition: form-data; name="%s"' % name)
        lines.append("")
        lines.append(str(value))
    if file_path is None:
        return ("\r\n".join(lines) + "\r\n--" + boundary + "--\r\n").encode("utf-8"), "multipart/form-data; boundary=" + boundary
    filename = os.path.basename(file_path)
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    with open(file_path, "rb") as handle:
        payload = handle.read()
    lines.append("--" + boundary)
    lines.append('Content-Disposition: form-data; name="%s"; filename="%s"' % (file_field, filename))
    lines.append("Content-Type: " + content_type)
    lines.append("")
    head = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    tail = ("\r\n--" + boundary + "--\r\n").encode("utf-8")
    return head + payload + tail, "multipart/form-data; boundary=" + boundary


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
        raise CloneError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def _detail(answer):
    if not isinstance(answer, dict):
        return str(answer)
    error = answer.get("error")
    if isinstance(error, dict):
        return error.get("message") or str(error)
    data = answer.get("data")
    if isinstance(data, dict) and data.get("message"):
        return data["message"]
    return answer.get("message") or answer.get("failure_reasons") or answer.get("raw") or str(answer)


def create_voice(
    reference_path,
    name,
    language_code,
    api_key=None,
    style=None,
    gender=None,
    remove_background_noise=True,
    transport=None,
    timeout=120,
):
    """Turn one short reference clip into a saved voice.

    The clip has to be a real recording of the person whose voice it is: Sarvam
    transcribes it to build the clone, so a synthetic clip would clone a synthetic
    voice and say nothing about the person.
    """
    if not reference_path:
        raise CloneError("no reference clip given")
    if not os.path.isfile(reference_path):
        raise CloneError("reference clip not found: " + str(reference_path))
    if not name or not name.strip():
        raise CloneError("a voice needs a name")

    language = languages.normalise(language_code)
    if not language:
        raise CloneError("unknown language: %s" % language_code)

    key = api_key or sarvam_api_key()
    fields = {
        "name": name.strip(),
        "language": language,
        "remove_background_noise": "true" if remove_background_noise else "false",
    }
    if style:
        fields["style"] = style
    if gender:
        fields["gender"] = gender

    body, content_type = _multipart(fields, "file", reference_path)
    send = transport or _urllib_transport
    status, answer = send(SARVAM_CREATE_VOICE_URL, {KEY_HEADER: key}, body, content_type, timeout)

    if status is None or status >= 400:
        raise CloneError("Sarvam voice cloning failed with status %s: %s" % (status, _detail(answer)))

    data = (answer or {}).get("data") or {}
    voice_id = data.get("voice_id") or ""
    if not voice_id:
        raise CloneError("Sarvam returned no voice id: %r" % (answer,))

    return ClonedVoice(
        voice_id=voice_id,
        name=fields["name"],
        reference_text=data.get("reference_text", ""),
        language=language,
        raw=answer,
    )


def delete_voice(voice_id, api_key=None, transport=None, timeout=60):
    """Remove a saved voice.

    A clone is a recording of a person. It should not be left lying in a workspace
    after a test or a one-off reminder, so removing one is part of the module.
    """
    if not voice_id:
        raise CloneError("no voice id given")

    key = api_key or sarvam_api_key()
    send = transport or _delete_transport
    status, answer = send(
        SARVAM_CREATE_VOICE_URL.replace("/create", "/delete/" + voice_id),
        {KEY_HEADER: key},
        timeout,
    )
    if status is None or status >= 400:
        raise CloneError("Sarvam could not delete the voice, status %s: %s" % (status, _detail(answer)))
    return True


def speak_as(
    voice_id,
    text,
    language_code,
    api_key=None,
    transport=None,
    timeout=60,
):
    """Say one line in a saved voice.

    The endpoint takes multipart form fields, not JSON, and answers with one
    base64 string under `audio_b64`. Both are easy to get wrong and both were.
    """
    if not voice_id:
        raise CloneError("no voice id given")
    if not text or not text.strip():
        raise CloneError("nothing to say: the text is empty")

    language = languages.normalise(language_code)
    if not language:
        raise CloneError("unknown language: %s" % language_code)

    key = api_key or sarvam_api_key()
    body, content_type = _multipart(
        {"voice_id": voice_id, "text": text, "language_code": language},
        "ref_audio",
        None,
    )
    send = transport or _urllib_transport
    status, answer = send(SARVAM_CLONE_URL, {KEY_HEADER: key}, body, content_type, timeout)

    if status is None or status >= 400:
        raise CloneError("Sarvam cloned voice failed with status %s: %s" % (status, _detail(answer)))

    encoded = (answer or {}).get("audio_b64") or (answer or {}).get("audio") or ""
    if not encoded:
        raise CloneError("Sarvam returned no audio for the cloned voice")

    try:
        audio = base64.b64decode(encoded)
    except (binascii.Error, ValueError) as error:
        raise CloneError("Sarvam returned audio that would not decode: %s" % error)

    return SpokenAs(text=text, audio=audio, voice_id=voice_id, raw=answer)
