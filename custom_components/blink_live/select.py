"""Archive retention mode (fork addition).

Selects which archive limit applies: none, days, folder size, or both. The
day and size values are separate number entities and are kept while their
limit is switched off. Changes apply without reloading the integration.
"""

from homeassistant.components.select import SelectEntity
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory

from .const import (
    DEFAULT_OPTIONS,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_RETENTION_GB,
    RETENTION_MODES,
    account_device_info,
    archive_signal,
    retention_mode,
)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([BlinkRetentionMode(entry.runtime_data)])


class BlinkRetentionMode(SelectEntity):
    _attr_has_entity_name = True
    _attr_name = "Archive retention"
    _attr_translation_key = "archive_retention"
    _attr_icon = "mdi:delete-clock"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_options = list(RETENTION_MODES)

    def __init__(self, coordinator):
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.client.account_id}_archive_retention_mode"
        self._attr_device_info = account_device_info(coordinator.client.account_id)

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                archive_signal(self.coordinator.entry.entry_id),
                self.async_write_ha_state,
            )
        )

    @property
    def current_option(self):
        return retention_mode(self.coordinator.options)

    async def async_select_option(self, option: str) -> None:
        entry = self.coordinator.entry
        options = {**DEFAULT_OPTIONS, **entry.options, "retention_mode": option}
        # A limit that is switched on needs a value; start with a sensible default.
        if option in ("days", "days_and_size") and options["retention_days"] <= 0:
            options["retention_days"] = DEFAULT_RETENTION_DAYS
        if option in ("size", "days_and_size") and options["retention_max_gb"] <= 0:
            options["retention_max_gb"] = DEFAULT_RETENTION_GB
        self.hass.config_entries.async_update_entry(entry, options=options)
