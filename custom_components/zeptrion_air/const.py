from __future__ import annotations

"""Constants for zeptrion_air."""

from logging import Logger, getLogger

from homeassistant.const import Platform

LOGGER: Logger = getLogger(__package__)

DOMAIN: str = "zeptrion_air"

CONF_NAME: str ="name"
CONF_IP_ADDRESS: str = "ip_address"
CONF_HOSTNAME: str = "hostname"
CONF_STEP_DURATION_MS: str = "step_duration_ms"
# Removed options, dropped from config entries by the migration to 1.2
OBSOLETE_OPTIONS: tuple[str, ...] = ("light_polling",)
CONF_AUTO_TRAVEL_TIMES: str = "auto_travel_times"

# Services
SERVICE_BLIND_RECALL_S1: str = "blind_recall_s1"
SERVICE_BLIND_RECALL_S2: str = "blind_recall_s2"
SERVICE_BLIND_RECALL_S3: str = "blind_recall_s3"
SERVICE_BLIND_RECALL_S4: str = "blind_recall_s4"
SERVICE_BLIND_STORE_SCENE: str = "blind_store_scene"
SERVICE_BLIND_UP_STEP: str = "blind_up_step"
SERVICE_BLIND_DOWN_STEP: str = "blind_down_step"
# Same actions under the names of the HomersDroid fork
SERVICE_BLIND_STEP_UP: str = "blind_step_up"
SERVICE_BLIND_STEP_DOWN: str = "blind_step_down"
SERVICE_BLIND_CALIBRATE: str = "blind_calibrate"
SERVICE_LIGHT_STORE_SCENE: str = "light_store_scene"
SERVICE_LIGHT_RECALL_SCENE: str = "light_recall_scene"
SERVICE_PROGRAM_SMARTBUTTON: str = "program_smartbutton"
SERVICE_WRITE_NAME: str = "write_name_to_zapp"
SERVICE_REMEMBER_SMARTBUTTON: str = "remember_smartbutton"

# Default values
DEFAULT_STEP_DURATION_MS: int = 250
DEFAULT_AUTO_TRAVEL_TIMES: bool = True

# Validation values
MIN_STEP_DURATION_MS: int = 100
MAX_STEP_DURATION_MS: int = 32000

# Platforms
PLATFORMS: list[Platform] = [
    Platform.COVER,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.LIGHT,
    Platform.EVENT,
]

# Events
ZEPTRION_AIR_WEBSOCKET_MESSAGE: str = "zeptrion_air_websocket_message"

# Connection handling (see docs/protocol.md of diaznet/zeptrionair-api, section 5):
# the zApp sends nothing while idle and does not answer WebSocket pings, so a
# cheap HTTP request checks that it is still there after this much silence.
LIVENESS_INTERVAL_S: float = 60.0
# Entities only become unavailable after the event stream has been down this long.
UNAVAILABLE_GRACE_S: float = 60.0
# After a pushed channel change, all channel states are read again after this delay.
# A zApp that switches several channels with one request (e.g. a Smartbutton
# programme) does not always send eid1 for every channel.
RESYNC_AFTER_CHANGE_S: float = 1.5
# Reconnect backoff with +/-20 % jitter, so many zApps do not reconnect in lockstep.
RECONNECT_BACKOFF_MIN_S: float = 1.0
RECONNECT_BACKOFF_MAX_S: float = 60.0
# The zApp web server is small: at most this many HTTP requests per device at once.
MAX_PARALLEL_REQUESTS: int = 2

# Dispatcher signals (formatted with the config entry id)
SIGNAL_AVAILABILITY: str = "zeptrion_air_availability_{}"
SIGNAL_KEY_EVENT: str = "zeptrion_air_key_event_{}"
# A remembered Smartbutton programme was pressed: one signal per target entity (unique_id)
SIGNAL_SMARTBUTTON_COMMAND: str = "zeptrion_air_smartbutton_command_{}"
# Entry data: Smartbutton programmes set from Home Assistant, {"<key>": [{"unique_id", "command"}]}
CONF_SMARTBUTTONS: str = "smartbuttons"
# Older button faces without /zapi/smartfront/id: keys learnt from the event stream
SIGNAL_LEGACY_KEYS: str = "zeptrion_air_legacy_keys_{}"
CONF_LEGACY_KEYS: str = "legacy_keys"
MAX_LEGACY_KEYS: int = 16
SIGNAL_TRAVEL_TIMES: str = "zeptrion_air_travel_times_{}"
SIGNAL_CHANNEL_DESCRIPTOR: str = "zeptrion_air_chdes_{}"


# Smartfront key events
EVENT_PRESS: str = "press"
EVENT_RELEASE: str = "release"

# Blind travel times (options, seconds; 0 / missing = unknown)
def travel_option_key(direction: str, channel: int) -> str:
    """Option key of a blind's travel time, e.g. ``travel_up_ch1``."""
    return f"travel_{direction}_ch{channel}"


def tilt_option_key(channel: int) -> str:
    """Option key of a blind's slat tilt time, e.g. ``tilt_time_ch1``."""
    return f"tilt_time_ch{channel}"


def blind_type_option_key(channel: int) -> str:
    """Option key of a blind's type, e.g. ``blind_type_ch1``."""
    return f"blind_type_ch{channel}"


# auto: venetian blind if a slat tilt time is set, otherwise as before (shutter
# with the open/close slat actions); venetian: slats that tilt (device class
# blind); roller: roller shutter without slats (device class shutter, no tilt).
BLIND_TYPE_AUTO = "auto"
BLIND_TYPE_VENETIAN = "venetian"
BLIND_TYPE_ROLLER = "roller"
# awning: device class awning, no slats; "auto" picks it for channels set up as
# awning in the zApp (category 6)
BLIND_TYPE_AWNING = "awning"
BLIND_TYPES = (BLIND_TYPE_AUTO, BLIND_TYPE_VENETIAN, BLIND_TYPE_ROLLER, BLIND_TYPE_AWNING)
CHANNEL_CATEGORY_AWNING = 6


def tilt_dead_option_key(channel: int) -> str:
    """Option key of a blind's slat dead time when opening, in ms, e.g. ``tilt_dead_time_ch1``."""
    return f"tilt_dead_time_ch{channel}"


# The first part of every slat turn upwards (opening) changes nothing, measured on
# venetian blinds with zApps: about 350 ms. Turning down has no dead time.
DEFAULT_TILT_DEAD_TIME_MS = 350
MAX_TILT_DEAD_TIME_MS = 2000


def is_travel_option(key: str) -> bool:
    """True for the per-blind time options (changed without a reload)."""
    return key.startswith(("travel_up_ch", "travel_down_ch", "tilt_time_ch", "tilt_dead_time_ch"))

# Time a zApp dimmer needs to dim from 100 % to its minimum (wall key held down),
# measured on a 3340-2-B with firmware 01.08.28: about 5.5 s. Option per dimmer.
DIMMER_FULL_TRAVEL_MS = 5500
MIN_DIM_TIME_MS = 1000
MAX_DIM_TIME_MS = 20000


def dim_time_option_key(channel: int) -> str:
    """Option key of a dimmer's full dim time in ms, e.g. ``dim_time_ch2``."""
    return f"dim_time_ch{channel}"
