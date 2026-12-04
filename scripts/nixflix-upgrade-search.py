#!/usr/bin/env python3
"""Submit at most one monitored, profile-eligible upgrade search per timer run."""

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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DAY = 86400
SEARCH_SPACING = 19 * 60
RETRY_AFTER = 7 * DAY


def api(port, credential, version, *, sab=False):
    key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / credential).read_text().strip()
    if not key:
        raise ValueError("Missing API credential")

    def call(path, *, data=None, **params):
        if sab:
            params.update(apikey=key, output="json")
        query = "?" + urlencode(params) if params else ""
        body = json.dumps(data).encode() if data is not None else None
        request = Request(
            f"http://127.0.0.1:{port}/api{version}{path}{query}",
            data=body,
            headers={"X-Api-Key": key, "Content-Type": "application/json"},
        )
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    return call


def guard_downloads(catalog, get_prowlarr, get_sab, now):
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
            data = (
                {"name": "EpisodeSearch", "episodeIds": [item]}
                if instance["type"] == "sonarr"
                else {"name": "MoviesSearch", "movieIds": [item]}
            )
            result = call("/command", data=data)
            return f"{name}: submitted one upgrade search (command {int(result['id'])})"
    return "No eligible instance or upgrade candidate in this pass"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("policy", type=Path)
    parser.add_argument("--preview", action="store_true")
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
                    run(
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
