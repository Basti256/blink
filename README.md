# Home Assistant Blink Camera Live Video Integration

> **This is a fork with additional features.** It is based on
> [madmachinations/blink](https://github.com/madmachinations/blink) (Blink Live) and
> adds the fix from upstream PR
> [#8](https://github.com/madmachinations/blink/pull/8) (UUID `Client-Id` header)
> plus USB storage management: deleting USB originals after archiving, archiving
> the existing USB backlog, background USB deletion, full USB drives, an archive
> size limit, readable archive folder layouts, browsing that mirrors the archive
> folders, automatic index cleanup for deleted files and archive progress sensors.
> Sections marked **(fork addition)**
> describe these features. Prefer the upstream repository once the features you
> need are available there.

**Live video, recordings and Blink camera controls for Home Assistant.**

Bring on-demand Blink camera video with listening audio into Home Assistant,
alongside snapshots, USB and cloud recordings, motion sensors and system controls.

Blink Live is standalone and uses the `blink_live` domain. It can run alongside
HA's official Blink integration with separate credentials, devices and entities.

## Features

| Feature | What you get |
| --- | --- |
| Live video and audio | On-demand live viewing, with a shared upstream session when multiple viewers open the same camera. |
| Optional RTSP server | Authenticated, on-demand H.264 video and AAC listening audio for Scrypted and other RTSP-over-TCP viewers. Disabled by default. |
| HTTP event requests | Generic, templated HTTP requests for doorbell presses, motion detection and motion clearing, filtered by camera. Disabled by default. |
| Apple Home integration | Camera streaming with listening audio and linked doorbell/motion entities through HA's HomeKit Bridge. |
| Camera thumbnails | Blink's latest stored image displayed without waking the camera, plus an action to take a fresh snapshot. |
| USB and cloud recordings | Discover and download clips from Sync Module USB storage, Blink cloud storage, or both. |
| Optional recording archive | Automatic downloads, configurable local retention and playback in HA's Media browser. |
| USB storage management (fork addition) | Archive the existing USB backlog by age, delete USB originals after archiving or in the background, keep reading full drives, limit the archive by size, sort the archive by system, camera and day, and follow progress with sensors. |
| Motion sensors | Live notification-driven Motion sensors per camera; recording-derived detection remains available when live events are disabled. |
| Camera controls | Enable or disable motion detection on individual cameras and doorbells. |
| System controls | Arm or disarm each Blink system. |
| Live events (experimental) | Bundled FCM receiver for physical doorbell presses and motion, enabled by default; no extra container. |
| Doorbell buttons | A "ring doorbell" button in HA, and an optional ring-on-motion-detected setting per doorbell which will trigger that the doorbell was pressed. This can be automated via an Alexa routine currently, direct Blink push reception is enabled by default. |
| Automation events | Events for new clips, successful downloads, inferred motion and locally reported doorbell presses. |
| Browser-based sign-in | Blink-hosted login and MFA, token refresh and HA reauthentication. |

## Current limitations and work in progress

- **Live motion and doorbell events are enabled by default.** Physical testing has
  confirmed live motion reception; compatibility still depends on camera models
  and Blink's cloud protocol. A connected Google transport alone does not establish
  event delivery for a particular account.
- **With live events disabled, motion is inferred from completed recordings.**
  Detection then includes recording completion and polling delay. A recording's
  cause is not verified, so manually requested recordings can also count as motion.
- Two-way talk, HomeKit Secure Video and continuous recording are not provided.
  Live sessions default to 60 seconds and can be configured up to 300 seconds.
- Blink connectivity is required, including for USB retrieval. This is not a
  direct local connection to the cameras or USB drive. Cloud recordings must
  already be accessible to your Blink account; this integration does not provide
  a cloud storage subscription.

Blink's APIs are private and may change.

## Install in Home Assistant

### Requirements

- Home Assistant **2026.10 or newer**.
- FFmpeg available inside HA. The integration uses HA's FFmpeg integration;
  a separate media sidecar is not required.
- A Blink account and outbound connectivity to Blink.
- Active Sync Module USB storage for USB clips, or accessible cloud recordings
  for cloud retrieval.
- A writable persistent directory if you want to archive downloaded recordings.

The official Blink integration can remain enabled. Blink Live signs in separately.

### Manual installation

1. Copy `custom_components/blink_live` into `/config/custom_components/` in your HA
   installation. Alternatively, download `blink-live-homeassistant.zip` from a
   GitHub Release and extract it into `/config/`.
2. Restart Home Assistant.
3. Open **Settings → Devices & services → Add integration → Blink Live**.
4. Follow the Blink sign-in link, complete login/MFA, and paste the final callback
   URL into the HA form. Enter any additional verification code requested.
5. Open the new Blink Live devices to find cameras, sensors, buttons and switches.

The callback starts with `https://applinks.blink.com/signin/callback`. A failed
final browser page is expected; copy its URL from the address bar. If Safari or
the Blink app hides the callback, use a desktop browser such as Firefox. Do not
share callback URLs or credential files.

### HACS installation

1. Add [Basti256/blink](https://github.com/Basti256/blink) (this fork) or
   [madmachinations/blink](https://github.com/madmachinations/blink) (upstream, without
   the fork additions) as a custom **Integration** repository in HACS.
2. Download Blink Live and restart HA.
3. Follow manual installation steps 3–5 above.

### Configure recordings and playback

Initial setup handles sign-in. Afterwards, open **Settings → Devices & integrations →
Blink Live → Configure/Options** to change the settings below. Saving options
reloads the integration. These settings are not supplied in `configuration.yaml`.
Choose **Recordings and playback** for the settings in this table. RTSP and HTTP
event delivery have their own options sections and can be enabled independently.

| Setting | Default | Purpose |
| --- | --- | --- |
| Recording sources | `usb` | Choose `usb`, `cloud`, or `all` for both. Controls discovery and inferred motion. |
| Automatic downloads | Off | Archive newly discovered recordings when enabled. |
| Archive directory | Empty | Text field requiring the full absolute filesystem path to the archive folder, as seen by the running HA process. For a folder inside your HA configuration directory, use that directory's actual absolute path: `/config/videos` if HA's configuration is at `/config`. The archive folder must already exist, be writable and persistent, and be included in `allowlist_external_dirs`. A separate persistent directory outside the configuration directory is also supported. |
| Retention | 30 days | Keep local copies for this many days after saving; `0` retains indefinitely. |
| Archive size limit (fork addition) | 0 (no limit) | Keep the archive below this many GB; the oldest recordings are removed first. Works together with Retention: whichever limit is reached first applies. |
| Archive layout (fork addition) | `flat` | `flat`, `by_system` or `structured`. Controls folders and file names of new archive files. See [Archive layouts](#archive-layouts-fork-addition). |
| Delete USB original after archiving | Off | After a USB clip is saved to the configured archive directory and verified, delete it from the Sync Module's USB drive. **Cannot be undone.** See below. |
| Poll interval | 60 seconds | Refresh devices and discover completed recordings; minimum 30 seconds. |
| Maximum live session | 60 seconds | Limit live sessions; maximum 300 seconds. |
| Recording-derived motion reset delay | 60 seconds | Keep motion on after recording discovery; new clips extend the timer. Range 1–3600 seconds. |
| Live motion expiry | 15 seconds | With live events enabled, clear motion after this time without another accepted motion notification for that camera. Configure under Live events; range 1–3600 seconds. |

Discovery and motion sensors work with downloads off. Each newly enabled source
establishes a historical baseline: existing clips remain available for explicit
download, but are not announced as new or automatically archived.

With live events enabled, a camera's motion changing from on to off starts extra
recording checks every 5 seconds for up to 1 minute. Checks stop early when new
clips for that camera have been downloaded (or discovered, if automatic downloads
are off). Each camera has its own window. These checks use the configured USB/cloud
sources and leave the normal device refresh interval unchanged.

Startup makes cameras available after account and device discovery. USB clip
listing, queued downloads and thumbnail updates then run in the background, so a
busy hub or a large download backlog does not hold up Home Assistant startup.
Account/device initialization times out after 60 seconds and Home Assistant
retries it automatically.

Explicit USB busy responses are retried up to three times with increasing pauses
(2 then 4 seconds, or Blink's longer `Retry-After` value). If the hub stays busy
or a download's hub command times out, the remaining clips for that hub stay
queued for a later refresh. Other hubs can still sync. Timeouts and ambiguous
command failures are not immediately replayed.

Integration diagnostics include `initial_sync_in_progress`, `recording_operation`
and `pending_download_count`. Info logging reports initial sync start/completion
and queue sizes; debug logging reports busy retries and download progress.

Enable the integration's **debug logging** before reproducing a sync problem.
It captures successful API/media connections, HTTP status and timing, bounded
JSON summaries, hub command waits/completion, listing/baseline/new-clip counts,
and each download's start, byte progress, failure or successful local commit.
The stable clip ID in download logs matches `blink-live-CLIP_ID.mp4` with the
`flat` archive layout; download logs also state the layout. A
`Download completed` entry means the file and archive index have been committed;
`Download started` alone does not mean a local copy exists yet.

JSON summaries retain protocol flags, status codes, counts and up to three sample
items. Credentials, names, account/camera identifiers, URLs and arbitrary vendor
text are redacted. Full raw payloads and authorization headers are not logged.

**Retention deletes only local files downloaded and indexed by Blink Live. It
never deletes USB or cloud originals.** Scheduled pruning runs while automatic
archiving is enabled; disabling automatic downloads also stops scheduled pruning.
Age is measured from local save time. Unrelated or replaced files are left alone;
Blink's own cloud expiration policy still applies.

The archive size limit (fork addition) counts only indexed archive files. When the
archive is larger than the limit, recordings are removed oldest first, by their
recording time, until it fits. Choose either limit, both, or neither (`0` for both
keeps everything).

### Dashboard controls for the archive (fork addition)

These entities change archive settings without opening the options dialog and
without reloading the integration. Changes are used on the next refresh.

| Entity | Device | Purpose |
| --- | --- | --- |
| Archive retention (select) | Blink Live | `Keep everything`, `By age (days)`, `By folder size (GB)` or `By age and folder size`. |
| Archive retention days (number) | Blink Live | Days used when the mode includes age. |
| Archive size limit (number) | Blink Live | GB used when the mode includes folder size. |
| Archive recordings (switch) | each camera | On by default. Off: new recordings of this camera are not archived. |

- The day and size values are kept while their limit is switched off, so you can
  switch between modes without entering them again. Switching a limit on that
  has no value yet starts with 30 days or 10 GB.
- Older setups without a mode use the values as before: a value above `0` means
  that limit is on.
- The options dialog shows the limits that currently apply (`0` for a limit that
  is off). Saving it sets the mode from those values.
- **Archive recordings off** also removes that camera's recordings from the
  automatic and backlog queues. Its recordings stay on the USB drive and are not
  deleted there, also not with *Delete USB original after archiving*. Recordings
  made while it was off are not archived later automatically; after switching it
  on again, use the USB backlog for them. Files already in the archive are kept.
  The setting is stored with the archive index and also works while the camera
  is offline.

### USB drive status (fork addition)

Each **Blink Live System** device has a **USB drive full** binary sensor
(problem class). It is on when a Sync Module of that system reports the USB
storage status `full` or `memory_full`; the `storage_status` attribute shows the
reported value. Use it for a notification: a full drive stops recording until
space is freed, for example with *Delete USB original after archiving*.

Blink does **not** report the capacity, the free space or the size of the clips
on a USB drive (the clip listing reports a size of `0`), and the listing has been
observed to stop at 1000 clips on a full 32 GB drive. A fill level in GB or
percent is therefore not available.

### Deleting USB originals after archiving (fork addition)

> **After a USB original is deleted, the archive file is the only copy of that
> recording.** Deleting archive files yourself, or a retention or size limit that
> removes them, then loses the recording permanently. Keep the archive on reliable,
> backed-up storage before enabling any USB deletion.

Blink never removes Local Storage clips from the USB drive by itself; they stay
until they are deleted manually, so the drive eventually fills up. With
**Delete USB original after archiving** enabled, Blink Live removes a USB clip
from the drive right after it has been archived. The deletion only happens when
all of the following are true:

- the clip came from USB storage (cloud clips are never deleted),
- it was downloaded into the configured archive directory (downloads to another
  directory via `blink_live.download_clip` never delete the original),
- the download completed, was recognized as MP4, was flushed to disk and the
  archive index entry was written, and
- the indexed archive file is re-verified immediately before deletion.

The integration resolves the current USB manifest first (manifest IDs change)
and then asks the Sync Module to delete that clip. If the clip is already gone,
nothing happens. If the deletion fails, the archive copy is kept, the USB
original stays on the drive, and a warning is logged; there is no automatic
retry for that clip. Clips that were on the drive before the first listing (the
historical baseline) are only archived and deleted when you queue them with
`blink_live.archive_usb_backlog`.

Archive retention is independent: set retention to `0` to keep the archive
copies forever, because after deletion they are the only copy.

### Archive layouts (fork addition)

The archive layout decides where new archive files are written and how they are
named. It only applies to downloads into the configured archive directory;
`blink_live.download_clip` with another `directory` always uses the `flat` name.

| Layout | Path below the archive directory |
| --- | --- |
| `flat` (default) | `blink-live-CLIP_ID.mp4`, all files in one folder, as upstream. |
| `by_system` | `SYSTEM/YYYY-MM-DD_HH-MM-SS_CAMERA.mp4`, one folder per Blink system. |
| `structured` | `SYSTEM/CAMERA/YYYY-MM-DD/YYYY-MM-DD_HH-MM-SS_CAMERA.mp4` |

For example, with `structured` a clip from the camera "Aussen" of the system
"Sonnenhof" recorded on 27 November 2026 at 14:32:05 local time is saved as
`Sonnenhof/Aussen/2026-11-27/2026-11-27_14-32-05_Aussen.mp4`.

- Dates and times use Home Assistant's configured time zone.
- With `by_system` and `structured`, the file modification time is set to the
  recording time, so file managers, Nextcloud, Immich and gallery cards sort
  recordings correctly, including backlog downloads made days later.
- `SYSTEM` and `CAMERA` are the names from the Blink app, made safe for file
  systems: letters (including umlauts), digits, spaces, `-`, `_` and `.` are kept,
  anything else becomes `_`, and names are limited to 64 characters. Renaming a
  system or camera in the Blink app only affects new files.
- Two recordings of the same camera in the same second never overwrite each
  other; the second one gets a short clip ID suffix.
- Retention and the size limit remove folders that became empty, but never the
  archive directory itself.
- Changing the layout does not move existing files. They stay indexed and keep
  playing in the Media browser and keep counting for retention.

### Browsing recordings (fork addition)

**Media → Blink Live recordings** shows the archive exactly like a file manager
shows the archive directory: the same folders and the same file names, whatever
archive layout is configured. Files from an earlier layout appear where they are,
for example `blink-live-CLIP_ID.mp4` next to the `structured` folders.

- Dated folders and files (`YYYY-MM-DD…`) are listed newest first, everything
  else alphabetically, folders before files.
- Only indexed files that still exist unchanged are shown. Replaced or modified
  files are hidden and can no longer be played.
- Files downloaded with `blink_live.download_clip` into another directory are
  shown at the top level by file name.
- If the archive directory is inside HA's local media folder (for example
  `/media`), the same files also appear under **Local media**. That view only
  shows files; playback, verification and indexing belong to Blink Live recordings.
- Playback URLs end in `.mp4` (`/api/blink_live/archive/ENTRY_ID/CLIP_KEY.mp4`),
  so players and gallery cards recognise the file as a video, for example to
  create thumbnails from its first frame.
- Media IDs contain the archive path, for example
  `media-source://blink_live/ENTRY_ID/file/Sonnenhof/Aussen/2026-11-27/2026-11-27_14-32-05_Aussen.mp4`
  (folders: `.../ENTRY_ID/dir/Sonnenhof/Aussen`). Gallery cards that read the
  date and time from the media path can use them directly. With the
  `structured` layout, point such a card at one camera folder and use the
  format `YYYY-MM-DD/YYYY-MM-DD_HH-mm-ss`. Older IDs (`ENTRY_ID/CLIP_ID`) still play.

### Deleting archive files yourself (fork addition)

You can delete archive files with a file manager, Samba, Nextcloud and so on. On
the next refresh Blink Live notices files that no longer exist and removes them
from its index; an info log line states how many. Until then they are hidden in
the browser already.

- If the archive directory is empty or unavailable (for example a disconnected
  network share), nothing is removed from the index. Entries reappear when the
  files are back.
- A recording whose index entry was removed counts as not archived again. If it
  is still on the USB drive, `blink_live.archive_usb_backlog` can archive it again.
- If the USB original was already deleted, the recording is gone for good; see the
  warning in [Deleting USB originals after archiving](#deleting-usb-originals-after-archiving-fork-addition).

### Archiving the existing USB backlog (fork addition)

Clips that were already on the drive when a USB source was first listed form the
historical baseline and are not archived automatically. Run
`blink_live.archive_usb_backlog` with `days` to queue the baseline clips recorded
within that many past days. Only clips that are on the drive and not archived yet
are queued. Automatic downloads and an archive directory are required.

The backlog is processed in the background, newest recording first. Each refresh
spends at most 60 seconds on it, so new recordings and normal polling continue in
between. A busy hub pauses the backlog until a later refresh. A clip that has
disappeared from the drive is skipped with a warning. With **Delete USB original
after archiving** enabled, every archived backlog clip is removed from the drive
as well, which frees space step by step. The queue survives restarts.

Each USB clip is relayed from the Sync Module through Blink's servers before it is
downloaded, so a full drive can take hours. `blink_live.cancel_usb_queues` stops
the backlog and any USB deletion; new recordings keep being archived.

### Deleting USB recordings in the background (fork addition)

`blink_live.delete_usb_clips` queues USB recordings for deletion:

| Scope | Deletes |
| --- | --- |
| `archived` | Only clips with an archive copy that is re-verified when queuing. |
| `all` | Every clip on the drive. Requires `confirm: true`. |

**Deletion cannot be undone.** It runs in the background with the same 60 second
budget per refresh, in batches that share one manifest listing per Sync Module.
Clips that are already gone count as done. A failed batch is logged and dropped,
so one bad clip cannot block the queue; run the action again to retry.

### Cleaning up a USB drive (fork addition)

`blink_live.usb_cleanup` keeps the last recorded days of each Blink system and,
if wanted, deletes everything older from the USB drive:

```yaml
action: blink_live.usb_cleanup
data:
  recorded_days: 14
  delete_older: true
  confirm: true
```

- Days are counted back from the **newest recording on the drive**, in local
  time, that day included. A drive that stopped recording because it is full
  therefore keeps its last 14 recorded days, not the last 14 calendar days.
- Recordings in that period are archived (newest first) and, with *Delete USB
  original after archiving*, then deleted from the drive. Cameras with
  *Archive recordings* off are skipped and keep their recordings on the drive.
- With `delete_older: true`, all older recordings are deleted from the drive
  **without archiving**. This cannot be undone.
- Blink lists only part of a full drive (about 1000 recordings have been
  observed). The cleanup continues on every refresh as deletions make further
  recordings visible, and ends by itself when nothing is left to do. The
  archive activity sensor shows when it has finished.
- `blink_live.cancel_usb_queues` stops a running cleanup.

Recordings that only become visible after others were deleted are not treated
as new recordings: a clip recorded more than 6 hours before the newest known
recording of its Sync Module is added to the index without a
`blink_live_clip_available` event and without automatic archiving. New
recordings are downloaded in portions of at most 60 seconds per refresh, so a
long queue does not hold up other actions such as switches.

### Full USB drives (fork addition)

A full drive can no longer record, but its clips can still be listed, downloaded
and deleted, which is how it gets space back. Blink Live treats the USB storage
status values `active`, `memory_full` and `full` as readable. A Sync Module 2 with
a full drive has been observed to report `memory_full`. Each Sync Module's status
is logged at info level when it changes, for example
`Blink Live USB storage status: memory_full (readable=True)`. If a full drive
reports a different value on your system, it stays unreadable; please report the
logged value.

### Archive progress sensors (fork addition)

Account-level entities are grouped on a **Blink Live** device: the three archive
sensors below and, with live events enabled, the Blink Live events connection
sensor.

| Sensor | State | Attributes |
| --- | --- | --- |
| Blink Live archive queue | Recordings waiting: new recordings, USB backlog and USB deletions. | `new_recordings`, `usb_backlog`, `usb_deletions`, `operation` |
| Blink Live archive progress | Percent of the current run that is finished; `100` when idle. | `active`, `total`, `done`, `failed`, `current_clip`, `current_clip_percent` |
| Blink Live archive size | Size of all indexed archive files in GB. | `recordings`, `size_limit_gb` |
| Blink Live archive activity | The newest activity message, for example `Archived Sonnenhof / Einfahrt 2026-11-21 16:57:21 (1.2 MB)`. | `operation`, `queued`, `usb_cleanup`, `entries` |

**Archive activity:** `entries` holds the last 30 activity entries, newest first,
each with `time` (UTC), `kind` and `message`. Kinds: `archived`, `usb_deleted`,
`queued`, `finished`, `pruned`, `error`, `info`. The list is kept in memory only
(empty after a restart) and is not written to the recorder database. Every entry
is also fired as a `blink_live_activity` event and shown in the **logbook** as
"Blink Live", so the history stays available there. Example markdown card:

```yaml
type: markdown
content: >
  {% for e in state_attr('sensor.blink_live_archive_activity', 'entries') or [] %}
  {{ as_local(as_datetime(e.time)).strftime('%H:%M:%S') }} {{ e.message }}
  {% endfor %}
```

Each **Blink Live System** device additionally has an **Archive queue** sensor
with the same counts for that system only, for example to show one building on
a dashboard. Its attributes are `new_recordings`, `usb_backlog`, `usb_deletions`
and `network_id`.

A run starts when the first item is queued and ends when all queues are empty.
`current_clip_percent` shows the download of the clip in progress when Blink
reports its size. Use the progress sensor in a dashboard, for example with a gauge
or a tile card.

## Cameras, motion and doorbells

### Live viewing and thumbnails

Open a camera in HA to start live viewing. Up to four local viewers can share one
Blink session per camera. Sessions close on disconnect, failure or duration expiry.
HA may retain its input until its own idle timeout, but the configured maximum
duration still applies.

**Do not enable Preload stream** on these camera entities. Preloading or dashboard
reconnections can repeatedly wake battery cameras. Prefer thumbnail cards that
open live view when selected.

To take a new photo, use **Developer tools → Actions → Blink Live: Take snapshot**,
or an automation:

```yaml
action: blink_live.take_snapshot
data:
  entity_id: camera.blink_live_front_door
```

This wakes the selected camera, waits for capture and refreshes its image cache.
A failed capture preserves the previous image. It starts no live stream and saves
no standalone image file. To export the image, follow it with HA's `camera.snapshot`
action using an allowed destination. `camera.snapshot` alone saves the cached image without taking
a new photo.

### Snapshot URLs

Each camera exposes a **`snapshot_url`** attribute in **Developer tools → States**.
Copy that complete URL into Scrypted's snapshot URL setting for the camera:

```text
http://HA-HOST:8123/api/blink_live/snapshot/ENTRY-ID/2_doorbell_3?token=CAMERA-TOKEN
```

Use the Home Assistant address reachable from Scrypted, replacing `HA-HOST:8123`
if shown. Keep the path and token unchanged. This uses HA's HTTP server (and its
configured HTTP/HTTPS port), independently of the RTSP server.

The URL and token persist across integration reloads and Home Assistant restarts.
They are tied to the configuration entry and camera, so removing and re-adding the
integration creates new URLs. Renaming a camera entity does not change its URL.
The token grants access to that camera's cached image; treat the complete URL as
a password. No Home Assistant bearer token or login is needed.

Every request returns the latest cached JPEG without requesting a new capture,
contacting Blink, or starting a live stream. Repeated HomeKit snapshot requests
therefore do not wake the camera. The cache updates when the normal refresh finds
a changed Blink thumbnail, when `blink_live.take_snapshot` succeeds, or when an
automatically archived video supplies a newer derived image. It may be
older than the most recent motion event. Until an image is cached, the URL returns
HTTP 404; a missing or incorrect token returns HTTP 401 for an available camera.

With automatic downloads enabled, each saved video generates a JPEG from its
first three frames. Only the newest derived image per camera is retained, using
the video's recording time rather than its download time. HA camera images,
`camera.snapshot`, HomeKit thumbnails and the snapshot URL all use the same cache,
selecting the newer of the Blink thumbnail and the derived image. Blink timestamp
references supply their capture time; references without a timestamp use the time
they were first observed. Explicit captures use the time the request started.
The cache persists across reloads and restarts. Turning automatic downloads off
excludes derived images and uses only Blink thumbnails. A failed video extraction
preserves the previous image and does not prevent the recording from being saved.

### System and camera controls

| Entity | What it controls |
| --- | --- |
| System **Armed** switch | On arms that Blink system/network; Off disarms it. |
| Camera **Motion detection** switch | Enables/disables that camera's actual Blink motion setting. |
| Camera **Motion** sensor | Reports activity inferred from a newly discovered recording. |
| Camera **Live stream active** sensor | On while an HTTP or RTSP consumer has a pending or running live stream for that camera. Multiple viewers share one process. |
| Doorbell **Ring on motion** switch | Triggers a doorbell pressed event if the doorbell detects motion. |
| Doorbell **Ring doorbell** button | Reports a press locally for HA/HomeKit; does not operate the physical chime. |

**Live stream active** includes waiting for a live connection to be established,
and turns off when the stream fails, expires or stops, even if a viewer remains
subscribed. Reading a cached snapshot or looking up the stream URL does not
activate it. A dashboard card configured to automatically request live video
does count as a consumer. It tracks sessions through this integration;
viewing independently in the Blink app is not reported.

A picture-glance card with `camera_view: auto` displays cached thumbnails.
Opening its default camera popup loads HA's live player, which requests a stream
before a separate Play press. That pending live request activates the sensor.

Motion recording generally requires **both an armed system and an enabled camera**.
Each system has its own device and switch. Enabling one camera does not arm the
system or enable other cameras. Use normal HA actions with your actual entity IDs:

```yaml
# Arm a system. Use switch.turn_off to disarm.
action: switch.turn_on
target:
  entity_id: switch.blink_live_system_home_armed
```

```yaml
# Disable a camera's motion detection. Use switch.turn_on to enable.
action: switch.turn_off
target:
  entity_id: switch.blink_live_front_door_motion_detection
```

### Motion and doorbell behavior

With live events disabled, a new recording turns its camera's Motion sensor on; it resets after the configured
delay. Another new clip extends the timer. Expect a delay in these motion events because it cannot trigger until the new recording has finished being created by Blink.

Motion sensors expose `detection_source: recording`, `inferred: true`, `occurred_at`
and `observed_at`. Use `blink_live_motion_detected` for repeated reports while the
sensor is already on.

For doorbells, **Ring on motion** routes accepted motion through the Press event.
This uses live motion when enabled; recording-derived motion includes recording
and polling delays.

Enabling it while motion is already on will not cause the doorbell to be "pressed".

The Ring doorbell button works independently of that switch and creates fresh button pressed events for each doorbell:

```yaml
action: button.press
target:
  entity_id: button.blink_live_front_door_ring_doorbell
```

This exists to use an existing Alexa fallback for getting doorbell pressed signals out of Blink,xpose the

Expose the HA button as a scene and use an Alexa routine triggered by the actual Blink
doorbell press to activate it. This fallback still depends on Alexa. The experimental
live receiver below provides an alternative that needs testing with your account.

### Live events (experimental)

**Live events are enabled by default.** Open **Configure → Live events
(experimental)** to change this setting or adjust the motion expiry. An explicit
saved opt-out is preserved. Existing entries without a saved preference enable
live events on their next reload or HA restart.
The integration registers an independent Firebase/Android identity, associates it
with its existing Blink login, and listens for doorbell presses and motion through
Google's push service. There is no additional container, Firebase project, webhook,
command-line registration, or separate login to configure. HA needs outbound HTTPS
and TCP 5228 to `mtalk.google.com`. This remains cloud-dependent.

A diagnostic **Blink Live events connection** binary sensor shows transport status
and the last accepted event time. **Connected proves only the Google connection**;
verify that Blink actually sends events to this account session. Persistent failures
also appear in Repairs. Firebase credentials and FCM tokens are refreshed and
re-associated automatically; expired Blink authorization uses the existing reauth flow.

In live mode, motion has `detection_source: blink_push` and `inferred: false`.
Each accepted motion notification turns the sensor on and restarts a per-camera
expiry, **15 seconds from receipt** by default. If no further motion notification
arrives, the sensor clears. Adjust **Live motion expiry** in Live events options
for cameras that notify less frequently. This is an estimate based on recent
notifications, not an explicit motion-ended signal; delayed or missing pushes can
clear the sensor while movement continues. Both basic motion reports such as
`motion/cam2sm_motion` and camera motion reports such as `media/cv_motion` restart
the same expiry: whichever arrived most recently keeps motion active. Duplicate
deliveries and unrecognized notifications do not extend the expiry. Recording-derived
motion keeps its separate reset delay (60 seconds by default).
Physical presses use `source: blink_push` with a stable event ID and provider time.
Existing motion sensors, Press entities, HomeKit links, event-bus automations and
HTTP event rules receive these events. Recording discovery and downloads continue,
but recordings no longer generate inferred motion, including during push outages.
Disable Live events to restore recording-derived motion. Manual ringing and the
optional Ring on motion setting continue to work.

The receiver rejects events older than two minutes, undated events, mismatched
accounts/regions and ambiguous devices. IDs take precedence over camera names;
name-only pushes require an exact unique match. Recent IDs persist across restarts
to suppress replay. A crash after saving an ID but before dispatch can lose that
event; this is not an exactly-once delivery guarantee. Blink and Google's
undocumented Android protocols may change.

Before relying on live events:

1. Press the physical button without triggering motion; check for one Press event.
2. Trigger motion without pressing; check the right camera's Motion sensor and reset.
3. Repeat both, including on other cameras; confirm events arrive before clip discovery.
4. Restart HA and interrupt/reconnect the network; check recovery without old rings.
5. Confirm the Blink mobile app still receives its own notifications.

Our automated tests are offline. Live reception using Blink Live's existing Android OAuth session has been verified
on a physical camera; use these checks to validate additional devices and accounts. Upstream
reports successful reception on doorbell, Outdoor 3 and Mini Pan-Tilt hardware;
that does not establish compatibility with every account or model.

## Credentials

OAuth credentials are stored in the config entry
under `/config/.storage/core.config_entries`; your Blink password is not stored.
Protect access to the config volume and backups. Use HA's reauthentication prompt
to sign in again if authorization expires. The separate private push identity and
recent delivery IDs are stored under `/config/.storage/blink_live.<entry_id>.push`.
Raw push payloads are not logged or retained.

RTSP credentials and HTTP rule templates (including any endpoint tokens or header
secrets you enter) are also stored in the config entry. Passwords are masked in the
RTSP form; request templates remain visible to HA administrators when editing a
rule. These values are excluded from integration diagnostics and routine logs.

## Automation actions and events

| Action | Purpose |
| --- | --- |
| `blink_live.take_snapshot` | Take a new thumbnail for a camera and refresh its cached image. |
| `blink_live.refresh_clips` | Discover recordings now; optionally supply `entry_id` to select an account. |
| `blink_live.download_clip` | Download a known clip using camera `entity_id`, stable `clip_id`, and optional allowed `directory`. Returns `path` and `clip_id`. |
| `blink_live.archive_usb_backlog` (fork addition) | Queue USB clips from the last `days` days that are not archived yet. Optional `entry_id`. Returns `queued`. |
| `blink_live.delete_usb_clips` (fork addition) | Queue USB clips for deletion with `scope` `archived` or `all` (`all` requires `confirm: true`). Optional `entry_id`. Returns `queued`. |
| `blink_live.cancel_usb_queues` (fork addition) | Stop the USB backlog and USB deletion queues. Optional `entry_id`. Returns `removed`. |

| Event | Meaning |
| --- | --- |
| `blink_live_clip_available` | A previously unseen USB/cloud recording was discovered. |
| `blink_live_clip_saved` | A complete local recording and archive index were committed. |
| `blink_live_motion_detected` | Motion arrived through live push, or was inferred from a recording with live events disabled. |
| `blink_live_motion_cleared` | The motion reset timer expired for a camera. |
| `blink_live_doorbell_pressed` | A press arrived through live push, a button/automation, or enabled motion routing. |

Each camera also has a Recording event entity with `clip_available` and `clip_saved`
types. Use it for recording automations.

## Apple Home through HomeKit Bridge

Use HA's HomeKit Bridge in **accessory mode**, with one instance per camera and a
unique port. Enable listening audio and link the doorbell's Press event to its camera:

```yaml
homekit:
  - name: Blink Front Door
    mode: accessory
    port: 21064
    filter:
      include_entities:
        - camera.blink_live_front_door
    entity_config:
      camera.blink_live_front_door:
        support_audio: true
        linked_doorbell_sensor: event.blink_live_front_door_press
        # Optional recording-derived motion notifications:
        # linked_motion_sensor: binary_sensor.blink_live_front_door_motion

  - name: Blink Back Camera
    mode: accessory
    port: 21065
    filter:
      include_entities:
        - camera.blink_live_back
    entity_config:
      camera.blink_live_back:
        support_audio: true
```

## Optional RTSP server

Open **Settings → Devices & services → Blink Live → Configure/Options → RTSP
server**. Set a username and password, enable the server, and save. It is **off by
default** and uses the FFmpeg already available to HA; no sidecar is required.

| Setting | Default | Purpose |
| --- | --- | --- |
| Enable RTSP server | Off | Listen for authenticated RTSP viewers. |
| Listen address | `0.0.0.0` | Bind to the HA process's IPv4 network interfaces. Use a specific local interface address to restrict listening. |
| Listen port | `8554` | TCP port. Each enabled Blink Live account needs a different port. |
| Username / password | Empty | Both are required when enabled. Choose separate RTSP credentials; these are not your Blink login. |

Every discovered camera has a stable path using its Blink Live device key. Find
the credential-free `rtsp_url` attribute in **Developer tools → States** for the
camera, replace `HA-HOST` with HA's reachable hostname/IP, and enter the RTSP
credentials in your player. With the default port, for example:

```text
rtsp://HA-HOST:8554/123456_doorbell_789012
rtsp://HA-HOST:8554/123456_camera_345678
```

If the player requires credentials in the address:

```text
rtsp://viewer:YOUR-RTSP-PASSWORD@192.168.1.20:8554/123456_doorbell_789012
```

URL-encode special characters in embedded credentials. To test from a laptop:

```sh
ffplay -rtsp_transport tcp 'rtsp://viewer:YOUR-RTSP-PASSWORD@192.168.1.20:8554/123456_doorbell_789012'
```

Only **RTSP 1.0 with RTP/RTCP interleaved over TCP** is supported. Video remains
H.264 without another video encode; audio is AAC-LC using MPEG4-GENERIC RTP
packetization. Audio is omitted if the input has none. The RTSP audio packetizer
encodes audio to provide codec headers expected by common clients. Up to four
RTSP clients per camera share one packetizer and one gateway subscription; the
gateway allows four subscriptions total across RTSP and HA/HomeKit viewers.
There is a limit of 16 simultaneous RTSP connections per account.

Starting the listener or inspecting camera addresses does not wake cameras.
Opening/describing a particular stream can wake it to obtain its media description.
The existing maximum session duration still applies, including when HA was already
viewing that camera. Expiry disconnects RTSP viewers; Blink Live does not
automatically restart their sessions. A new request can start a new session.
**Disable prebuffering, continuous recording, and automatic reconnect loops in
downstream applications** to avoid repeatedly waking battery cameras. RTSP has no
camera directory or discovery API; add each address manually. ONVIF is not included.

This listener uses Basic authentication and **does not encrypt credentials or
media**. Keep it on a trusted private network; do not expose it to the internet.

### Network ports

Addresses and ports refer to the network namespace in which HA runs. With Docker
bridge networking, publish the configured port, for example `8554:8554/tcp` in
addition to your existing HA ports. With host networking, use the container host's
reachable IP and allow that TCP port through the host firewall.

Allow viewers to reach the configured RTSP TCP port (default **8554**). No UDP
ports need to be exposed. Use HA's reachable hostname or IP in stream addresses.
A viewer in a different container must use an address that reaches HA;
`127.0.0.1` normally refers to the viewer's own container.

## Optional HTTP event requests

Open **Configure/Options → HTTP event requests**, enable delivery, select **Add
rule**, then submit. Add up to 32 named rules. Select **Edit rule** to change or
disable one, or **Delete rule** to remove it. Saving a rule also saves the master
enable setting; simply opening or editing a form sends no requests.

Each rule selects an event, cameras (empty means all), method, URL, headers, and
body. Supported methods are GET, POST, PUT, PATCH, and DELETE. Events are:

| Rule event | When it fires |
| --- | --- |
| `doorbell_pressed` | Each accepted press: local button/Alexa fallback, enabled Ring on motion, or an accepted Blink push. |
| `motion_detected` | Each newly accepted motion report, including repeated reports while the sensor is on. From push in live mode; otherwise inferred from recordings. |
| `motion_cleared` | The camera's motion timeout expires; subsequent detections extend this timer. |

Existing HA events and entities continue working independently. Initial recording
baselines, restored states, startup, and unload send no synthetic detections or
presses. Direct realtime Blink event reception is still work in progress.

URL, header **values**, and body support HA/Jinja templates. Headers must be a JSON
object with string values; leave `{}` for no custom headers. Leave the body empty
for no body. Available variables are:

| Variable | Meaning |
| --- | --- |
| `camera_key` / `camera_name` | Stable Blink device key / current display name. |
| `entity_id` | The HA camera entity ID. |
| `event_type` / `event_id` | One of the rule events above / identifier of this report. |
| `source` | `recording`, `manual`, `motion` for Ring on motion, or `blink_push` for a direct push. |
| `occurred_at` / `observed_at` | Original occurrence time when known (otherwise null) / integration observation time, as ISO timestamps. |
| `motion_active` | `true` for detection, `false` for clearing, null for a press. |
| `event` | Original event data, including account/network/camera identifiers and any inference attributes. |

For a generic JSON receiver, select **POST** and use, for example:

URL:

```jinja
http://event-receiver:8080/cameras/{{ camera_key | urlencode }}/events
```

Headers:

```json
{"Content-Type": "application/json", "Authorization": "Bearer YOUR-ENDPOINT-TOKEN"}
```

Body:

```jinja
{{ {"camera": camera_key, "name": camera_name, "entity_id": entity_id, "type": event_type, "id": event_id, "source": source, "motion": motion_active, "time": occurred_at, "observed_at": observed_at} | to_json }}
```

Use `to_json` for JSON escaping and `urlencode` for URL path/query values. Templates
can also map camera keys to different endpoint device IDs or tokens, though separate
camera-specific rules are usually simpler.

Requests are best effort, queued in order per camera, with a five-second timeout
per request, 32 queued reports per camera, and at most 32 active camera workers.
Slow endpoints can delay later requests; full queues drop new reports. There is no
retry or replay after restart, no redirect following, and no response-body download.
HTTPS certificate verification stays enabled. For a receiver with a self-signed
certificate, establish trusted HTTPS or use its private-network HTTP endpoint.
Failures do not interrupt HA events. Integration diagnostics contain rule IDs and
last delivery status, without request details or secrets.

### Example: Scrypted without MQTT or a custom plugin

1. Install Scrypted's existing **RTSP Camera**, **Dummy Switch**, and **Webhook**
   plugins. Add each camera manually using its Blink Live RTSP address and
   credentials. Select TCP transport. Disable prebuffering and any automatic
   continuous streaming; if needed, choose Scrypted's FFmpeg RTSP parser for
   audio compatibility.
2. Create a separate dummy switch for each camera's motion. Enable **Custom Motion
   Sensor** on the camera and select that dummy switch as its motion sensor.
3. For a doorbell, create another dummy switch. Enable **Custom Doorbell Button**
   on that camera and select the doorbell switch. Configure this switch to reset
   after one second, so later presses create a new activation. Keep separate
   switches for motion and presses.
4. Enable the **Webhook** extension on each dummy switch. In its Webhook settings,
   create a webhook for **OnOff**, then copy the **Local Base URL** (trusted HTTPS)
   or **Insecure Local Base URL** (HTTP) from the device console. Append `/turnOn`
   or `/turnOff` to that URL. Use the generated device IDs/tokens, not Blink keys.
5. Add the following camera-specific HTTP rules in Blink Live. Use **GET**, headers
   `{}`, and an empty body. Replace the example host, port, device IDs, and tokens
   with the URLs Scrypted generated:

| Blink Live event | Example URL |
| --- | --- |
| `doorbell_pressed` | `http://scrypted:11080/endpoint/@scrypted/webhook/DOORBELL-SWITCH-ID/TOKEN/turnOn` |
| `motion_detected` | `http://scrypted:11080/endpoint/@scrypted/webhook/MOTION-SWITCH-ID/TOKEN/turnOn` |
| `motion_cleared` | `http://scrypted:11080/endpoint/@scrypted/webhook/MOTION-SWITCH-ID/TOKEN/turnOff` |

Set the motion dummy switch's **Reset Sensor** to `0` when using explicit clearing,
or use a finite reset as a fallback if a clearing request is lost. The doorbell
dummy switch should retain its short reset. Pressing the HA **Ring doorbell** button
tests the press path; this does not verify a physical Blink press. Presses faster
than the dummy switch's reset may merge into one Scrypted activation.

Configure these camera associations before pairing through Scrypted's HomeKit
plugin. Scrypted handles its Apple Home presentation; Blink Live does not implement
HKSV. Recording-derived motion arrives after Blink has finished recording, so it
cannot provide timely HKSV recording triggers. Physical Scrypted/HomeKit playback,
notifications, and recording behaviour still need validation with your devices.

See Scrypted's [camera setup](https://docs.scrypted.app/add-camera.html),
[Webhook implementation](https://github.com/koush/scrypted/tree/main/plugins/webhook),
and [Dummy Switch implementation](https://github.com/koush/scrypted/tree/main/plugins/dummy-switch)
for the existing endpoint and sensor capabilities used by this example.

## Development CLI client

This is not for general use, more for development purposes and testing.

The bundled Python client runs independently of HA. It supports macOS/Linux with
Python **3.13+**. Live preview also requires FFmpeg **including ffplay**. From the
project root:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
# macOS, if FFmpeg is missing:
brew install ffmpeg

.venv/bin/blink-live login
.venv/bin/blink-live devices
.venv/bin/blink-live live 'Front Door' --duration 60
.venv/bin/blink-live clips --source all
mkdir -p recordings
.venv/bin/blink-live download CLIP_ID --directory ./recordings
```

Alternatively, download `blink_live_cli-VERSION-py3-none-any.whl` from a GitHub
Release and install it inside a Python 3.13+ virtual environment:

```sh
python -m pip install ./blink_live_cli-VERSION-py3-none-any.whl
blink-live login
```

Use the actual downloaded filename in place of `VERSION`. The version and
`py3-none-any` portions are required by Python's wheel naming format.

For login, finish the printed browser sign-in flow and paste the final callback URL
into the hidden terminal prompt. Device keys from `devices` are unambiguous; unique
names also match without regard to case. `download` uses the stable ID from `clips`
and automatically selects its USB/cloud source.

```sh
# Watch for new clips without saving video:
.venv/bin/blink-live watch --source all

# Automatically archive new clips, retaining local copies for 30 days:
.venv/bin/blink-live watch --source all --directory ./recordings --retention-days 30
```

`clips` and `watch` accept `--source usb|cloud|all`; USB is the default.
`watch` polls rather than receiving push notifications, with a minimum interval of
30 seconds. Retention `0` keeps files indefinitely. Historical first-baseline clips
are not automatically downloaded. Ctrl-C stops the command and cleans up a preview.

`diagnose DEVICE` checks a bounded live session without a player.

```sh
# Capture for five minutes (the output file must not already exist):
.venv/bin/blink-live notification-log --output notifications.jsonl --duration 300

# Include original payloads and binary message fields for protocol investigation:
.venv/bin/blink-live notification-log --output notifications-raw.jsonl --raw
```

FCM state and recent delivery IDs are stored in `~/.blink-live/auth-push.json`,
separately from the CLI login and recording metadata.

Press `d` then Enter to mark a physical doorbell press, `m` for motion, or `b` for
baseline. Use `--no-interactive` when running without a terminal. Ctrl-C or
`--duration` closes the receiver and flushes the log.

Each JSONL row includes UTC receipt time and elapsed time. `notification_received`
records the signal before filtering; `notification_result` records acceptance or
an explicit reason such as `unknown_event_type`, `ambiguous_device`,
`device_not_found`, `account_mismatch`, `stale`, or `duplicate`. Accepted events,
connection states, receiver errors and notification receipt outcomes are logged
separately. Unknown payload key names remain visible even in normal capture.

Output files are created with owner-only permissions and never overwrite an
existing file. Normal capture retains selected protocol/device fields, omitting
arbitrary values and credentials. `--raw` deliberately includes unredacted push
payloads and original protobuf fields (binary fields use base64); keep that file
private and redact it before sharing. Registration credentials and login frames
are never included. These captures are development evidence, not HA events.

Credentials are stored in `~/.blink-live/auth.json` with owner-only permissions;
recording metadata is stored separately beside it. One CLI process may use that
credential file at a time. Put `--state /another/private/auth.json` before the
command to use a separate identity. Windows is not currently supported by the
client's POSIX credential lock.

## Inspiration, attribution and licence

Blink Live was inspired by
[sealad886/homebridge-blink-cameras-new-api](https://github.com/sealad886/homebridge-blink-cameras-new-api),
the Homebridge plugin by Dr Andrew Cox. Its work on Blink's API and live-stream
transport provided the foundation for investigating live viewing in Home Assistant.

This is a separate Python implementation. It does not load files from the original
repository or require Homebridge. Adapted IMMIS protocol code and public vendor
trust certificates retain the upstream copyright and MIT licence text in the bundled
[NOTICE](custom_components/blink_live/blink_live_client/NOTICE). Blink Live's own
licence is [MIT](LICENSE).

Live event functionality is based on work done by Corey Hayward with [ha-blink-live-events](https://github.com/CoreyHayward/ha-blink-live-events)
