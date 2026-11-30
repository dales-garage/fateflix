#!/usr/bin/env python3
"""Update the Comic Vine credential in Mylar's persistent configuration."""

import configparser
import os
from pathlib import Path
import re
import stat
import sys
import tempfile


def configure(path, key_file):
    key = key_file.read_text().strip()
    if not re.fullmatch(r"[a-fA-F0-9]{40}", key):
        raise ValueError("Invalid Comic Vine API key")

    existing = path.lstat()
    if not stat.S_ISREG(existing.st_mode):
        raise ValueError("Mylar configuration must be a regular file")

    config = configparser.RawConfigParser()
    with path.open() as stream:
        config.read_file(stream)
    if config.get("CV", "comicvine_api", fallback=None) == key:
        return
    if not config.has_section("CV"):
        config.add_section("CV")
    config.set("CV", "comicvine_api", key)

    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        pending = Path(stream.name)
        try:
            os.fchown(stream.fileno(), existing.st_uid, existing.st_gid)
            config.write(stream)
            stream.flush()
            os.fsync(stream.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


if __name__ == "__main__":
    try:
        configure(Path(sys.argv[1]), Path(sys.argv[2]))
    except (OSError, ValueError, configparser.Error):
        sys.exit(
            "Unable to configure the Mylar Comic Vine credential (values suppressed)."
        )
