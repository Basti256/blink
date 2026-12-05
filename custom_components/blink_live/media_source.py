"""Authenticated playback of indexed local recording copies.

Fork addition: browsing mirrors the folders of the archive directory exactly
(the same tree as in a file manager), whatever archive layout is configured.
Only indexed files that still exist unchanged are shown.
"""

import re
from pathlib import Path

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import MediaClass, MediaType
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)

from .blink_live_client import BlinkError
from .blink_live_client.recordings import archive_file
from .const import DOMAIN

# Folder identifiers: "<entry_id>/dir/<relative path>".
# File identifiers: "<entry_id>/file/<relative path>", so the archive path (and
# with it the recording date and time) is visible to cards that parse media
# IDs. The older "<entry_id>/<clip id>" form is still resolved.
DIR_MARKER = "dir"
FILE_MARKER = "file"
_NEWEST_FIRST = re.compile(r"^\d{4}-\d{2}-\d{2}")


async def async_get_media_source(hass):
    if not hass.data.get(f"{DOMAIN}_media_view"):
        hass.http.register_view(BlinkArchiveView())
        hass.data[f"{DOMAIN}_media_view"] = True
    return BlinkArchiveSource(hass)


def _relative_parts(record: dict, root: Path | None) -> tuple[str, ...]:
    """Path of an archive file below the archive directory, as folder/file parts.

    Files saved outside the archive directory (download_clip with another
    directory) are shown at the top level by file name.
    """
    path = Path(record["path"])
    if root is not None:
        try:
            return path.relative_to(root).parts
        except ValueError:
            pass
    return (path.name,)


def _ordered(names):
    """Dated names (folders "YYYY-MM-DD", files "YYYY-MM-DD_HH-MM-SS_...") newest
    first, then all other names alphabetically."""
    dated = sorted((name for name in names if _NEWEST_FIRST.match(name)), reverse=True)
    other = sorted((name for name in names if not _NEWEST_FIRST.match(name)), key=str.casefold)
    return dated + other


def _visible_tree(coordinator) -> dict:
    """{relative parts: clip key} for indexed files that still verify. Executor only."""
    recordings = coordinator.recordings
    root = None
    if recordings.directory is not None:
        try:
            root = recordings.directory.resolve()
        except OSError:
            root = None
    files = {}
    for key, record in tuple(recordings.state["archive"].items()):
        try:
            archive_file(record)
        except (OSError, BlinkError):
            continue  # deleted, replaced or modified outside Blink Live
        files[_relative_parts(record, root)] = key
    return files


class BlinkArchiveSource(MediaSource):
    name = "Blink Live recordings"

    def __init__(self, hass):
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item: MediaSourceItem):
        runtimes = self.hass.data.get(DOMAIN, {})
        identifier = item.identifier or ""
        if not identifier:
            if len(runtimes) == 1:
                entry_id = next(iter(runtimes))
                return await self._browse_folder(entry_id, (), root=True)
            children = [
                self._folder(f"{entry_id}/{DIR_MARKER}", coordinator.entry.title)
                for entry_id, coordinator in runtimes.items()
            ]
            return self._directory("", self.name, children)
        parts = identifier.split("/")
        if len(parts) < 2 or parts[1] != DIR_MARKER or parts[0] not in runtimes:
            raise Unresolvable("Unknown Blink Live folder")
        folder = tuple(parts[2:])
        if any(part in ("", ".", "..") for part in folder):
            raise Unresolvable("Unknown Blink Live folder")
        return await self._browse_folder(parts[0], folder)

    async def _browse_folder(self, entry_id: str, folder: tuple, root: bool = False):
        coordinator = self.hass.data[DOMAIN][entry_id]
        files = await self.hass.async_add_executor_job(_visible_tree, coordinator)
        depth = len(folder)
        subfolders, clips = set(), []
        for parts, key in files.items():
            if parts[:depth] != folder or len(parts) == depth:
                continue
            if len(parts) == depth + 1:
                clips.append((parts[-1], key))
            else:
                subfolders.add(parts[depth])
        children = [
            self._folder(f"{entry_id}/{DIR_MARKER}/{'/'.join((*folder, name))}", name)
            for name in _ordered(subfolders)
        ]
        keys = dict(clips)
        children += [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{entry_id}/{FILE_MARKER}/{'/'.join((*folder, name))}",
                media_class=MediaClass.VIDEO,
                media_content_type="video/mp4",
                title=name,
                can_play=True,
                can_expand=False,
            )
            for name in _ordered(keys)
        ]
        if folder and not children:
            raise Unresolvable("Blink Live folder is empty or no longer exists")
        identifier = "" if root else f"{entry_id}/{DIR_MARKER}/{'/'.join(folder)}".rstrip("/")
        title = self.name if root or not folder else folder[-1]
        return self._directory(identifier, title, children)

    @staticmethod
    def _folder(identifier: str, title: str) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=title,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.VIDEO,
        )

    def _directory(self, identifier: str, title: str, children: list) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.VIDEO,
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def async_resolve_media(self, item: MediaSourceItem):
        try:
            entry_id, key = await self._clip_key(item.identifier or "")
            coordinator = self.hass.data[DOMAIN][entry_id]
            record = coordinator.recordings.state["archive"][key]
            path = await self.hass.async_add_executor_job(archive_file, record)
        except (KeyError, ValueError, OSError, BlinkError):
            raise Unresolvable("Blink recording is no longer available") from None
        # The ".mp4" suffix lets players and cards detect a video from the URL.
        return PlayMedia(f"/api/blink_live/archive/{entry_id}/{key}.mp4", "video/mp4", path=path)

    async def _clip_key(self, identifier: str) -> tuple[str, str]:
        """(entry id, clip key) for a file identifier, path based or legacy."""
        parts = identifier.split("/")
        if len(parts) == 2:
            return parts[0], parts[1]
        if len(parts) < 3 or parts[1] != FILE_MARKER:
            raise ValueError(identifier)
        entry_id, relative = parts[0], tuple(parts[2:])
        if any(part in ("", ".", "..") for part in relative):
            raise ValueError(identifier)
        coordinator = self.hass.data[DOMAIN][entry_id]
        files = await self.hass.async_add_executor_job(_visible_tree, coordinator)
        return entry_id, files[relative]


class BlinkArchiveView(HomeAssistantView):
    url = "/api/blink_live/archive/{entry_id}/{key}"
    name = "api:blink_live:archive"
    requires_auth = True

    async def get(self, request, entry_id, key):
        hass = request.app["hass"]
        key = key.removesuffix(".mp4")
        try:
            record = hass.data[DOMAIN][entry_id].recordings.state["archive"][key]
            path = await hass.async_add_executor_job(archive_file, record)
        except (KeyError, OSError, BlinkError):
            raise web.HTTPNotFound() from None
        return web.FileResponse(path, headers={"Cache-Control": "no-store"})
