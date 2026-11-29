"""Constants shared by the setup flow and the provider. No Music Assistant imports."""

from __future__ import annotations

# Setup data keys (collected by setup_flow.py, read back with get_setup_value).
CONF_URL = "tandem_url"
CONF_API_KEY = "tandem_api_key"
# Not asked for: the account the key belongs to, stored by the setup flow after it
# checked the key, and used to tell several Tandem instances apart in the UI.
CONF_USERNAME = "tandem_username"

DEVICE_NAME = "Music Assistant"
DEVICE_ID_PREFIX = "music-assistant:"
