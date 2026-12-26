#!/usr/bin/env python3
"""Resolve reviewed image tracks alongside Tack and verify proposed pins in CI."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

MANIFEST = Path("hosts/nixflix/containers.json")
COVERAGE = Path("scripts/dependency-coverage.json")
# Full release tags only. The one capture group is the numeric component to order.
# Keep database major, Alpine branch and Timescale extension changes out of discovery.
TRACKS = {
    "kometa": ("docker.io/kometateam/kometa", r"v(2\.\d+\.\d+)"),
    "tracearr": ("ghcr.io/connorgallopo/tracearr", r"(3\.\d+\.\d+)"),
    "ryot": ("ghcr.io/ignisda/ryot", r"v(10\.\d+\.\d+)"),
    "seerrng-pilot": ("ghcr.io/snapetech-org/seerrng", r"v(3\.\d+\.\d+)"),
    "tracearr-db": ("docker.io/timescale/timescaledb-ha", r"pg(18\.\d+)-ts2\.29\.1"),
    "tracearr-redis": ("docker.io/library/redis", r"(8\.12\.\d+)-alpine3\.23"),
    "ryot-db": ("docker.io/library/postgres", r"(18\.\d+)-alpine3\.24"),
}
DIGEST = r"sha256:[a-f0-9]{64}"


def version(name, tag):
    match = re.fullmatch(TRACKS[name][1], tag, re.ASCII)
    if not match:
        raise ValueError(f"{name}: tag outside the approved track")
    return tuple(map(int, match[1].split(".")))


def parse(name, pin):
    repo = TRACKS[name][0]
    match = re.fullmatch(re.escape(repo) + r":([^@]+)@(" + DIGEST + ")", pin)
    if not match:
        raise ValueError(f"{name}: expected the approved repository, tag and digest")
    version(name, match[1])
    return match[1], match[2]


def registry(command, reference):
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "registries.conf"
        config.write_text("unqualified-search-registries = []\n")
        env = dict(os.environ, CONTAINERS_REGISTRIES_CONF=str(config))
        for key in ("GH_TOKEN", "GITHUB_TOKEN", "PLEX_PASS_TOKEN"):
            env.pop(key, None)
        return json.loads(
            subprocess.check_output(
                [
                    "skopeo",
                    "--override-os",
                    "linux",
                    "--override-arch",
                    "amd64",
                    "--command-timeout",
                    "90s",
                    command,
                    "--retry-times",
                    "3",
                    *(["--no-tags"] if command == "inspect" else []),
                    "docker://" + reference,
                ],
                env=env,
                timeout=120,
            )
        )


def resolve(name, tag):
    release = version(name, tag)
    repository = TRACKS[name][0]
    data = registry("inspect", f"{repository}:{tag}")
    digest = data["Digest"]
    if (data["Os"], data["Architecture"]) != ("linux", "amd64") or not re.fullmatch(
        DIGEST, digest
    ):
        raise ValueError(f"{name}: expected a Linux amd64 image with a digest")
    env = dict(s.split("=", 1) for s in data.get("Env") or [] if "=" in s)
    labels = data.get("Labels") or {}
    expected = ".".join(map(str, release))
    if name in ("kometa", "tracearr", "seerrng-pilot"):
        if (
            labels.get("org.opencontainers.image.version", "").removeprefix("v")
            != expected
        ):
            raise ValueError(f"{name}: version label differs from release tag")
    if name == "tracearr-redis" and env.get("REDIS_VERSION") != expected:
        raise ValueError("Unexpected Redis version")
    if name == "ryot-db" and (env.get("PG_VERSION"), env.get("PGDATA")) != (
        expected,
        "/var/lib/postgresql/18/docker",
    ):
        raise ValueError("Unexpected Ryot PostgreSQL version or data directory")
    if name == "tracearr-db" and env.get("PGDATA") != "/home/postgres/pgdata/data":
        raise ValueError("Unexpected Tracearr data directory")
    return f"{repository}:{tag}@{digest}"


def refresh(pins):
    result = pins.copy()
    for name, (repository, pattern) in TRACKS.items():
        old, _ = parse(name, pins[name])
        tags = registry("list-tags", repository)["Tags"]
        releases = [t for t in tags if re.fullmatch(pattern, t, re.ASCII)]
        if not releases:
            raise ValueError(f"{name}: no releases on the approved track")
        tag = max(releases, key=lambda t: version(name, t))
        if version(name, tag) < version(name, old):
            raise ValueError(f"{name}: refusing a downgrade")
        result[name] = resolve(name, tag)
        if result[name] != pins[name]:
            print(f"{name}: {old} -> {tag} ({result[name].split('@')[1]})")
    return result


def validate(pins, owners, previous=None, verify=False, publisher=False):
    if {n for n, owner in owners.items() if owner == "tack-images"} != set(TRACKS):
        raise ValueError("Tack image ownership and registry tracks differ")
    if publisher and {k: v for k, v in pins.items() if k not in TRACKS} != {
        k: v for k, v in previous.items() if k not in TRACKS
    }:
        raise ValueError("Unexpected changes to images outside the Tack workflow")
    for name in TRACKS:
        tag, _ = parse(name, pins[name])
        if previous is None or previous.get(name) == pins[name]:
            continue
        old = previous.get(name, "").split("@")[0]
        if ":" in old:
            prior, _ = parse(name, previous[name])
            if version(name, tag) < version(name, prior):
                raise ValueError(f"{name}: refusing a downgrade")
        if verify and resolve(name, tag) != pins[name]:
            raise ValueError(f"{name}: digest does not match the registry release")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "refresh", "verify", "publish"))
    parser.add_argument("--base")
    args = parser.parse_args()
    pins = json.loads(MANIFEST.read_text())
    owners = json.loads(COVERAGE.read_text())["containers"]
    previous = None
    if args.mode in ("verify", "publish"):
        if not args.base or not re.fullmatch(
            r"[a-f0-9]{40}|origin/main|HEAD", args.base
        ):
            parser.error("provide the base revision")
        previous = json.loads(
            subprocess.check_output(["git", "show", f"{args.base}:{MANIFEST}"])
        )
    validate(pins, owners, previous, args.mode == "verify", args.mode == "publish")
    if args.mode == "refresh":
        updated = refresh(pins)
        validate(updated, owners, pins, publisher=True)
        if updated != pins:
            MANIFEST.write_text(json.dumps(updated, indent=2) + "\n")


if __name__ == "__main__":
    main()
