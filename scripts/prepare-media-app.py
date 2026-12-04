#!/usr/bin/env python3
"""Prepare private runtime configuration for the Nixflix media add-ons."""

import argparse
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import xml.etree.ElementTree as ET


def write_private(path, contents):
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def prepare_stack(app, state, runtime, tmdb_access_token=None):
    state_file = state / f"{app}.json"
    try:
        credentials = json.loads(state_file.read_text())
    except FileNotFoundError:
        names = ["password", "admin"]
        if app == "tracearr":
            names += ["cookie", "claim", "encryption"]
        credentials = {name: secrets.token_hex(32) for name in names}
        write_private(state_file, json.dumps(credentials) + "\n")

    password = credentials["password"]
    app_env = {
        "DATABASE_URL": f"postgres://{app}:{password}@{app}-db:5432/{app}",
    }
    if app == "tracearr":
        app_env.update(
            JWT_SECRET=credentials["admin"],
            COOKIE_SECRET=credentials["cookie"],
            ENCRYPTION_KEY=credentials["encryption"],
            CLAIM_CODE=credentials["claim"],
        )
    else:
        app_env.update(
            SERVER_ADMIN_ACCESS_TOKEN=credentials["admin"],
            USERS_ALLOW_REGISTRATION=str(
                (state / "ryot-registration").is_file()
            ).lower(),
        )
        if tmdb_access_token is not None:
            try:
                token = tmdb_access_token.read_text().strip()
            except FileNotFoundError:
                pass
            else:
                if not re.fullmatch(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){2}", token):
                    raise ValueError("Invalid Ryot TMDb read access token")
                app_env["MOVIES_AND_SHOWS_TMDB_ACCESS_TOKEN"] = token
    for name, values in (
        (app, app_env),
        (f"{app}-db", {"POSTGRES_PASSWORD": password}),
    ):
        write_private(
            runtime / f"{name}.env",
            "".join(f"{key}={value}\n" for key, value in values.items()),
        )


def prepare_kometa(args):
    libraries = json.loads((args.state / "libraries.json").read_text())
    if (
        not isinstance(libraries, list)
        or not libraries
        or any(not isinstance(name, str) or not name.strip() for name in libraries)
        or len(set(libraries)) != len(libraries)
    ):
        raise ValueError("Expected unique Plex library names")
    plex_token = ET.parse(args.plex_preferences).getroot().get("PlexOnlineToken")
    tmdb_key = args.tmdb_key.read_text().strip()
    notifiarr_key = (
        args.notifiarr_key.read_text().strip() if args.notifiarr_key else None
    )
    if not plex_token or not tmdb_key or (args.notifiarr_key and not notifiarr_key):
        raise ValueError("Missing Kometa credentials")
    config = {
        "libraries": {
            name: {
                "collection_files": [{"default": "basic"}],
                "overlay_files": [{"default": "resolution"}],
                "remove_overlays": (args.state / "restore-overlays").is_file(),
            }
            for name in libraries
        },
        "plex": {"url": args.plex_url, "token": plex_token},
        "tmdb": {"apikey": tmdb_key},
    }
    if notifiarr_key:
        config["notifiarr"] = {"apikey": notifiarr_key}
        config["webhooks"] = {"error": ["notifiarr"]}
    # JSON is a YAML subset. Kometa is free to update this disposable config.
    write_private(args.runtime / "config.yml", json.dumps(config, indent=2) + "\n")


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=["tracearr", "ryot", "kometa", "kavita"])
    parser.add_argument("state", type=Path)
    parser.add_argument("runtime", type=Path)
    parser.add_argument("--plex-preferences", type=Path)
    parser.add_argument("--plex-url")
    parser.add_argument("--tmdb-key", type=Path)
    parser.add_argument("--tmdb-access-token", type=Path)
    parser.add_argument("--notifiarr-key", type=Path)
    args = parser.parse_args()
    try:
        if args.app == "kometa":
            prepare_kometa(args)
        elif args.app == "kavita":
            token = args.state / "kavita-token"
            if not token.exists():
                write_private(token, secrets.token_hex(64))
        else:
            prepare_stack(args.app, args.state, args.runtime, args.tmdb_access_token)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        parser.exit(1, f"Could not prepare {args.app} runtime configuration.\n")


if __name__ == "__main__":
    main()
