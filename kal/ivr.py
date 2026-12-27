"""The machine that answers first.

Almost every call starts with a robot: "for existing customers press 1, for
billing press 2, to speak to an executive press 0". A person gets through that by
knowing what they want and guessing which door leads to it. Kal has to do the same
thing from the words alone, and it has to know when to press nothing at all.

Three jobs, kept apart so each can be tested on its own:

    parse_menu()    the words that came down the line -> keys and what each one is
    choose()        which key gets this call to a person who can act on it
    IvrSession      the policy across a whole call: press, wait, zero out, or stop
                    and say what the menu wanted that the request does not say

The menu arrives as text, because that is what a call gives you: the speech to
text of the machine's turn. `review_call()` walks a finished call's transcript the
way Sarvam returns it and reports how the IVR was navigated and where it stopped.

What decides the key: Sarvam Prism, asked as a choice among the keys the menu
actually offered, with a rules fallback for when there is no key or no answer. It
is the same decision model that gates the call, used for the smaller decision
inside it. Nothing here invents a key that was not on the menu.

The fixture menus in tests/test_ivr.py are transcribed from published IVR listings
rather than from recordings, and nothing in this module has been run against a live
phone line. That is said in the README too, because it is the one part of Kal that
cannot be proven without a phone.
"""

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List, Optional

from . import languages
from .config import sarvam_api_key
from .decide import KEY_HEADER, PRISM_MODEL, PRISM_URL

# Keys that usually reach a human, in the order Kal tries them. The voice agent is
# given the same list, so the two paths cannot disagree about how to zero out.
IVR_OPERATOR_KEYS = ("0", "9")

# What Kal presses when a menu offers nothing that fits, before giving up.
HOLD = "hold"

MAX_PRESSES = 4

# The words a menu uses for each thing Kal might be calling about. Only used when
# Prism is unavailable or unsure, and only to pick between keys that were offered.
TOPIC_WORDS = {
    "account": (
        "billing", "bill", "payment", "paid", "account", "existing", "my account",
        "plan", "package", "subscription", "recharge",
    ),
    "leave": (
        "cancel", "cancellation", "disconnect", "disconnection", "close", "surrender",
        "terminate", "refund", "charge", "dispute", "complaint", "grievance",
    ),
    "human": (
        "agent", "executive", "customer care", "operator", "representative",
        "speak to", "talk to", "helpline",
    ),
}

# Words a menu uses to ask for something Kal does not have.
DIGIT_REQUEST = re.compile(
    r"(enter|dial|type|key in)\b[^.]{0,40}?(number|mobile|account|customer id|id|code)",
    re.IGNORECASE,
)

KEY_PATTERNS = (
    # "press 1", "press key 1", "dial 2", "select 3"
    re.compile(r"\b(?:press|dial|select|choose|enter)\s+(?:key\s+)?([0-9*#])", re.IGNORECASE),
    # "1 dabaiye", "2 dabaye", "1 dabakar"
    re.compile(r"([0-9*#])\s*daba(?:iye|ye|kar|o|en)\b", re.IGNORECASE),
    # "कुंजी 1 दबाएं", "1 दबाएँ"
    re.compile(r"(?:कुंजी\s*)?([0-9*#])\s*दबाए"),
    # "1. Billing", "2) Payments", "3 - New connection"
    re.compile(r"^\s*([0-9*#])\s*[\).:\-]\s*\S"),
    # "for billing 1"
    re.compile(r"\bfor\s+[^,.;]{2,60}?[\s,]+([0-9*#])\s*$", re.IGNORECASE),
)

LANGUAGE_WORDS = {}
for _language in languages.END_TO_END + languages.HEARD_ONLY:
    LANGUAGE_WORDS[_language.name.lower()] = _language.code
    if _language.native:
        LANGUAGE_WORDS[_language.native.lower()] = _language.code
LANGUAGE_WORDS["english"] = "en-IN"


def variables():
    """What the voice agent is told about pressing keys, so both paths agree."""
    return {"ivr_operator_keys": ", ".join(IVR_OPERATOR_KEYS)}


class IvrError(RuntimeError):
    """The menu could not be read, or the decision model could not be asked."""


@dataclass(frozen=True)
class Option:
    """One key on the menu, and what the menu says it is for."""

    key: str
    text: str
    language: str = ""

    def describe(self):
        if self.language:
            return "%s: %s (%s)" % (self.key, self.text, languages.describe(self.language))
        return "%s: %s" % (self.key, self.text)


@dataclass
class Menu:
    """What the machine said, as keys."""

    text: str
    options: List[Option] = field(default_factory=list)
    asks_for_digits: bool = False

    def keys(self):
        return [option.key for option in self.options]

    def option(self, key):
        for option in self.options:
            if option.key == key:
                return option
        return None

    def is_menu(self):
        return bool(self.options)

    def describe(self):
        if not self.options:
            if self.asks_for_digits:
                return "no keys, it wants a number"
            return "no keys"
        return " | ".join(option.describe() for option in self.options)


@dataclass
class Move:
    """What Kal does with one turn of the machine."""

    kind: str  # press, wait, give_up
    key: str = ""
    because: str = ""

    def describe(self):
        if self.kind == "press":
            return "press %s (%s)" % (self.key, self.because)
        if self.kind == "wait":
            return "wait (%s)" % self.because
        return "give up (%s)" % self.because


@dataclass
class Choice:
    """Which key, how sure, and what decided it."""

    key: str = HOLD
    confidence: float = 0.0
    because: str = ""
    source: str = ""

    @property
    def is_key(self):
        return self.key not in ("", HOLD)


SENTENCE_SPLIT = re.compile(r"[\n\r|;]+|(?<=[.!?\u0964])\s+")

# "1. Bill payment" and "2) New connection" are a menu with no verb in them. They
# are read first, because splitting that text into sentences would leave a bare
# digit in one clause and the thing it leads to in the next.
NUMBERED_ITEM = re.compile(r"(?m)^\s*([0-9*#])\s*[\).:\-]\s*(\S.*?)\s*$")


def _clauses(text):
    parts = SENTENCE_SPLIT.split(text or "")
    return [part.strip(" \t-") for part in parts if part.strip(" \t-")]


def _key_in(clause):
    """The key this clause offers, or "" when it offers none."""
    for pattern in KEY_PATTERNS:
        match = pattern.search(clause)
        if match:
            return match.group(1)
    return ""


def _description(clause, key):
    """The clause with the key and the words that introduce it taken out."""
    text = re.sub(r"\b(?:press|dial|select|choose|enter)\s+(?:key\s+)?[0-9*#]\b", " ", clause, flags=re.IGNORECASE)
    text = re.sub(r"\bfor\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:कुंजी\s*)?[0-9*#]\s*(?:दबाएं|दबाएँ|दबायें)", " ", text)
    text = text.replace(key, " ", 1) if text.count(key) == 1 else text
    text = re.sub(r"^\s*[\).:\-]\s*", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip(" ,.:-\u0964")
    return text


def _language_of(text):
    lowered = (text or "").lower()
    for word, code in LANGUAGE_WORDS.items():
        if word and word in lowered:
            return code
    return ""


def parse_menu(text):
    """Read what the machine said into keys, without guessing any that were not said."""
    menu = Menu(text=(text or "").strip())
    seen = set()

    for match in NUMBERED_ITEM.finditer(menu.text):
        key, description = match.group(1), match.group(2).strip(" ,.:-")
        fingerprint = (key, description.lower())
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        menu.options.append(Option(key=key, text=description, language=_language_of(description)))

    for clause in _clauses(NUMBERED_ITEM.sub(" ", menu.text)):
        key = _key_in(clause)
        if not key:
            continue
        description = _description(clause, key)
        fingerprint = (key, description.lower())
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        menu.options.append(
            Option(key=key, text=description, language=_language_of(description))
        )
    if not menu.options and DIGIT_REQUEST.search(menu.text):
        menu.asks_for_digits = True
    return menu


def _rules_choice(menu, goal):
    """Pick a key by the words on the menu, for when Prism is not there."""
    wanted = set()
    action = (goal.action or "").lower()
    if action in ("cancel", "refund", "dispute"):
        wanted |= set(TOPIC_WORDS["account"]) | set(TOPIC_WORDS["leave"])
    elif action == "complain":
        wanted |= set(TOPIC_WORDS["leave"]) | set(TOPIC_WORDS["human"])
    elif action in ("upgrade", "reschedule"):
        wanted |= set(TOPIC_WORDS["account"])
    else:
        wanted |= set(TOPIC_WORDS["account"])

    best = None
    best_score = 0
    for option in menu.options:
        lowered = (option.text or "").lower()
        score = sum(1 for word in wanted if word in lowered)
        if score > best_score:
            best, best_score = option, score
    if best is None:
        return Choice(because="no key on the menu matches this request", source="rules")
    return Choice(
        key=best.key,
        confidence=min(1.0, 0.3 + 0.2 * best_score),
        because='the menu says "%s"' % best.text,
        source="rules",
    )


def build_payload(menu, goal):
    """The request Prism gets: the menu, the goal, and the keys that were offered."""
    criteria = {option.key: option.text or "option %s" % option.key for option in menu.options}
    criteria[HOLD] = "Press nothing: none of these options leads to someone who can help with this request"
    return {
        "model": PRISM_MODEL,
        "state": "The menu said: %s\nThe call is about: %s" % (menu.text, goal.sentence()),
        "questions": {
            "option": {
                "type": "choice",
                "instructions": "Which key gets this call to a person who can act on it?",
                "criteria": criteria,
            },
        },
    }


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
        raise IvrError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def choose(menu, goal, language=None, api_key=None, transport=None, timeout=30):
    """Which key to press, or hold when the menu does not answer the question."""
    if not menu.options:
        return Choice(because="the machine did not offer a key", source="menu")
    if len(menu.options) == 1:
        only = menu.options[0]
        return Choice(key=only.key, confidence=1.0, because="it was the only key on the menu", source="menu")

    if language:
        wanted = languages.normalise(language)
        for option in menu.options:
            if option.language and option.language == wanted:
                return Choice(
                    key=option.key,
                    confidence=1.0,
                    because="the menu offers the language the note was left in",
                    source="language",
                )

    key = api_key or sarvam_api_key()
    body = json.dumps(build_payload(menu, goal)).encode("utf-8")
    send = transport or _urllib_transport
    status, answer = send(PRISM_URL, {KEY_HEADER: key}, body, "application/json", timeout)

    if status is None or status >= 400:
        fallback = _rules_choice(menu, goal)
        fallback.because += " (Prism was not reachable)"
        return fallback

    try:
        answers = answer["answers"]["option"]
        picked = answers.get("choice")
        probability = float((answers.get("probabilities") or {}).get(picked, 0.0))
    except (KeyError, TypeError, ValueError):
        fallback = _rules_choice(menu, goal)
        fallback.because += " (Prism answered without a choice)"
        return fallback

    if picked == HOLD or probability < 0.5:
        return Choice(
            key=HOLD,
            confidence=probability,
            because="no key on the menu looked like the right one",
            source="prism",
        )
    option = menu.option(picked) or Option(key=picked, text="")
    return Choice(
        key=picked,
        confidence=probability,
        because='the menu says "%s"' % (option.text or "option %s" % picked),
        source="prism",
    )


class IvrSession:
    """One call's worth of IVR decisions, remembered between turns.

    Every decision is made knowing what was pressed before, because an IVR is a
    loop and the second time the same menu comes back the answer is different.
    """

    def __init__(self, goal, language=None, api_key=None, transport=None, timeout=30, max_presses=MAX_PRESSES):
        self.goal = goal
        self.language = language
        self.api_key = api_key
        self.transport = transport
        self.timeout = timeout
        self.max_presses = max_presses
        self.presses: List[str] = []
        self.menus_seen: List[str] = []
        self.moves: List[Move] = []

    def _operator_key(self, menu=None):
        """The key to a person, but only one the machine actually offered.

        With no menu (the machine is asking for a number rather than reading a
        list) the usual operator keys are tried, because there is nothing to read
        them off. With a menu in hand, a key that was not offered is a guess, and
        Kal does not guess keys.
        """
        if menu is not None:
            for key in IVR_OPERATOR_KEYS:
                if key in menu.keys() and key not in self.presses:
                    return key
            return ""
        for key in IVR_OPERATOR_KEYS:
            if key not in self.presses:
                return key
        return ""

    def _record(self, move):
        self.moves.append(move)
        if move.kind == "press":
            self.presses.append(move.key)
        return move

    def next_move(self, menu_text):
        """What to do with this turn of the machine."""
        text = (menu_text or "").strip()
        if not text:
            return self._record(Move("wait", because="nothing came down the line"))

        menu = parse_menu(text)
        fingerprint = " ".join(text.lower().split())

        if len(self.presses) >= self.max_presses:
            return self._record(
                Move("give_up", because="pressed %d keys already and it is still asking" % len(self.presses))
            )

        if fingerprint in self.menus_seen:
            operator = self._operator_key(menu)
            if operator and operator not in self.presses:
                return self._record(
                    Move("press", key=operator, because="the menu came round again, so zero out")
                )
            return self._record(Move("give_up", because="the menu repeats and there is no way to a person on it"))
        self.menus_seen.append(fingerprint)

        if menu.asks_for_digits and not menu.options:
            operator = self._operator_key()
            if operator and operator not in self.presses:
                return self._record(
                    Move(
                        "press",
                        key=operator,
                        because="it wants a number Kal does not have, so zero out to a person",
                    )
                )
            return self._record(
                Move("give_up", because="the machine wants a number that is not in the request")
            )

        if not menu.options:
            return self._record(Move("wait", because="the machine offered no keys, so hold"))

        choice = choose(
            menu,
            self.goal,
            language=self.language,
            api_key=self.api_key,
            transport=self.transport,
            timeout=self.timeout,
        )
        if choice.is_key:
            return self._record(
                Move("press", key=choice.key, because="%s [%s %.0f%%]" % (choice.because, choice.source, choice.confidence * 100))
            )

        operator = self._operator_key(menu)
        if operator and operator not in self.presses:
            return self._record(
                Move("press", key=operator, because="nothing on the menu fits, so ask for a person")
            )
        return self._record(
            Move("give_up", because="nothing on the menu fits and there is no key to a person")
        )

    def summary(self):
        if not self.moves:
            return "IVR: nothing heard yet"
        return "IVR: %d menus, pressed %s, ended with %s" % (
            len(self.menus_seen),
            ", ".join(self.presses) if self.presses else "nothing",
            self.moves[-1].kind,
        )


@dataclass
class IvrReview:
    """How a finished call went through the machine at the other end."""

    menus: int = 0
    presses: List[str] = field(default_factory=list)
    ended: str = "nothing heard"
    stuck_at: str = ""

    @property
    def reached_a_human(self):
        return self.ended == "wait" or self.ended == "press"

    def summary(self):
        line = "IVR: %d menus, pressed %s, last move %s" % (
            self.menus,
            ", ".join(self.presses) if self.presses else "nothing",
            self.ended,
        )
        if self.stuck_at:
            line += '\nStopped at: "%s"' % self.stuck_at
        return line


def review_call(transcript, goal, language=None, api_key=None, transport=None, timeout=30):
    """Walk a finished call's transcript and say how the IVR was navigated.

    The transcript is the list Sarvam returns on the call webhook, or a list of
    {"role", "en_text"} turns: the machine and the human are both "user" there,
    because they are both the other side of the call.
    """
    session = IvrSession(goal, language=language, api_key=api_key, transport=transport, timeout=timeout)
    for turn in transcript or []:
        if str((turn or {}).get("role") or "") != "user":
            continue
        said = str((turn or {}).get("en_text") or "").strip()
        if not said:
            continue
        menu = parse_menu(said)
        if not menu.options and not menu.asks_for_digits:
            continue
        move = session.next_move(said)
        if move.kind == "give_up":
            return IvrReview(
                menus=len(session.menus_seen),
                presses=list(session.presses),
                ended="give_up",
                stuck_at=said,
            )
    return IvrReview(
        menus=len(session.menus_seen),
        presses=list(session.presses),
        ended=session.moves[-1].kind if session.moves else "nothing heard",
    )
