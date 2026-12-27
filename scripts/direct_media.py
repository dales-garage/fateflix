#!/usr/bin/env python3
"""Resolve five native applications with Tack and attest their stable GitHub releases."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.request import Request, urlopen

if __name__ == "__main__" and not __package__:
    from tack_inputs import local_env, resolver_env
else:
    from scripts.tack_inputs import local_env, resolver_env

DIRECT = Path("pkgs/direct-media")
PINS = DIRECT / ".tack/pins.toml"
LOCK = DIRECT / ".tack/pins.lock.json"
DEPS = DIRECT / "homepage-deps.json"
# Archive pins build from source. The other three are official Linux x64 binaries.
APPS = {
    "homepage": ("gethomepage/homepage", None),
    "kavita": ("Kareadita/Kavita", "kavita-linux-x64.tar.gz"),
    "radarr": ("Radarr/Radarr", "Radarr.master.{version}.linux-core-x64.tar.gz"),
    "recyclarr": ("recyclarr/recyclarr", "recyclarr-linux-x64.tar.xz"),
    "tautulli": ("Tautulli/Tautulli", None),
}


def declaration(repo, asset):
    base = f"https://github.com/{repo}"
    result = {"type": "fixed", "unpack": "file", "tag": "v{version}"}
    if asset:
        result["url"] = base + "/releases/download/{tag}/" + asset
    else:
        result["url"] = base + "/archive/refs/tags/{tag}.tar.gz"
        result["tags_from"] = "github:" + repo
    return result


def version(value):
    if not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2,3}", value
    ):
        raise ValueError("Expected a numeric stable version")
    return tuple(map(int, value.split(".")))


def validate(pins, lock, previous=None):
    expected = {name: declaration(*spec) for name, spec in APPS.items()}
    if pins != expected or set(lock) != set(APPS) | {"$declared"}:
        raise ValueError("Unexpected direct media declarations or lock keys")
    if lock["$declared"] != {name: p["url"] for name, p in pins.items()}:
        raise ValueError("Tack declaration URLs differ from the approved repositories")
    for name, spec in pins.items():
        pin = lock[name]
        number = version(pin["version"])
        tag = "v" + pin["version"]
        digest = pin["sha256"]
        if (
            not re.fullmatch(r"sha256-[0-9A-Za-z+/]{43}=", digest)
            or digest == "sha256-" + "A" * 43 + "="
        ):
            raise ValueError(f"{name}: invalid SHA-256")
        if pin != {
            "type": "fixed",
            "unpack": "file",
            "version": pin["version"],
            "tag": tag,
            "url": spec["url"].format(tag=tag, version=pin["version"]),
            "sha256": digest,
        }:
            raise ValueError(
                f"{name}: expected the approved release URL, version and file format"
            )
        if previous and pin != previous[name]:
            if number <= version(previous[name]["version"]):
                raise ValueError(
                    f"{name}: refusing downgrade or replacement of an existing release"
                )


def verify_release(name, pin, release):
    if (
        release.get("draft") is not False
        or release.get("prerelease") is not False
        or release.get("tag_name") != pin["tag"]
    ):
        raise ValueError(f"{name}: release is not the expected stable tag")
    if APPS[name][1]:
        expected = "sha256:" + base64.b64decode(pin["sha256"][7:], validate=True).hex()
        assets = [
            a for a in release["assets"] if a.get("browser_download_url") == pin["url"]
        ]
        if (
            len(assets) != 1
            or assets[0].get("state") != "uploaded"
            or assets[0].get("digest") != expected
        ):
            raise ValueError(f"{name}: official release asset or digest mismatch")


def verify(lock, previous=None, latest=False):
    for name, (repo, _) in APPS.items():
        pin = lock[name]
        if previous and pin == previous[name]:
            continue
        endpoint = "latest" if latest else "tags/" + pin["tag"]
        request = Request(f"https://api.github.com/repos/{repo}/releases/{endpoint}")
        if token := os.getenv("GH_TOKEN"):
            request.add_unredirected_header("Authorization", "Bearer " + token)
        with urlopen(request, timeout=30) as response:
            verify_release(name, pin, json.load(response))
        print(f"{name}: verified {pin['tag']}")


def update(pins, current):
    # Tack scaffolding and failed release candidates never enter the checkout.
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / ".tack").mkdir()
        for source in (PINS, LOCK):
            shutil.copyfile(source, directory / ".tack" / source.name)
        # Keep the local updater anonymous as before. Only the Actions resolver
        # receives the read-only token used for the GitHub release checks.
        env = resolver_env() if os.getenv("GITHUB_ACTIONS") == "true" else local_env()
        subprocess.run(
            ["tack", "update"], cwd=directory, env=env, timeout=900, check=True
        )
        candidate = (directory / ".tack" / LOCK.name).read_bytes()
        lock = json.loads(candidate)
        validate(pins, lock, current)
        verify(lock, latest=True)
    if lock == current:
        return
    before = {path: path.read_bytes() for path in (LOCK, DEPS)}
    try:
        LOCK.write_bytes(candidate)
        subprocess.run(
            ["python3", str(DIRECT / "homepage.py")], env=local_env(), check=True
        )
    except BaseException:
        for path, data in before.items():
            path.write_bytes(data)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "verify", "update"))
    parser.add_argument("--base")
    args = parser.parse_args()
    pins = tomllib.loads(PINS.read_text())["inputs"]
    lock = json.loads(LOCK.read_text())
    previous = None
    if args.base:
        paths = subprocess.check_output(
            ["git", "ls-tree", "--name-only", args.base, "--", str(LOCK)],
            text=True,
            env=local_env(),
        )
        if paths.strip():
            previous = json.loads(
                subprocess.check_output(
                    ["git", "show", f"{args.base}:{LOCK}"], env=local_env()
                )
            )
    validate(pins, lock, previous)
    if args.mode == "update":
        update(pins, lock)
    elif args.mode == "verify":
        verify(lock, previous)
    subprocess.run(
        ["python3", str(DIRECT / "homepage.py"), "--check"], check=True, env=local_env()
    )


if __name__ == "__main__":
    main()
