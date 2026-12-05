"""Archive status sensors (fork addition).

Account-level sensors (queue, progress, size) belong to the "Blink Live" device.
Per-system queue sensors belong to the matching "Blink Live System ..." device.
"""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, UnitOfInformation
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory

from .const import account_device_info, archive_signal, network_device_info


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    async_add_entities(
        [
            BlinkArchiveQueue(coordinator),
            BlinkArchiveProgress(coordinator),
            BlinkArchiveSize(coordinator),
        ]
    )
    known_networks = set()

    @callback
    def add_networks():
        entities = []
        for network_id, network in coordinator.client.networks.items():
            if network_id not in known_networks:
                known_networks.add(network_id)
                entities.append(BlinkSystemArchiveQueue(coordinator, network))
                entities.append(BlinkUsbUsed(coordinator, network))
                entities.append(BlinkUsbFillLevel(coordinator, network))
        async_add_entities(entities)

    add_networks()
    entry.async_on_unload(coordinator.async_add_listener(add_networks))


class BlinkArchiveSensor(SensorEntity):
    """Pushed by the recording queues; independent of device polling."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, suffix):
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.client.account_id}_{suffix}"
        self._attr_device_info = account_device_info(coordinator.client.account_id)

    @property
    def recordings(self):
        return self.coordinator.recordings

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                archive_signal(self.coordinator.entry.entry_id),
                self.async_write_ha_state,
            )
        )


class BlinkArchiveQueue(BlinkArchiveSensor):
    _attr_name = "Blink Live archive queue"
    _attr_icon = "mdi:tray-full"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "recordings"

    def __init__(self, coordinator):
        super().__init__(coordinator, "archive_queue")

    @property
    def native_value(self):
        return self.recordings.queued

    @property
    def extra_state_attributes(self):
        state = self.recordings.state
        return {
            "new_recordings": len(state["pending"]),
            "usb_backlog": len(state["backlog"]),
            "usb_deletions": len(state["delete_queue"]),
            "operation": self.recordings.operation,
        }


class BlinkArchiveProgress(BlinkArchiveSensor):
    _attr_name = "Blink Live archive progress"
    _attr_icon = "mdi:progress-download"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator):
        super().__init__(coordinator, "archive_progress")

    @property
    def native_value(self):
        progress = self.recordings.progress
        if not progress["total"]:
            return 100
        finished = progress["done"] + progress["failed"]
        return round(min(100, 100 * finished / progress["total"]), 1)

    @property
    def extra_state_attributes(self):
        progress = self.recordings.progress
        size = progress["clip_size"]
        return {
            "active": bool(self.recordings.queued),
            "total": progress["total"],
            "done": progress["done"],
            "failed": progress["failed"],
            "current_clip": progress["current"],
            "current_clip_percent": (
                round(min(100, 100 * progress["clip_bytes"] / size), 1) if size else None
            ),
        }


class BlinkArchiveSize(BlinkArchiveSensor):
    _attr_name = "Blink Live archive size"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator):
        super().__init__(coordinator, "archive_size")

    @property
    def native_value(self):
        return round(self.recordings.archive_bytes / 1024**3, 3)

    @property
    def extra_state_attributes(self):
        limit = self.recordings.retention_max_bytes
        return {
            "recordings": len(self.recordings.state["archive"]),
            "size_limit_gb": round(limit / 1024**3, 3) if limit else None,
        }


class BlinkSystemArchiveQueue(BlinkArchiveSensor):
    """Queue length for one Blink system, e.g. to show one building on a dashboard."""

    _attr_has_entity_name = True
    _attr_name = "Archive queue"
    _attr_icon = "mdi:tray-full"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "recordings"

    def __init__(self, coordinator, network):
        super().__init__(coordinator, f"network_{network.id}_archive_queue")
        self.network_id = network.id
        self._attr_device_info = network_device_info(coordinator.client.account_id, network)

    @property
    def native_value(self):
        return sum(self.recordings.queued_for_network(self.network_id).values())

    @property
    def extra_state_attributes(self):
        counts = self.recordings.queued_for_network(self.network_id)
        return {
            "new_recordings": counts["pending"],
            "usb_backlog": counts["backlog"],
            "usb_deletions": counts["delete_queue"],
            "network_id": self.network_id,
        }


class _BlinkUsbSensor(BlinkArchiveSensor):
    """Fork addition: USB drive usage of one Blink system.

    Blink reports the size of every clip but not the drive capacity or free
    space. "USB recordings" adds up the clip sizes of the latest listing;
    "USB fill level" divides that by the "USB drive size" entered per system.
    File system overhead is not included, so the real usage is a little higher.
    """

    _attr_has_entity_name = True
    _attr_entity_category = None
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, network, suffix):
        super().__init__(coordinator, f"network_{network.id}_{suffix}")
        self.network_id = network.id
        self._attr_device_info = network_device_info(coordinator.client.account_id, network)

    @property
    def usage(self):
        return self.recordings.usb_usage(self.network_id)

    @property
    def capacity_gb(self):
        return self.recordings.usb_capacity_gb(self.network_id)

    @property
    def available(self):
        return self.coordinator.recordings is not None and self.usage is not None

    @property
    def extra_state_attributes(self):
        usage = self.usage or {"clips": 0, "bytes": 0}
        capacity = self.capacity_gb
        used_gb = usage["bytes"] / 1024**3
        module = next(
            (
                module
                for module in self.coordinator.client.modules.values()
                if module.network_id == self.network_id
            ),
            None,
        )
        return {
            "recordings": usage["clips"],
            "used_gb": round(used_gb, 2),
            "drive_size_gb": capacity or None,
            "free_gb": round(max(capacity - used_gb, 0), 2) if capacity else None,
            "storage_status": module.local_storage_status if module else None,
        }


class BlinkUsbUsed(_BlinkUsbSensor):
    _attr_name = "USB recordings"
    _attr_icon = "mdi:usb-flash-drive"
    _attr_device_class = SensorDeviceClass.DATA_SIZE
    _attr_native_unit_of_measurement = UnitOfInformation.GIGABYTES
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator, network):
        super().__init__(coordinator, network, "usb_used")

    @property
    def native_value(self):
        return round(self.usage["bytes"] / 1024**3, 3)


class BlinkUsbFillLevel(_BlinkUsbSensor):
    _attr_name = "USB fill level"
    _attr_icon = "mdi:gauge"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 0

    def __init__(self, coordinator, network):
        super().__init__(coordinator, network, "usb_fill_level")

    @property
    def available(self):
        return super().available and self.capacity_gb > 0

    @property
    def native_value(self):
        used_gb = self.usage["bytes"] / 1024**3
        return round(min(100.0, 100 * used_gb / self.capacity_gb), 1)
