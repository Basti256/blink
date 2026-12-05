"""Blink Live uses separate identity, authentication and services from official Blink."""

import asyncio
from pathlib import Path

import probatio as vol
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from .blink_live_client import AuthError, BlinkError
from .const import DEFAULT_OPTIONS, DOMAIN, PLATFORMS, RETENTION_OPTIONS
from .coordinator import BlinkLiveCoordinator
from .snapshot import async_setup_snapshots

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
SETUP_TIMEOUT = 60


async def async_setup(hass, config):
    hass.data.setdefault(DOMAIN, {})
    if not hass.services.has_service(DOMAIN, "refresh_clips"):

        async def refresh(call):
            runtimes = hass.data[DOMAIN]
            entry_id = call.data.get("entry_id")
            targets = [runtimes[entry_id]] if entry_id in runtimes else list(runtimes.values())
            if entry_id and entry_id not in runtimes:
                raise ServiceValidationError("Unknown Blink Live configuration entry")
            for coordinator in targets:
                await coordinator.async_request_refresh()
                if not coordinator.last_update_success:
                    raise HomeAssistantError("Blink Live refresh failed")
                if coordinator.clip_error:
                    raise HomeAssistantError(coordinator.clip_error)

        async def download(call):
            entity = er.async_get(hass).async_get(call.data["entity_id"])
            if not entity or entity.platform != DOMAIN or entity.domain != "camera":
                raise ServiceValidationError("Select a Blink Live camera entity")
            coordinator = hass.data[DOMAIN].get(entity.config_entry_id)
            if coordinator is None:
                raise ServiceValidationError("Blink Live camera is not loaded")
            key = call.data["clip_id"]
            clip = coordinator.recordings.clips.get(key)
            if not clip or entity.unique_id != (
                f"{coordinator.client.account_id}_{clip.camera_key}_camera"
            ):
                raise ServiceValidationError("Clip does not belong to the selected camera")
            directory = call.data.get("directory") or coordinator.options["archive_directory"]
            if (
                not directory
                or not Path(directory).is_absolute()
                or not hass.config.is_allowed_path(directory)
            ):
                raise ServiceValidationError("Provide an allowed absolute archive directory")
            try:
                path = await coordinator.recordings.download(key, Path(directory))
            except (BlinkError, OSError):
                raise HomeAssistantError("Blink recording download failed") from None
            return {"path": str(path), "clip_id": key}

        async def take_snapshot(call):
            entity = er.async_get(hass).async_get(call.data["entity_id"])
            if not entity or entity.platform != DOMAIN or entity.domain != "camera":
                raise ServiceValidationError("Select a Blink Live camera entity")
            coordinator = hass.data[DOMAIN].get(entity.config_entry_id)
            if coordinator is None:
                raise ServiceValidationError("Blink Live camera is not loaded")
            matches = [
                device.key
                for device in coordinator.client.devices.values()
                if entity.unique_id == f"{coordinator.client.account_id}_{device.key}_camera"
            ]
            if len(matches) != 1:
                raise ServiceValidationError("Blink Live camera is no longer available")
            try:
                await coordinator.async_take_snapshot(matches[0])
            except AuthError:
                coordinator.entry.async_start_reauth(hass)
                raise HomeAssistantError("Blink Live requires sign-in again") from None
            except (BlinkError, TimeoutError, OSError, ValueError, KeyError, TypeError):
                raise HomeAssistantError(
                    "Blink could not capture and retrieve a snapshot"
                ) from None

        def targets_for(call):
            runtimes = hass.data[DOMAIN]
            entry_id = call.data.get("entry_id")
            if entry_id and entry_id not in runtimes:
                raise ServiceValidationError("Unknown Blink Live configuration entry")
            return [runtimes[entry_id]] if entry_id else list(runtimes.values())

        async def archive_usb_backlog(call):
            # Fork addition: archive clips that were already on the USB drive.
            total = 0
            for coordinator in targets_for(call):
                await coordinator.async_refresh()  # current USB listing first
                try:
                    total += await coordinator.recordings.queue_backlog(call.data["days"])
                except BlinkError as error:
                    raise ServiceValidationError(str(error)) from None
            return {"queued": total}

        async def delete_usb_clips(call):
            # Fork addition: free USB space. Cannot be undone.
            scope = call.data["scope"]
            if scope == "all" and not call.data.get("confirm"):
                raise ServiceValidationError(
                    "Deleting all USB recordings requires confirm: true"
                )
            total = 0
            for coordinator in targets_for(call):
                await coordinator.async_refresh()
                try:
                    total += await coordinator.recordings.queue_usb_delete(scope)
                except BlinkError as error:
                    raise ServiceValidationError(str(error)) from None
            return {"queued": total}

        async def usb_cleanup(call):
            # Fork addition: keep the last recorded days, optionally delete the rest.
            if call.data["delete_older"] and not call.data.get("confirm"):
                raise ServiceValidationError(
                    "Deleting older USB recordings requires confirm: true"
                )
            started = {}
            for coordinator in targets_for(call):
                await coordinator.async_refresh()
                try:
                    started.update(
                        await coordinator.recordings.start_usb_cleanup(
                            call.data["recorded_days"], call.data["delete_older"]
                        )
                    )
                except BlinkError as error:
                    raise ServiceValidationError(str(error)) from None
            return {"archive_from": started}

        async def cancel_usb_queues(call):
            total = 0
            for coordinator in targets_for(call):
                total += await coordinator.recordings.cancel_queues()
            return {"removed": total}

        hass.services.async_register(
            DOMAIN,
            "archive_usb_backlog",
            archive_usb_backlog,
            schema=vol.Schema(
                {
                    vol.Required("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3650)),
                    vol.Optional("entry_id"): str,
                }
            ),
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register(
            DOMAIN,
            "delete_usb_clips",
            delete_usb_clips,
            schema=vol.Schema(
                {
                    vol.Required("scope"): vol.In(["archived", "all"]),
                    vol.Optional("confirm", default=False): bool,
                    vol.Optional("entry_id"): str,
                }
            ),
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register(
            DOMAIN,
            "usb_cleanup",
            usb_cleanup,
            schema=vol.Schema(
                {
                    vol.Required("recorded_days"): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=3650)
                    ),
                    vol.Optional("delete_older", default=False): bool,
                    vol.Optional("confirm", default=False): bool,
                    vol.Optional("entry_id"): str,
                }
            ),
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register(
            DOMAIN,
            "cancel_usb_queues",
            cancel_usb_queues,
            schema=vol.Schema({vol.Optional("entry_id"): str}),
            supports_response=SupportsResponse.OPTIONAL,
        )
        hass.services.async_register(
            DOMAIN,
            "refresh_clips",
            refresh,
            schema=vol.Schema({vol.Optional("entry_id"): str}),
        )
        hass.services.async_register(
            DOMAIN,
            "take_snapshot",
            take_snapshot,
            schema=vol.Schema({vol.Required("entity_id"): cv.entity_id}),
        )
        hass.services.async_register(
            DOMAIN,
            "download_clip",
            download,
            schema=vol.Schema(
                {
                    vol.Required("entity_id"): cv.entity_id,
                    vol.Required("clip_id"): str,
                    vol.Optional("directory"): str,
                }
            ),
            supports_response=SupportsResponse.OPTIONAL,
        )
    return True


async def async_setup_entry(hass, entry):
    coordinator = BlinkLiveCoordinator(hass, entry)
    try:
        await async_setup_snapshots(hass, coordinator)
        async with asyncio.timeout(SETUP_TIMEOUT):
            await coordinator.initialize()
        # initialize() already discovers devices. USB manifests and pending
        # downloads can take minutes and must not hold up HA's bootstrap.
        coordinator.async_set_updated_data(dict(coordinator.client.devices))
        entry.runtime_data = coordinator
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        # Initial reconciliation and restored switch state must never replay rings.
        coordinator.motion_ready = True
        await coordinator.start_push()
        coordinator.start_initial_refresh()
    except TimeoutError:
        await coordinator.close()
        raise ConfigEntryNotReady(
            f"Blink Live account/device initialization timed out after {SETUP_TIMEOUT} "
            "seconds; retrying"
        ) from None
    except BlinkError:
        await coordinator.close()
        raise ConfigEntryNotReady("Blink Live service unavailable") from None
    except BaseException:
        await coordinator.close()
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        raise
    entry.async_on_unload(entry.add_update_listener(_options_updated))

    async def stop(event):
        await coordinator.close()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stop))
    return True


async def _options_updated(hass, entry):
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None:
        changed = {
            key
            for key in {*coordinator.options, *entry.options}
            if coordinator.options.get(key) != {**DEFAULT_OPTIONS, **entry.options}.get(key)
        }
        if changed and changed <= set(RETENTION_OPTIONS):
            # Fork addition: dashboard retention controls apply without a reload.
            coordinator.apply_retention(entry.options)
            hass.async_create_task(coordinator.recordings.prune())
            return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    coordinator = hass.data[DOMAIN].pop(entry.entry_id)
    await coordinator.async_shutdown()
    await coordinator.close()
    return True
