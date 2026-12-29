"""The outbound call, through Sarvam Voice Agents.

Kal does not own a telephone line and does not pretend to. The call itself is a
Sarvam Voice Agent: an agent committed in the Voice Agents workspace holds the
instruction for the call, speaks Hindi (or whichever language the note was left
in) with Bulbul, listens with Saaras, and argues with the IVR and the human. Kal's
job is to hand that agent one well-formed call and to read back what happened.

So this module is two things:

    place_call()    one outbound call, through Instant Outbound, with the goal as
                    the agent's variables and the language as its starting language
    read_report()   the webhook Sarvam posts when the call ends, turned into an
                    outcome, a transcript and the reference number

What it needs, and does not have yet: a Voice Agents workspace (its own API key,
org id and workspace id), a committed agent, a telephony connection with a number
to dial from, and a number to dial. All seven come from the environment through
config.voice_setup(), and if any is missing Kal says exactly which and where the
value lives rather than inventing a call path that would fail at the first hop.

Docs:
    https://docs.sarvam.ai/api-reference/instant-outbound/create
    https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload
"""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List

from . import ivr, languages
from .config import VoiceSetup, voice_setup
from .state import CallState, Speaker

# Where Sarvam posts the outcome of a call. The production page is the default,
# so a call placed from the deployment comes back with its transcript; the
# environment can point it somewhere else.
DEFAULT_WEBHOOK_URL = (os.environ.get("KAL_WEBHOOK_URL") or "").strip() or (
    "https://kal-pi-nine.vercel.app/api/webhook"
)

APPS_BASE = "https://apps.sarvam.ai/api"
OUTBOUND_PATH = "/outbounds/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds"
KEY_HEADER = "X-API-Key"

# The languages a Voice Agent can be started in, spelled the way the API spells
# them. Kal's own table is keyed by BCP-47, so the name is looked up there.
AGENT_LANGUAGE_NAMES = (
    "Bengali", "Gujarati", "Kannada", "Malayalam", "Tamil", "Telugu",
    "Punjabi", "Sanskrit", "Odia", "Marathi", "Hindi", "English", "Assamese",
)

# The variables the committed agent reads. The instruction lives in the
# dashboard, so these names are the contract between Kal and that instruction.
GOAL_VARIABLES = ("goal_action", "goal_subject", "goal_reason", "goal_months", "goal_sentence", "goal_points")

# Whatever the agent's instruction is told to collect at the end of the call, the
# reference number is the one thing the person asked for.
REFERENCE_KEYS = (
    "reference_number", "reference_no", "reference", "ref_no",
    "complaint_id", "ticket_id", "case_id",
)


class CallError(RuntimeError):
    """The call could not be placed, with a message worth showing a person."""


@dataclass
class CallAttempt:
    """A call Sarvam accepted. The outcome arrives later, on the webhook."""

    attempt_id: str
    raw: dict = field(default_factory=dict)


@dataclass
class CallReport:
    """What came back from one finished call attempt."""

    attempt_id: str = ""
    status: str = ""
    duration: float = 0.0
    transcript: List[dict] = field(default_factory=list)
    variables: dict = field(default_factory=dict)
    interaction_id: str = ""
    failure_reason: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def connected(self):
        return self.status == "connected"

    @property
    def reference(self):
        """The reference number the call came back with, if the agent got one."""
        lowered = {str(key).lower(): value for key, value in (self.variables or {}).items()}
        for key in REFERENCE_KEYS:
            value = lowered.get(key)
            if value:
                return str(value).strip()
        return ""

    @property
    def outcome(self):
        """What was agreed, in the agent's own words when it recorded any."""
        lowered = {str(key).lower(): value for key, value in (self.variables or {}).items()}
        for key in ("outcome", "disposition", "result", "what_was_agreed"):
            value = lowered.get(key)
            if value:
                return str(value).strip()
        if self.connected:
            return "call connected, nothing recorded"
        return "call " + (self.status or "unknown")

    def summary(self):
        lines = ["Call " + (self.attempt_id or "(unknown attempt)") + ": " + (self.status or "unknown")]
        if self.duration:
            lines.append("Duration: %.1fs" % self.duration)
        lines.append("Outcome: " + self.outcome)

Kal does not own a telephone line and does not pretend to. The call itself is a
Sarvam Voice Agent: an agent committed in the Voice Agents workspace holds the
instruction for the call, speaks Hindi (or whichever language the note was left
in) with Bulbul, listens with Saaras, and argues with the IVR and the human. Kal's
job is to hand that agent one well-formed call and to read back what happened.

So this module is two things:

    place_call()    one outbound call, through Instant Outbound, with the goal as
                    the agent's variables and the language as its starting language
    read_report()   the webhook Sarvam posts when the call ends, turned into an
                    outcome, a transcript and the reference number

What it needs, and does not have yet: a Voice Agents workspace (its own API key,
org id and workspace id), a committed agent, a telephony connection with a number
to dial from, and a number to dial. All seven come from the environment through
config.voice_setup(), and if any is missing Kal says exactly which and where the
value lives rather than inventing a call path that would fail at the first hop.

Docs:
    https://docs.sarvam.ai/api-reference/instant-outbound/create
    https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload
"""

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import List

from . import ivr, languages
from .config import VoiceSetup, voice_setup
from .state import CallState, Speaker

# Where Sarvam posts the outcome of a call. The production page is the default,
# so a call placed from the deployment comes back with its transcript; the
# environment can point it somewhere else.
DEFAULT_WEBHOOK_URL = (os.environ.get("KAL_WEBHOOK_URL") or "").strip() or (
    "https://kal-pi-nine.vercel.app/api/webhook"
)

APPS_BASE = "https://apps.sarvam.ai/api"
OUTBOUND_PATH = "/outbounds/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds"
KEY_HEADER = "X-API-Key"

# The languages a Voice Agent can be started in, spelled the way the API spells
# them. Kal's own table is keyed by BCP-47, so the name is looked up there.
AGENT_LANGUAGE_NAMES = (
    "Bengali", "Gujarati", "Kannada", "Malayalam", "Tamil", "Telugu",
    "Punjabi", "Sanskrit", "Odia", "Marathi", "Hindi", "English", "Assamese",
)

# The variables the committed agent reads. The instruction lives in the
# dashboard, so these names are the contract between Kal and that instruction.
GOAL_VARIABLES = ("goal_action", "goal_subject", "goal_reason", "goal_months", "goal_sentence", "goal_points")

# Whatever the agent's instruction is told to collect at the end of the call, the
# reference number is the one thing the person asked for.
REFERENCE_KEYS = (
    "reference_number", "reference_no", "reference", "ref_no",
    "complaint_id", "ticket_id", "case_id",
)


class CallError(RuntimeError):
    """The call could not be placed, with a message worth showing a person."""


@dataclass
class CallAttempt:
    """A call Sarvam accepted. The outcome arrives later, on the webhook."""

    attempt_id: str
    raw: dict = field(default_factory=dict)


@dataclass
class CallReport:
    """What came back from one finished call attempt."""

    attempt_id: str = ""
    status: str = ""
    duration: float = 0.0
    transcript: List[dict] = field(default_factory=list)
    variables: dict = field(default_factory=dict)
    interaction_id: str = ""
    failure_reason: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def connected(self):
        return self.status == "connected"

    @property
    def reference(self):
        """The reference number the call came back with, if the agent got one."""
        lowered = {str(key).lower(): value for key, value in (self.variables or {}).items()}
        for key in REFERENCE_KEYS:
            value = lowered.get(key)
            if value:
                return str(value).strip()
        return ""

    @property
    def outcome(self):
        """What was agreed, in the agent's own words when it recorded any."""
        lowered = {str(key).lower(): value for key, value in (self.variables or {}).items()}
        for key in ("outcome", "disposition", "result", "what_was_agreed"):
            value = lowered.get(key)
            if value:
                return str(value).strip()
        if self.connected:
            return "call connected, nothing recorded"
        return "call " + (self.status or "unknown")

    def summary(self):
        lines = ["Call " + (self.attempt_id or "(unknown attempt)") + ": " + (self.status or "unknown")]
        if self.duration:
            lines.append("Duration: %.1fs" % self.duration)
        lines.append("Outcome: " + self.outcome)
        if self.reference:
            lines.append("Reference: " + self.reference)
        if self.failure_reason:
            lines.append("Failed because: " + self.failure_reason)
        lines.append("Turns: %d" % len(self.transcript))
        return "\n".join(lines)


def e164(number):
    """The number in the one shape the telephony provider accepts, or a clear error."""
    cleaned = "".join(character for character in str(number or "").strip() if character not in " -()")
    if not cleaned.startswith("+"):
        raise CallError(
            "a number to dial has to be in E.164 with the country code, such as +918041234567; got %r"
            % (number,)
        )
    digits = cleaned[1:]
    if not digits.isdigit() or not 8 <= len(digits) <= 15:
        raise CallError("%r is not a phone number in E.164" % (number,))
    return cleaned


def agent_language(code):
    """The Voice Agents spelling of a language, or "" when it cannot start a call."""
    language = languages.lookup(code)
    if language is None or not language.end_to_end:
        return ""
    return language.name if language.name in AGENT_LANGUAGE_NAMES else ""


def goal_variables(goal):
    """The goal, as the variables the committed agent's instruction reads."""
    return {
        "goal_action": goal.action,
        "goal_subject": goal.subject,
        "goal_reason": goal.reason,
        "goal_months": ", ".join(goal.months),
        "goal_sentence": goal.sentence(),
        "goal_points": "; ".join(goal.points),
    }


def outbound_url(setup):
    return APPS_BASE + OUTBOUND_PATH.format(
        org_id=setup.org_id, workspace_id=setup.workspace_id
    )


def opening_for(goal):
    """The first thing Kal says: who is calling, then why.

    The saved greeting cannot be trusted to introduce Kal, so every call opens
    with this line instead: the name first, then the ask the note carried.
    """
    subject = (getattr(goal, "subject", "") or "").strip().rstrip(".")
    if subject:
        return "Namaste, main Kal bol raha hoon. " + subject + " ke baare mein baat karni hai."
    return "Namaste, main Kal bol raha hoon. " + goal.sentence().strip()


def build_call(goal, to_number, setup, language=None, webhook_url=None, metadata=None, opening_line=None):
    """The Instant Outbound request for one goal.

    Kept separate from the network so the shape can be read and tested: the agent
    id and version name the committed agent, the connection and number name the
    line it dials from, the variables carry the goal, and the language sets what
    the agent speaks first.
    """
    overrides = {}
    # The first thing the agent says is the goal itself, so the call opens with
    # why Kal rang rather than whatever greeting the agent was saved with.
    if not opening_line:
        opening_line = opening_for(goal)
    spoken = agent_language(language) if language else ""
    if spoken:
        overrides["initial_language_name"] = spoken
    if opening_line:
        overrides["initial_bot_message"] = opening_line

    app_config = {
        "app_id": setup.app_id,
        "app_version": setup.app_version,
        "connection_config": {
            "connection_id": setup.connection_id,
            "agent_phone_number": e164(setup.agent_phone_number),
        },
        "agent_variables": dict(goal_variables(goal), **ivr.variables()),
    }
    if overrides:
        app_config["app_overrides"] = overrides

    payload = {
        "app_config": app_config,
        "user_config": {"user_phone_number": e164(to_number)},
    }
    if webhook_url:
        payload["webhook_config"] = {"url": webhook_url, "metadata": metadata or {}}
    return payload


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
        raise CallError("could not reach Sarvam Voice Agents: %s" % error.reason)


def _parse(raw):
    try:
        return json.loads(raw)
    except ValueError:
        return {"raw": raw}


def place_call(
    goal,
    to_number,
    setup=None,
    language=None,
    webhook_url=None,
    metadata=None,
    opening_line=None,
    transport=None,
    timeout=60,
):
    """Dial the number and argue the goal, through Sarvam Voice Agents."""
    settings = setup or voice_setup()
    webhook_url = webhook_url or DEFAULT_WEBHOOK_URL
    payload = build_call(
        goal,
        to_number,
        settings,
        language=language,
        webhook_url=webhook_url,
        metadata=metadata,
        opening_line=opening_line,
    )
    body = json.dumps(payload).encode("utf-8")
    send = transport or _urllib_transport

    status, answer = send(
        outbound_url(settings), {KEY_HEADER: settings.api_key}, body, "application/json", timeout
    )
    if status is None or status >= 400:
        detail = ""
        if isinstance(answer, dict):
            error = answer.get("error")
            if isinstance(error, dict):
                details = error.get("data") or {}
                detail = error.get("message", "")
                if isinstance(details, dict) and details.get("details"):
                    detail = "%s (%s)" % (detail, details["details"])
            detail = detail or answer.get("message") or answer.get("detail") or answer.get("raw") or ""
        raise CallError("Sarvam Voice Agents refused the call with status %s: %s" % (status, detail or answer))

    attempt_id = ""
    if isinstance(answer, dict):
        attempt_id = str(answer.get("attempt_id") or "")
    if not attempt_id:
        raise CallError("Sarvam Voice Agents accepted the call but returned no attempt id: %r" % (answer,))
    return CallAttempt(attempt_id=attempt_id, raw=answer if isinstance(answer, dict) else {})


def read_report(payload):
    """Turn the webhook Sarvam posts after a call into a CallReport."""
    if not isinstance(payload, dict):
        raise CallError("the call webhook payload is not an object: %r" % (payload,))
    duration = payload.get("duration")
    return CallReport(
        attempt_id=str(payload.get("attempt_id") or ""),
        status=str(payload.get("status") or ""),
        duration=float(duration) if isinstance(duration, (int, float)) else 0.0,
        transcript=list(payload.get("interaction_transcript") or []),
        variables=dict(payload.get("final_agent_variables") or {}),
        interaction_id=str(payload.get("interaction_id") or ""),
        failure_reason=str(payload.get("failure_reason") or ""),
        raw=payload,
    )


def apply_report(state: CallState, report: CallReport):
    """Put a finished call into the call state, so the summary is the one Kal keeps.

    The agent's own turns come back as "agent" and the other side's as "user", in
    English. They are recorded in the same order they were spoken, and the call is
    closed with the outcome and the reference number.
    """
    if state.is_finished():
        return state
    for turn in report.transcript:
        role = str((turn or {}).get("role") or "")
        text = str((turn or {}).get("en_text") or "").strip()
        if not text:
            continue
        speaker = Speaker.KAL if role == "agent" else Speaker.HUMAN
        state.add_turn(speaker, text)
    state.finish(report.outcome, report.reference)
    return state
