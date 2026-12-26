#!/usr/bin/env python3
"""Publish one reviewed PR per updater; never write to the production branch."""

import argparse
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import uuid
import tempfile

UPDATERS = {
    "extra-dependencies": (
        ["python3", "scripts/extra_dependencies.py", "refresh"],
        [
            "capabilities/monitoring/notifications.nix",
            "integrations/nixflix/plugins/jellyfin/plugins.json",
            "pkgs/plex-pass/sources.json",
        ],
    ),
    "whisparr": (["python3", "pkgs/whisparr/update.py"], ["pkgs/whisparr/default.nix"]),
    "notifiarr": (
        ["python3", "pkgs/notifiarr/update.py"],
        ["pkgs/notifiarr/default.nix"],
    ),
    "maintainerr": (
        ["bash", "pkgs/maintainerr/update.sh"],
        ["pkgs/maintainerr/default.nix", "pkgs/maintainerr/missing-hashes.json"],
    ),
    "caddy": (
        ["bash", "integrations/nixflix/compatibility/caddy/update.sh"],
        ["integrations/nixflix/compatibility/caddy/default.nix"],
    ),
    "jellyfin-plugins": (
        [
            "bash",
            "integrations/nixflix/plugins/jellyfin/update.sh",
            "--manifest-only",
        ],
        ["integrations/nixflix/plugins/jellyfin/plugins.json"],
    ),
    "navidrome-plugins": (
        [
            "bash",
            "integrations/nixflix/plugins/navidrome/update.sh",
        ],
        ["integrations/nixflix/plugins/navidrome/gen/*-plugin.nix"],
    ),
}


def run(*args, capture=False, check=True):
    return subprocess.run(
        args, check=check, text=True, stdout=subprocess.PIPE if capture else None
    )


def allowed_changes(paths, patterns):
    return all(
        any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)
        for path in paths
    )


def changed_files():
    tracked = run(
        "git", "diff", "--name-only", "-z", "HEAD", capture=True
    ).stdout.split("\0")
    new = run(
        "git", "ls-files", "--others", "--exclude-standard", "-z", capture=True
    ).stdout.split("\0")
    return sorted(set(filter(None, tracked + new)))


def formatted_changes(patterns):
    changed = changed_files()
    if not allowed_changes(changed, patterns):
        raise RuntimeError(
            "Updater changed files outside its allowlist: " + ", ".join(changed)
        )
    nix_files = [p for p in changed if p.endswith(".nix") and Path(p).exists()]
    if nix_files:
        run("nix", "fmt", "--", *nix_files)
        run("nix", "fmt", "--", "--no-cache", "--fail-on-change", *nix_files)
    changed = changed_files()
    if not allowed_changes(changed, patterns):
        raise RuntimeError("Formatter changed files outside the updater allowlist")
    return changed


def pending(repository, prefix):
    # The old publisher reused the unsuffixed branch. Closed branches are
    # history, and unrelated active updates must not block weekly discovery.
    heads = run(
        "gh",
        "api",
        "--paginate",
        f"repos/{repository}/pulls?state=open&base=main&per_page=100",
        "--jq",
        ".[] | select(.head.repo.full_name == .base.repo.full_name) | .head.ref",
        capture=True,
    ).stdout.splitlines()
    return any(head == prefix or head.startswith(prefix + "-") for head in heads)


def branch_name(prefix):
    run_id = os.environ.get("GITHUB_RUN_ID") or uuid.uuid4().hex
    return f"{prefix}-{run_id}-{os.environ.get('GITHUB_RUN_ATTEMPT', '1')}"


def apply_supplemental(payload, base, root):
    import extra_dependencies as extra

    if payload["base"] != base:
        raise RuntimeError("main changed during discovery; rerun on current main")
    files = payload["files"]
    if not files or not set(files) <= set(extra.OUTPUTS):
        raise ValueError("Unexpected supplemental files")
    # Treat downloaded data as untrusted. Preserve the reviewed Nix source,
    # allowing only Apprise's digest to change. Recheck both JSON formats.
    policy = json.loads((root / extra.POLICY).read_text())
    originals = {name: (root / name).read_bytes() for name in files}
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        for name, content in files.items():
            path = scratch / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        if extra.CATALOG in files:
            catalog = json.loads(files[extra.CATALOG])
            if (
                extra.merge_catalog(json.loads(originals[extra.CATALOG]), catalog)
                != catalog
            ):
                raise ValueError("Supplemental catalog dropped verified versions")
        if extra.PLEX_PASS_PIN in files:
            pin = scratch / extra.PLEX_PASS_PIN
            candidate = scratch / "candidate.json"
            pin.rename(candidate)
            pin.write_bytes(originals[extra.PLEX_PASS_PIN])
            extra.stage_plex_pass(scratch, candidate)
        for image in policy["supplementalImages"]:
            if image["path"] in files:
                extra.validate_image_edits(
                    root, scratch, {"supplementalImages": [image]}
                )
        extra.publish_files(root, scratch, originals, sorted(files))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=list(UPDATERS))
    parser.add_argument("--plex-pass-pin", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", type=Path)
    mode.add_argument("--publish", type=Path)
    args = parser.parse_args()
    if (
        args.prepare or args.publish or args.plex_pass_pin
    ) and args.kind != "extra-dependencies":
        parser.error("Only supplemental updates accept prepared files")
    if args.publish and args.plex_pass_pin:
        parser.error("Plex discovery belongs in the read-only job")
    repository = os.environ["GITHUB_REPOSITORY"]
    if repository != "dales-garage/fateflix":
        parser.error("This publisher is scoped to dales-garage/fateflix")
    prefix = "automated/" + (
        "media-applications" if args.kind == "jellyfin-plugins" else args.kind
    )
    if pending(repository, prefix):
        print("An update PR is already open for this updater.")
        return
    if changed_files():
        raise RuntimeError("A clean checkout of main is required")
    base = run("git", "rev-parse", "HEAD", capture=True).stdout.strip()
    command, patterns = UPDATERS[args.kind]
    if args.publish:
        apply_supplemental(json.loads(args.publish.read_text()), base, Path.cwd())
        changed = changed_files()
        if not allowed_changes(changed, patterns):
            raise RuntimeError("Unexpected publisher changes")
    else:
        if args.plex_pass_pin is not None:
            command = [*command, "--plex-pass-pin", str(args.plex_pass_pin.resolve())]
        if args.prepare:
            os.environ.pop("GH_TOKEN", None)
        run("nix", "develop", "--command", *command)
        changed = formatted_changes(patterns)
        if args.prepare:
            if changed:
                files = {name: Path(name).read_text() for name in changed}
                args.prepare.write_text(json.dumps({"base": base, "files": files}))
            return
    if not changed:
        print("Already current; no PR needed.")
        return
    current = run(
        "git", "ls-remote", "--exit-code", "origin", "refs/heads/main", capture=True
    )
    if current.stdout.split()[0] != base:
        raise RuntimeError("main advanced before publication")
    branch = branch_name(prefix)
    run("git", "switch", "-c", branch)
    run("git", "config", "user.name", "github-actions[bot]")
    run(
        "git",
        "config",
        "user.email",
        "41898282+github-actions[bot]@users.noreply.github.com",
    )
    run("git", "add", "--", *changed)
    run("git", "commit", "-m", "Update " + args.kind)
    run("git", "push", "origin", "HEAD:refs/heads/" + branch)
    with tempfile.NamedTemporaryFile(mode="w", suffix=".md") as body:
        body.write(
            f"Update {args.kind} against current main.\n\nCI must pass and the owner must review and merge. Comin deploys merged main.\n"
        )
        if args.kind == "extra-dependencies":
            body.write(
                "\nRefresh Apprise's Linux amd64 image digest, Jellyfin's ABI-aware catalog, "
                "and the Plex Pass pin when an authenticated release check is configured.\n"
            )
        body.flush()
        run(
            "gh",
            "pr",
            "create",
            "--repo",
            repository,
            "--base",
            "main",
            "--head",
            branch,
            "--title",
            "Update " + args.kind,
            "--body-file",
            body.name,
        )
    # GITHUB_TOKEN PR runs wait for approval; dispatch the generated update explicitly.
    run(
        "gh",
        "workflow",
        "run",
        "ci.yml",
        "--repo",
        repository,
        "--ref",
        branch,
        *(["-f", "full=true"] if args.kind == "extra-dependencies" else []),
    )


if __name__ == "__main__":
    main()
