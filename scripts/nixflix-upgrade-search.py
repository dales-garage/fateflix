#!/usr/bin/env python3
"""Pace profile-aware upgrades and independent Whisparr missing-scene searches."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DAY = 86400
SEARCH_SPACING = 19 * 60
RETRY_AFTER = 7 * DAY


def api(port, credential, version, *, sab=False):
    key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / credential).read_text().strip()
    if credential == "whisparr-config":
        key = ET.fromstring(key).findtext("ApiKey")
    if not key:
        raise ValueError("Missing API credential")

    def call(path, *, data=None, timeout=10, **params):
        if sab:
            params.update(apikey=key, output="json")
        query = "?" + urlencode(params) if params else ""
        body = json.dumps(data).encode() if data is not None else None
        request = Request(
            f"http://127.0.0.1:{port}/api{version}{path}{query}",
            data=body,
            headers={"X-Api-Key": key, "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)

    return call


def guard_downloads(catalog, get_prowlarr, get_sab, now, *, required=None):
    queue = get_sab("", mode="queue", limit=1)["queue"]
    if queue["paused"] or queue["status"] not in {"Idle", "Downloading"}:
        return "SABnzbd is paused or unavailable"
    if (
        int(queue["noofslots_total"]) >= 15
        or min(float(queue[key]) for key in ("diskspace1", "diskspace2")) < 75
    ):
        return "SABnzbd is busy or low on space"
    for status in get_prowlarr("/indexerstatus"):
        until = status.get("disabledTill")
        if until and datetime.fromisoformat(until).timestamp() > now:
            return "Prowlarr has an indexer in backoff"
    stats = get_prowlarr(
        "/indexerstats",
        startDate=datetime.fromtimestamp(now - DAY, timezone.utc).isoformat(),
        endDate=datetime.fromtimestamp(now, timezone.utc).isoformat(),
    )["indexers"]
    if required is not None:
        by_id = {row["indexerId"]: row for row in stats}
        for identifier, name in required.items():
            row = by_id.get(identifier, {})
            fields = (
                "numberOfQueries",
                "numberOfRssQueries",
                "numberOfAuthQueries",
                "numberOfGrabs",
            )
            if row.get("indexerName") != name or not all(
                type(row.get(k)) is int and row[k] >= 0 for k in fields
            ):
                return "Missing rolling indexer usage"
            # Leave room for pagination and other applications, even on a busy day.
            if (sum(row[k] for k in fields) + 50) * 2 >= catalog[name]["queries"] or (
                row["numberOfGrabs"] + 1
            ) * 4 >= catalog[name]["grabs"] * 3:
                return "Whisparr quota reserve reached"
    for row in stats:
        limits = catalog.get(row["indexerName"])
        if limits is None:
            continue
        requests = sum(
            row.get(key, 0)
            for key in ("numberOfQueries", "numberOfRssQueries", "numberOfAuthQueries")
        )
        if (
            requests * 4 >= limits["queries"] * 3
            or row["numberOfGrabs"] * 4 >= limits["grabs"] * 3
        ):
            return f"Prowlarr is near the {row['indexerName']} quota"
    return None


def page_records(call, endpoint, *, page_size=100, limit=None, **params):
    page = 1
    while limit is None or page <= limit:
        result = call(endpoint, page=page, pageSize=page_size, **params)
        yield from result["records"]
        if page * page_size >= result["totalRecords"] or not result["records"]:
            return
        page += 1


def eligible(record, profile, media_file):
    if not (
        record.get("monitored")
        and record.get("hasFile")
        and profile.get("upgradeAllowed")
    ):
        return False
    score = media_file.get("customFormatScore")
    cutoff = profile.get("cutoffFormatScore")
    return media_file.get("qualityCutoffNotMet") is True or (
        isinstance(score, int) and isinstance(cutoff, int) and score < cutoff
    )


def current_file(call, kind, item):
    if kind == "sonarr":
        target = call(
            f"/episode/{item}", includeSeries="true", includeEpisodeFile="true"
        )
        owner = target.get("series") or {}
        media_file = target.get("episodeFile") or {}
    else:
        target = owner = call(f"/movie/{item}")
        files = call("/moviefile", movieId=item)
        if len(files) != 1:
            return None
        (media_file,) = files
    if not owner.get("monitored") or not media_file.get("id"):
        return None
    profile = call(f"/qualityprofile/{owner['qualityProfileId']}")
    if not eligible(target, profile, media_file):
        return None
    return media_file, profile


def quality_ranks(profile):
    return {
        row["quality"]["id"]: (rank, group["allowed"] and row["allowed"])
        for rank, group in enumerate(profile["items"])
        for row in (group.get("items") or [group])
        if row.get("quality")
    }


def improves_file(current, release, ranks):
    old = (current.get("quality") or {}).get("quality") or {}
    new = (release.get("quality") or {}).get("quality") or {}
    old_rank = ranks.get(old.get("id"))
    new_rank = ranks.get(new.get("id"))
    if old_rank is None or new_rank is None or not new_rank[1]:
        return False
    old_res, new_res = old.get("resolution"), new.get("resolution")
    old_score, new_score = current.get("customFormatScore"), release.get(
        "customFormatScore"
    )
    if not all(type(v) is int for v in (old_res, new_res, old_score, new_score)):
        return False
    if (
        old_res <= 0
        or new_res < old_res
        or new_score < old_score
        or new_rank[0] < old_rank[0]
    ):
        return False
    if (
        "remux" in old.get("name", "").lower()
        and "remux" not in new.get("name", "").lower()
    ):
        return False
    return new_score > old_score or new_res > old_res or new_rank[0] > old_rank[0]


def matches_target(info, kind, item, *, parsed=False):
    if kind == "sonarr":
        episodes = info.get("episodes" if parsed else "mappedEpisodeInfo") or []
        return [episode.get("id") for episode in episodes] == [item] and (
            parsed
            or (
                info.get("episodeRequested") is True and info.get("fullSeason") is False
            )
        )
    if parsed:
        return (info.get("movie") or {}).get("id") == item
    return info.get("movieRequested") is True and info.get("mappedMovieId") == item


def checked_search(call, kind, item, current, profile, indexers):
    field = "episodeId" if kind == "sonarr" else "movieId"
    releases = call("/release", timeout=90, **{field: item})
    scope = (
        {"seriesIds": current["seriesId"]} if kind == "sonarr" else {"movieIds": item}
    )
    # Arr can accept the same title from an indexer with different NZB metadata.
    blocked_titles = {
        entry["sourceTitle"].strip().casefold()
        for entry in page_records(call, "/blocklist", **scope)
    }
    ranks = quality_ranks(profile)
    candidates = [
        release
        for release in releases
        if release.get("approved") is True
        and release.get("downloadAllowed") is True
        and release.get("rejected") is False
        and release.get("temporarilyRejected") is False
        and release.get("indexerId") in indexers
        and release.get("guid")
        and release.get("title")
        and release["title"].strip().casefold() not in blocked_titles
        and matches_target(release, kind, item)
        and improves_file(current, release, ranks)
    ]
    for release in candidates[:12]:
        # Parse the title independently of the indexer's IDs. One wrong ID
        # can otherwise map an unrelated release to the requested episode.
        parsed = call("/parse", title=release["title"]) or {}
        score = parsed.get("customFormatScore")
        info = (
            parsed.get("parsedEpisodeInfo" if kind == "sonarr" else "parsedMovieInfo")
            or {}
        )
        parsed_quality = (info.get("quality") or {}).get("quality") or {}
        if (
            matches_target(parsed, kind, item, parsed=True)
            and parsed_quality.get("id") == release["quality"]["quality"]["id"]
            and type(score) is int
            and improves_file(
                current,
                {
                    **release,
                    "customFormatScore": min(score, release["customFormatScore"]),
                },
                ranks,
            )
        ):
            return release
    return None


def find_candidate(call, kind, recent, cursor, score_first):
    is_tv = kind == "sonarr"
    if any(
        command["status"] in {"queued", "started"}
        and "search" in command["name"].lower()
        for command in call("/command")
    ):
        return None, cursor

    queue = list(page_records(call, "/queue", page_size=250))
    id_field = "episodeId" if is_tv else "movieId"
    blocked = recent | {row[id_field] for row in queue if row.get(id_field)}
    blocked_series = {row.get("seriesId") for row in queue if not row.get("episodeId")}
    profiles = {profile["id"]: profile for profile in call("/qualityprofile")}

    def check(record, *, known_cutoff=False):
        if record["id"] in blocked or record.get("seriesId", -1) in blocked_series:
            return None
        if not (record.get("monitored") and record.get("hasFile")):
            return None
        title = record.get("series") if is_tv else record
        if not title or not title.get("monitored"):
            return None
        profile = profiles.get(title["qualityProfileId"], {})
        if not profile.get("upgradeAllowed"):
            return None
        if known_cutoff:
            return record["id"]
        media_file = record.get("episodeFile" if is_tv else "movieFile") or {}
        return record["id"] if eligible(record, profile, media_file) else None

    def wanted():
        for record in page_records(
            call, "/wanted/cutoff", limit=4, monitored="true", includeSeries="true"
        ):
            candidate = check(record, known_cutoff=True)
            if candidate is not None:
                return candidate
        return None

    if not score_first:
        candidate = wanted()
        if candidate is not None:
            return candidate, cursor

    if is_tv:
        series = sorted(
            (
                row
                for row in call("/series")
                if row.get("monitored") and row["id"] not in blocked_series
            ),
            key=lambda row: (row["id"] <= cursor, row["id"]),
        )
        for show in series[:8]:
            cursor = show["id"]
            if not profiles.get(show["qualityProfileId"], {}).get("upgradeAllowed"):
                continue
            for record in call("/episode", seriesId=cursor, includeEpisodeFile="true"):
                candidate = check({**record, "series": show})
                if candidate is not None:
                    return candidate, cursor
    else:
        movies = sorted(
            (
                row
                for row in call("/movie")
                if row.get("monitored")
                and row.get("hasFile")
                and row["id"] not in blocked
            ),
            key=lambda row: (row["id"] <= cursor, row["id"]),
        )
        for movie in movies[:12]:
            cursor = movie["id"]
            if not profiles.get(movie["qualityProfileId"], {}).get("upgradeAllowed"):
                continue
            files = call("/moviefile", movieId=cursor)
            for media_file in files:
                candidate = check({**movie, "movieFile": media_file})
                if candidate is not None:
                    return candidate, cursor
    return (wanted() if score_first else None), cursor


def run(state, config, policy, preview):
    now = int(time.time())
    counts = dict(
        state.execute(
            "SELECT instance, COUNT(*) FROM attempts WHERE time > ? GROUP BY instance",
            (now - DAY,),
        )
    )
    if sum(counts.values()) >= config["dailyLimit"]:
        return "Rolling 24-hour search cap reached"
    if state.execute(
        "SELECT 1 FROM attempts WHERE time > ?", (now - SEARCH_SPACING,)
    ).fetchone():
        return "Waiting between searches"

    guard = guard_downloads(
        policy["indexers"],
        api(config["prowlarrPort"], "prowlarr", "/v1"),
        api(config["sabnzbdPort"], "sabnzbd", "", sab=True),
        now,
    )
    if guard:
        return guard

    history = {
        name: (cursor, visits, last)
        for name, cursor, visits, last in state.execute("SELECT * FROM scans")
    }
    instances = sorted(
        config["instances"], key=lambda name: history.get(name, (0, 0, 0))[2]
    )
    for name in instances:
        instance = config["instances"][name]
        if counts.get(name, 0) >= instance["dailyLimit"]:
            continue
        cursor, visits, _last = history.get(name, (0, 0, 0))
        recent = {
            row[0]
            for row in state.execute(
                "SELECT item FROM attempts WHERE instance = ? AND time > ?",
                (name, now - RETRY_AFTER),
            )
        }
        call = api(instance["port"], name, "/v3")
        item, cursor = find_candidate(
            call, instance["type"], recent, cursor, visits % 2 == 1
        )
        if preview:
            if item is not None:
                return f"{name}: eligible candidate found; preview only"
            continue

        current = (
            current_file(call, instance["type"], item) if item is not None else None
        )
        if current is None:
            item = None
        if item is not None:
            indexers = call("/indexer")
            automatic = {
                row["id"] for row in indexers if row.get("enableAutomaticSearch")
            }
            interactive = {
                row["id"] for row in indexers if row.get("enableInteractiveSearch")
            }
            if not automatic or automatic != interactive:
                return f"{name}: automatic and interactive search indexers must match"

        with state:
            state.execute(
                "INSERT OR REPLACE INTO scans VALUES (?, ?, ?, ?)",
                (name, cursor, visits + 1, now),
            )
            if item is not None:
                # Reserve before sending. An ambiguous response can still mean Arr accepted the search.
                state.execute(
                    "INSERT INTO attempts VALUES (?, ?, ?)",
                    (name, item, int(time.time())),
                )
            state.execute("DELETE FROM attempts WHERE time <= ?", (now - RETRY_AFTER,))
        if item is not None:
            media_file, profile = current
            kind = instance["type"]
            release = checked_search(call, kind, item, media_file, profile, automatic)
            if release is None:
                return f"{name}: searched item {item}; no verified improvement"
            if current_file(call, kind, item) != current:
                return f"{name}: existing file or profile changed during search"
            field = "episodeId" if kind == "sonarr" else "movieId"
            if any(
                row.get(field) == item
                or (
                    kind == "sonarr"
                    and not row.get("episodeId")
                    and row.get("seriesId")
                    and row["seriesId"] == media_file.get("seriesId")
                )
                for row in page_records(
                    call, "/queue", page_size=250, includeUnknownSeriesItems="true"
                )
            ):
                return f"{name}: item {item} entered the download queue during search"
            call("/release", data={key: release[key] for key in ("guid", "indexerId")})
            return f"{name}: grabbed verified upgrade for item {item} (score {media_file['customFormatScore']} to {release['customFormatScore']})"
    return "No eligible instance or upgrade candidate in this pass"


def whisparr_routes(whisparr, prowlarr, port, catalog):
    # Refuse unmanaged routes. The Prowlarr limits cover all clients sharing a key.
    routes = {}
    for indexer in prowlarr("/indexer"):
        name = indexer["name"]
        if not indexer["enable"] or name not in catalog:
            continue
        fields = {f["name"]: f.get("value") for f in indexer["fields"]}
        if (
            fields.get("baseSettings.queryLimit") == catalog[name]["queries"]
            and fields.get("baseSettings.grabLimit") == catalog[name]["grabs"]
            and fields.get("baseSettings.limitsUnit") == 0
        ):
            routes[f"http://127.0.0.1:{port}/{indexer['id']}/"] = (indexer["id"], name)
    required = {}
    for indexer in whisparr("/indexer"):
        if not indexer["enableAutomaticSearch"]:
            continue
        fields = {f["name"]: f.get("value") for f in indexer["fields"]}
        url = fields.get("baseUrl")
        if indexer["implementation"] != "Newznab" or url not in routes:
            return {}
        identifier, name = routes[url]
        if identifier in required:
            return {}
        required[identifier] = name
    return required


def search_missing(state, config, policy, preview):
    now = int(time.time())
    # This service has its own state and timer, separate from the upgrade queue.
    attempts = dict(state.execute("SELECT item, max(time) FROM attempts GROUP BY item"))
    if (
        state.execute(
            "SELECT count(*) FROM attempts WHERE time > ?", (now - DAY,)
        ).fetchone()[0]
        >= 12
        or max(attempts.values(), default=0) > now - 7200
    ):
        return "Waiting for the next Whisparr search slot"
    whisparr = api(config["whisparrPort"], "whisparr-config", "/v3")
    prowlarr = api(config["prowlarrPort"], "prowlarr", "/v1")
    required = whisparr_routes(
        whisparr, prowlarr, config["prowlarrPort"], policy["indexers"]
    )
    if not required:
        return "No verified quota-managed Whisparr routes"
    if any(
        c["status"].lower() in {"queued", "started"} and "search" in c["name"].lower()
        for c in whisparr("/command")
    ):
        return "A Whisparr search is active"
    if whisparr("/queue", pageSize=1)["totalRecords"]:
        return "Waiting for the Whisparr queue"

    def eligible_scene(row):
        return (
            row.get("itemType") == "scene"
            and row.get("monitored") is True
            and row.get("hasFile") is False
            and row.get("isAvailable") is True
        )

    # Prefer never-attempted scenes, then the least recently searched.
    candidates = [
        r
        for r in page_records(
            whisparr, "/wanted/missing", page_size=250, monitored="true"
        )
        if eligible_scene(r) and attempts.get(r["id"], 0) < now - 30 * DAY
    ]
    if not candidates:
        return "No eligible missing scenes"
    item = max(
        candidates,
        key=lambda r: (-attempts.get(r["id"], 0), r.get("releaseDate") or "", r["id"]),
    )["id"]
    guard = guard_downloads(
        policy["indexers"],
        prowlarr,
        api(config["sabnzbdPort"], "sabnzbd", "", sab=True),
        now,
        required=required,
    )
    if guard:
        return guard
    if not eligible_scene(whisparr(f"/movie/{item}")):
        return "Scene eligibility changed"
    if preview:
        return "Whisparr search eligible, preview only"
    # Reserve before POST. A timeout can still mean Eros accepted the command.
    with state:
        state.execute("INSERT INTO attempts VALUES ('whisparr', ?, ?)", (item, now))
    whisparr("/command", data={"name": "MoviesSearch", "movieIds": [item]})
    return "Submitted one monitored missing scene to Whisparr"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("policy", type=Path)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--whisparr", action="store_true")
    args = parser.parse_args()
    directory = Path(os.environ["STATE_DIRECTORY"])
    try:
        with (directory / "search.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with closing(sqlite3.connect(directory / "search.sqlite")) as state:
                state.executescript("""
                    CREATE TABLE IF NOT EXISTS attempts (instance TEXT, item INTEGER, time INTEGER);
                    CREATE TABLE IF NOT EXISTS scans (instance TEXT PRIMARY KEY, cursor INTEGER, visits INTEGER, last INTEGER);
                """)
                print(
                    (search_missing if args.whisparr else run)(
                        state,
                        json.loads(args.config.read_text()),
                        json.loads(args.policy.read_text()),
                        args.preview,
                    )
                )
    except BlockingIOError:
        print("Upgrade search already running")
    except Exception as error:
        # Exception details may contain the SABnzbd credential in a URL.
        print(f"Upgrade search deferred ({type(error).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
