"""Settings Kal reads from the environment.

Two groups. The Sarvam API key is what Saaras, Prism and Bulbul speak to. The
voice settings are the call itself: the Voice Agents workspace, the committed
agent that argues the goal, the telephony connection it dials from and the
number it dials from. A missing key or a missing line fails loudly and early
instead of halfway through a phone call.
"""

import os
from dataclasses import dataclass

SARVAM_KEY_ENV = "SARVAM_API_KEY"

# The outbound call, through Sarvam Voice Agents. Each one comes from the
# console: Deploy > Phone numbers has the connection and the number, the agent
# page has the app id and the published version, and Settings > API key has the
# workspace key.
VOICE_KEY_ENV = "SARVAM_VOICE_API_KEY"
VOICE_ORG_ENV = "SARVAM_VOICE_ORG_ID"
VOICE_WORKSPACE_ENV = "SARVAM_VOICE_WORKSPACE_ID"
VOICE_APP_ENV = "SARVAM_VOICE_APP_ID"
VOICE_APP_VERSION_ENV = "SARVAM_VOICE_APP_VERSION"
VOICE_CONNECTION_ENV = "SARVAM_VOICE_CONNECTION_ID"
VOICE_NUMBER_ENV = "SARVAM_VOICE_PHONE_NUMBER"

VOICE_SETTING_ENVS = (
    VOICE_ORG_ENV,
    VOICE_WORKSPACE_ENV,
    VOICE_APP_ENV,
    VOICE_APP_VERSION_ENV,
    VOICE_CONNECTION_ENV,
    VOICE_NUMBER_ENV,
)

VOICE_KEY_HINT = (
    "Create one under Settings > API key in the Voice Agents console at "
    "https://indus.sarvam.ai"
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
            "  export {name}=your-key-here".format(name=SARVAM_KEY_ENV)
        )
    return key

def has_sarvam_key(environ=None):
    """True when a Sarvam key is present. Never raises."""
    try:
        sarvam_api_key(environ)
    except ConfigError:
        return False
    return True

def voice_settings(environ=None):
    """The voice settings as a name -> value map, "" for any that is unset."""
    env = os.environ if environ is None else environ
    settings = {}
    for name in VOICE_SETTING_ENVS:
        settings[name] = (env.get(name) or "").strip()
    # The workspace key is its own key when it is set, and the Sarvam key
    # otherwise: the same account issues both, and one key for everything is
    # the common case.
    settings[VOICE_KEY_ENV] = (env.get(VOICE_KEY_ENV) or "").strip() or (
        env.get(SARVAM_KEY_ENV) or ""
    ).strip()
    return settings

def missing_voice_settings(environ=None):
    """The voice settings that are unset, as a list. Empty means a line is ready.

    A list, not a bool, so the page can say which value is missing instead of
    only that something is.
    """
    settings = voice_settings(environ)
    return [name for name in VOICE_SETTING_ENVS if not settings[name]]

@dataclass
class VoiceSetup:
    """One line to dial from, and the agent that speaks on it."""

    org_id: str
    workspace_id: str
    app_id: str
    app_version: object
    connection_id: str
    agent_phone_number: str
    api_key: str

def voice_setup(environ=None):
    """The voice settings, or ConfigError naming every value that is missing."""
    settings = voice_settings(environ)
    missing = [name for name in VOICE_SETTING_ENVS if not settings[name]]
    if missing:
        raise ConfigError(
            "Kal cannot place a call yet: {names} {verb} not set.\n"
            "The phone line comes from the Voice Agents console at "
            "https://indus.sarvam.ai: Deploy > Phone numbers has the "
            "connection id and the number, the agent page has the app id and "
            "the published version.".format(
                names=", ".join(missing),
                verb="is" if len(missing) == 1 else "are",
            )
        )
    if not settings[VOICE_KEY_ENV]:
        raise ConfigError(
            "{name} is not set, so Kal cannot place a call yet.\n"
            "{hint}".format(name=VOICE_KEY_ENV, hint=VOICE_KEY_HINT)
        )
    version = settings[VOICE_APP_VERSION_ENV]
    return VoiceSetup(
        org_id=settings[VOICE_ORG_ENV],
        workspace_id=settings[VOICE_WORKSPACE_ENV],
        app_id=settings[VOICE_APP_ENV],
        app_version=int(version) if version.isdigit() else version,
        connection_id=settings[VOICE_CONNECTION_ENV],
        agent_phone_number=settings[VOICE_NUMBER_ENV],
        api_key=settings[VOICE_KEY_ENV],
    )
