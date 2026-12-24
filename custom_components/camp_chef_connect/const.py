"""Constants for the Camp Chef Connect integration."""

from homeassistant.const import Platform

DOMAIN = "camp_chef_connect"
READ_PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONTROL_PLATFORMS = [Platform.CLIMATE, Platform.NUMBER]

API_URL = "https://api.campchef.app"
WS_URL = "wss://ws.api.campchef.app/?path=multiplex"

CONF_MODEL_NAME = "model_name"
CONF_PIN = "pin"
CONF_READ_ONLY = "read_only"
DEFAULT_READ_ONLY = True

DEFAULT_MIN_TEMP_F = 160
DEFAULT_MAX_TEMP_F = 500
TEMP_STEP_F = 5
SMOKE_MIN = 1
SMOKE_MAX = 10
DEFAULT_SMOKE = 3
