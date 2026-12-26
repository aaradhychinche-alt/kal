"""Which languages Kal can hear, answer in and speak, and where the three models differ.

One call goes through three Sarvam models: Saaras hears the voice note, the 105B
model decides what to say, and Bulbul says it out loud. Their language coverage is
not the same, so a language that is listed on one model's page is not automatically
usable end to end.

    Saaras (speech to text)   23 languages: 22 Indian languages and English
    Sarvam 105B (dialogue)    11: ten Indian languages and English
    Bulbul (text to speech)   11: the same ten Indian languages and English

Ten Indian languages and English therefore work end to end, and the other twelve
Indian languages Saaras knows can be heard and read but not answered or spoken.
Every module asks this file instead of hard-coding a code, so the answer to "does
this language actually work" lives in one place, and the README quotes it.

The codes are BCP-47 and come from Sarvam's own pages, not from memory:

    speech to text   https://docs.sarvam.ai/api-reference-docs/speech-to-text/transcribe
    text to speech   https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/how-to/set-the-language
    speakers         https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/bulbul-v3-best-practices
    model coverage   https://docs.sarvam.ai/api/getting-started/models

Odia is `od-IN` on all three of the endpoints Kal calls. Sarvam's realtime speech to
text endpoint is the one that wants `or-IN`, so that spelling is accepted here and
mapped, rather than being rejected as an unknown language.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

# What Kal answers in when the note was left in a language it can hear but not speak.
FALLBACK_CODE = "hi-IN"


@dataclass(frozen=True)
class Language:
    """One language, and which of the three models in a call handle it."""

    code: str
    name: str
    native: str
    speaker: str = ""
    listens: bool = True
    answers: bool = True
    speaks: bool = True

    @property
    def end_to_end(self):
        """True only when all three models handle the language."""
        return self.listens and self.answers and self.speaks

    def describe(self):
        return "%s (%s)" % (self.name, self.code)


# Ten Indian languages and English: Saaras, the 105B model and Bulbul all cover
# these. The speaker is the one Sarvam recommends for that language on bulbul:v3.
END_TO_END: Tuple[Language, ...] = (
    Language("hi-IN", "Hindi", "हिन्दी", "priya"),
    Language("bn-IN", "Bengali", "বাংলা", "roopa"),
    Language("ta-IN", "Tamil", "தமிழ்", "ishita"),
    Language("te-IN", "Telugu", "తెలుగు", "neha"),
    Language("kn-IN", "Kannada", "ಕನ್ನಡ", "neha"),
    Language("ml-IN", "Malayalam", "മലയാളം", "pooja"),
    Language("mr-IN", "Marathi", "मराठी", "ritu"),
    Language("gu-IN", "Gujarati", "ગુજરાતી", "ritu"),
    Language("pa-IN", "Punjabi", "ਪੰਜਾਬੀ", "roopa"),
    Language("od-IN", "Odia", "ଓଡ଼ିଆ", "ritu"),
    Language("en-IN", "English", "English", "ishita"),
)

# Saaras knows these twelve too, so a note left in one is read correctly. Neither
# the 105B model nor Bulbul covers them, so Kal cannot answer or speak in them and
# says so instead of pretending: it answers in the fallback language and the call
# report marks the language as partial.
HEARD_ONLY: Tuple[Language, ...] = (
    Language("as-IN", "Assamese", "অসমীয়া", listens=True, answers=False, speaks=False),
    Language("ur-IN", "Urdu", "اردو", listens=True, answers=False, speaks=False),
    Language("ne-IN", "Nepali", "नेपाली", listens=True, answers=False, speaks=False),
    Language("kok-IN", "Konkani", "कोंकणी", listens=True, answers=False, speaks=False),
    Language("ks-IN", "Kashmiri", "کٲشُر", listens=True, answers=False, speaks=False),
    Language("sd-IN", "Sindhi", "سنڌي", listens=True, answers=False, speaks=False),
    Language("sa-IN", "Sanskrit", "संस्कृतम्", listens=True, answers=False, speaks=False),
    Language("sat-IN", "Santali", "ᱥᱟᱱᱛᱟᱲᱤ", listens=True, answers=False, speaks=False),
    Language("mni-IN", "Manipuri", "ꯃꯤꯇꯩꯂꯣꯟ", listens=True, answers=False, speaks=False),
    Language("brx-IN", "Bodo", "बड़ो", listens=True, answers=False, speaks=False),
    Language("mai-IN", "Maithili", "मैथिली", listens=True, answers=False, speaks=False),
    Language("doi-IN", "Dogri", "डोगरी", listens=True, answers=False, speaks=False),
)

_BY_CODE: Dict[str, Language] = {language.code: language for language in END_TO_END + HEARD_ONLY}

# Sarvam spells Odia `or-IN` on its realtime speech to text endpoint and `od-IN` on
# the REST endpoints Kal calls. Both spellings are accepted.
ALIASES = {"or-in": "od-IN", "or": "od-IN", "od": "od-IN"}


def normalise(code):
    """The canonical code for what Sarvam returned, or "" when there is none."""
    if not code:
        return ""
    cleaned = str(code).strip()
    if not cleaned:
        return ""
    if cleaned in _BY_CODE:
        return cleaned
    lowered = cleaned.lower()
    if lowered in ALIASES:
        return ALIASES[lowered]
    for known in _BY_CODE:
        if known.lower() == lowered:
            return known
    return ""


def lookup(code) -> Optional[Language]:
    """The Language for a code, or None when Kal has never heard of it."""
    return _BY_CODE.get(normalise(code))


def speakable(code):
    """True when Bulbul can say a line in this language."""
    language = lookup(code)
    return bool(language and language.speaks)


def speaker_for(code):
    """The Bulbul voice to use for this language, or "" when it cannot be spoken."""
    language = lookup(code)
    if language is None or not language.speaks:
        return ""
    return language.speaker


def answer_language(code):
    """The language Kal answers and speaks in, and whether it had to fall back.

    A note left in Urdu or Assamese can be read, but the answer cannot be spoken in
    it, so Kal answers in Hindi. The second value says that happened, so the call
    report can admit it instead of claiming ten languages where it has twelve.
    """
    language = lookup(code)
    if language is not None and language.answers and language.speaks:
        return language, False
    return _BY_CODE[FALLBACK_CODE], True


def describe(code):
    """A code as a person would say it, for logs and error messages."""
    language = lookup(code)
    if language is not None:
        return language.describe()
    if code:
        return "unsupported language (%s)" % code
    return "language not detected"


def end_to_end_codes() -> List[str]:
    return [language.code for language in END_TO_END]


def heard_only_codes() -> List[str]:
    return [language.code for language in HEARD_ONLY]


def coverage() -> List[Dict[str, object]]:
    """The table the README prints, built from the same data the code uses."""
    rows = []
    for language in END_TO_END + HEARD_ONLY:
        rows.append(
            {
                "code": language.code,
                "name": language.name,
                "native": language.native,
                "listens": language.listens,
                "answers": language.answers,
                "speaks": language.speaks,
                "end_to_end": language.end_to_end,
            }
        )
    return rows
