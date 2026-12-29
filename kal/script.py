"""The words Kal would say on the call, when there is no line to say them on.

Kal cannot dial without a telephony connection and a number to dial from. That is
a fact about the workspace, not a fact about the note, and it is not something to
show a person as an error: the ask is understood, the call is shaped, and the only
thing missing is the phone line.

So this module writes the call out. It builds the lines the agent would speak, in
the order it would speak them, from this note's own ask: what it opens with, how it
identifies itself, who it asks for, the questions it puts to this company about
this request, what it offers to prove who it is calling for, and how it closes for
a reference number. A cancellation of a broadband line and a claim on an insurance
policy get different questions, because they are different calls.

Nothing here dials, and nothing here invents a result. There is no reference
number in this file, no transcript and no outcome, because there is no call.
"""

from dataclasses import dataclass, field
from typing import List

from .goal import Goal


@dataclass(frozen=True)
class Step:
    """One line of the call, and what it is doing there."""

    label: str
    text: str


@dataclass
class CallScript:
    """The call as it would be spoken, in order."""

    steps: List[Step] = field(default_factory=list)

    def as_dict(self):
        return {"steps": [{"label": step.label, "text": step.text} for step in self.steps]}

    def spoken(self):
        """Only the words, for a test or a reader that does not want the labels."""
        return [step.text for step in self.steps]


# Who the agent needs to reach, per action. The call is the same shape every time;
# what changes is the person on the other end of it.
HANDLES = {
    "cancel": "take a cancellation today",
    "refund": "check a refund that has not arrived",
    "dispute": "correct a charge on a bill",
    "reschedule": "move an appointment",
    "complain": "log a complaint and take it up the chain",
    "upgrade": "change a plan on the account",
}

# The questions, per action. Each one is something this company can answer and the
# person needs before the call is worth anything: the account, the money, the date
# and the record. Months from the note are added where they matter.
QUESTIONS = {
    "cancel": (
        "Which plan is this on, and what is the account number on the last bill?",
        "What is the last date I can cancel so that next month is not billed?",
        "Is there a final bill, and how much of the advance comes back, and by when?",
        "Does the notice period start today, and is there a cancellation charge?",
    ),
    "refund": (
        "What is the refund or claim number, and when was it raised?",
        "What is still missing from your side, and who is holding it?",
        "How much is being refunded, and when does it reach the account?",
        "Which bill or policy does it come out of, and is there a credit note?",
    ),
    "dispute": (
        "Which bill is this, and what does it say was charged?",
        "What should the charge have been instead?",
        "When will the correction show on the account, and will I get a credit note?",
        "Who is making the correction, and what is their name?",
    ),
    "reschedule": (
        "What is the appointment reference, and what date is it booked for?",
        "Can it move to a later date, and who confirms the new one?",
        "What is the new date and time, and what is the reference for the change?",
    ),
    "complain": (
        "What is the complaint or ticket number for this?",
        "What does your record say the complaint is about?",
        "Who owns it now, and when is the next update due?",
        "If it is not fixed by then, who does it go to next?",
    ),
    "upgrade": (
        "Which plan is the line on now, and what does the change cost?",
        "From which date does the new plan apply?",
        "Is there a lock-in on it, and what does it cost to leave?",
    ),
}

# An ask Kal could not name. Still a call, still questions, just the plain ones.
GENERIC_QUESTIONS = (
    "Can you find the account this is about, and tell me what you have on it?",
    "What do you need from the person to act on this?",
    "Who is handling it, and when will it be done?",
)


def _about(goal):
    """The subject, as a phrase that survives being read aloud."""
    subject = (goal.subject or "").strip().rstrip(".")
    if not subject:
        return "a request that was left as a voice note"
    # A model-written subject arrives capitalised ("Broadband cancellation and
    # router issue"); in the middle of a sentence it reads better in lower case,
    # unless it is an acronym or a name.
    if len(subject) > 1 and subject[0].isupper() and subject[1].islower():
        subject = subject[0].lower() + subject[1:]
    return subject


def _months(goal):
    months = [month for month in (goal.months or []) if month]
    if not months:
        return ""
    if len(months) == 1:
        return months[0]
    return ", ".join(months[:-1]) + " and " + months[-1]


def build_script(goal, company=""):
    """The call Kal would make for this goal, as ordered steps."""
    action = goal.action or ""
    about = _about(goal)
    months = _months(goal)
    company = (company or "").strip()

    steps = []

    steps.append(Step(
        "opens",
        "Hello. This is Kal, an AI assistant. I am calling about %s." % about,
    ))
    steps.append(Step(
        "says who it is",
        "I am an AI assistant, not a person, and this is not a recording. I am calling on "
        "behalf of the person who asked me to make this call.",
    ))
    steps.append(Step(
        "asks for",
        "I would like to speak to someone who can %s."
        % HANDLES.get(action, "deal with this request"),
    ))

    if action == "cancel" and months:
        steps.append(Step(
            "asks",
            "%s is the month in question: the person is not paying for it." % months.capitalize(),
        ))
    elif months:
        steps.append(Step(
            "asks",
            "The months in question are %s. I want the answer for those months." % months,
        ))

    for question in QUESTIONS.get(action, GENERIC_QUESTIONS):
        steps.append(Step("asks", question))

    if (goal.reason or "").strip():
        steps.append(Step(
            "gives the reason",
            "The reason I was given is this: %s. I want it noted against the request."
            % goal.reason.strip().rstrip("."),
        ))

    for point in (goal.points or []):
        point = (point or "").strip().rstrip(".")
        if not point:
            continue
        steps.append(Step("raises", "I also want this on the record: %s." % point))

    steps.append(Step(
        "offers",
        "If you need to check who I am calling for, I can give the account number, the phone "
        "number on the account and the amount of the last bill, and the person can confirm "
        "from this number.",
    ))
    steps.append(Step(
        "closes",
        "Before we finish, please read me the reference number for this call, and read back "
        "what has been agreed and when it takes effect.",
    ))

    if company:
        steps.insert(0, Step("dials", company))

    return CallScript(steps=steps)
