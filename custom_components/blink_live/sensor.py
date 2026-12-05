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
            BlinkArchiveActivity(coordinator),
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


class BlinkArchiveActivity(BlinkArchiveSensor):
    """Fork addition: what the archive is doing and the latest activity.

    State: the newest activity message. Attributes: the running operation, the
    USB cleanup jobs and the last entries (newest first). The entry list is
    kept in memory only and not written to the recorder database.
    """

    _attr_name = "Blink Live archive activity"
    _attr_icon = "mdi:text-box-search-outline"
    _attr_entity_category = None
    _unrecorded_attributes = frozenset({"entries"})

    def __init__(self, coordinator):
        super().__init__(coordinator, "archive_activity")

    @property
    def native_value(self):
        activity = self.recordings.activity
        return activity[0]["message"][:255] if activity else "No activity since start"

    @property
    def extra_state_attributes(self):
        recordings = self.recordings
        return {
            "operation": recordings.operation,
            "queued": recordings.queued,
            "usb_cleanup": {
                network_id: job["from"] for network_id, job in recordings.state["cleanup"].items()
            },
            "entries": list(recordings.activity),
        }
