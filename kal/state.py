"""The state of one phone call.

Kal makes a call in stages: it plans, it dials, it gets stuck in an IVR, it
argues with a human, and then it either wins something or it does not. This
module keeps that progress in one object so the rest of the code never has to
guess where a call is.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import List


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Speaker(str, Enum):
    """Who said a line."""

    KAL = "kal"
    IVR = "ivr"
    AGENT = "agent"
    HUMAN = "human"


class Stage(str, Enum):
    """Where a call has got to."""

    NEW = "new"
    PLANNING = "planning"
    DIALLING = "dialling"
    IVR = "ivr"
    NEGOTIATING = "negotiating"
    DONE = "done"
    FAILED = "failed"


FINISHED_STAGES = (Stage.DONE, Stage.FAILED)


@dataclass
class Turn:
    """One line in the call transcript."""

    speaker: Speaker
    text: str
    at: str = field(default_factory=_now)


@dataclass
class CallState:
    """Everything Kal knows about the call it is making."""

    goal: str
    target: str = ""
    stage: Stage = Stage.NEW
    turns: List[Turn] = field(default_factory=list)
    outcome: str = ""
    reference: str = ""

    def add_turn(self, speaker, text):
        """Record a line. A finished call accepts no new lines."""
        if self.is_finished():
            raise ValueError("call is already finished; not recording: " + text)
        speaker = Speaker(speaker)
        turn = Turn(speaker=speaker, text=text)
        self.turns.append(turn)
        return turn

    def move_to(self, stage):
        """Move the call forward. Finished calls stay finished."""
        if self.is_finished():
            raise ValueError("call is already finished at stage " + self.stage.value)
        self.stage = Stage(stage)
        return self.stage

    def finish(self, outcome, reference=""):
        """Close the call with what was agreed and, if any, the reference number."""
        if self.is_finished():
            raise ValueError("call is already finished at stage " + self.stage.value)
        self.outcome = outcome.strip()
        self.reference = reference.strip()
        self.stage = Stage.DONE if self.outcome else Stage.FAILED
        return self.stage

    def is_finished(self):
        return self.stage in FINISHED_STAGES

    def last_human_turn(self):
        """The most recent thing a person on the other end said."""
        for turn in reversed(self.turns):
            if turn.speaker in (Speaker.HUMAN, Speaker.AGENT):
                return turn
        return None

    def summary(self):
        """A short plain-text report, the thing the user actually wants back."""
        lines = ["Goal: " + self.goal]
        if self.target:
            lines.append("Called: " + self.target)
        lines.append("Stage: " + self.stage.value)
        if self.outcome:
            lines.append("Outcome: " + self.outcome)
        if self.reference:
            lines.append("Reference: " + self.reference)
        lines.append("Turns: {}".format(len(self.turns)))
        return "\n".join(lines)
