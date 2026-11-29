#!/usr/bin/env python3
"""Refresh the pinned Linux packages from the authenticated Plex Pass feed."""

import argparse
import base64
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT / "pkgs/plex-pass/sources.json"
PLEX = "https://plex.tv"
DOWNLOADS = "https://downloads.plex.tv/plex-media-server-new"
PLATFORMS = {
    "x86_64-linux": ("linux-x86_64", "amd64"),
    "aarch64-linux": ("linux-aarch64", "arm64"),
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def release_pin(token):
    account = urllib.request.build_opener(NoRedirect())

    def get(path):
        request = urllib.request.Request(
            PLEX + path, headers={"Accept": "application/json", "X-Plex-Token": token}
        )
        with account.open(request, timeout=30) as response:
            return json.load(response)

    if not (get("/api/v2/user").get("subscription") or {}).get("active"):
        raise ValueError("An active Plex Pass subscription is required")
    release = get("/api/downloads/5.json?channel=plexpass")["computer"]["Linux"]
    version = release["version"]
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}-[a-f0-9]+", version):
        raise ValueError("Unexpected Plex release version")
    sources = {}
    for system, (build, arch) in PLATFORMS.items():
        matches = [
            asset
            for asset in release["releases"]
            if asset["distro"] == "debian" and asset["build"] == build
        ]
        url = f"{DOWNLOADS}/{version}/debian/plexmediaserver_{version}_{arch}.deb"
        if len(matches) != 1 or matches[0]["url"] != url:
            raise ValueError(f"Unexpected Plex download for {system}")
        upstream = hashlib.sha1(usedforsecurity=False)
        pin = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=120) as response:
            while chunk := response.read(1024 * 1024):
                upstream.update(chunk)
                pin.update(chunk)
        if upstream.hexdigest() != matches[0]["checksum"]:
            raise ValueError(f"Plex download checksum mismatch for {system}")
        sources[system] = {
            "url": url,
            "hash": "sha256-" + base64.b64encode(pin.digest()).decode(),
        }
    return {"version": version, "sources": sources}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--preferences",
        type=Path,
        help="Read the owner token from the Plex server's Preferences.xml",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print the verified pin")
    args = parser.parse_args()
    token = (
        ET.parse(args.preferences).getroot().get("PlexOnlineToken")
        if args.preferences
        else os.environ.get("PLEX_PASS_TOKEN") or getpass.getpass("Plex owner token: ")
    )
    if not token or not token.strip():
        parser.error("A Plex owner token is required")
    try:
        pin = release_pin(token.strip())
    except (OSError, KeyError, ValueError) as error:
        parser.exit(1, f"Plex Pass refresh failed: {error}\n")
    content = json.dumps(pin, indent=2) + "\n"
    if args.dry_run:
        print(content, end="")
    elif PIN.read_text() == content:
        print(f"Plex Pass is already pinned to {pin['version']}")
    else:
        with tempfile.TemporaryDirectory(dir=PIN.parent) as directory:
            temporary = Path(directory) / PIN.name
            temporary.write_text(content)
            temporary.replace(PIN)
        print(f"Updated {PIN.relative_to(ROOT)} to {pin['version']}")


if __name__ == "__main__":
    main()
