"""Blink Live constants; keep the domain distinct from the built-in Blink integration."""

from homeassistant.const import Platform
from homeassistant.helpers.device_registry import DeviceInfo

DOMAIN = "blink_live"
# Fork addition: one event per archive activity entry (shown in the logbook).
EVENT_ACTIVITY = "blink_live_activity"
PLATFORMS = [
    Platform.CAMERA,
    Platform.EVENT,
    Platform.BUTTON,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.SENSOR,
    Platform.SELECT,
    Platform.NUMBER,
]


def doorbell_press_signal(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_doorbell_press"


def motion_signal(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_motion"


def push_signal(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_push"


def archive_signal(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_archive"


def account_device_info(account_id) -> DeviceInfo:
    """Groups account-level entities (archive status, live events) on one device."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{account_id}_account")},
        name="Blink Live",
        manufacturer="Blink",
        model="Blink account",
    )


def network_device_info(account_id, network) -> DeviceInfo:
    """Same identity as the system arm switch, so entities share that device."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{account_id}_network_{network.id}")},
        name=f"Blink Live System {network.name}",
        manufacturer="Blink",
        model="Blink system",
    )


def stream_signal(entry_id: str) -> str:
    return f"{DOMAIN}_{entry_id}_stream"


DEFAULT_OPTIONS = {
    "live_events": True,
    "live_motion_timeout": 15,
    "poll_interval": 60,
    "stream_duration": 60,
    "automatic_downloads": False,
    "archive_directory": "",
    "retention_days": 30,
    "delete_usb_after_archive": False,
    "retention_max_gb": 0,
    "archive_layout": "flat",
    "recording_source": "usb",
    "motion_timeout": 60,
    "rtsp_enabled": False,
    "rtsp_host": "0.0.0.0",
    "rtsp_port": 8554,
    "rtsp_username": "",
    "rtsp_password": "",
    "http_events_enabled": False,
    "http_event_rules": [],
}


# Fork addition: retention mode, selectable in the dashboard. The day and size
# values are kept while their limit is switched off.
RETENTION_MODES = ("off", "days", "size", "days_and_size")
RETENTION_OPTIONS = ("retention_mode", "retention_days", "retention_max_gb")
DEFAULT_RETENTION_DAYS = 30
DEFAULT_RETENTION_GB = 10.0


def retention_mode(options) -> str:
    """Configured mode; without one (older setups) it follows the values."""
    mode = options.get("retention_mode")
    if mode in RETENTION_MODES:
        return mode
    days = options.get("retention_days", 0) > 0
    size = options.get("retention_max_gb", 0) > 0
    return "days_and_size" if days and size else "days" if days else "size" if size else "off"


def effective_retention(options) -> tuple[int, float]:
    """(days, GB) that apply; 0 switches a limit off."""
    mode = retention_mode(options)
    days = options.get("retention_days", 0) if mode in ("days", "days_and_size") else 0
    size = options.get("retention_max_gb", 0) if mode in ("size", "days_and_size") else 0
    return int(days), float(size)
