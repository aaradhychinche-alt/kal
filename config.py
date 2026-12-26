"""Settings Kal reads from the environment.

Two Sarvam keys are involved and they are not the same key. The platform key
(`SARVAM_API_KEY`) is the one from indus.sarvam.ai and it covers speech, the
models, translation, Vision and Prism. Voice Agents is a separate workspace with
its own key, its own organisation and workspace ids, and a telephone line behind
it, so everything the call itself needs is read here too, under its own names.

Nothing is dialled from this module. It only makes sure that when the call is
placed, a missing setting fails loudly and early, with the name of the setting
and where in the dashboard the value comes from, instead of halfway through a
phone call.
"""

import os
from dataclasses import dataclass
from typing import List, Tuple

SARVAM_KEY_ENV = "SARVAM_API_KEY"

# The seven things Voice Agents needs before Kal can dial, and where each one is.
# Reported together, because one missing setting is as fatal as seven and finding
# them one restart at a time is how an evening disappears.
VOICE_SETTINGS: Tuple[Tuple[str, str, str], ...] = (
    ("api_key", "SARVAM_VOICE_API_KEY", "Settings -> API Key in the Voice Agents dashboard (apps.sarvam.ai), not the Indus key"),
    ("org_id", "SARVAM_VOICE_ORG_ID", "the org id in the Voice Agents dashboard URL, or Settings"),
    ("workspace_id", "SARVAM_VOICE_WORKSPACE_ID", "the workspace id in the same URL"),
    ("app_id", "SARVAM_VOICE_APP_ID", "the agent's id, from the agent's own page"),
    ("app_version", "SARVAM_VOICE_APP_VERSION", "the committed version of that agent"),
    ("connection_id", "SARVAM_VOICE_CONNECTION_ID", "Deploy -> Phone Numbers, the telephony connection"),
    ("agent_phone_number", "SARVAM_VOICE_NUMBER", "the number the agent dials from, in E.164"),
)


class ConfigError(RuntimeError):
    """A required setting is missing or unusable."""


def sarvam_api_key(environ=None):
    """Return the Sarvam API key, or raise ConfigError explaining what to do."""
    env = os.environ if environ is None else environ
    key = (env.get(SARVAM_KEY_ENV) or "").strip()
    if not key:
        raise ConfigError(
            "{name} is not set, so Kal cannot speak to Sarvam yet.\n"
            "Create a key at https://indus.sarvam.ai and export it:\n"
            "    export {name}=your-key-here".format(name=SARVAM_KEY_ENV)
        )
    return key


def has_sarvam_key(environ=None):
    """True when a Sarvam key is present. Never raises."""
    try:
        sarvam_api_key(environ)
    except ConfigError:
        return False
    return True


@dataclass(frozen=True)
class VoiceSetup:
    """Everything the outbound call needs, read from the environment."""

    api_key: str
    org_id: str
    workspace_id: str
    app_id: str
    app_version: int
    connection_id: str
    agent_phone_number: str


def missing_voice_settings(environ=None) -> List[Tuple[str, str]]:
    """The Voice Agents settings that are not set, as (variable, where it lives)."""
    env = os.environ if environ is None else environ
    missing = []
    for field_name, variable, where in VOICE_SETTINGS:
        if not (env.get(variable) or "").strip():
            missing.append((variable, where))
    return missing


def voice_setup(environ=None) -> VoiceSetup:
    """Return the Voice Agents settings, or raise one error naming all that are missing."""
    env = os.environ if environ is None else environ
    missing = missing_voice_settings(env)
    if missing:
        lines = [
            "Kal cannot place the call yet: Sarvam Voice Agents needs settings that are not set.",
            "",
        ]
        for variable, where in missing:
            lines.append("    %-26s %s" % (variable, where))
        lines.append("")
        lines.append(
            "Voice Agents is its own workspace at https://apps.sarvam.ai: it needs a phone "
            "number behind it before it can dial anyone, and its API key is not the Indus key."
        )
        raise ConfigError("\n".join(lines))

    raw_version = (env.get("SARVAM_VOICE_APP_VERSION") or "").strip()
    try:
        app_version = int(raw_version)
    except ValueError:
        raise ConfigError(
            "SARVAM_VOICE_APP_VERSION must be a whole number, the committed version of the agent; got %r"
            % raw_version
        )

    return VoiceSetup(
        api_key=(env.get("SARVAM_VOICE_API_KEY") or "").strip(),
        org_id=(env.get("SARVAM_VOICE_ORG_ID") or "").strip(),
        workspace_id=(env.get("SARVAM_VOICE_WORKSPACE_ID") or "").strip(),
        app_id=(env.get("SARVAM_VOICE_APP_ID") or "").strip(),
        app_version=app_version,
        connection_id=(env.get("SARVAM_VOICE_CONNECTION_ID") or "").strip(),
        agent_phone_number=(env.get("SARVAM_VOICE_NUMBER") or "").strip(),
    )
