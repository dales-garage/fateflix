"""Durable Whisparr intake and verified H.264-to-HEVC Stash replacements."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import fcntl
from fractions import Fraction
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit
import uuid
import xml.etree.ElementTree as ET

import nixflix_remux as media

CONFIG = Path("/etc/nixflix/imports.json")
FORMATS = {
    "NixFlix HEVC": (r"(?i)\b(?:x[ ._-]?265|h[ ._-]?265|hevc)\b", 100),
    "NixFlix AV1": (r"(?i)\b(?:av1|av01)\b", 100),
}
TIMESTAMP_ERROR = re.compile(
    r"non[- ]monoton(?:ous|ic(?:ally increasing)?)\s+dts", re.I
)
MAX_FRAME_SHIFT = Fraction(1, 8)
MP4 = r"(?<![a-z0-9])mp4(?![a-z0-9])"
OTHER_CONTAINERS = r"(?<![a-z0-9])(?:mkv|webm|avi|mov|m4v|wmv|mpeg)(?![a-z0-9])"
AV1 = r"(?<![a-z0-9])(?:av1|av01)(?![a-z0-9])"
HEVC = r"(?<![a-z0-9])(?:(?:x|h)[ ._-]?265|hevc)(?![a-z0-9])"
H264 = r"(?<![a-z0-9])(?:(?:x|h)[ ._-]?264|avc)(?![a-z0-9])"
MP4_ONLY = rf"(?i)^(?=.*{MP4})(?!.*{OTHER_CONTAINERS})"
EROS_FORMATS = {
    "MP4 - AV1": (rf"{MP4_ONLY}(?=.*{AV1})", 3000),
    "MP4 - H.265": (rf"{MP4_ONLY}(?!.*{AV1})(?=.*{HEVC})", 2000),
    "MP4 - H.264": (rf"{MP4_ONLY}(?!.*{AV1})(?!.*{HEVC})(?=.*{H264})", 1000),
    "MP4 - Other": (rf"{MP4_ONLY}(?!.*{AV1})(?!.*{HEVC})(?!.*{H264})", 500),
}


def whisparr_file(cfg, file_id):
    resource = "moviefile" if cfg.get("whisparrModel") == "movie" else "episodefile"
    return arr(cfg, "GET", f"{resource}/{file_id}")


def whisparr_owner(cfg):
    return "movieId" if cfg.get("whisparrModel") == "movie" else "seriesId"


def whisparr_files(cfg, owner=None):
    if cfg.get("whisparrModel") == "movie":
        query = f"?movieId={owner}" if owner is not None else ""
        return arr(cfg, "GET", "moviefile" + query)
    return arr(cfg, "GET", f"episodefile?seriesId={owner}")


class RetryConversion(media.Skip):
    """One low-delay retry may repair this conversion failure."""

    def __init__(self, message, duration=None):
        super().__init__(message)
        self.duration = duration


class RetryStashTask(media.Halt):
    """A vanished or terminated task can be safely resubmitted."""


def identifier(value):
    value = str(value)
    media.require(bool(re.fullmatch(r"[1-9][0-9]{0,12}", value)), "invalid import ID")
    return value


def arr(cfg, method, path, value=None):
    key = ET.parse(cfg["whisparrConfig"]).findtext("ApiKey")
    req = urllib.request.Request(
        cfg["whisparrUrl"].rstrip("/") + "/api/v3/" + path,
        data=json.dumps(value).encode() if value is not None else None,
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        body = response.read()
        return json.loads(body) if body else None


def enqueue(inbox, environ, whisparr_model="episode"):
    env = {k.lower(): v for k, v in environ.items()}
    event = env.get("whisparr_eventtype", "")
    if event == "Test":
        return
    if event != "Download":
        return
    if whisparr_model == "movie":
        file_id = identifier(env.get("whisparr_moviefile_id", ""))
        series_id = identifier(env.get("whisparr_movie_id", ""))
    else:
        file_id = identifier(env.get("whisparr_episodefile_id", ""))
        series_id = identifier(env.get("whisparr_series_id", ""))
    # No media paths, credentials, API access, or FFmpeg in the import hook.
    media.atomic_json(
        Path(inbox) / (file_id + ".json"),
        {"file_id": file_id, "series_id": series_id, "created": time.time()},
    )


def reconcile(cfg, call=arr):
    deadline = time.monotonic() + 120
    while True:
        try:
            call(cfg, "GET", "system/status")
            break
        except (OSError, ET.ParseError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)
    formats = call(cfg, "GET", "customformat")
    managed = {}
    codec_policy = EROS_FORMATS if cfg.get("whisparrModel") == "movie" else FORMATS
    for name, (regex, score) in codec_policy.items():
        desired = {
            "name": name,
            "includeCustomFormatWhenRenaming": False,
            "specifications": [
                {
                    "name": "Release title",
                    "implementation": "ReleaseTitleSpecification",
                    "negate": False,
                    "required": True,
                    "fields": [{"name": "value", "value": regex}],
                }
            ],
        }
        found = next((f for f in formats if f["name"] == name), None)
        canonical = lambda f: [
            (
                s.get("implementation"),
                s.get("negate"),
                s.get("required"),
                [(v["name"], v.get("value")) for v in s.get("fields", [])],
            )
            for s in f.get("specifications", [])
        ]
        if found is None:
            found = call(cfg, "POST", "customformat", desired)
        elif canonical(found) != canonical(desired) or found.get(
            "includeCustomFormatWhenRenaming"
        ):
            found = call(
                cfg, "PUT", "customformat/" + str(found["id"]), dict(found, **desired)
            )
        managed[found["id"]] = (name, score)
    for profile in call(cfg, "GET", "qualityprofile"):
        updated = deepcopy(profile)
        items = updated.setdefault("formatItems", [])
        for fmt, (name, score) in managed.items():
            item = next((i for i in items if i["format"] == fmt), None)
            if item is None:
                items.append({"format": fmt, "name": name, "score": score})
            else:
                item["score"] = score
        # Keep quality ordering, unrelated scores, minimum/cutoff scores and
        # upgrade choices. In particular H.264 remains an eligible fallback.
        if updated != profile:
            call(cfg, "PUT", "qualityprofile/" + str(profile["id"]), updated)
    name = "NixFlix Stash imports"
    existing = next(
        (n for n in call(cfg, "GET", "notification") if n["name"] == name), None
    )
    desired = (
        deepcopy(existing)
        if existing
        else deepcopy(
            next(
                n
                for n in call(cfg, "GET", "notification/schema")
                if n["implementation"] == "CustomScript"
            )
        )
    )
    desired.update(
        name=name, onDownload=True, onUpgrade=True, onGrab=False, onRename=False
    )
    for f in desired["fields"]:
        if f["name"] == "path":
            f["value"] = cfg["hook"]
        elif f["name"] == "arguments":
            f["value"] = ""
    if existing is None:
        desired.pop("id", None)
        call(cfg, "POST", "notification", desired)
    elif desired != existing:
        call(cfg, "PUT", "notification/" + str(existing["id"]), desired)


class Imports(media.Queue):
    def save(self, job, **changes):
        job.update(changes, updated=time.time())
        media.atomic_json(self.jobs / (job["key"] + ".json"), job)

    def target_codec(self, job):
        # Journals already encoding or publishing before the migration use AV1.
        codec = job.get("target_codec", "av1")
        media.require(codec in {"hevc", "av1"}, "unknown journal codec")
        return codec

    def destination_suffix(self, job):
        return "." + self.target_codec(job) + ".mp4"

    def scenes_for_path(self, path):
        scenes = super().scenes_for_path(path)
        if not scenes:
            alternate = path.lstrip("/") if path.startswith("/") else "/" + path
            scenes = super().scenes_for_path(alternate)
        return scenes

    def virtual_path(self, host_path):
        path, root = PurePosixPath(host_path), PurePosixPath(self.cfg["mediaRoot"])
        media.require(
            path.is_absolute() and ".." not in path.parts and path.is_relative_to(root),
            "import outside media root",
        )
        virtual = str(PurePosixPath(self.cfg["stashRoot"]) / path.relative_to(root))
        media.require(
            not media.candidate_exclusion(virtual),
            "hidden or encoder work file excluded",
        )
        return virtual

    def wait_stash(self, task):
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            job = self.api(
                "query($id:ID!){findJob(input:{id:$id}){status error}}", {"id": task}
            )["findJob"]
            if job is None:
                raise RetryStashTask("Stash task disappeared; retry its verified stage")
            if job["status"] == "FINISHED":
                if job["error"]:
                    raise RetryStashTask("Stash task failed; inspect Stash job logs")
                return
            if job["error"] or job["status"] in {"FAILED", "CANCELLED", "STOPPED"}:
                raise RetryStashTask("Stash task did not finish")
            time.sleep(2)
        raise media.Halt("Stash task exceeded ten minutes")

    def stash_scan_path(self, path):
        canonical = PurePosixPath("/") / path
        config = self.api("{configuration{general{stashes{path}}}}")
        roots = [
            PurePosixPath(stash["path"])
            for stash in config["configuration"]["general"]["stashes"]
        ]
        matches = [
            root
            for root in roots
            if canonical.is_relative_to(PurePosixPath("/") / root)
        ]
        if not matches:
            raise media.Halt("Stash has no configured library for the import path")
        root = max(
            matches, key=lambda candidate: len((PurePosixPath("/") / candidate).parts)
        )
        return str(root / canonical.relative_to(PurePosixPath("/") / root))

    def scan(self, job, path, label):
        key = label + "_task"
        if not job.get(key):
            options = {
                "paths": [self.stash_scan_path(path)],
                "rescan": True,
                "scanGeneratePhashes": label == "source_scan",
            }
            for name in (
                "Covers",
                "Previews",
                "ImagePreviews",
                "Sprites",
                "ImagePhashes",
                "Thumbnails",
                "ClipPreviews",
            ):
                options["scanGenerate" + name] = False
            task = self.api(
                "mutation($input:ScanMetadataInput!){metadataScan(input:$input)}",
                {"input": options},
            )["metadataScan"]
            self.save(job, **{key: task})
        if not job.get(label + "_done"):
            try:
                self.wait_stash(job[key])
            except RetryStashTask:
                # An idempotent path scan can safely be resubmitted next time.
                self.save(job, **{key: None})
                raise
            self.save(job, **{label + "_done": True})

    def identify(self, job):
        if job.get("identify_done"):
            return
        if not job.get("identify_task"):
            cfg = self.api("{configuration{general{stashBoxes{endpoint}}}}")
            endpoints = [
                x["endpoint"]
                for x in cfg["configuration"]["general"]["stashBoxes"]
                if urlsplit(x["endpoint"]).hostname == "stashdb.org"
            ]
            if not endpoints:
                raise media.Halt("StashDB provider is not configured")
            options = {
                "skipMultipleMatches": True,
                "skipSingleNamePerformers": True,
                "setOrganized": False,
                "setCoverImage": True,
                "fieldOptions": [
                    {
                        "field": k,
                        "strategy": "MERGE",
                        "createMissing": k in {"performers", "studio", "tags"},
                    }
                    for k in (
                        "title",
                        "details",
                        "date",
                        "director",
                        "urls",
                        "performers",
                        "studio",
                        "tags",
                    )
                ],
            }
            task = self.api(
                "mutation($input:IdentifyMetadataInput!){metadataIdentify(input:$input)}",
                {
                    "input": {
                        "sceneIDs": [job["scene_id"]],
                        "sources": [
                            {"source": {"stash_box_endpoint": e}} for e in endpoints
                        ],
                        "options": options,
                    }
                },
            )["metadataIdentify"]
            self.save(job, identify_task=task)
        try:
            self.wait_stash(job["identify_task"])
        except RetryStashTask:
            self.save(job, identify_task=None)
            raise
        self.save(job, identify_done=True)

    @contextmanager
    def intake_lock(self):
        with (self.state / "intake.lock").open("a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise media.Halt("another intake worker owns the lock") from e
            yield

    def ingest(self):
        with self.intake_lock():
            return self.collect()

    def collect(self):
        inbox = Path(self.cfg["inbox"])
        handled = {
            str(j["whisparr_file_id"]): j
            for p in self.jobs.glob("*.json")
            if (j := json.loads(p.read_text())).get("whisparr_file_id")
        }
        for path in sorted(inbox.glob("*.json")):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    s = os.fstat(f.fileno())
                    media.require(
                        stat.S_ISREG(s.st_mode) and s.st_size <= 4096,
                        "invalid import event",
                    )
                    event = json.loads(f.read(4097))
                file_id, series_id = identifier(event["file_id"]), identifier(
                    event["series_id"]
                )
                media.require(
                    path.name == file_id + ".json", "import event identity mismatch"
                )
                media.require(
                    isinstance(event["created"], (int, float))
                    and 0 < event["created"] <= time.time() + 60,
                    "invalid event timestamp",
                )
            except (OSError, ValueError, KeyError, media.Skip):
                quarantine = self.state / "quarantine"
                quarantine.mkdir(mode=0o700, exist_ok=True)
                media.atomic_json(
                    quarantine / (uuid.uuid4().hex + ".json"),
                    {"reason": "invalid import event", "created": time.time()},
                )
                path.unlink()
                continue
            key = "whisparr-" + file_id
            known = handled.get(file_id)
            if known is None:
                known = {
                    "key": key,
                    "origin": "whisparr",
                    "whisparr_file_id": file_id,
                    "series_id": int(series_id),
                    "created": event["created"],
                    "phase": "queued",
                    "status": "ingesting",
                }
                self.save(known)
            if known["status"] == "ingesting":
                if known.get("next_attempt", 0) > time.time():
                    continue
                try:
                    info = whisparr_file(self.cfg, file_id)
                    media.require(
                        info[whisparr_owner(self.cfg)] == int(series_id),
                        "Whisparr event series changed",
                    )
                    virtual = self.virtual_path(info["path"])
                    self.scan(known, virtual, "source_scan")
                    scenes = self.scenes_for_path(virtual)
                    media.require(
                        len(scenes) == 1, "import scene association requires review"
                    )
                    matches = [
                        f
                        for f in scenes[0]["files"]
                        if str(PurePosixPath("/") / f["path"]) == virtual
                    ]
                    media.require(
                        len(matches) == 1, "import file association requires review"
                    )
                    source = matches[0]
                    self.save(
                        known,
                        path=source["path"],
                        id=source["id"],
                        scene_id=scenes[0]["id"],
                    )
                    self.identify(known)
                    if source["video_codec"] == "h264":
                        self.save(
                            known,
                            status="queued",
                            phase="queued",
                            identify_done=False,
                            identify_task=None,
                            next_attempt=max(time.time(), event["created"] + 120),
                        )
                    else:
                        self.save(
                            known,
                            status="complete",
                            phase="complete",
                            action="scan-identify-only",
                            completed=time.time(),
                        )
                except media.Skip as e:
                    self.save(known, status="skipped", error=str(e))
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        self.save(
                            known,
                            status="skipped",
                            error="Whisparr import record no longer exists",
                        )
                    else:
                        self.save(
                            known,
                            status="ingesting",
                            error_type=type(e).__name__,
                            next_attempt=time.time() + 300,
                        )
                        break
                except Exception as e:
                    self.save(
                        known,
                        status="ingesting",
                        error_type=type(e).__name__,
                        next_attempt=time.time() + 300,
                    )
                    break
            media.require(
                path.lstat().st_ino == s.st_ino, "import event changed while collecting"
            )
            path.unlink()
        return self.status()

    def refresh_inventory(self):
        record_path = self.state / "backfill-scan.json"
        record = json.loads(record_path.read_text()) if record_path.exists() else {}
        if not record.get("task") or record.get("finished"):
            options = {
                "paths": [self.stash_scan_path(self.cfg["stashRoot"])],
                "rescan": False,
            }
            for name in (
                "Covers",
                "Previews",
                "ImagePreviews",
                "Sprites",
                "Phashes",
                "ImagePhashes",
                "Thumbnails",
                "ClipPreviews",
            ):
                options["scanGenerate" + name] = False
            task = self.api(
                "mutation($input:ScanMetadataInput!){metadataScan(input:$input)}",
                {"input": options},
            )["metadataScan"]
            record = {"task": task, "started": time.time()}
            media.atomic_json(record_path, record)
        try:
            self.wait_stash(record["task"])
        except RetryStashTask:
            media.atomic_json(record_path, dict(record, task=None))
            raise
        media.atomic_json(record_path, dict(record, finished=time.time()))

    def backfill(self, refresh=False):
        with self.lock():
            if refresh:
                self.refresh_inventory()
            if self.cfg.get("whisparrModel") == "movie":
                whisparr_records = whisparr_files(self.cfg)
            else:
                whisparr_records = (
                    f
                    for series in arr(self.cfg, "GET", "series")
                    for f in whisparr_files(self.cfg, series["id"])
                )
            managed = {}
            for f in whisparr_records:
                try:
                    managed[self.virtual_path(f["path"])] = {
                        "series_id": f[whisparr_owner(self.cfg)],
                        "whisparr_file_id": str(f["id"]),
                    }
                except media.Skip:
                    continue
            known = [json.loads(p.read_text()) for p in self.jobs.glob("*.json")]
            page, added, size = 1, 0, 0
            while True:
                data = self.api(
                    'query($page:Int!){findFiles(file_filter:{video_file_filter:{video_codec:{value:"h264",modifier:EQUALS}}},filter:{page:$page,per_page:200,sort:"id",direction:ASC}){count files{... on VideoFile{id path size audio_codec}}}}',
                    {"page": page},
                )["findFiles"]
                for f in data["files"]:
                    virtual = str(PurePosixPath("/") / f["path"])
                    if not PurePosixPath(virtual).is_relative_to(
                        PurePosixPath(self.cfg["stashRoot"])
                    ) or media.candidate_exclusion(virtual):
                        continue
                    key = "stash-" + identifier(f["id"])
                    whisparr = managed.get(virtual, {})
                    if (self.jobs / (key + ".json")).exists() or any(
                        j.get("id") == f["id"]
                        or (
                            whisparr.get("whisparr_file_id")
                            and j.get("whisparr_file_id")
                            == whisparr["whisparr_file_id"]
                        )
                        for j in known
                    ):
                        continue
                    self.save(
                        {
                            **f,
                            **whisparr,
                            "key": key,
                            "origin": "backfill",
                            "created": time.time(),
                        },
                        phase="queued",
                        status="queued",
                        next_attempt=0,
                    )
                    added += 1
                    size += f["size"]
                if page * 200 >= data["count"]:
                    break
                page += 1
            return {"added": added, "source_bytes": size}

    def prepare(self, job):
        if job["phase"] == "queued":
            if job["origin"] == "whisparr":
                info = whisparr_file(self.cfg, job["whisparr_file_id"])
                media.require(
                    info[whisparr_owner(self.cfg)] == job["series_id"],
                    "Whisparr import series changed",
                )
                path = self.virtual_path(info["path"])
                self.save(job, path=path)
            media.require(
                not media.candidate_exclusion(job["path"]),
                "hidden or work file excluded",
            )
            self.scan(job, job["path"], "source_scan")
            scenes = self.scenes_for_path(job["path"])
            media.require(len(scenes) == 1, "source scene association needs review")
            scene = scenes[0]
            matches = [
                f
                for f in scene["files"]
                if str(PurePosixPath("/") / f["path"])
                == str(PurePosixPath("/") / job["path"])
            ]
            media.require(len(matches) == 1, "source file association needs review")
            source = matches[0]
            self.save(
                job,
                id=source["id"],
                path=source["path"],
                size=source["size"],
                before_scene=scene,
                scene_id=scene["id"],
                phase="pending",
            )
        src = self.host_path(job["path"])
        if job["phase"] == "pending":
            probe = self.probe(src, job)
            video = [s for s in probe["streams"] if s["codec_type"] == "video"]
            media.require(len(video) == 1, "multiple video streams require review")
            if video[0]["codec_name"] != "h264":
                self.identify(job)
                self.save(
                    job,
                    phase="complete",
                    status="complete",
                    action="scan-identify-only",
                    completed=time.time(),
                )
                return
            media.require(
                job["before_scene"]["files"][0]["id"] == job["id"],
                "source is not scene primary; review alternatives",
            )
            media.require(
                all(s["codec_type"] in {"video", "audio"} for s in probe["streams"]),
                "subtitle or attachment requires review; source retained",
            )
            media.require(
                any(s["codec_type"] == "audio" for s in probe["streams"]),
                "no audio track; review required",
            )
            media.require(
                video[0].get("color_transfer") not in {"smpte2084", "arib-std-b67"},
                "HDR source requires review; source retained",
            )
            sig = media.signature(src)
            media.require(
                sig["st_size"] == job["size"], "source size changed after scan"
            )
            if time.time() - sig["st_mtime_ns"] / 1e9 < 120:
                raise media.Halt("source is still settling")
            if self.cfg.get("requireMount", True) and not os.path.ismount(
                self.cfg["mount"]
            ):
                raise media.Halt("media mount is unavailable")
            capacity = os.statvfs(src.parent)
            if (
                capacity.f_bavail * capacity.f_frsize
                < self.cfg["reserveBytes"] + 2 * sig["st_size"]
            ):
                raise media.Halt("insufficient free space above reserve")
            job["target_codec"] = "hevc"
            media.require(
                not os.path.lexists(src.with_suffix(self.destination_suffix(job))),
                "HEVC destination already exists",
            )
            partial = src.parent / (
                ".nixflix-remux-" + job["id"] + "-" + uuid.uuid4().hex + ".part"
            )
            self.save(
                job,
                source=sig,
                source_sha256=media.file_sha256(src, sig),
                probe=probe,
                partial=str(partial),
                phase="encoding",
                published_after=time.time(),
            )
        partial = Path(job["partial"])
        media.require(
            partial.parent == src.parent
            and partial.name.startswith(".nixflix-remux-" + job["id"] + "-")
            and partial.suffix == ".part",
            "invalid temporary output path",
        )
        if not job.get("source_sha256"):
            # Resume older encoding journals only while the original identity
            # still matches the one recorded before conversion.
            self.save(job, source_sha256=media.file_sha256(src, job["source"]))
        while True:
            try:
                if job["phase"] == "encoding":
                    self.encode(job, src, partial)
                media.require(
                    job.get("validation_attempts", 0) < 3,
                    "validation interrupted three times; source retained for review",
                )
                self.save(
                    job, validation_attempts=job.get("validation_attempts", 0) + 1
                )
                self.validate(job, src, partial)
                return
            except RetryConversion as error:
                if job.get("timing_repair"):
                    raise
                self.save(
                    job,
                    phase="encoding",
                    timing_repair=True,
                    trim_duration=error.duration,
                    repair_reason=str(error),
                )

    def encode(self, job, src, partial):
        media.require(
            job.get("encoding_attempts", 0) < 3,
            "encoding interrupted three times; source retained for review",
        )
        self.save(job, encoding_attempts=job.get("encoding_attempts", 0) + 1)
        self.check_file(job, src, "source", "source changed before encoding")
        if os.path.lexists(partial):
            media.signature(partial)
            partial.unlink()
        video = next(s for s in job["probe"]["streams"] if s["codec_type"] == "video")
        # A rate-derived encoder clock rounds variable frame timestamps.
        time_base = Fraction(video["time_base"])
        scale = time_base.denominator
        repair = job.get("timing_repair", False)
        keyframe_interval = self.cfg.get("keyframeIntervalSeconds", 2)
        if self.target_codec(job) == "hevc":
            params = "pools=2:frame-threads=2:open-gop=0:repeat-headers=0"
            encoder = [
                "-c:v",
                "libx265",
                "-tag:v",
                "hvc1",
                "-forced-idr",
                "1",
                "-x265-params",
                params + (":bframes=0" if repair else ""),
                "-crf",
                str(self.cfg["crf"]),
                "-preset",
                self.cfg["preset"],
            ]
        else:
            encoder = [
                "-c:v",
                "libsvtav1",
                "-svtav1-params",
                "lp=2:pred-struct=1" if repair else "lp=2",
                "-crf",
                "28",
                "-preset",
                "8",
            ]
        args = [
            self.cfg["ffmpeg"],
            "-hide_banner",
            "-v",
            "warning",
            "-xerror",
            "-err_detect",
            "explode",
            "-nostdin",
            "-n",
            "-i",
            str(src),
            "-map",
            "0",
            "-map_metadata",
            "0",
            "-map_chapters",
            "0",
            *encoder,
            "-pix_fmt",
            "yuv420p10le",
            "-threads",
            "2",
            "-flags:v",
            "+cgop",
            "-force_key_frames:v",
            f"expr:if(isnan(prev_forced_t),1,gte(t,prev_forced_t+{keyframe_interval}))",
            "-enc_time_base:v",
            f"1/{scale}",
            "-video_track_timescale",
            str(scale),
            "-fps_mode",
            "passthrough",
            "-c:a",
            "copy",
        ]
        if repair:
            args += [
                "-vf",
                f"settb=1/{scale},setpts=if(eq(N\\,0)\\,PTS\\,max(PTS\\,PREV_OUTPTS+1))",
            ]
        if job.get("trim_duration"):
            args += ["-t", job["trim_duration"]]
        for field, option in (
            ("color_range", "-color_range"),
            ("color_space", "-colorspace"),
            ("color_transfer", "-color_trc"),
            ("color_primaries", "-color_primaries"),
        ):
            if video.get(field) and video[field] not in {"unknown", "unspecified"}:
                args += [option, video[field]]
        audio = [s for s in job["probe"]["streams"] if s["codec_type"] == "audio"]
        for i, stream in enumerate(audio):
            if stream["codec_name"] != "aac":
                args += [
                    "-c:a:" + str(i),
                    "aac",
                    "-b:a:" + str(i),
                    "384k" if stream.get("channels", 2) > 2 else "192k",
                ]
        args += [
            "-movflags",
            "+faststart",
            "-fs",
            str(2 * job["source"]["st_size"]),
            "-f",
            "mp4",
            str(partial),
        ]
        try:
            self.command(args, job)
        except media.CommandError as error:
            if TIMESTAMP_ERROR.search(error.diagnostics):
                raise RetryConversion("muxer rejected video timestamps") from error
            raise
        self.save(job, phase="encoded")

    def validate(self, job, src, partial):
        self.check_file(job, src, "source", "source changed during encoding")
        target = media.signature(partial)
        original, converted = job["probe"], self.probe(partial, job)
        codec = self.target_codec(job)
        expected = deepcopy(original)
        for stream in expected["streams"]:
            if stream["codec_type"] == "video":
                stream.update(
                    codec_name=codec,
                    profile="Main 10" if codec == "hevc" else "Main",
                    pix_fmt="yuv420p10le",
                )
            elif stream["codec_name"] != "aac":
                stream.update(codec_name="aac", profile="LC")
        media.verify_layout(expected, converted)
        old_video = next(s for s in original["streams"] if s["codec_type"] == "video")
        new_video = next(s for s in converted["streams"] if s["codec_type"] == "video")
        if codec == "hevc":
            media.require(
                new_video.get("codec_tag_string") == "hvc1",
                "HEVC sample entry must be hvc1",
            )
        for key in (
            "sample_aspect_ratio",
            "color_range",
            "color_space",
            "color_transfer",
            "color_primaries",
        ):
            if old_video.get(key) and old_video[key] not in {"unknown", "unspecified"}:
                media.require(
                    new_video.get(key) == old_video[key],
                    "video presentation metadata changed: " + key,
                )
        duration = original["format"]["duration"]
        drift = Fraction(converted["format"]["duration"]) - Fraction(duration)
        if (
            Fraction(1, 4) <= drift <= 1
            and "mp4" in original["format"].get("format_name", "").split(",")
            and all(
                s["codec_name"] == "aac"
                for s in original["streams"]
                if s["codec_type"] == "audio"
            )
        ):
            # MOV edit lists can hide a tail that the muxer otherwise exposes.
            # The retry must still retain every playable frame and AAC packet.
            raise RetryConversion(
                "converted MP4 extended past the original duration", duration
            )
        media.require(abs(drift) < Fraction(1, 4), "converted duration differs")
        frames = json.loads(
            self.command(
                [
                    self.cfg["ffprobe"],
                    "-v",
                    "error",
                    "-count_frames",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=nb_read_frames",
                    "-of",
                    "json",
                    str(src),
                ],
                job,
                output=True,
            )
        )["streams"][0]["nb_read_frames"]
        try:
            decoded = self.command(
                [
                    self.cfg["ffmpeg"],
                    "-hide_banner",
                    "-v",
                    "error",
                    "-xerror",
                    "-err_detect",
                    "explode",
                    "-nostdin",
                    "-threads",
                    "2",
                    "-c:v",
                    "hevc" if codec == "hevc" else "libdav1d",
                    "-i",
                    str(partial),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a",
                    "-fps_mode",
                    "passthrough",
                    "-progress",
                    "pipe:1",
                    "-f",
                    "null",
                    "-",
                ],
                job,
                output=True,
            )
        except media.CommandError as error:
            if "Invalid data" in error.diagnostics and (
                "libdav1d" in error.diagnostics or "hevc" in error.diagnostics
            ):
                raise RetryConversion(
                    "strict decoder rejected encoded video"
                ) from error
            raise
        counts = re.findall(r"^frame=([0-9]+)$", decoded, re.M)
        media.require(
            "progress=end" in decoded
            and bool(counts)
            and int(counts[-1]) == int(frames) > 0,
            "decoded frame count differs",
        )
        if job.get("timing_repair"):
            self.verify_frame_timing(
                job, src, partial, original, converted, int(frames)
            )
        old, new = self.stream_hashes(src, job), self.stream_hashes(partial, job)
        audio = [s for s in original["streams"] if s["codec_type"] == "audio"]
        media.require(
            len(old) == len(new) == 1 + len(audio), "stream hash count differs"
        )
        for i, stream in enumerate(audio, 1):
            if stream["codec_name"] == "aac":
                media.require(old[i] == new[i], "copied audio packet hashes differ")
        self.check_file(job, src, "source", "source changed during validation")
        target_sha256 = media.file_sha256(partial, target)
        s = src.stat()
        os.chown(partial, s.st_uid, s.st_gid)
        os.chmod(partial, stat.S_IMODE(s.st_mode))
        with partial.open("rb") as f:
            os.fsync(f.fileno())
        media.require(
            media.signature(partial) == target, "verified temporary file changed"
        )
        self.save(
            job,
            phase="verified",
            target=target,
            target_sha256=target_sha256,
            hashes=new,
            validated_frames=int(frames),
        )

    def frame_times(self, path, probe, job):
        frames = json.loads(
            self.command(
                [
                    self.cfg["ffprobe"],
                    "-v",
                    "error",
                    "-threads",
                    "2",
                    "-select_streams",
                    "v:0",
                    "-show_frames",
                    "-show_entries",
                    "frame=best_effort_timestamp",
                    "-of",
                    "json",
                    str(path),
                ],
                job,
                output=True,
            )
        )["frames"]
        video = next(s for s in probe["streams"] if s["codec_type"] == "video")
        scale = Fraction(video["time_base"])
        start = Fraction(probe["format"].get("start_time", "0"))
        media.require(
            all("best_effort_timestamp" in frame for frame in frames),
            "playable frame has no presentation timestamp",
        )
        return [frame["best_effort_timestamp"] * scale - start for frame in frames]

    def verify_frame_timing(self, job, src, partial, original, converted, frames):
        before = self.frame_times(src, original, job)
        after = self.frame_times(partial, converted, job)
        media.require(
            len(before) == len(after) == frames, "playable frame count differs"
        )
        video = next(s for s in original["streams"] if s["codec_type"] == "video")
        tick = Fraction(1, Fraction(video["time_base"]).denominator)
        expected = None
        for i, (old, new) in enumerate(zip(before, after)):
            expected = old if expected is None else max(old, expected + tick)
            media.require(
                abs(new - old) < MAX_FRAME_SHIFT
                and abs(new - expected) <= Fraction(1, 500)
                and (i == 0 or new > after[i - 1]),
                "repaired video timestamps differ from the playable timeline",
            )

    def finalize(self, job):
        target = str(
            PurePosixPath(job["path"]).with_suffix(self.destination_suffix(job))
        )
        self.scan(job, target, "final_scan")
        if job.get("series_id") and not job.get("whisparr_rescan_done"):
            if not job.get("whisparr_rescan_id"):
                cmd = arr(
                    self.cfg,
                    "POST",
                    "command",
                    (
                        {"name": "RescanMovie", "movieId": job["series_id"]}
                        if self.cfg.get("whisparrModel") == "movie"
                        else {"name": "RescanSeries", "seriesId": job["series_id"]}
                    ),
                )
                self.save(job, whisparr_rescan_id=cmd["id"])
            deadline = time.monotonic() + 600
            while time.monotonic() < deadline:
                cmd = arr(self.cfg, "GET", "command/" + str(job["whisparr_rescan_id"]))
                if cmd["status"].lower() == "completed":
                    files = whisparr_files(self.cfg, job["series_id"])
                    target_path = str(PurePosixPath("/") / target)
                    matches = []
                    for f in files:
                        try:
                            if (
                                str(PurePosixPath("/") / self.virtual_path(f["path"]))
                                == target_path
                            ):
                                matches.append(f)
                        except media.Skip:
                            continue
                    if len(matches) != 1:
                        self.save(job, whisparr_rescan_id=None)
                        raise media.Halt(
                            "Whisparr has not registered the MP4 replacement"
                        )
                    self.save(job, whisparr_rescan_done=True)
                    break
                if cmd["status"].lower() in {"failed", "aborted", "cancelled"}:
                    self.save(job, whisparr_rescan_id=None)
                    raise media.Halt("Whisparr rescan failed")
                time.sleep(2)
            if not job.get("whisparr_rescan_done"):
                raise media.Halt("Whisparr rescan exceeded ten minutes")
        self.identify(job)

    def process(self, job):
        if job["phase"] in {"queued", "pending", "encoding", "encoded"}:
            self.prepare(job)
        if job["phase"] != "complete":
            super().process(job)

    def run_imports(self):
        with self.lock():
            jobs = [json.loads(p.read_text()) for p in self.jobs.glob("*.json")]
            for job in sorted(
                jobs, key=lambda j: (j["origin"] != "whisparr", j["created"])
            ):
                if (
                    job["status"] not in {"queued", "waiting", "running"}
                    or job.get("next_attempt", 0) > time.time()
                ):
                    continue
                try:
                    self.save(job, status="running", error=None, error_type=None)
                    self.process(job)
                except media.Skip as e:
                    self.save(job, status="skipped", error=str(e))
                except Exception as e:
                    self.save(
                        job,
                        status="waiting",
                        error=str(e),
                        error_type=type(e).__name__,
                        next_attempt=time.time() + 300,
                    )
                    # A blocked API/NAS or timeout must not start more jobs.
                    break
                print(
                    json.dumps(
                        {
                            "job": job["key"],
                            "phase": job["phase"],
                            "status": job["status"],
                        }
                    ),
                    flush=True,
                )
                # One bounded media job per unit invocation; intake runs
                # separately so scans/identification do not wait for encoding.
                break
        return self.status()

    def status(self):
        counts = {}
        for p in self.jobs.glob("*.json"):
            s = json.loads(p.read_text())["status"]
            counts[s] = counts.get(s, 0) + 1
        return {"counts": counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument(
        "action",
        choices=["enqueue", "ingest", "reconcile", "backfill", "run", "status"],
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="refresh Stash's directory inventory before a backfill",
    )
    args = parser.parse_args()
    cfg = json.loads(args.config.read_text())
    if args.action == "enqueue":
        enqueue(cfg["inbox"], os.environ, cfg.get("whisparrModel", "episode"))
        return
    os.umask(0o077)
    if args.action == "reconcile":
        reconcile(cfg)
        return
    queue = Imports(cfg, cfg["state"])
    if args.action == "backfill":
        print(json.dumps(queue.backfill(refresh=args.scan)), flush=True)
        return
    result = {
        "run": queue.run_imports,
        "status": queue.status,
        "ingest": queue.ingest,
    }[args.action]()
    print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
