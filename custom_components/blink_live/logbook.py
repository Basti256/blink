"""Logbook entries for archive activity (fork addition)."""

from homeassistant.components.logbook import LOGBOOK_ENTRY_MESSAGE, LOGBOOK_ENTRY_NAME
from homeassistant.core import callback

from .const import DOMAIN, EVENT_ACTIVITY


@callback
def async_describe_events(hass, async_describe_event):
    @callback
    def describe(event):
        return {
            LOGBOOK_ENTRY_NAME: "Blink Live",
            LOGBOOK_ENTRY_MESSAGE: event.data.get("message", ""),
        }

    async_describe_event(DOMAIN, EVENT_ACTIVITY, describe)
