"""Ask Sarvam Prism whether a note is worth spending a call on.

The moment Kal dials, money starts moving: speech in, speech out, a model turn
for every exchange, and the call itself. In front of that spend there is one
question worth asking, and it is a decision rather than a sentence: is this note
a request that needs a phone call at all, and if it is, what does the caller want
done?

That is what Sarvam Prism is for. It is a decision model, not a chat model: Kal
sends the note as the state and two typed questions, and gets back a probability
for every option instead of a sentence to parse. It costs four rupees per million
input tokens and nothing for output, so gating a call on it costs a fraction of a
paisa, and the answer arrives already typed.

    callable   yes/no     does this note need a call to a company?
    intent     pick one   cancel, refund, dispute, reschedule, complain,
                          upgrade, or none

The rules in goal.py stay, and stay first: they are free and they are right on
the phrasings they list. Prism backs them where they are weak (Hinglish that uses
none of the words the rules know, a request phrased in a way nobody wrote a rule
for) and overrules them where the note is not a call at all ("remind me to buy
milk"). When Prism is not sure, the answer is neither: Kal asks the person
instead of spending a call on a guess, which is what the model's calibrated
confidence is for.

Docs: https://docs.sarvam.ai/api/token-factory/models/sarvam-prism
"""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .config import sarvam_api_key
from .goal import ACTIONS, Goal

PRISM_URL = "https://api.sarvam.ai/v2/systemone"
PRISM_MODEL = "sarvam-prism"
KEY_HEADER = "api-subscription-key"

# Prism's probabilities are calibrated, so a threshold is a safe way to automate.
# At or above SURE_AT Kal acts on the answer; between CALL_AT and SURE_AT it asks
# the person; below CALL_AT the note is not a request for a call at all.
CALL_AT = 0.5
SURE_AT = 0.8

NONE = "none"

CALLABLE_CRITERIA = {
    "true": "It asks for something to be done about an account, a service, a bill or a booking, "
    "which takes a phone call to the company",
    "false": "It is a reminder, a shopping list, a question, a note to keep, or small talk",
}

# Every action goal.py can return, plus the option that says nothing is being
# asked for. tests/test_decide.py fails if the two lists drift apart.
INTENT_CRITERIA = {
    "cancel": "Stop or close a service, a connection or a subscription",
    "refund": "Get money back for something already paid",
    "dispute": "Argue about a charge or a bill that is wrong",
    "reschedule": "Move a booking, an appointment or a date",
    "complain": "Escalate a complaint about how something was handled",
    "upgrade": "Increase, change or add to a plan",
    NONE: "Nothing is being asked for",
}


class DecisionError(RuntimeError):
    """Prism could not be reached, or answered with something unusable."""


@dataclass
class Decision:
    """What Prism decided about one note."""

    callable_probability: float = 0.0
    action: str = NONE
    action_probability: float = 0.0
    probabilities: dict = field(default_factory=dict)
    tokens: int = 0
    raw: dict = field(default_factory=dict)

    @property
    def wants_something(self):
        """True when the best action beats "nothing is being asked for".

        Two nearby actions can split the vote, refund and dispute over the same wrong
        bill for instance, and that split says nothing about whether the person wants
        something done. What matters is that an action beats doing nothing.
        """
        if self.action in ("", NONE):
            return False
        return self.action_probability > self.probabilities.get(NONE, 0.0)

    @property
    def wants_call(self):
        """True when Prism thinks this is a call request that asks for something."""
        return self.callable_probability >= CALL_AT and self.wants_something

    @property
    def verdict(self):
        """call, ask or no call.

        "ask" is the honest third answer: Prism is a coin toss on this note, so
        the person who left it gets one question instead of a wasted call.
        """
        if not self.wants_call:
            return "no call"
        # Sure it is a call, and enough of an idea what it wants to argue it. The
        # action only names the intent; the call carries every point either way, so
        # a split between two nearby actions (refund and dispute both mean billing)
        # does not need to stop the call.
        if self.callable_probability >= SURE_AT and self.wants_something:
            return "call"
        return "ask"

    def describe(self):
        """One line a person can read, with the numbers that decided it."""
        if self.action == NONE or not self.action:
            wanted = "nothing to do"
        else:
            wanted = "%s (%.0f%% sure)" % (self.action, self.action_probability * 100)
        return "Call for this note: %.0f%% | Wants: %s | Verdict: %s" % (
            self.callable_probability * 100,
            wanted,
            self.verdict,
        )


STATE_PREFIX = "A person left this note for an assistant that makes phone calls.\nNote: "


def build_payload(note):
    """The request Prism gets: one state, two typed questions, nothing to parse.

    The state says what the note is for, because a note read cold ("my broadband is
    not working, the bill is wrong, I live in Pune") reads like a complaint rather
    than a request, and the question Prism is being asked is whether it is one.
    """
    return {
        "model": PRISM_MODEL,
        "state": STATE_PREFIX + (note or "").strip(),
        "questions": {
            "callable": {
                "type": "noul",
                "instructions": "Does this note ask for a phone call to a company to get something done?",
                "criteria": dict(CALLABLE_CRITERIA),
            },
            "intent": {
                "type": "choice",
                "instructions": "What does the caller want done?",
                "criteria": dict(INTENT_CRITERIA),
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
        raise DecisionError("could not reach Sarvam: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def read_answers(answer):
    """Turn Prism's response into a Decision, or say why it is unusable."""
    if not isinstance(answer, dict):
        raise DecisionError("Prism answered with something that is not JSON: %r" % (answer,))
    answers = answer.get("answers")
    if not isinstance(answers, dict):
        raise DecisionError("Prism answered without answers: %r" % (answer,))

    callable_answer = answers.get("callable") or {}
    intent_answer = answers.get("intent") or {}
    if "noul" not in callable_answer:
        raise DecisionError("Prism did not answer the callable question: %r" % (answer,))

    probabilities = intent_answer.get("probabilities") or {}
    usage = answer.get("usage") or {}
    return Decision(
        callable_probability=float(callable_answer.get("noul") or 0.0),
        action=intent_answer.get("choice") or NONE,
        action_probability=float(probabilities.get(intent_answer.get("choice"), 0.0)),
        probabilities={key: float(value) for key, value in probabilities.items()},
        tokens=int(usage.get("input_tokens") or 0),
        raw=answer,
    )


def decide(note, api_key=None, transport=None, timeout=60):
    """Ask Prism whether this note is a call, and what it wants done."""
    key = api_key or sarvam_api_key()
    body = json.dumps(build_payload(note)).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(PRISM_URL, {KEY_HEADER: key}, body, "application/json", timeout)
    if status is None or status >= 400:
        detail = ""
        if isinstance(answer, dict):
            error = answer.get("error")
            if isinstance(error, dict):
                detail = error.get("message", "")
            detail = detail or answer.get("message") or answer.get("raw") or ""
        raise DecisionError("Sarvam Prism failed with status %s: %s" % (status, detail or answer))

    return read_answers(answer)


def sharpen(goal, decision):
    """Let Prism name the action when the rules could not.

    The rules are kept as the first reader of a note, and Prism is only allowed
    to fill a gap: an action the rules missed, and only when Prism is sure of it.
    Nothing the rules did read is thrown away.
    """
    if goal.action or decision.action in ("", NONE):
        return goal
    if decision.action_probability < SURE_AT:
        return goal
    if decision.action not in ACTIONS:
        return goal
    return Goal(
        action=decision.action,
        subject=goal.subject,
        reason=goal.reason,
        months=list(goal.months),
        raw=goal.raw,
    )
