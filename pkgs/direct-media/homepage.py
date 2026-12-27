#!/usr/bin/env python3
"""Refresh Homepage's pnpm store hash after Tack pins a stable source archive."""

import argparse
import json
from pathlib import Path
import re
import subprocess

DIRECT = Path(__file__).resolve().parent
LOCK = DIRECT / ".tack/pins.lock.json"
DEPS = DIRECT / "homepage-deps.json"
SRI = r"sha256-[A-Za-z0-9+/]{43}="
FAKE = "sha256-" + "A" * 43 + "="


def source_version(pin):
    version = pin["version"]
    if (
        not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version)
        or pin["type"] != "fixed"
        or pin["unpack"] != "file"
        or pin["tag"] != f"v{version}"
        or pin["url"]
        != f"https://github.com/gethomepage/homepage/archive/refs/tags/v{version}.tar.gz"
        or not re.fullmatch(SRI, pin["sha256"])
        or pin["sha256"] == FAKE
    ):
        raise ValueError("Expected a fixed Homepage release archive")
    return version


def resolve_hash():
    # Use the deployment package and lock. Only fetch the fixed-output
    # dependency store, leaving the application build to the normal CI jobs.
    expression = """
      let
        flake = builtins.getFlake (toString ./.);
        pkgs = flake.inputs.nixpkgs.legacyPackages.${builtins.currentSystem};
        pins = builtins.fromJSON (builtins.readFile ./pkgs/direct-media/.tack/pins.lock.json);
      in (pkgs.callPackage ./pkgs/direct-media/homepage.nix {
        pin = pins.homepage;
        pnpmHash = pkgs.lib.fakeHash;
      }).pnpmDeps
    """
    result = subprocess.run(
        ["nix", "build", "--impure", "--no-link", "--expr", expression],
        cwd=DIRECT.parents[1],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=1200,
    )
    output = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
    # Reject source download errors or hash failures in other dependencies.
    hashes = re.findall(
        r"hash mismatch in fixed-output derivation [^\n]+-homepage-dashboard-pnpm-deps\.drv.?:"
        rf"\s+specified:\s+{re.escape(FAKE)}\s+got:\s+({SRI})",
        output,
    )
    if not result.returncode or len(hashes) != 1:
        raise RuntimeError(
            f"Could not resolve Homepage pnpm dependencies\n{output[-2000:]}"
        )
    return hashes[0]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify pins offline")
    args = parser.parse_args()
    version = source_version(json.loads(LOCK.read_text())["homepage"])
    deps = json.loads(DEPS.read_text())
    if (
        set(deps) == {"version", "pnpmHash"}
        and deps["version"] == version
        and re.fullmatch(SRI, deps["pnpmHash"])
        and deps["pnpmHash"] != FAKE
    ):
        return
    if args.check:
        parser.error(
            "Homepage dependency pin is stale. Run pkgs/direct-media/homepage.py"
        )
    updated = {"version": version, "pnpmHash": resolve_hash()}
    DEPS.write_text(json.dumps(updated, indent=2) + "\n")


if __name__ == "__main__":
    main()
