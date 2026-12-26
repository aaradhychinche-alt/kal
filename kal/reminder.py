"""The reminder: the line Kal speaks back when the call is over.

Two languages can be in play at once. The note was left in one, and the person can
ask to hear the reminder in another: argue in Tamil on the phone, hear the summary in
Hindi. So the line is translated when those differ, then spoken, and the result says
which language it actually came out in rather than assuming.
"""

from dataclasses import dataclass

from . import languages
from .translate import translate
from .voice import speak


@dataclass
class Reminder:
    """What Kal says back, and in what language."""

    text: str
    language: str
    translated: bool = False
    fell_back: bool = False
    audio: bytes = b""

    def save(self, path):
        with open(path, "wb") as handle:
            handle.write(self.audio)
        return path


def speak_reminder(
    text,
    text_language,
    reminder_language=None,
    api_key=None,
    translate_transport=None,
    voice_transport=None,
):
    """Say the reminder in the language the person chose.

    text_language is the language the line is already written in. reminder_language is
    what the person asked to hear; without it the line is spoken as it is. When the two
    differ the line is translated first, and the result says so.
    """
    spoken_in, text_fell_back = languages.answer_language(text_language)
    target, target_fell_back = languages.answer_language(reminder_language or spoken_in.code)
    fell_back = text_fell_back or target_fell_back

    line = text
    translated = False
    if target.code != spoken_in.code:
        line = translate(
            text,
            target.code,
            source_language_code=spoken_in.code,
            api_key=api_key,
            transport=translate_transport,
        ).text
        translated = True

    audio = speak(line, language_code=target.code, api_key=api_key, transport=voice_transport)

    return Reminder(
        text=line,
        language=target.code,
        translated=translated,
        fell_back=fell_back,
        audio=audio.audio,
    )
