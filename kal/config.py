"""Settings Kal reads from the environment.

Nothing here talks to Sarvam yet. It only makes sure that when the first
Sarvam call is wired in, a missing key fails loudly and early instead of
halfway through a phone call.
"""

import os

SARVAM_KEY_ENV = "SARVAM_API_KEY"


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
