"""Persistent recording discovery, optional archives, and lifecycle notifications."""

import asyncio
import contextlib
import errno
import logging
import os
import stat
import tempfile
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

from .client import BlinkClient
from .errors import ApiError, BlinkError, ClipNotListed, StorageBusy
from .models import Clip

SaveState = Callable[[dict], Awaitable[None]]
Notify = Callable[[str, dict], Awaitable[None]]
Progress = Callable[[], None]
# Fork addition: (kind, message) for the activity log; kinds: archived, usb_deleted,
# queued, finished, pruned, error, info.
Activity = Callable[[str, str], None]
ACTIVITY_SIZE = 30
_LOGGER = logging.getLogger(__name__)

# Long-running queues (USB backlog, USB deletion) only use this much time per
# refresh, so new recordings and normal polling are never held up for long.
QUEUE_TIME_BUDGET = 60
DELETE_BATCH = 20
# A recording that is missing from the USB listing this many times in a row is
# taken as gone and leaves the queues (fork addition; Blink lists only part of a
# full drive, and which part can change between listings).
NOT_LISTED_LIMIT = 20
# A clip not seen before is new unless it was recorded this much earlier than the
# newest known recording of its Sync Module (fork addition).
REVEALED_SLACK_HOURS = 6

# flat:       <archive>/blink-live-<clip id>.mp4 (upstream behaviour)
# by_system:  <archive>/<system>/<YYYY-MM-DD_HH-MM-SS>_<camera>.mp4
# structured: <archive>/<system>/<camera>/<YYYY-MM-DD>/<YYYY-MM-DD_HH-MM-SS>_<camera>.mp4
ARCHIVE_LAYOUTS = ("flat", "by_system", "structured")


def safe_name(value: str, fallback: str = "unknown") -> str:
    """Turn a Blink system or camera name into one safe path component.

    Letters (including umlauts), digits, spaces, "-", "_" and "." are kept;
    anything else becomes "_". Leading/trailing dots and spaces are removed so
    the result can never be "." or "..", and the length is limited.
    """
    cleaned = "".join(
        char if char.isalnum() or char in " -_." else "_" for char in str(value)
    )
    cleaned = " ".join(cleaned.split()).strip(" .")[:64].strip(" .")
    return cleaned or fallback


def storage_busy(error: Exception) -> bool:
    return isinstance(error, StorageBusy) or (
        isinstance(error, ApiError) and error.status in (409, 423, 429)
    )


def recording_error(error: Exception) -> str:
    """Describe failures without exposing paths, vendor payloads or credentials."""
    if isinstance(error, ApiError):
        return f"Blink HTTP {error.status}"
    if isinstance(error, BlinkError):
        # Blink errors use fixed, locally defined descriptions.
        return str(error)
    if isinstance(error, TimeoutError):
        return "operation timed out"
    if isinstance(error, OSError):
        return f"filesystem {errno.errorcode.get(error.errno, 'error')}"
    return type(error).__name__


def fingerprint(path: Path) -> list[int]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise BlinkError("Archive entry is not a regular file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def archive_file(record: dict) -> Path:
    """Only serve/prune the exact file that was indexed after download."""
    path = Path(record["path"])
    if not path.is_absolute() or path.parent.resolve() != path.parent:
        raise BlinkError("Archive directory changed")
    if fingerprint(path) != record["fingerprint"]:
        raise BlinkError("Archive file has been replaced or modified")
    return path


class Recordings:
    def __init__(
        self,
        client: BlinkClient,
        state: dict,
        save: SaveState,
        notify: Notify,
        directory: Path | None = None,
        automatic: bool = False,
        retention_days: int = 30,
        recording_source: str = "usb",
        delete_usb_after_archive: bool = False,
        retention_max_gb: float = 0,
        on_progress: Progress | None = None,
        archive_layout: str = "flat",
        local_timezone: tzinfo = UTC,
        on_activity: Activity | None = None,
    ) -> None:
        self.client = client
        self.state = state
        self.save = save
        self.notify = notify
        self.directory = directory
        self.automatic = automatic
        self.retention_days = retention_days
        if recording_source not in ("usb", "cloud", "all"):
            raise BlinkError("Unknown recording source")
        self.recording_source = recording_source
        self.delete_usb_after_archive = delete_usb_after_archive
        if retention_max_gb < 0:
            raise BlinkError("Archive size limit cannot be negative")
        self.retention_max_bytes = int(retention_max_gb * 1024**3)
        self.on_progress = on_progress
        if archive_layout not in ARCHIVE_LAYOUTS:
            raise BlinkError("Unknown archive layout")
        self.archive_layout = archive_layout
        self.local_timezone = local_timezone
        self.on_activity = on_activity
        # Fork addition: recent activity, newest first; kept in memory only.
        self.activity: deque[dict] = deque(maxlen=ACTIVITY_SIZE)
        self.state.setdefault("baselined", [])
        self.state.setdefault("seen", {})
        self.state.setdefault("pending", [])
        self.state.setdefault("archive", {})
        self.state.setdefault("backlog", [])
        self.state.setdefault("delete_queue", [])
        # Fork addition: newest recording time seen per Sync Module, so clips that
        # only become visible after others were deleted are not taken as new.
        self.state.setdefault("newest", {})
        # Fork addition: USB cleanup jobs per Blink system (see start_usb_cleanup).
        self.state.setdefault("cleanup", {})
        # Fork addition: camera keys whose recordings are not archived.
        self.state.setdefault("excluded_cameras", [])
        # Removed fork experiment (Blink reports no USB sizes); drop stored values.
        self.state.pop("usb_capacity_gb", None)
        self.state.setdefault("not_listed", {})
        # Fork addition: one entry per recording, keyed by camera and recording time.
        self._identities: dict[tuple, str] = {}
        self._merge_duplicates()
        self._lock = asyncio.Lock()
        self.operation = "Recording refresh"
        # Keys of the clips seen in the latest USB listing, per Sync Module.
        self.listed: dict[int, set[str]] = {}
        self.progress = {
            "total": self.queued,
            "done": 0,
            "failed": 0,
            "current": None,
            "clip_bytes": 0,
            "clip_size": 0,
        }
        self._progress_at = 0.0

    @property
    def queued(self) -> int:
        return (
            len(self.state["pending"])
            + len(self.state["backlog"])
            + len(self.state["delete_queue"])
        )

    def queued_for_network(self, network_id: int) -> dict[str, int]:
        """Queue lengths for one Blink system (Sync Module network)."""
        counts = {}
        for name in ("pending", "backlog", "delete_queue"):
            counts[name] = sum(
                1
                for key in self.state[name]
                if self.state["seen"].get(key, {}).get("network_id") == network_id
            )
        return counts

    @property
    def archive_bytes(self) -> int:
        return sum(record["fingerprint"][2] for record in self.state["archive"].values())

    def _report(self, force: bool = True) -> None:
        if self.on_progress is None:
            return
        now = time.monotonic()
        if force or now - self._progress_at >= 1:
            self._progress_at = now
            self.on_progress()

    def _track_added(self, count: int) -> None:
        if count:
            self.progress["total"] += count
            self._report()

    def _track_finished(self, ok: bool) -> None:
        self.progress["done" if ok else "failed"] += 1
        self.progress.update(current=None, clip_bytes=0, clip_size=0)
        self._report()

    def _track_reset_if_idle(self) -> None:
        if not self.queued and self.progress["total"]:
            self.progress.update(total=0, done=0, failed=0, current=None)
            self._report()

    @property
    def clips(self) -> dict[str, Clip]:
        return {key: Clip(**value) for key, value in self.state["seen"].items()}

    async def refresh(self) -> None:
        async with self._lock:
            await self._reconcile_archive()
            _LOGGER.debug(
                "Recording refresh started: source=%s automatic=%s known=%s pending=%s",
                self.recording_source, self.automatic,
                len(self.state["seen"]), len(self.state["pending"]),
            )
            failures = []
            busy_modules = set()
            sources = []
            if self.recording_source in ("usb", "all"):
                sources.extend(
                    (module.id, module)
                    for module in self.client.modules.values()
                    if module.local_storage
                )
            if self.recording_source in ("cloud", "all"):
                sources.append(("cloud", None))
            for identity, module in sources:
                # Overlap catches delayed updates; stable identities deduplicate them.
                checkpoint = (datetime.now(UTC) - timedelta(days=1)).isoformat()
                self.operation = f"{'USB' if module is not None else 'Cloud'} clip listing"
                _LOGGER.debug("Recording listing started: %s", self.operation)
                try:
                    clips = (
                        await self.client.clips(module)
                        if module is not None
                        else await self.client.cloud_clips(self.state.get("cloud_since"))
                    )
                except BlinkError as error:
                    _LOGGER.debug(
                        "Recording listing failed: %s: %s", self.operation, recording_error(error)
                    )
                    failures.append((self.operation, error))
                    if module is not None and storage_busy(error):
                        busy_modules.add(module.id)
                    continue
                new = []
                # Fork addition: the same recording can come back with another clip
                # number; keep using the key it was first indexed under.
                clips = [self._canonical(clip) for clip in clips]
                if module is not None:
                    self.listed[module.id] = {clip.key for clip in clips}
                    for clip in clips:
                        self.state["not_listed"].pop(clip.key, None)
                baseline = identity not in self.state["baselined"]
                newest = self.state["newest"].get(str(identity))
                revealed = 0
                for clip in clips:
                    previous = self.state["seen"].get(clip.key, {})
                    clip = replace(
                        clip,
                        discovered_at=(
                            previous.get("discovered_at") or datetime.now(UTC).isoformat()
                        ),
                    )
                    if clip.key not in self.state["seen"] and not baseline:
                        if _older_than_newest(clip, newest):
                            # Fork addition: an old clip that only became visible
                            # (e.g. after USB deletions), not a new recording.
                            revealed += 1
                        else:
                            new.append(clip)
                            if self.automatic and self.camera_archived(clip.camera_key):
                                self.state["pending"].append(clip.key)
                                self._track_added(1)
                    self.state["seen"][clip.key] = clip.to_dict()
                    self._identities.setdefault(clip.identity, clip.key)
                    if newest is None or clip.created_at > newest:
                        newest = clip.created_at
                if newest is not None:
                    self.state["newest"][str(identity)] = newest
                if revealed:
                    _LOGGER.debug("Recording listing: %s older recordings became visible", revealed)
                if baseline:
                    self.state["baselined"].append(identity)
                if identity == "cloud":
                    self.state["cloud_since"] = checkpoint
                _LOGGER.debug(
                    "Recording listing complete: source=%s listed=%s new=%s baseline=%s pending=%s",
                    "usb" if module is not None else "cloud", len(clips), len(new),
                    baseline, len(self.state["pending"]),
                )
                self.operation = "Recording discovery index write"
                await self.save(self.state)
                for clip in new:
                    self.operation = "New recording notification"
                    await self.notify("clip_available", clip.event_data())
            self._update_cleanup_jobs()
            if self.automatic and self.directory:
                if self.state["pending"]:
                    _LOGGER.info(
                        "Blink archive sync: %s recordings pending", len(self.state["pending"])
                    )
                # Fork addition: bounded, so a long queue never blocks other actions.
                deadline = time.monotonic() + QUEUE_TIME_BUDGET
                for key in tuple(self.state["pending"]):
                    if time.monotonic() >= deadline:
                        break
                    clip = self.clips[key]
                    if (
                        self.recording_source != "all"
                        and clip.source != self.recording_source
                    ):
                        continue
                    if clip.source == "usb" and clip.module_id in busy_modules:
                        _LOGGER.debug("Download deferred: clip=%s hub busy", key)
                        continue
                    self.operation = f"{clip.source.upper()} recording download"
                    try:
                        await self._download(key, self.directory)
                    except ClipNotListed:
                        if self._not_listed_again(key, clip):
                            self.state["pending"].remove(key)
                            self._track_finished(False)
                        continue
                    except (BlinkError, OSError) as error:
                        _LOGGER.debug(
                            "Download failed: clip=%s step=%s error=%s; remains queued",
                            key, self.operation, recording_error(error),
                        )
                        failures.append((self.operation, error))
                        self._log(
                            "error",
                            f"Download failed, will retry: {self._label(clip)} "
                            f"({recording_error(error)})",
                        )
                        if clip.source == "usb" and (
                            storage_busy(error) or isinstance(error, TimeoutError)
                        ):
                            busy_modules.add(clip.module_id)
                    else:
                        self._track_finished(True)
                        _LOGGER.debug(
                            "Blink archive sync: %s recordings remaining",
                            len(self.state["pending"]),
                        )
                await self._process_backlog(failures, busy_modules)
                self.operation = "Archive retention"
                await self._prune()
            if self.state["delete_queue"] and not self._archiving_waits():
                await self._process_delete_queue(failures, busy_modules)
            self._track_reset_if_idle()
            self._report()
            if failures:
                # Successful modules remain committed; failed operations retry next poll.
                self.operation, error = failures[0]
                raise error
            _LOGGER.debug(
                "Recording refresh complete: archived=%s pending=%s automatic=%s directory_set=%s",
                len(self.state["archive"]), len(self.state["pending"]),
                self.automatic, self.directory is not None,
            )

    async def download(self, key: str, directory: Path | None = None) -> Path:
        async with self._lock:
            target = directory or self.directory
            if target is None:
                raise BlinkError("Configure an archive directory or provide a destination")
            try:
                return await self._download(key, target)
            except (BlinkError, OSError) as error:
                _LOGGER.debug(
                    "Download failed: clip=%s step=%s error=%s",
                    key, self.operation, recording_error(error),
                )
                raise

    async def _download(self, key: str, directory: Path) -> Path:
        clip = self.clips.get(key)
        if clip is None:
            raise BlinkError("Unknown clip ID; refresh clips first")
        if record := self.state["archive"].get(key):
            try:
                existing = await asyncio.to_thread(archive_file, record)
            except (OSError, BlinkError):
                pass
            else:
                _LOGGER.debug("Download skipped: clip=%s already archived and verified", key)
                await self._clear_pending(key)
                if (
                    self.delete_usb_after_archive
                    and clip.source == "usb"
                    and self.directory is not None
                    and directory == self.directory
                ):
                    # Fork addition: an archived recording that is still on the
                    # drive (archived while deleting was off) is removed now.
                    await self._delete_usb_original(clip, existing)
                return existing
        # Decide before resolving: only the configured archive counts as a safe copy.
        into_archive = self.directory is not None and directory == self.directory
        self.operation = "Archive directory access"
        directory = await asyncio.to_thread(directory.resolve, True)
        readable = into_archive and self.archive_layout != "flat"
        if readable:
            path = await asyncio.to_thread(self._layout_path, directory, clip)
        else:
            path = directory / f"blink-live-{key}.mp4"
        fd, temporary = await _temporary_file(directory)
        total = 0
        prefix = bytearray()
        started = time.monotonic()
        next_progress = 0
        last_progress = started
        _LOGGER.debug("Download started: clip=%s source=%s", key, clip.source)
        self.progress.update(current=key, clip_bytes=0, clip_size=clip.size)
        self._report()
        try:
            self.operation = f"{clip.source.upper()} recording transfer"
            async for chunk in self.client.clip_chunks(clip):
                total += len(chunk)
                if len(prefix) < 64:
                    prefix.extend(chunk[: 64 - len(prefix)])
                await _disk_call(_write_all, fd, chunk)
                self.progress["clip_bytes"] = total
                self._report(force=False)
                if total >= next_progress or time.monotonic() - last_progress >= 10:
                    last_progress = time.monotonic()
                    next_progress = total + 1024 * 1024
                    _LOGGER.debug(
                        "Download progress: clip=%s bytes=%s elapsed=%.2fs",
                        key, total, last_progress - started,
                    )
            if not total or b"ftyp" not in prefix:
                raise BlinkError("Downloaded recording is not an MP4 file")
            await _disk_call(os.fsync, fd)
            os.close(fd)
            fd = -1
            # Finish local commit + indexing even if a viewer/automation cancels at this point.
            task = asyncio.create_task(
                self._commit(
                    temporary,
                    path,
                    clip,
                    recorded=readable,
                )
            )
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            if (
                self.delete_usb_after_archive
                and clip.source == "usb"
                and into_archive
            ):
                await self._delete_usb_original(clip, path)
            return path
        except asyncio.CancelledError:
            _LOGGER.debug("Download task cancelled: clip=%s bytes=%s", key, total)
            raise
        finally:
            if fd != -1:
                os.close(fd)
            with contextlib.suppress(FileNotFoundError):
                await asyncio.to_thread(os.unlink, temporary)

    async def _commit(
        self, temporary: str, path: Path, clip: Clip, recorded: bool = False
    ) -> None:
        # Atomic link refuses to overwrite a replaced or unindexed user file.
        self.operation = "Archive file commit"
        if recorded:
            # Readable layouts: file time = recording time, so file managers,
            # Nextcloud and Immich sort backlog downloads correctly.
            stamp = datetime.fromisoformat(clip.created_at).timestamp()
            await asyncio.to_thread(os.utime, temporary, (stamp, stamp))
        signature = await asyncio.to_thread(fingerprint, Path(temporary))
        await asyncio.to_thread(os.link, temporary, path)
        previous = self.state["archive"].get(clip.key)
        self.state["archive"][clip.key] = {
            "path": str(path),
            "saved_at": time.time(),
            "clip": clip.to_dict(),
            "fingerprint": signature,
        }
        try:
            self.operation = "Archive index write"
            await self._clear_pending(clip.key)
        except BaseException:
            if previous is None:
                self.state["archive"].pop(clip.key, None)
            else:
                self.state["archive"][clip.key] = previous
            # This new file was never successfully indexed or announced. Leave it retryable.
            if await asyncio.to_thread(fingerprint, path) == signature:
                await asyncio.to_thread(path.unlink)
            raise
        self.operation = "Saved recording notification"
        self._log("archived", f"Archived {self._label(clip)} ({signature[2] / 1024**2:.1f} MB)")
        _LOGGER.debug(
            "Download completed: clip=%s bytes=%s layout=%s indexed=true",
            clip.key, signature[2], self.archive_layout,
        )
        await self.notify("clip_saved", {**clip.event_data(), "path": str(path)})

    async def _delete_usb_original(self, clip: Clip, path: Path) -> None:
        """Remove the USB original only after the archive copy is committed and verified."""
        self.operation = "USB original deletion"
        try:
            record = self.state["archive"].get(clip.key)
            if record is None:
                raise BlinkError("Archive index entry missing")
            # Re-verify the exact indexed file (regular file, same inode/size/mtime).
            archived = await asyncio.to_thread(archive_file, record)
            if archived != path:
                raise BlinkError("Archive path changed")
            deleted = await self.client.delete_usb_clip(clip)
        except (BlinkError, OSError) as error:
            # The archive copy is safe; the USB original stays and only costs space.
            _LOGGER.warning(
                "Blink Live kept USB original after archiving: clip=%s error=%s",
                clip.key, recording_error(error),
            )
            self._log(
                "error",
                f"Kept USB original of {self._label(clip)} ({recording_error(error)})",
            )
            return
        self._log("usb_deleted", f"Deleted USB original of {self._label(clip)}")
        _LOGGER.info(
            "Blink Live deleted USB original after archiving: clip=%s deleted=%s",
            clip.key, deleted,
        )

    # ---- Fork additions: USB backlog, USB deletion queue, size retention ----

    def _log(self, kind: str, message: str) -> None:
        """Fork addition: record one activity entry and notify listeners."""
        self.activity.appendleft(
            {"time": datetime.now(UTC).isoformat(timespec="seconds"), "kind": kind,
             "message": message}
        )
        if self.on_activity is not None:
            self.on_activity(kind, message)

    def _label(self, clip: Clip) -> str:
        """Readable "System / Camera YYYY-MM-DD HH:MM:SS" for activity messages."""
        network = (getattr(self.client, "networks", None) or {}).get(clip.network_id)
        device = (getattr(self.client, "devices", None) or {}).get(clip.camera_key)
        local = datetime.fromisoformat(clip.created_at).astimezone(self.local_timezone)
        return (
            f"{network.name if network else clip.network_id} / "
            f"{device.name if device else clip.camera_key} "
            f"{local.strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def _canonical(self, clip: Clip) -> Clip:
        """The listed recording as first indexed (same key and clip record).

        The stored clip number may be outdated; downloads and deletions look the
        recording up by camera and recording time in a fresh listing anyway.
        """
        key = self._identities.get(clip.identity)
        if key is None or key == clip.key or key not in self.state["seen"]:
            return clip
        return Clip(**self.state["seen"][key])

    def _merge_duplicates(self) -> None:
        """Fork addition: merge index entries of the same recording that were stored
        under different clip numbers. Archived entries win."""
        order = sorted(
            self.state["seen"],
            key=lambda key: (key not in self.state["archive"],
                             self.state["seen"][key].get("discovered_at") or ""),
        )
        duplicates = {}
        for key in order:
            clip = self._clip(key)
            if clip is None:
                continue
            first = self._identities.setdefault(clip.identity, key)
            if first != key:
                duplicates[key] = first
        if not duplicates:
            return
        for key in duplicates:
            self.state["seen"].pop(key, None)
            self.state["not_listed"].pop(key, None)
        for queue in ("pending", "backlog", "delete_queue"):
            merged = []
            for key in self.state[queue]:
                key = duplicates.get(key, key)
                if key not in merged and key in self.state["seen"]:
                    merged.append(key)
            self.state[queue] = merged
        _LOGGER.info("Blink Live merged %s duplicate recording entries", len(duplicates))

    def _archiving_waits(self) -> bool:
        """Fork addition: saving comes first. USB deletions wait while recordings
        that Blink currently lists are still queued for archiving; only then are
        older recordings deleted (which also makes further recordings visible)."""
        if not (self.automatic and self.directory):
            return False
        return any(
            key not in self.state["not_listed"]
            for key in (*self.state["pending"], *self.state["backlog"])
        )

    def _not_listed_again(self, key: str, clip: Clip) -> bool:
        """Count a miss; True when the recording is taken as gone from the drive."""
        misses = self.state["not_listed"].get(key, 0) + 1
        self.state["not_listed"][key] = misses
        _LOGGER.debug("Recording not in USB listing: clip=%s misses=%s", key, misses)
        if misses < NOT_LISTED_LIMIT:
            return False
        self.state["not_listed"].pop(key, None)
        self._log("info", f"No longer on the USB drive: {self._label(clip)}")
        return True

    def _clip(self, key: str) -> Clip | None:
        value = self.state["seen"].get(key)
        return Clip(**value) if value else None

    def camera_archived(self, camera_key: str) -> bool:
        return camera_key not in self.state["excluded_cameras"]

    async def set_camera_archived(self, camera_key: str, enabled: bool) -> None:
        """Turn archiving of one camera's recordings on or off (fork addition).

        Turning it off also removes that camera's recordings from the automatic
        and backlog queues. Recordings made while it is off are not archived
        later; use the backlog to archive them after turning it on again.
        """
        async with self._lock:
            excluded = set(self.state["excluded_cameras"])
            if enabled:
                excluded.discard(camera_key)
            else:
                excluded.add(camera_key)
            self.state["excluded_cameras"] = sorted(excluded)
            if not enabled:
                for queue in ("pending", "backlog"):
                    kept = [key for key in self.state[queue] if not self._excluded(key)]
                    removed = len(self.state[queue]) - len(kept)
                    self.state[queue] = kept
                    self.progress["total"] = max(self.progress["total"] - removed, 0)
            await self.save(self.state)
            self._track_reset_if_idle()
            self._report()

    def set_retention(self, days: int, max_gb: float) -> None:
        """Apply new retention limits without a reload; used on the next refresh."""
        if days < 0 or max_gb < 0:
            raise BlinkError("Retention limits cannot be negative")
        self.retention_days = days
        self.retention_max_bytes = int(max_gb * 1024**3)

    def _excluded(self, key: str) -> bool:
        clip = self._clip(key)
        return clip is not None and clip.camera_key in self.state["excluded_cameras"]

    async def queue_backlog(self, days: int) -> int:
        """Queue USB clips recorded in the last `days` days that are not archived yet.

        Covers the historical baseline, which is otherwise never archived
        automatically. Processed newest first, a little on every refresh.
        """
        if days < 1:
            raise BlinkError("Backlog period must be at least one day")
        if not (self.automatic and self.directory):
            raise BlinkError("Enable automatic downloads and set an archive directory first")
        async with self._lock:
            cutoff = datetime.now(UTC) - timedelta(days=days)
            queued = set(self.state["pending"]) | set(self.state["backlog"])
            listed = set().union(*self.listed.values()) if self.listed else set()
            added = [
                clip
                for key, clip in ((key, self._clip(key)) for key in listed)
                if clip is not None
                and clip.source == "usb"
                and key not in queued
                and key not in self.state["archive"]
                and self.camera_archived(clip.camera_key)
                and datetime.fromisoformat(clip.created_at) >= cutoff
            ]
            added.sort(key=lambda clip: clip.created_at, reverse=True)
            self.state["backlog"].extend(clip.key for clip in added)
            await self.save(self.state)
            self._track_added(len(added))
            _LOGGER.info("Blink Live USB backlog: %s recordings queued", len(added))
            self._log("queued", f"USB backlog: {len(added)} recordings queued ({days} days)")
            return len(added)

    async def queue_usb_delete(self, scope: str) -> int:
        """Queue USB clips for deletion: "archived" (verified archive copy) or "all"."""
        if scope not in ("archived", "all"):
            raise BlinkError("Unknown USB deletion scope")
        async with self._lock:
            listed = set().union(*self.listed.values()) if self.listed else set()
            keys = []
            for key in sorted(listed):
                clip = self._clip(key)
                if clip is None or clip.source != "usb" or key in self.state["delete_queue"]:
                    continue
                if scope == "archived":
                    record = self.state["archive"].get(key)
                    if record is None:
                        continue
                    try:
                        await asyncio.to_thread(archive_file, record)
                    except (OSError, BlinkError):
                        continue  # Never delete an original without an intact copy.
                keys.append(key)
            self.state["delete_queue"].extend(keys)
            await self.save(self.state)
            self._track_added(len(keys))
            _LOGGER.info("Blink Live USB deletion (%s): %s recordings queued", scope, len(keys))
            self._log("queued", f"USB deletion ({scope}): {len(keys)} recordings queued")
            return len(keys)

    async def cancel_queues(self) -> int:
        """Stop the USB backlog and USB deletion queues. New recordings are unaffected."""
        async with self._lock:
            removed = len(self.state["backlog"]) + len(self.state["delete_queue"])
            self.state["backlog"] = []
            self.state["delete_queue"] = []
            self.state["cleanup"] = {}
            self._log("info", f"USB queues and cleanup cancelled ({removed} recordings)")
            await self.save(self.state)
            self.progress["total"] = max(
                self.progress["done"] + self.progress["failed"] + self.queued,
                0,
            )
            self._track_reset_if_idle()
            self._report()
            return removed

    async def start_usb_cleanup(self, recorded_days: int, delete_older: bool) -> dict:
        """Archive the last `recorded_days` recorded days of every Blink system and,
        optionally, delete all older USB recordings (fork addition).

        Days are counted back from the newest recording on each USB drive, in
        local time, so a drive that stopped recording keeps its last days. Blink
        lists at most part of a full drive; the job continues on every refresh,
        as deletions make further recordings visible, until nothing is left.
        Returns {system name: first archived day}.
        """
        if recorded_days < 1:
            raise BlinkError("Cleanup period must be at least one day")
        if not (self.automatic and self.directory):
            raise BlinkError("Enable automatic downloads and set an archive directory first")
        async with self._lock:
            started = {}
            for module in self.client.modules.values():
                newest = self.state["newest"].get(str(module.id))
                if not module.local_storage or newest is None:
                    continue
                last_day = datetime.fromisoformat(newest).astimezone(self.local_timezone).date()
                first_day = last_day - timedelta(days=recorded_days - 1)
                start = datetime.combine(first_day, datetime.min.time(), self.local_timezone)
                job = self.state["cleanup"].setdefault(
                    str(module.network_id), {"from": start.astimezone(UTC).isoformat()}
                )
                job["from"] = min(job["from"], start.astimezone(UTC).isoformat())
                job["delete_older"] = delete_older
                network = (getattr(self.client, "networks", None) or {}).get(module.network_id)
                name = network.name if network else str(module.network_id)
                started[name] = first_day.isoformat()
                self._log(
                    "queued",
                    f"USB cleanup {name}: archive from {first_day.isoformat()}"
                    + (", delete older recordings" if delete_older else ""),
                )
            self._update_cleanup_jobs()
            await self.save(self.state)
            return started

    def _update_cleanup_jobs(self) -> None:
        """Queue listed clips for the running cleanup jobs; finish jobs that are done."""
        for network_id, job in tuple(self.state["cleanup"].items()):
            modules = [
                module.id
                for module in self.client.modules.values()
                if str(module.network_id) == network_id and module.id in self.listed
            ]
            if not modules:
                continue
            queued = set(self.state["pending"]) | set(self.state["backlog"])
            deleting = set(self.state["delete_queue"])
            archive, delete, waiting = [], [], 0
            for key in set().union(*(self.listed[module_id] for module_id in modules)):
                clip = self._clip(key)
                if clip is None or clip.source != "usb":
                    continue
                if clip.created_at >= job["from"]:
                    if not self.camera_archived(clip.camera_key):
                        continue
                    # Already archived: only queued again to delete the USB original
                    # (with Delete USB original after archiving; copy verified first).
                    if key in self.state["archive"] and not self.delete_usb_after_archive:
                        continue
                    if key in queued:
                        waiting += 1
                    else:
                        archive.append(clip)
                elif job.get("delete_older"):
                    if key in deleting:
                        waiting += 1
                    else:
                        delete.append(clip)
            archive.sort(key=lambda clip: clip.created_at, reverse=True)
            self.state["backlog"].extend(clip.key for clip in archive)
            delete.sort(key=lambda clip: clip.created_at)
            self.state["delete_queue"].extend(clip.key for clip in delete)
            self._track_added(len(archive) + len(delete))
            if not (archive or delete or waiting):
                del self.state["cleanup"][network_id]
                network = (getattr(self.client, "networks", None) or {}).get(int(network_id))
                self._log(
                    "finished",
                    f"USB cleanup {network.name if network else network_id} finished",
                )

    async def _process_backlog(self, failures: list, busy_modules: set) -> None:
        deadline = time.monotonic() + QUEUE_TIME_BUDGET
        while self.state["backlog"] and time.monotonic() < deadline:
            key = self.state["backlog"][0]
            clip = self._clip(key)
            if clip is None or (
                key in self.state["archive"] and not self.delete_usb_after_archive
            ):
                self.state["backlog"].pop(0)
                await self.save(self.state)
                self._track_finished(clip is not None)
                continue
            if clip.module_id in busy_modules:
                return
            self.operation = "USB backlog download"
            try:
                await self._download(key, self.directory)
            except ClipNotListed:
                # Not in this listing: try the others first, this one again later.
                self.state["backlog"].pop(0)
                if self._not_listed_again(key, clip):
                    self._track_finished(False)
                else:
                    self.state["backlog"].append(key)
                await self.save(self.state)
                if all(k in self.state["not_listed"] for k in self.state["backlog"]):
                    return  # Only unlisted ones left: wait for the next listing.
                continue
            except (BlinkError, OSError) as error:
                if storage_busy(error) or isinstance(error, TimeoutError):
                    busy_modules.add(clip.module_id)
                    failures.append((self.operation, error))
                    return  # Retry the same clip on a later refresh.
                _LOGGER.warning(
                    "Blink Live skipped USB backlog recording: clip=%s error=%s",
                    key, recording_error(error),
                )
                self._log(
                    "error",
                    f"Skipped USB backlog recording {self._label(clip)} "
                    f"({recording_error(error)})",
                )
                ok = False
            else:
                ok = True
            if self.state["backlog"] and self.state["backlog"][0] == key:
                self.state["backlog"].pop(0)
                await self.save(self.state)
            self._track_finished(ok)

    async def _process_delete_queue(self, failures: list, busy_modules: set) -> None:
        deadline = time.monotonic() + QUEUE_TIME_BUDGET
        while self.state["delete_queue"] and time.monotonic() < deadline:
            batch = []
            for key in self.state["delete_queue"][:DELETE_BATCH]:
                clip = self._clip(key)
                if clip is not None and clip.module_id not in busy_modules:
                    batch.append(clip)
            if not batch:
                stale = [
                    key for key in self.state["delete_queue"][:DELETE_BATCH]
                    if key not in self.state["seen"]
                ]
                if not stale:
                    return  # Only busy hubs left; continue on a later refresh.
                for key in stale:
                    self.state["delete_queue"].remove(key)
                    self._track_finished(False)
                await self.save(self.state)
                continue
            self.operation = "USB deletion"
            try:
                results = await self.client.delete_usb_clips(batch)
            except (BlinkError, OSError) as error:
                failures.append((self.operation, error))
                if storage_busy(error) or isinstance(error, TimeoutError):
                    busy_modules.update(clip.module_id for clip in batch)
                    return
                # Unknown failure: drop this batch so one bad clip cannot block the queue.
                _LOGGER.warning(
                    "Blink Live USB deletion failed for %s recordings: %s",
                    len(batch), recording_error(error),
                )
                self._log(
                    "error",
                    f"USB deletion failed for {len(batch)} recordings ({recording_error(error)})",
                )
                results = {}
            for clip in batch:
                self.state["delete_queue"].remove(clip.key)
                self._track_finished(clip.key in results)
            deleted = sum(1 for clip in batch if clip.key in results)
            if deleted:
                newest = max(batch, key=lambda clip: clip.created_at)
                self._log(
                    "usb_deleted",
                    f"Deleted {deleted} USB recordings (up to {self._label(newest)})",
                )
            await self.save(self.state)

    def _layout_path(self, root: Path, clip: Clip) -> Path:
        """Readable archive path for the "by_system" and "structured" layouts.

        Times are local to the configured time zone. Runs in a worker thread.
        """
        network = self.client.networks.get(clip.network_id)
        device = self.client.devices.get(clip.camera_key)
        system = safe_name(network.name if network else f"System {clip.network_id}")
        camera = safe_name(device.name if device else clip.camera_key)
        local = datetime.fromisoformat(clip.created_at).astimezone(self.local_timezone)
        folder = root / system
        if self.archive_layout == "structured":
            folder = folder / camera / local.strftime("%Y-%m-%d")
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{local.strftime('%Y-%m-%d_%H-%M-%S')}_{camera}"
        path = folder / f"{stem}.mp4"
        if path.exists() or path.is_symlink():
            # Two recordings in the same second: keep both, never overwrite.
            path = folder / f"{stem}_{clip.key[:8]}.mp4"
        return path

    def _remove_empty_folders(self, path: Path) -> None:
        """After pruning, remove now-empty folders up to (not including) the archive."""
        if self.directory is None:
            return
        root = self.directory.resolve()
        folder = path.parent
        while folder != root and root in folder.parents:
            try:
                folder.rmdir()  # only succeeds when the folder is empty
            except OSError:
                return
            folder = folder.parent

    async def _reconcile_archive(self) -> None:
        """Forget archive entries whose file was deleted outside Blink Live.

        Files that still exist but were replaced or modified are kept in the
        index (and never deleted by retention), but are hidden from browsing.
        """
        records = tuple(self.state["archive"].items())
        if not records:
            return
        directory = self.directory

        def find_missing():
            # A disconnected network share looks like an empty or missing
            # directory. Never treat that as "every file was deleted".
            if directory is None or not directory.is_dir() or not any(directory.iterdir()):
                return []
            return [key for key, record in records if not os.path.lexists(record["path"])]

        missing = await asyncio.to_thread(find_missing)
        if not missing:
            return
        for key in missing:
            self.state["archive"].pop(key, None)
        await self.save(self.state)
        _LOGGER.info(
            "Blink Live archive: %s recordings were deleted outside Blink Live and "
            "were removed from the index",
            len(missing),
        )
        self._report()

    async def _clear_pending(self, key: str) -> None:
        previous = list(self.state["pending"])
        if key in self.state["pending"]:
            self.state["pending"].remove(key)
        try:
            await self.save(self.state)
        except BaseException:
            self.state["pending"] = previous
            raise

    async def prune(self) -> None:
        async with self._lock:
            await self._prune()

    async def _prune(self) -> None:
        if self.retention_days <= 0 and self.retention_max_bytes <= 0:
            return
        before = len(self.state["archive"])
        if self.retention_days > 0:
            deadline = time.time() - self.retention_days * 86400
            for key, record in tuple(self.state["archive"].items()):
                if record["saved_at"] < deadline:
                    await self._remove_archived(key, record)
        if self.retention_max_bytes > 0:
            # Oldest recordings go first until the archive fits the size limit.
            ordered = sorted(
                self.state["archive"].items(), key=lambda item: item[1]["clip"]["created_at"]
            )
            total = self.archive_bytes
            for key, record in ordered:
                if total <= self.retention_max_bytes:
                    break
                size = record["fingerprint"][2]
                if await self._remove_archived(key, record):
                    total -= size
        await self.save(self.state)
        removed = before - len(self.state["archive"])
        if removed:
            self._log("pruned", f"Retention removed {removed} archived recordings")

    async def _remove_archived(self, key: str, record: dict) -> bool:
        try:
            path = await asyncio.to_thread(archive_file, record)
            await asyncio.to_thread(path.unlink)
        except FileNotFoundError:
            pass
        except (OSError, BlinkError):
            return False  # Replaced files and symlinks are never deleted.
        else:
            await asyncio.to_thread(self._remove_empty_folders, path)
        del self.state["archive"][key]
        return True


def _older_than_newest(clip: Clip, newest: str | None) -> bool:
    """Fork addition: a clip recorded well before the newest known recording of its
    source is an older recording that became visible, not a new one."""
    if newest is None:
        return False
    created = datetime.fromisoformat(clip.created_at)
    return created < datetime.fromisoformat(newest) - timedelta(hours=REVEALED_SLACK_HOURS)


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


async def _disk_call(function, *args):
    # Cancellation must not close an fd while a worker thread is still writing it.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def _temporary_file(directory: Path):
    task = asyncio.create_task(
        asyncio.to_thread(
            tempfile.mkstemp,
            prefix=".blink-live-",
            dir=directory,
        )
    )
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        fd, temporary = await task
        os.close(fd)
        await asyncio.to_thread(os.unlink, temporary)
        raise
