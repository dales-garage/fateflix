# Whisparr imports and HEVC conversion

Production Whisparr Eros scores MP4 releases by their title labels. AV1
receives 3000 points, HEVC 2000, H.264 1000 and other MP4s 500. These
download preferences are separate from the HEVC output format for H.264
conversions. The v2 fallback gives HEVC and AV1 100 points each.
Reconciliation preserves quality ordering, upgrade settings and unrelated
format scores. It waits up to two minutes for the API and runs every five
minutes.

## Missing scenes on Eros

The production `nixflix-whisparr-search` timer asks Whisparr to search for one
available, monitored, missing scene every two hours. It uses Eros's automatic
Newznab routes through Prowlarr, independently of autobrr. Native RSS settings,
quality decisions and other applications' feeds are unchanged. Attempts are
reserved before sending, limited to 12 per rolling day and spaced by at least
30 days per scene. A search can cause several provider requests.

The timer requires the expected loopback routes, daily Prowlarr limits and
rolling usage for every participating indexer. It includes RSS, authentication
and grabs in its request estimate, reserves 50 more requests and stops at half
the local query budget or three quarters of the grab budget including one
more grab. Provider backoff, an active search, a nonempty Whisparr queue
or an unhealthy downloader also defer work. These checks only see traffic
recorded by this Prowlarr instance. Review decisions with
`sudo journalctl -u nixflix-whisparr-search`.

## New imports

The managed Custom Script connection uses the `Download` event and movie-file
and movie IDs on Eros, or episode-file and series IDs on v2. It atomically writes a private local event and returns;
it never encodes media or contacts Stash from Whisparr's import process. Test
events are harmless. Other notification connections remain unchanged.

A separate intake service runs each minute. It validates event IDs, asks Whisparr
for the actual imported path, and accepts only files inside `/data/media/porn`.
It scans that exact file in Stash, generates its pHash, and runs Identify with
the existing StashDB provider. HEVC/AV1 imports finish there. H.264 imports enter
the durable conversion queue after a settling period. Intake runs independently
of the encoder, so new scenes do not wait for a long conversion to become visible.
Malformed/symlink events are rejected and recorded privately without blocking
other imports. Events survive an application/API outage and retry after five
minutes; no credentials are exported by the hook.

## Existing directory

The backfill is explicit and finite; no recurring full-directory scan is added:

```sh
sudo nixflix-imports backfill --scan
sudo nixflix-imports status
sudo systemctl start nixflix-import-worker
```

`--scan` asks Stash to refresh the configured directory inventory without
generating covers/previews or transcoding. Discovery then pages existing H.264
file metadata, filters the configured media root and excludes hidden files,
hidden directories and encoder work files. It neither encodes nor deletes during
discovery. Existing queue entries are not overwritten. Whisparr's episode-file
metadata links managed backfill files to their series so their references can
also be refreshed after conversion. Duplicate import events do not create a
second conversion of the same managed file.

## Encoding and validation

One file is converted at a time. New imports have priority over backfill. The
worker can run at any time, capped at **150% CPU** (one and a half vCPUs), a bounded
x265 thread pool, low CPU/I/O priority, 3 GiB RAM, and no swap. Commands
have six-hour bounds and an invocation has an eighteen-hour limit. A worker
blocked in the kernel keeps its lock through inherited child descriptors; do
not force-unmount the share or launch extra workers to bypass it.

New H.264 conversions use x265 Main 10, 10-bit 4:2:0, CRF 24 and the
`veryfast` preset. The fast-start MP4 uses the `hvc1` sample entry, closed GOPs
and forced IDR frames about every two seconds for seeking in Stash on iPhone.
The worker verifies the tag before publication. Existing HEVC and AV1 files
are left alone. Jobs already encoding or publishing AV1 before this change
finish with their original codec and filename.
The interval is configured with `fateflix.processing.conversion.keyframeIntervalSeconds`.
Dimensions, frame timing and known colour/aspect metadata are preserved.
AAC audio is copied; other audio
tracks are converted to AAC without downmixing or dropping tracks. HDR,
subtitles/attachments, multiple video streams and non-primary scene alternatives
remain for review with their originals intact. Encoding is lossy; validation
does not claim pixel-identical quality or recover missing detail from the input.

Before publication the worker checks all stream/track layout and chapter
metadata, video dimensions/presentation metadata, duration, a complete output
decode and exact decoded video frame count. Copied AAC packets must retain their
SHA-256 hashes. It verifies source identity, syncs the output, preserves ownership
and permissions, and publishes `<original-name>.hevc.mp4` without overwriting an
existing file. A 500 GiB free-space reserve plus temporary-output headroom is
required; output size is bounded to prevent an unlimited temporary file.

The encoder uses the source video clock for variable frame timing. A timestamp
failure or invalid encoded output can trigger one low-delay retry. A short overrun
on MP4 input with AAC can also trigger a bounded trim. A retry must pass strict
decode, frame timing and audio checks before publication. If CIFS reassigns an
inode, the worker requires the recorded whole-file checksum to match. It checks
the device and size in all cases where the identity changes and accepts a
refreshed modification time only across its own journalled rename.

The original Stash scene is preserved using the same journalled association,
primary-file selection and pHash transfer used by the verified remux queue.
After the MP4 becomes primary, the worker moves the original to a hidden
`.nixflix-remux-*.original` file beside the media. It clears the obsolete Stash
file reference, performs a targeted scan, confirms the MP4 path in Whisparr for
managed imports, and runs Identify for the preserved scene. The original stays
at its library path if media validation fails. It stays in the hidden file if
the final checks fail, and is removed only after they pass.

## Recovery and operations

```sh
sudo nixflix-imports status
sudo journalctl -u nixflix-import-ingest -u nixflix-import-worker
sudo systemctl stop nixflix-import-worker
sudo systemctl stop nixflix-import-worker.timer
```

Eros keeps events and jobs under `/var/lib/nixflix-eros-imports-inbox` and
`/var/lib/nixflix-eros-imports`. The older v2 directories omit `eros-`. FFmpeg logs are private alongside the jobs. CLI status
and normal worker logs show IDs, phases and counts rather than media titles or
credentials. Review skipped jobs locally; do not reset their state to completed.

Transient failures retry from the recorded stage. A scan/identify task still
running is polled rather than duplicated; a terminated or disappeared task may
be resubmitted. A post-replacement metadata outage retries metadata work without
re-encoding or repeating deletion. Encoding/validation interrupted three times
is retained for review, preventing repeated OOM/timeout loops. Completed or
skipped conversions are not automatically repeated. Do not enable a retry of a
retained source until its failure has been understood.

Global, Whisparr and Stash maintenance holds inhibit new intake/policy/conversion
invocations. Holds do not interrupt an already-running conversion; stop its unit
for immediate maintenance. Nix generations do not restore media or application
databases. This automation is explicitly authorized to delete originals only
after the stated validation; it is not backup or database rollback automation.
