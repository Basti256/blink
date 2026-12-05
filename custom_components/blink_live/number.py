"""Archive limits and USB drive sizes (fork addition).

- "Archive retention days" and "Archive size limit": the values used by the
  archive retention mode (select entity). Kept while their limit is off.
- "USB drive size" per Blink system: Blink does not report the capacity of the
  USB drive, so enter it once (for example 32 GB) to get a fill level.
"""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfInformation, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory

from .const import (
    DEFAULT_OPTIONS,
    account_device_info,
    archive_signal,
    network_device_info,
    retention_mode,
)


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(
        [
            BlinkRetentionNumber(
                coordinator,
                "retention_days",
                "Archive retention days",
                1,
                3650,
                1,
                UnitOfTime.DAYS,
                "mdi:calendar-clock",
                None,
            ),
            BlinkRetentionNumber(
                coordinator,
                "retention_max_gb",
                "Archive size limit",
                0.5,
                10000,
                0.5,
                UnitOfInformation.GIGABYTES,
                "mdi:folder-alert",
                NumberDeviceClass.DATA_SIZE,
            ),
        ]
    )
    known_networks = set()

    @callback
    def add_networks():
        entities = []
        for network_id, network in coordinator.client.networks.items():
            if network_id not in known_networks:
                known_networks.add(network_id)
                entities.append(BlinkUsbCapacity(coordinator, network))
        async_add_entities(entities)

    add_networks()
    entry.async_on_unload(coordinator.async_add_listener(add_networks))


class _BlinkConfigNumber(NumberEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_should_poll = False
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator):
        self.coordinator = coordinator

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                archive_signal(self.coordinator.entry.entry_id),
                self.async_write_ha_state,
            )
        )


class BlinkRetentionNumber(_BlinkConfigNumber):
    def __init__(self, coordinator, key, name, low, high, step, unit, icon, device_class):
        super().__init__(coordinator)
        self.key = key
        self._attr_name = name
        self._attr_native_min_value = low
        self._attr_native_max_value = high
        self._attr_native_step = step
        self._attr_native_unit_of_measurement = unit
        self._attr_icon = icon
        self._attr_device_class = device_class
        self._attr_unique_id = f"{coordinator.client.account_id}_archive_{key}"
        self._attr_device_info = account_device_info(coordinator.client.account_id)

    @property
    def native_value(self):
        value = self.coordinator.options.get(self.key, 0)
        return value if value > 0 else None  # 0: not set yet

    async def async_set_native_value(self, value: float) -> None:
        entry = self.coordinator.entry
        value = int(value) if self.key == "retention_days" else float(value)
        options = {**DEFAULT_OPTIONS, **entry.options}
        if "retention_mode" not in entry.options:
            # Keep the mode of an older setup when one value changes.
            options["retention_mode"] = retention_mode(options)
        options[self.key] = value
        self.hass.config_entries.async_update_entry(entry, options=options)


class BlinkUsbCapacity(_BlinkConfigNumber):
    _attr_name = "USB drive size"
    _attr_icon = "mdi:usb-flash-drive"
    _attr_native_min_value = 0
    _attr_native_max_value = 2048
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_device_class = NumberDeviceClass.DATA_SIZE

    def __init__(self, coordinator, network):
        super().__init__(coordinator)
        self.network_id = network.id
        self._attr_unique_id = f"{coordinator.client.account_id}_network_{network.id}_usb_capacity"
        self._attr_device_info = network_device_info(coordinator.client.account_id, network)

    @property
    def available(self):
        return self.coordinator.recordings is not None

    @property
    def native_value(self):
        return self.coordinator.recordings.usb_capacity_gb(self.network_id)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.recordings.set_usb_capacity_gb(self.network_id, float(value))
