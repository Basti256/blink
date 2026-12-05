import asyncio
import copy
import errno
import logging
import time
from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from blink_live_client import BlinkError
from blink_live_client.errors import ApiError, StorageBusy
from blink_live_client.recordings import Recordings, archive_file, recording_error


class FakeClient:
    def __init__(self, module, clips):
        self.modules = {module.id: module}
        self.listed = clips
        self.downloads = 0
        self.fail = False

    async def clips(self, module):
        return self.listed

    async def clip_chunks(self, clip):
        self.downloads += 1
        yield b"\x00\x00\x00\x18ftypisom" + b"\0" * 16
        if self.fail:
            raise BlinkError("interrupted")
        yield b"media"


async def test_refresh_reports_listing_failure_after_pending_download_succeeds(
    module, clip, memory, tmp_path
):
    client = FakeClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()
    recordings.state["pending"] = [clip.key]
    client.clips = AsyncMock(side_effect=ApiError(500))
    with pytest.raises(ApiError):
        await recordings.refresh()
    assert recordings.operation == "USB clip listing"
    assert clip.key in recordings.state["archive"]
    assert recordings.state["pending"] == []


@pytest.mark.parametrize("stage", ["listing", "download", "timeout"])
async def test_busy_usb_preserves_queue_and_retries_on_later_refresh(
    module, clip, memory, tmp_path, stage
):
    client = FakeClient(module, [])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()
    other = replace(clip, id="other")
    client.listed = [clip, other]
    if stage == "listing":
        # Simulate an already-persisted backlog at startup.
        recordings.state["seen"] = {item.key: item.to_dict() for item in client.listed}
        recordings.state["pending"] = [clip.key, other.key]
        client.clips = AsyncMock(side_effect=ApiError(409))
    else:
        async def busy_chunks(_clip):
            client.downloads += 1
            if stage == "timeout":
                raise TimeoutError
            raise StorageBusy("Blink USB storage is busy; retry later")
            yield  # pragma: no cover

        client.clip_chunks = busy_chunks
    with pytest.raises((BlinkError, TimeoutError)):
        await recordings.refresh()
    assert recordings.state["pending"] == [clip.key, other.key]
    assert client.downloads == (0 if stage == "listing" else 1)
    assert recordings.state["archive"] == {}
    assert list(tmp_path.iterdir()) == []
    client.clips = AsyncMock(return_value=[clip, other])
    client.clip_chunks = FakeClient.clip_chunks.__get__(client)
    await recordings.refresh()
    assert recordings.state["pending"] == []
    assert set(recordings.state["archive"]) == {clip.key, other.key}


async def test_refresh_reports_missing_archive_directory(module, clip, memory, tmp_path):
    client = FakeClient(module, [])
    recordings = Recordings(
        client, {}, memory.save, memory.notify, tmp_path / "missing", automatic=True
    )
    await recordings.refresh()
    client.listed = [clip]
    with pytest.raises(FileNotFoundError):
        await recordings.refresh()
    assert recordings.operation == "Archive directory access"
    assert recordings.state["pending"] == [clip.key]


@pytest.mark.parametrize(
    ("error", "description"),
    [
        (ApiError(429), "Blink HTTP 429"),
        (OSError(errno.ENOSPC, "disk full", "/private/archive"), "filesystem ENOSPC"),
        (PermissionError(errno.EACCES, "denied", "/private/archive"), "filesystem EACCES"),
        (KeyError("private vendor payload"), "KeyError"),
        (ValueError("private URL"), "ValueError"),
        (TimeoutError(), "operation timed out"),
    ],
)
def test_recording_errors_are_actionable_without_exposing_private_details(error, description):
    assert recording_error(error) == description


async def test_baseline_late_arrival_changed_manifest_and_restart(module, clip, memory):
    client = FakeClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify)
    await recordings.refresh()
    assert memory.events == []
    # A delayed clip can have an earlier creation timestamp than the last refresh.
    late = replace(clip, id="7", created_at="2026-10-19T11:59:00+00:00")
    client.listed = [replace(clip, manifest_id="99"), late]
    restarted = Recordings(client, copy.deepcopy(memory.value), memory.save, memory.notify)
    await restarted.refresh()
    assert [kind for kind, _ in memory.events] == ["clip_available"]
    assert memory.events[0][1]["clip_id"] == late.key
    await restarted.refresh()
    assert len(memory.events) == 1


async def test_optional_archive_events_order_and_atomic_save(module, clip, memory, tmp_path):
    client = FakeClient(module, [])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()
    client.listed = [clip]
    await recordings.refresh()
    assert [kind for kind, _ in memory.events] == ["clip_available", "clip_saved"]
    assert memory.events[0][1]["discovered_at"] == memory.events[1][1]["discovered_at"]
    record = recordings.state["archive"][clip.key]
    assert archive_file(record).read_bytes().endswith(b"media")
    assert archive_file(record).stat().st_mode & 0o777 == 0o600
    assert recordings.state["pending"] == []
    await recordings.download(clip.key)
    assert client.downloads == 1
    assert len(memory.events) == 2


@pytest.mark.parametrize("failure", [None, "transfer", "index"])
async def test_download_debug_logs_distinguish_transfer_and_committed_file(
    module, clip, memory, tmp_path, caplog, failure
):
    client = FakeClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    if failure == "transfer":
        client.fail = True
    elif failure == "index":
        recordings.save = AsyncMock(side_effect=OSError(errno.ENOSPC, "full", str(tmp_path)))
    with caplog.at_level(logging.DEBUG, logger="blink_live_client"):
        if failure:
            with pytest.raises((BlinkError, OSError)):
                await recordings.download(clip.key)
        else:
            path = await recordings.download(clip.key)
            assert path.is_file()
            assert clip.key in recordings.state["archive"]
    assert f"Download started: clip={clip.key}" in caplog.text
    assert f"Download progress: clip={clip.key}" in caplog.text
    assert ("Download completed:" in caplog.text) is (failure is None)
    assert ("Download failed:" in caplog.text) is (failure is not None)
    if failure == "index":
        assert "Archive index write" in caplog.text and "ENOSPC" in caplog.text
    assert str(tmp_path) not in caplog.text


async def test_archive_disabled_never_downloads(module, clip, memory, tmp_path):
    client = FakeClient(module, [])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    client.listed = [clip]
    await recordings.refresh()
    assert client.downloads == 0
    assert list(tmp_path.iterdir()) == []
    assert memory.events[0][0] == "clip_available"


async def test_interrupted_download_retains_pending_and_emits_no_saved(
    module, clip, memory, tmp_path
):
    client = FakeClient(module, [])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()
    client.listed, client.fail = [clip], True
    with pytest.raises(BlinkError):
        await recordings.refresh()
    assert recordings.state["pending"] == [clip.key]
    assert list(tmp_path.iterdir()) == []
    assert [kind for kind, _ in memory.events] == ["clip_available"]
    client.fail = False
    await recordings.refresh()
    assert [kind for kind, _ in memory.events] == ["clip_available", "clip_saved"]


async def test_retention_only_deletes_indexed_unchanged_files(module, clip, memory, tmp_path):
    client = FakeClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, retention_days=30)
    await recordings.refresh()
    path = await recordings.download(clip.key)
    unrelated = tmp_path / "other.mp4"
    unrelated.write_bytes(b"untouched")
    recordings.state["archive"][clip.key]["saved_at"] = time.time() - 31 * 86400
    await recordings.prune()
    assert not path.exists()
    assert unrelated.read_bytes() == b"untouched"


@pytest.mark.parametrize("replacement", ["modified", "symlink"])
async def test_retention_refuses_replaced_files(replacement, module, clip, memory, tmp_path):
    recordings = Recordings(FakeClient(module, [clip]), {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    path = await recordings.download(clip.key)
    record = recordings.state["archive"][clip.key]
    record["saved_at"] = time.time() - 40 * 86400
    if replacement == "symlink":
        target = tmp_path / "private"
        target.write_bytes(b"private")
        path.unlink()
        path.symlink_to(target)
    else:
        path.write_bytes(b"modified")
    with pytest.raises(BlinkError):
        archive_file(record)
    await recordings.prune()
    assert path.exists()


async def test_zero_retention_keeps_saved_files(module, clip, memory, tmp_path):
    recordings = Recordings(
        FakeClient(module, [clip]),
        {},
        memory.save,
        memory.notify,
        tmp_path,
        retention_days=0,
    )
    await recordings.refresh()
    path = await recordings.download(clip.key)
    recordings.state["archive"][clip.key]["saved_at"] = 0
    await recordings.prune()
    assert path.exists()


async def test_manifest_failure_does_not_baseline(module, memory):
    client = FakeClient(module, [])
    client.clips = AsyncMock(side_effect=BlinkError("unavailable"))
    recordings = Recordings(client, {}, memory.save, memory.notify)
    with pytest.raises(BlinkError):
        await recordings.refresh()
    assert recordings.state["baselined"] == []


async def test_download_refuses_to_overwrite_unindexed_file(module, clip, memory, tmp_path):
    recordings = Recordings(FakeClient(module, [clip]), {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    path = tmp_path / f"blink-live-{clip.key}.mp4"
    path.write_bytes(b"user-owned-file")
    with pytest.raises(FileExistsError):
        await recordings.download(clip.key)
    assert path.read_bytes() == b"user-owned-file"
    assert memory.events == []
    assert list(tmp_path.iterdir()) == [path]


async def test_cancelled_download_removes_partial_file(module, clip, memory, tmp_path):
    client = FakeClient(module, [clip])
    started = asyncio.Event()

    async def chunks(clip):
        yield b"\x00\x00\x00\x18ftypisom"
        started.set()
        await asyncio.Event().wait()

    client.clip_chunks = chunks
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    task = asyncio.create_task(recordings.download(clip.key))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(tmp_path.iterdir()) == []
    assert recordings.state["archive"] == {}
    assert memory.events == []


async def test_archive_index_write_failure_leaves_retryable_download(
    module, clip, memory, tmp_path
):
    recordings = Recordings(FakeClient(module, [clip]), {}, memory.save, memory.notify, tmp_path)
    await recordings.refresh()
    recordings.state["pending"] = [clip.key]
    recordings.save = AsyncMock(side_effect=OSError("disk full"))
    with pytest.raises(OSError):
        await recordings.download(clip.key)
    assert recordings.state["pending"] == [clip.key]
    assert recordings.state["archive"] == {}
    assert list(tmp_path.iterdir()) == []
    assert memory.events == []
    recordings.save = memory.save
    assert (await recordings.download(clip.key)).exists()
    assert memory.events[0][0] == "clip_saved"


class DeletingClient(FakeClient):
    def __init__(self, module, clips, fail_delete=False):
        super().__init__(module, clips)
        self.deleted = []
        self.fail_delete = fail_delete

    async def delete_usb_clip(self, clip):
        return (await self.delete_usb_clips([clip]))[clip.key]

    async def delete_usb_clips(self, clips):
        if self.fail_delete:
            raise ApiError(500)
        self.deleted.extend(clip.key for clip in clips)
        return {clip.key: True for clip in clips}


async def _archive_new_clip(client, clip, memory, tmp_path, **options):
    recordings = Recordings(
        client, {}, memory.save, memory.notify, tmp_path, automatic=True, **options
    )
    client.listed = []
    await recordings.refresh()  # first listing only establishes the baseline
    client.listed = [clip]
    await recordings.refresh()
    return recordings


async def test_usb_original_deleted_only_after_verified_archive(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _archive_new_clip(
        client, clip, memory, tmp_path, delete_usb_after_archive=True
    )
    assert clip.key in recordings.state["archive"]
    assert archive_file(recordings.state["archive"][clip.key]).exists()
    assert client.deleted == [clip.key]


async def test_usb_original_kept_when_option_disabled(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _archive_new_clip(client, clip, memory, tmp_path)
    assert clip.key in recordings.state["archive"]
    assert client.deleted == []


async def test_usb_original_kept_when_download_fails(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    client.fail = True
    with pytest.raises(BlinkError):
        await _archive_new_clip(client, clip, memory, tmp_path, delete_usb_after_archive=True)
    assert client.deleted == []


async def test_usb_original_kept_for_downloads_outside_archive(
    module, clip, memory, tmp_path
):
    client = DeletingClient(module, [clip])
    archive = tmp_path / "archive"
    other = tmp_path / "other"
    archive.mkdir()
    other.mkdir()
    recordings = Recordings(
        client, {}, memory.save, memory.notify, archive, delete_usb_after_archive=True
    )
    await recordings.refresh()
    await recordings.download(clip.key, other)
    assert client.deleted == []


async def test_failed_usb_delete_keeps_archive_and_does_not_raise(
    module, clip, memory, tmp_path, caplog
):
    client = DeletingClient(module, [clip], fail_delete=True)
    with caplog.at_level(logging.WARNING):
        recordings = await _archive_new_clip(
            client, clip, memory, tmp_path, delete_usb_after_archive=True
        )
    assert clip.key in recordings.state["archive"]
    assert recordings.state["pending"] == []
    assert "kept USB original" in caplog.text


# ---- Fork additions: USB backlog, USB deletion queue, size retention, progress ----


def older(clip):
    return replace(clip, id="7", created_at="2026-10-18T12:00:00+00:00")


async def _baselined(client, memory, tmp_path, **options):
    """Clips already on the drive at the first listing form the baseline."""
    recordings = Recordings(
        client, {}, memory.save, memory.notify, tmp_path, automatic=True, **options
    )
    await recordings.refresh()
    assert recordings.state["archive"] == {}
    return recordings


async def test_backlog_archives_baseline_clips_newest_first(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    assert await recordings.queue_backlog(3650) == 2
    assert recordings.state["backlog"] == [clip.key, older(clip).key]
    assert recordings.queued == 2
    await recordings.refresh()
    assert set(recordings.state["archive"]) == {clip.key, older(clip).key}
    assert recordings.state["backlog"] == []
    assert recordings.progress["total"] == 0  # reset once everything is finished


async def test_backlog_respects_days_and_skips_archived(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path)
    assert await recordings.queue_backlog(1) == 0  # fixture clip is older than a day
    assert await recordings.queue_backlog(3650) == 1
    assert await recordings.queue_backlog(3650) == 0  # already queued


async def test_backlog_requires_archive(module, clip, memory):
    client = DeletingClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify)
    with pytest.raises(BlinkError, match="archive directory"):
        await recordings.queue_backlog(30)


async def test_backlog_deletes_usb_original_when_enabled(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path, delete_usb_after_archive=True)
    await recordings.queue_backlog(3650)
    await recordings.refresh()
    assert client.deleted == [clip.key]


async def test_backlog_skips_recording_that_disappeared(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.queue_backlog(3650)

    async def gone(_clip):
        raise BlinkError("Recording is no longer available on USB storage")
        yield b""

    client.clip_chunks = gone
    await recordings.refresh()
    assert recordings.state["backlog"] == []
    assert recordings.state["archive"] == {}


async def test_delete_queue_archived_only_touches_verified_copies(
    module, clip, memory, tmp_path
):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.download(clip.key)
    assert await recordings.queue_usb_delete("archived") == 1
    await recordings.refresh()
    assert client.deleted == [clip.key]
    assert recordings.state["delete_queue"] == []


async def test_delete_queue_all(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    assert await recordings.queue_usb_delete("all") == 2
    await recordings.refresh()
    assert sorted(client.deleted) == sorted([clip.key, older(clip).key])


async def test_delete_queue_skips_archived_copy_that_was_modified(
    module, clip, memory, tmp_path
):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path)
    path = await recordings.download(clip.key)
    path.write_bytes(b"changed")
    assert await recordings.queue_usb_delete("archived") == 0


async def test_cancel_queues(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.queue_backlog(3650)
    await recordings.queue_usb_delete("all")
    assert await recordings.cancel_queues() == 4
    assert recordings.queued == 0
    assert recordings.progress["total"] == 0


async def test_size_retention_removes_oldest_first(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.download(older(clip).key)
    await recordings.download(clip.key)
    one = recordings.state["archive"][clip.key]["fingerprint"][2]
    recordings.retention_max_bytes = one  # room for exactly one recording
    await recordings.prune()
    assert set(recordings.state["archive"]) == {clip.key}
    assert recordings.archive_bytes == one


async def test_progress_callback_and_counts(module, clip, memory, tmp_path):
    calls = []
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path, on_progress=lambda: calls.append(1))
    await recordings.queue_backlog(3650)
    assert recordings.progress["total"] == 1
    await recordings.refresh()
    assert calls


# ---- Fork additions: archive layouts ----

from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from blink_live_client.recordings import safe_name  # noqa: E402


class LayoutClient(DeletingClient):
    def __init__(self, module, clips, device):
        super().__init__(module, clips)
        self.networks = {module.network_id: SimpleNamespace(id=2, name="Halle/Süd")}
        self.devices = {device.key: SimpleNamespace(name="Außen")}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Außen", "Außen"),
        ("Halle/Süd", "Halle_Süd"),
        ("..", "unknown"),
        ("  a   b  ", "a b"),
        ("", "unknown"),
        ("x" * 100, "x" * 64),
    ],
)
def test_safe_name(value, expected):
    assert safe_name(value) == expected


async def _layout_archive(layout, module, clip, device, memory, tmp_path, clips=None):
    client = LayoutClient(module, clips or [clip], device)
    recordings = Recordings(
        client,
        {},
        memory.save,
        memory.notify,
        tmp_path,
        automatic=True,
        archive_layout=layout,
        local_timezone=ZoneInfo("Europe/Berlin"),
    )
    await recordings.refresh()  # baseline
    return recordings


async def test_structured_layout_path_and_recording_time(module, clip, device, memory, tmp_path):
    recordings = await _layout_archive("structured", module, clip, device, memory, tmp_path)
    path = await recordings.download(clip.key)
    # 12:00 UTC on 2026-10-19 is 14:00 in Berlin (CEST).
    assert path == tmp_path / "Halle_Süd" / "Außen" / "2026-10-19" / (
        "2026-10-19_14-00-00_Außen.mp4"
    )
    recorded = datetime.fromisoformat(clip.created_at).timestamp()
    assert path.stat().st_mtime == pytest.approx(recorded)
    assert archive_file(recordings.state["archive"][clip.key]) == path


async def test_by_system_layout_path(module, clip, device, memory, tmp_path):
    recordings = await _layout_archive("by_system", module, clip, device, memory, tmp_path)
    path = await recordings.download(clip.key)
    assert path == tmp_path / "Halle_Süd" / "2026-10-19_14-00-00_Außen.mp4"


async def test_flat_layout_unchanged(module, clip, device, memory, tmp_path):
    recordings = await _layout_archive("flat", module, clip, device, memory, tmp_path)
    path = await recordings.download(clip.key)
    assert path == tmp_path / f"blink-live-{clip.key}.mp4"


async def test_same_second_recordings_never_overwrite(module, clip, device, memory, tmp_path):
    twin = replace(clip, id="9")
    recordings = await _layout_archive(
        "structured", module, clip, device, memory, tmp_path, clips=[clip, twin]
    )
    first = await recordings.download(clip.key)
    second = await recordings.download(twin.key)
    assert first != second
    assert second.name == f"2026-10-19_14-00-00_Außen_{twin.key[:8]}.mp4"
    assert first.exists() and second.exists()


async def test_pruning_removes_empty_folders_but_not_archive(
    module, clip, device, memory, tmp_path
):
    recordings = await _layout_archive("structured", module, clip, device, memory, tmp_path)
    path = await recordings.download(clip.key)
    recordings.retention_max_bytes = 1  # smaller than any recording
    await recordings.prune()
    assert not path.exists()
    assert not (tmp_path / "Halle_Süd").exists()
    assert tmp_path.exists()


async def test_unknown_layout_rejected(module, clip, memory, tmp_path):
    with pytest.raises(BlinkError, match="layout"):
        Recordings(
            DeletingClient(module, [clip]), {}, memory.save, memory.notify, tmp_path,
            archive_layout="nested",
        )


async def test_queue_counts_per_system(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.queue_backlog(3650)
    assert recordings.queued_for_network(2) == {"pending": 0, "backlog": 1, "delete_queue": 0}
    assert recordings.queued_for_network(99) == {"pending": 0, "backlog": 0, "delete_queue": 0}


# ---- Fork additions: archive index reconciliation ----


async def test_files_deleted_outside_are_removed_from_index(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    first = await recordings.download(older(clip).key)
    await recordings.download(clip.key)
    first.unlink()
    await recordings.refresh()
    assert set(recordings.state["archive"]) == {clip.key}
    # The clip is still on USB and no longer archived, so the backlog can restore it.
    assert await recordings.queue_backlog(3650) == 1


async def test_empty_archive_directory_is_treated_as_unavailable(module, clip, memory, tmp_path):
    client = DeletingClient(module, [clip])
    recordings = await _baselined(client, memory, tmp_path)
    path = await recordings.download(clip.key)
    path.unlink()  # archive directory is now empty, like a disconnected share
    await recordings.refresh()
    assert clip.key in recordings.state["archive"]


async def test_modified_files_stay_indexed(module, clip, memory, tmp_path):
    client = DeletingClient(module, [older(clip), clip])
    recordings = await _baselined(client, memory, tmp_path)
    await recordings.download(older(clip).key)
    path = await recordings.download(clip.key)
    path.write_bytes(b"changed")
    await recordings.refresh()
    assert clip.key in recordings.state["archive"]


async def test_camera_archiving_can_be_switched_off(module, clip, memory, tmp_path):
    """Fork addition: recordings of an excluded camera are not queued or archived."""
    client = FakeClient(module, [])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()  # baseline
    queued = replace(clip, id="queued")
    recordings.state["seen"][queued.key] = queued.to_dict()
    recordings.state["pending"] = [queued.key]
    await recordings.set_camera_archived(clip.camera_key, False)
    assert recordings.state["pending"] == []  # removed from the queue
    assert not recordings.camera_archived(clip.camera_key)
    client.listed = [clip]
    await recordings.refresh()
    assert recordings.state["archive"] == {}
    assert clip.key in recordings.state["seen"]  # still known, stays on USB
    assert await recordings.queue_backlog(365) == 0
    await recordings.set_camera_archived(clip.camera_key, True)
    assert await recordings.queue_backlog(365) == 1


async def test_removed_usb_capacity_state_is_dropped(module, memory, tmp_path):
    state = {"usb_capacity_gb": {"2": 32}}
    Recordings(FakeClient(module, []), state, memory.save, memory.notify, tmp_path)
    assert "usb_capacity_gb" not in state


async def test_retention_can_change_without_reload(module, clip, memory, tmp_path):
    recordings = Recordings(FakeClient(module, []), {}, memory.save, memory.notify, tmp_path)
    recordings.set_retention(7, 1.5)
    assert recordings.retention_days == 7
    assert recordings.retention_max_bytes == int(1.5 * 1024**3)
    with pytest.raises(BlinkError):
        recordings.set_retention(-1, 0)


async def test_revealed_older_clips_are_not_new(module, clip, memory, tmp_path):
    """Fork addition: clips that only become visible after deletions are not new."""
    client = DeletingClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()  # baseline, newest = clip
    old = replace(clip, id="old", created_at="2026-10-01T12:00:00+00:00")
    fresh = replace(clip, id="fresh", created_at="2026-10-19T13:00:00+00:00")
    client.listed = [old, clip, fresh]
    await recordings.refresh()
    assert old.key in recordings.state["seen"]
    assert old.key not in recordings.state["archive"]
    assert fresh.key in recordings.state["archive"]
    assert [kind for kind, _ in memory.events if kind == "clip_available"] == ["clip_available"]


async def test_usb_cleanup_keeps_last_recorded_days_and_deletes_older(
    module, clip, memory, tmp_path
):
    """Fork addition: archive the last recorded days, delete everything older."""
    days = [replace(clip, id=f"d{n}", created_at=f"2026-10-{n:02d}T12:00:00+00:00")
            for n in range(1, 20)]
    client = DeletingClient(module, days[:-1])
    activity = []
    recordings = Recordings(
        client, {}, memory.save, memory.notify, tmp_path, automatic=True,
        delete_usb_after_archive=True, on_activity=lambda kind, text: activity.append(kind),
    )
    await recordings.refresh()  # baseline: nothing archived automatically
    client.listed = days  # newest recording 2026-10-19
    await recordings.refresh()
    assert await recordings.start_usb_cleanup(3, delete_older=True)
    for _ in range(5):
        client.listed = [c for c in days if c.key not in client.deleted]
        await recordings.refresh()
    archived = {record["clip"]["id"] for record in recordings.state["archive"].values()}
    assert archived == {"d17", "d18", "d19"}
    assert set(client.deleted) == {c.key for c in days}  # older deleted, kept ones after archiving
    assert recordings.state["cleanup"] == {}
    assert {"queued", "archived", "usb_deleted", "finished"} <= set(activity)
    assert recordings.activity[0]["kind"] == "finished"


async def test_usb_cleanup_requires_archive(module, clip, memory, tmp_path):
    recordings = Recordings(FakeClient(module, [clip]), {}, memory.save, memory.notify, tmp_path)
    with pytest.raises(BlinkError):
        await recordings.start_usb_cleanup(14, delete_older=True)


async def test_renumbered_clip_stays_one_recording(module, clip, memory, tmp_path):
    """Fork addition: Blink renumbers USB clips; camera and time identify them."""
    client = DeletingClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()  # baseline
    fresh = replace(clip, id="new1", created_at="2026-10-19T13:00:00+00:00")
    client.listed = [clip, fresh]
    await recordings.refresh()
    assert fresh.key in recordings.state["archive"]
    renumbered = replace(fresh, id="new2")  # same recording, other clip number
    client.listed = [clip, renumbered]
    await recordings.refresh()
    assert renumbered.key not in recordings.state["seen"]
    assert recordings.listed[module.id] == {clip.key, fresh.key}
    assert len(recordings.state["archive"]) == 1


async def test_duplicate_entries_are_merged_on_start(module, clip, memory, tmp_path):
    other = replace(clip, id="other-number")
    state = {
        "seen": {clip.key: clip.to_dict(), other.key: other.to_dict()},
        "pending": [other.key, clip.key],
        "archive": {},
    }
    Recordings(FakeClient(module, []), state, memory.save, memory.notify, tmp_path)
    assert len(state["seen"]) == 1
    assert state["pending"] == list(state["seen"])


async def test_unlisted_backlog_clip_is_retried_then_dropped(module, clip, memory, tmp_path):
    from blink_live_client.errors import ClipNotListed
    from blink_live_client.recordings import NOT_LISTED_LIMIT

    client = DeletingClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()

    async def not_listed(_clip):
        raise ClipNotListed("not listed")
        yield  # pragma: no cover

    client.clip_chunks = not_listed
    assert await recordings.queue_backlog(3650) == 1
    client.listed = []  # Blink no longer lists it
    for _ in range(NOT_LISTED_LIMIT - 1):
        await recordings.refresh()
    assert recordings.state["backlog"] == [clip.key]  # kept for a later listing
    await recordings.refresh()
    assert recordings.state["backlog"] == []


async def test_usb_deletions_wait_for_archiving(module, clip, memory, tmp_path):
    """Fork addition: older recordings are only deleted once listed recordings
    that wait for archiving are saved."""
    old = replace(clip, id="old", created_at="2026-10-01T12:00:00+00:00")
    client = DeletingClient(module, [old, clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()

    async def busy(_clip):
        raise StorageBusy("busy")
        yield  # pragma: no cover

    client.clip_chunks = busy
    recordings.state["backlog"] = [clip.key]
    recordings.state["delete_queue"] = [old.key]
    with pytest.raises(BlinkError):
        await recordings.refresh()
    assert client.deleted == []  # archiving first
    client.clip_chunks = DeletingClient.clip_chunks.__get__(client)
    await recordings.refresh()
    assert clip.key in recordings.state["archive"]
    assert old.key in client.deleted


@pytest.mark.parametrize("delete_enabled", [True, False])
async def test_archived_recording_still_on_usb(module, clip, memory, tmp_path, delete_enabled):
    """Fork addition: an archived recording is never downloaded twice; its USB
    original is only deleted when deleting after archiving is enabled."""
    client = DeletingClient(module, [clip])
    recordings = Recordings(client, {}, memory.save, memory.notify, tmp_path, automatic=True)
    await recordings.refresh()  # baseline
    await recordings.download(clip.key, tmp_path)  # archived while deleting was off
    downloads = client.downloads
    recordings.delete_usb_after_archive = delete_enabled
    await recordings.start_usb_cleanup(1, delete_older=False)
    for _ in range(3):
        await recordings.refresh()
    assert client.downloads == downloads
    assert (clip.key in client.deleted) is delete_enabled
