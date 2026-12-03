#!/usr/bin/env python3
"""Resolve with SecretSpec as marty, pipe JSON into the root installer.
No values are logged, put in argv, or embedded in Nix expressions.
"""

from role import installed_role

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import fcntl
import stat

KEYS = {
    "SMB_CREDENTIALS": "smb",
    "SONARR_API_KEY": "sonarr",
    "SONARR_4K_API_KEY": "sonarr-4k",
    "RADARR_API_KEY": "radarr",
    "RADARR_4K_API_KEY": "radarr-4k",
    "LIDARR_API_KEY": "lidarr",
    "PROWLARR_API_KEY": "prowlarr",
    "SABNZBD_API_KEY": "sabnzbd",
}
MYLAR_KEY = "MYLAR_COMICVINE_API_KEY"
TMDB_KEY = "KOMETA_TMDB_API_KEY"
RYOT_TMDB_TOKEN = "RYOT_TMDB_ACCESS_TOKEN"
PRODUCTION_OPTIONAL = {
    MYLAR_KEY: "mylar-comicvine",
    TMDB_KEY: "kometa-tmdb",
    RYOT_TMDB_TOKEN: "ryot-tmdb",
}


def credential_files(values):
    return KEYS | {
        key: name for key, name in PRODUCTION_OPTIONAL.items() if key in values
    }


def validate(values):
    if (
        not isinstance(values, dict)
        or set(values) != credential_files(values).keys()
        or any(
            not isinstance(value, str) or not value.strip() or "\x00" in value
            for value in values.values()
        )
    ):
        raise ValueError("Missing or invalid required credentials")
    if MYLAR_KEY in values and not re.fullmatch(
        r"[a-fA-F0-9]{40}", values[MYLAR_KEY].strip()
    ):
        raise ValueError("Invalid Comic Vine API key")
    if TMDB_KEY in values and not re.fullmatch(
        r"[a-fA-F0-9]{32}", values[TMDB_KEY].strip()
    ):
        raise ValueError("Invalid TMDb v3 API key")
    if RYOT_TMDB_TOKEN in values and not re.fullmatch(
        r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}", values[RYOT_TMDB_TOKEN].strip()
    ):
        raise ValueError("Invalid Ryot TMDb read access token")
    lines = dict(
        line.split("=", 1)
        for line in values["SMB_CREDENTIALS"].splitlines()
        if "=" in line
    )
    if not lines.get("username") or not lines.get("password"):
        raise ValueError("SMB credentials require username and password")
    for key, value in values.items():
        if key != "SMB_CREDENTIALS" and (
            "\n" in value.strip() or "\r" in value.strip()
        ):
            raise ValueError("API credentials must be single-line values")


def install(values, root, *, keys=None, validator=None):
    (validate if validator is None else validator)(values)
    keys = credential_files(values) if keys is None else keys
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.geteuid():
        raise ValueError("Credential directory has unsafe ownership")
    os.chmod(root, 0o700)
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = root / "current"
        if valid_generation(current, root, values, keys=keys):
            return
        previous = os.readlink(current) if current.is_symlink() else None
        generation = Path(tempfile.mkdtemp(prefix="generation-", dir=root))
        link = root / ".next"
        try:
            for key, name in keys.items():
                path = generation / name
                with path.open("x") as f:
                    os.chmod(path, 0o600)
                    f.write(values[key])
                    f.flush()
                    os.fsync(f.fileno())
            fd = os.open(generation, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            link.unlink(missing_ok=True)
            link.symlink_to(generation.name)
            os.replace(link, current)
            fd = os.open(root, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except BaseException:
            # A durability failure after publication must restore the old pointer.
            if current.is_symlink() and current.resolve() == generation:
                if previous is None:
                    current.unlink()
                else:
                    link.unlink(missing_ok=True)
                    link.symlink_to(previous)
                    os.replace(link, current)
            if not current.is_symlink() or current.resolve() != generation:
                shutil.rmtree(generation)
            link.unlink(missing_ok=True)
            raise


def valid_generation(current, root, values, *, keys=None):
    """Permission drift and incomplete generations require atomic replacement."""
    keys = credential_files(values) if keys is None else keys
    try:
        target = current.resolve(strict=True)
        if not current.is_symlink() or target.parent != root.resolve():
            return False
        info = target.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_gid != os.getegid()
            or stat.S_IMODE(info.st_mode) != 0o700
        ):
            return False
        if set(p.name for p in target.iterdir()) != set(keys.values()):
            return False
        for key, name in keys.items():
            path = target / name
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_gid != os.getegid()
                or stat.S_IMODE(info.st_mode) != 0o600
                or path.read_text() != values[key]
            ):
                return False
        return True
    except (OSError, ValueError):
        return False


def main():
    role = installed_role(production_only=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["emit", "install"])
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "emit":
            values = {key: os.environ.get(key, "") for key in KEYS}
            if role == "production":
                for key in PRODUCTION_OPTIONAL:
                    value = os.environ.get(key, "").strip()
                    if value:
                        values[key] = value
            validate(values)
            json.dump(values, sys.stdout)
        else:
            if os.geteuid() != 0:
                raise ValueError("Installer must run as root")
            values = json.load(sys.stdin)
            if (
                role != "production"
                and isinstance(values, dict)
                and (PRODUCTION_OPTIONAL.keys() & values.keys())
            ):
                raise ValueError("Production-only credential")
            install(values, Path("/var/lib/nixflix-secrets"))
    except (ValueError, OSError, KeyError):
        sys.exit("Secret provisioning failed; no credential values were printed.")


if __name__ == "__main__":
    main()
