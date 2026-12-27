#!/usr/bin/env python3
"""Report differences between the candidate production config and stable releases."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

# Use the package selected by each service, including downstream overrides.
# The NixOS Komga module uses pkgs.komga directly.
APPS = {
    "Audiobookshelf": ("services.audiobookshelf.package", "advplyr/audiobookshelf"),
    "Autobrr": ("services.autobrr.package", "autobrr/autobrr"),
    "Bazarr": ("services.bazarr.package", "morpheus65535/bazarr"),
    "Homepage": ("services.homepage-dashboard.package", "gethomepage/homepage"),
    "Kavita": ("services.kavita.package", "Kareadita/Kavita"),
    "Komga": ("host.pkgs.komga", "gotson/komga"),
    "Lidarr": ("nixflix.lidarr.package", "Lidarr/Lidarr"),
    "Notifiarr": ("nixflix.notifiarr.package", "Notifiarr/notifiarr"),
    "Prowlarr": ("nixflix.prowlarr.package", "Prowlarr/Prowlarr"),
    "Radarr": ("nixflix.radarr.package", "Radarr/Radarr"),
    "Recyclarr": ("services.recyclarr.package", "recyclarr/recyclarr"),
    "SABnzbd": ("nixflix.usenetClients.sabnzbd.package", "sabnzbd/sabnzbd"),
    "Seerr": ("services.seerr.package", "seerr-team/seerr"),
    "Sonarr": ("nixflix.sonarr.package", "Sonarr/Sonarr"),
    "Tautulli": ("services.tautulli.package", "Tautulli/Tautulli"),
}


def read_object(command, **kwargs):
    try:
        data = json.loads(
            subprocess.check_output(command, stderr=subprocess.DEVNULL, **kwargs)
        )
        return data if isinstance(data, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def production_versions():
    fields = " ".join(
        f"{name} = {path}.version or null;" for name, (path, _) in APPS.items()
    )
    return read_object(
        [
            "nix",
            "eval",
            "--json",
            "--no-update-lock-file",
            "--no-write-lock-file",
            ".#nixosConfigurations.nixflix-production",
            "--apply",
            "host: let inherit (host.config) nixflix services; in { " + fields + " }",
        ],
        timeout=240,
        env={
            k: v for k, v in os.environ.items() if k not in {"GH_TOKEN", "GITHUB_TOKEN"}
        },
    )


def version(value):
    # Only emit numeric releases. Never put unchecked API text into Actions Markdown.
    if isinstance(value, str) and re.fullmatch(
        r"v?[0-9]{1,9}(?:\.[0-9]{1,9}){1,3}", value
    ):
        return value.removeprefix("v")


def latest(repo):
    data = read_object(["gh", "api", f"repos/{repo}/releases/latest"], timeout=15)
    if data.get("draft") is False and data.get("prerelease") is False:
        return version(data.get("tag_name"))


def status(selected, released):
    if not selected or not released:
        return "Review missing version"

    def key(v):
        parts = tuple(map(int, v.split(".")))
        return parts + (0,) * (4 - len(parts))

    if key(selected) < key(released):
        return "**Review update**"
    if key(selected) > key(released):
        return "Ahead of stable"
    return "Current"


def main(check=False):
    versions = production_versions()
    if check:
        missing = [name for name in APPS if not version(versions.get(name))]
        if missing:
            raise ValueError(
                "Check the production version selectors for " + ", ".join(missing)
            )
        pins = json.loads(Path("pkgs/direct-media/.tack/pins.lock.json").read_text())
        for name, pin in pins.items():
            if (
                name != "$declared"
                and versions.get(name.capitalize()) != pin["version"]
            ):
                raise ValueError(
                    f"{name}: production package differs from Tack release"
                )
        print(json.dumps(versions, sort_keys=True))
        return
    print("## Native media packages\n")
    print("| Service | Proposed config | Latest stable | Status |")
    print("| --- | --- | --- | --- |")
    for name, (_, repo) in APPS.items():
        selected, released = version(versions.get(name)), latest(repo)
        print(
            f"| [{name}](https://github.com/{repo}/releases/latest) "
            f"| {selected or '—'} | {released or '—'} | {status(selected, released)} |"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate Nix selectors without querying upstream",
    )
    main(parser.parse_args().check)
