"""Camera motion and live session sensors, plus account push connection status."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .blink_live_client.client import USB_FULL_STATUSES
from .const import (
    account_device_info,
    motion_signal,
    network_device_info,
    push_signal,
    stream_signal,
)
from .entity import BlinkLiveEntity


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = entry.runtime_data
    known = set()
    known_networks = set()
    if coordinator.options["live_events"]:
        async_add_entities([BlinkPushConnection(coordinator)])

    @callback
    def add_devices():
        entities = []
        for key, device in coordinator.client.devices.items():
            if key not in known:
                known.add(key)
                entities.append(BlinkMotionSensor(coordinator, device))
                entities.append(BlinkLiveStreamActive(coordinator, device))
        for network_id, network in coordinator.client.networks.items():
            if network_id not in known_networks:
                known_networks.add(network_id)
                entities.append(BlinkUsbDriveFull(coordinator, network))
        async_add_entities(entities)

    add_devices()
    entry.async_on_unload(coordinator.async_add_listener(add_devices))


class BlinkMotionSensor(BlinkLiveEntity, BinarySensorEntity):
    _attr_name = "Motion"
    _attr_device_class = BinarySensorDeviceClass.MOTION

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "motion")

    @property
    def is_on(self):
        return self.device_key in self.coordinator.motion_active

    @property
    def extra_state_attributes(self):
        last = self.coordinator.motion_last.get(self.device_key, {})
        return {
            "detection_source": last.get("source", self.coordinator.motion_backend),
            "inferred": last.get("inferred", self.coordinator.motion_backend == "recording"),
            "occurred_at": last.get("occurred_at"),
            "observed_at": last.get("observed_at"),
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        @callback
        def update(camera_key):
            if camera_key == self.device_key:
                self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, motion_signal(self.coordinator.entry.entry_id), update
            )
        )


class BlinkLiveStreamActive(BlinkLiveEntity, BinarySensorEntity):
    """Track pending and running live streams shared by HTTP and RTSP viewers."""

    _attr_name = "Live stream active"

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device, "live_stream_active")

    @property
    def available(self):
        # Local session status remains known even when a cloud poll fails.
        return self.device is not None

    @property
    def is_on(self):
        return self.coordinator.gateway.is_streaming(self.device_key)

    async def async_added_to_hass(self):
        await super().async_added_to_hass()

        @callback
        def update(camera_key):
            if camera_key == self.device_key:
                self.async_write_ha_state()

        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, stream_signal(self.coordinator.entry.entry_id), update
            )
        )


class BlinkPushConnection(BinarySensorEntity):
    """Account-level status independent of device polling and camera availability."""

    _attr_name = "Blink Live events connection"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_should_poll = False

    def __init__(self, coordinator):
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.client.account_id}_push_connection"
        self._attr_device_info = account_device_info(coordinator.client.account_id)

    @property
    def is_on(self):
        return bool(self.coordinator.push and self.coordinator.push.status == "connected")

    @property
    def extra_state_attributes(self):
        receiver = self.coordinator.push
        return {
            "status": receiver.status if receiver else "starting",
            "last_received_at": receiver.last_received_at if receiver else None,
        }

    async def async_added_to_hass(self):
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                push_signal(self.coordinator.entry.entry_id),
                self.async_write_ha_state,
            )
        )


class BlinkUsbDriveFull(CoordinatorEntity, BinarySensorEntity):
    """Fork addition: on when the USB drive of a Blink system is full.

    Blink reports only a storage status per Sync Module, no capacity, free
    space or clip sizes. A full drive stops recording until space is freed.
    """

    _attr_has_entity_name = True
    _attr_name = "USB drive full"
    _attr_icon = "mdi:usb-flash-drive"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator, network):
        super().__init__(coordinator)
        self.network_id = network.id
        self._attr_unique_id = (
            f"{coordinator.client.account_id}_network_{network.id}_usb_drive_full"
        )
        self._attr_device_info = network_device_info(coordinator.client.account_id, network)

    @property
    def modules(self):
        return [
            module
            for module in self.coordinator.client.modules.values()
            if module.network_id == self.network_id and module.local_storage_status
        ]

    @property
    def available(self):
        return super().available and bool(self.modules)

    @property
    def is_on(self):
        return any(module.local_storage_status in USB_FULL_STATUSES for module in self.modules)

    @property
    def extra_state_attributes(self):
        return {"storage_status": ", ".join(m.local_storage_status for m in self.modules)}
