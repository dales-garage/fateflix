#!/usr/bin/env python3
"""Resolve all Nix inputs with Tack and project their pins into Comin's flake.lock."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib

PINS = Path(".tack/pins.toml")
LOCK = Path(".tack/pins.lock.json")
FLAKE = Path("flake.lock")


def project(flake, pins, tack):
    """Keep the reviewed Nix graph, source identities, follows and policy pins."""
    result = deepcopy(flake)
    nodes = result["nodes"]
    names = set(nodes) - {result["root"]}
    if names != set(pins) or set(tack) != names | {"$declared"}:
        raise ValueError(
            "Tack must cover every locked input, including transitive inputs"
        )
    if tack["$declared"] != {name: pin["url"] for name, pin in pins.items()}:
        raise ValueError("Tack declarations differ from pins.toml")
    for name in sorted(names):
        node, pin, src = nodes[name], pins[name], tack[name]
        original = node["original"]
        url = f"github:{original['owner']}/{original['repo']}"
        if ref := original.get("rev", original.get("ref")):
            url += "/" + ref
        follows = {
            key: "/".join(value) if isinstance(value, list) else value
            for key, value in node.get("inputs", {}).items()
        }
        if (
            pin["url"] != url
            or pin.get("follows", {}) != follows
            or pin.get("type", "flake")
            != ("flake" if node.get("flake", True) else "fetch")
            or any(src[k] != original[k] for k in ("type", "owner", "repo"))
        ):
            raise ValueError(f"{name}: input identity or follows changed")
        if original.get("rev", src["rev"]) != src["rev"]:
            raise ValueError(f"{name}: refuse to move a fixed revision")
        if (
            not re.fullmatch("[a-f0-9]{40}", src["rev"])
            or not re.fullmatch("sha256-[a-zA-Z0-9+/]{43}=", src["narHash"])
            or type(src["lastModified"]) is not int
            or src["lastModified"] <= 0
        ):
            raise ValueError(f"{name}: invalid revision, hash or timestamp")
        node["locked"].update({k: src[k] for k in ("rev", "narHash", "lastModified")})
    return result


def selection(batch, names):
    if batch and names:
        raise ValueError("Select a batch or individual input names")
    if batch == "system":
        return ["--exclude=nixflix"]
    if batch == "nixflix":
        return ["nixflix"]
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "update"))
    parser.add_argument("names", nargs="*")
    parser.add_argument("--batch", choices=("all", "system", "nixflix", "images"))
    args = parser.parse_args()
    pins = tomllib.loads(PINS.read_text())["inputs"]
    flake = json.loads(FLAKE.read_text())
    current = json.loads(LOCK.read_text())
    if project(flake, pins, current) != flake:
        raise ValueError("flake.lock differs from the Tack pins")
    if args.mode == "check":
        print(f"Verified {len(pins)} Tack inputs")
        return
    if not set(args.names) <= pins.keys():
        parser.error("unknown input")
    if subprocess.check_output(["git", "status", "--porcelain"]):
        parser.error("run the update in a clean checkout")
    selected = selection(args.batch, args.names)
    if args.batch in ("all", "images"):
        subprocess.run(["python3", "scripts/media_images.py", "refresh"], check=True)
    # Tack can scaffold a resolver. Only lock data belongs in this flake.
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / ".tack").mkdir()
        for path in (PINS, LOCK):
            shutil.copyfile(path, directory / path)
        if args.batch != "images":
            subprocess.run(["tack", "update", *selected], cwd=directory, check=True)
        candidate = (directory / LOCK).read_text()
        projected = project(flake, pins, json.loads(candidate))
    if projected != flake:
        LOCK.write_text(candidate)
        FLAKE.write_text(json.dumps(projected, indent=2) + "\n")
    elif not subprocess.check_output(["git", "status", "--porcelain"]):
        print("All selected inputs and images are current")
        return
    subprocess.run(
        ["python3", "scripts/renovate-artifacts.py", "refresh", "--base", "HEAD"],
        check=True,
    )
    subprocess.run(
        ["nix", "flake", "metadata", "--no-update-lock-file", "--no-write-lock-file"],
        check=True,
    )


if __name__ == "__main__":
    main()
