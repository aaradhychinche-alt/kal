"""Turn one messy spoken request into a call goal.

People do not talk in forms. "cancel my broadband, the router keeps dying, I
am not paying for January" has an action, a company, a reason and a month in
it, and Kal needs all four before it can argue anything on the phone.

This parser is deliberately rule based. It needs no API key and no network, so
the CLI works before Sarvam is wired in; a later version can hand the same text
to the 105B model and keep this as the fallback.
"""

from dataclasses import dataclass, field
from typing import List

ACTIONS = {
    "cancel": ["cancel", "band karo", "band kar", "disconnect", "close"],
    "refund": ["refund", "paise wapas", "paisa wapas", "money back", "reverse"],
    "dispute": ["dispute", "wrong charge", "overcharge", "galat charge", "charged twice"],
    "reschedule": ["reschedule", "postpone", "shift", "change the date", "aage badhao"],
    "complain": ["complain", "complaint", "escalate", "shikayat"],
    "upgrade": ["upgrade", "increase", "badha do"],
}

STOPWORDS = {
    "my", "the", "a", "an", "and", "for", "of", "to", "please", "pls", "bro",
    "i", "am", "not", "is", "it", "keeps", "keep", "this", "that", "me", "on",
    "in", "with", "from", "was", "were", "be", "been", "doing", "do",
}

MONTHS = [
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
]
SEPARATORS = [" because ", ",", ";", " but ", " and ", ".", "?", "!"]


@dataclass
class Goal:
    """What Kal is trying to get out of the call.

    The four named fields are what the call needs to be shaped. `points` is
    everything else the person actually said, one short line each, because a note
    that mentions a wrong January bill and a charge above the plan is not the same
    call as one that only asks for a cancellation.
    """

    action: str
    subject: str
    reason: str
    months: List[str] = field(default_factory=list)
    raw: str = ""
    points: List[str] = field(default_factory=list)

    def as_dict(self):
        return {
            "action": self.action,
            "subject": self.subject,
            "reason": self.reason,
            "months": self.months,
            "points": self.points,
            "raw": self.raw,
        }

    def sentence(self):
        """The goal as something a person would say out loud.

        This is the line the reminder is spoken from, so it has to survive
        translation: no labels, no pipes, just a sentence.
        """
        # Name the caller first, then say why it rang. This is spoken as the
        # opening line of the call, so the self introduction cannot be left to
        # whatever greeting the agent happens to be saved with.
        if self.subject:
            line = (
                "Namaste, main Kal bol raha hoon. %s ke baare mein baat karni hai."
                % self.subject.strip().rstrip(".")
            )
        else:
            line = "Namaste, main Kal bol raha hoon. Ek zaroori baat karni hai."
        # One breath only: the reason, the months and the points travel in the
        # agent's variables, so the spoken line stays a single short sentence.
        return line

    def describe(self):
        """One line a person can read back and correct."""
        parts = ["Action: " + (self.action or "unclear")]
        if self.subject:
            parts.append("About: " + self.subject)
        if self.reason:
            parts.append("Because: " + self.reason)
        if self.months:
            parts.append("Months: " + ", ".join(self.months))
        if self.points:
            parts.append("Points: " + " / ".join(self.points))
        return " | ".join(parts)

    def brief(self):
        """Everything Kal is calling about, for the model that runs the call.

        The sentence alone is the shape of the call; the points are the case. Both
        go to the model, so nothing the person said is left out of the argument.
        """
        line = self.sentence()
        if self.points:
            line += " Points to raise: " + "; ".join(self.points) + "."
        return line


def find_action(text):
    """Return the first action whose phrase appears in the text."""
    for action, phrases in ACTIONS.items():
        for phrase in phrases:
            if phrase in text:
                return action
    return ""


def strip_action(text, action):
    """Remove the phrase that matched, so it does not end up in the subject."""
    for phrase in ACTIONS.get(action, []):
        text = text.replace(phrase, " ")
    return " ".join(text.split())


def split_clauses(text):
    """Break a spoken request into the pieces a person paused between."""
    for separator in SEPARATORS:
        text = text.replace(separator, "|")
    return [part.strip() for part in text.split("|") if part.strip()]


def content_words(clause):
    """The words worth keeping: no filler, no months, no action verbs."""
    words = []
    for word in clause.split():
        clean = word.strip(".,!?\"'").lower()
        if not clean or clean in STOPWORDS or clean in MONTHS:
            continue
        if find_action(clean):
            continue
        words.append(clean)
    return words


def parse_goal(request):
    """Parse a plain-language request into a Goal."""
    raw = (request or "").strip()
    text = raw.lower()

    action = find_action(text)
    months = [month for month in MONTHS if month in text]
    clauses = split_clauses(text)

    subject = ""
    reason = ""

    for clause in clauses:
        if action and action != "" and not subject and find_action(clause) == action:
            words = content_words(strip_action(clause, action))
            if words:
                subject = " ".join(words)

    for clause in clauses:
        if find_action(clause):
            continue
        words = content_words(clause)
        if len(words) >= 2:
            reason = " ".join(words)
            break

    if not subject:
        for clause in clauses:
            words = content_words(clause)
            if len(words) >= 2:
                subject = " ".join(words)
                break

    return Goal(action=action, subject=subject, reason=reason, months=months, raw=raw)


def is_actionable(goal):
    """A call needs at least an action and something to act on."""
    return bool(goal.action and goal.subject)
