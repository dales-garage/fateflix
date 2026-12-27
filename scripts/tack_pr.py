#!/usr/bin/env python3
"""Publish one generated Tack update and merge only its fully tested commit."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = "dales-garage/fateflix"
BOT = "github-actions[bot]"
ALL_BRANCH = re.compile(r"automated/tack-all-[1-9][0-9]*-[1-9][0-9]*")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def api(path, method="GET", data=None, *, pages=False):
    args = [
        "gh",
        "api",
        f"repos/{REPO}/{path}",
        "--method",
        method,
        "-H",
        "X-GitHub-Api-Version: 2026-03-10",
    ]
    if pages:
        args.extend(["--paginate", "--slurp"])
    if data is not None:
        args.extend(["--input", "-"])
    return json.loads(
        subprocess.check_output(
            args,
            input=json.dumps(data) if data is not None else None,
            text=True,
            timeout=90,
        )
    )


def git(*args):
    return subprocess.check_output(["git", *args], text=True, timeout=120).strip()


def description(batch, run, head):
    policy = (
        "Merges automatically after full CI passes on this commit."
        if batch == "all"
        else "Partial batch. Merge manually after review."
    )
    return (
        f"[Tack discovery and versions](https://github.com/{REPO}/actions/runs/{run})\n\n"
        f"{policy} Comin follows main.\n\n<!-- tack-head: {head} -->"
    )


def check_pr(pr, branch, head):
    body = (pr["body"] or "").replace("\r\n", "\n")
    source = re.search(r"/actions/runs/([0-9]+)\)", body)
    require(
        ALL_BRANCH.fullmatch(branch)
        and pr["state"] == "open"
        and not pr["draft"]
        and pr["user"]["login"] == BOT
        and pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO
        and pr["base"]["ref"] == "main"
        and pr["head"]["ref"] == branch
        and pr["head"]["sha"] == head
        and pr["title"] == "Refresh all dependencies with Tack"
        and source
        and body == description("all", source[1], head),
        "Tack PR was edited, paused or is no longer current",
    )
    reviews = api(f"pulls/{pr['number']}/reviews?per_page=100", pages=True)
    # Reviews arrive in chronological order. A later approval by the same
    # reviewer resolves their request, but a comment alone does not.
    decisions = {
        r["user"]["id"]: r["state"]
        for page in reviews
        for r in page
        if r["state"] in ("APPROVED", "CHANGES_REQUESTED")
    }
    require(
        "CHANGES_REQUESTED" not in decisions.values(), "A reviewer requested changes"
    )


def pending():
    return [
        pr
        for page in api("pulls?state=open&base=main&per_page=100", pages=True)
        for pr in page
        if (pr["head"]["repo"] or {}).get("full_name") == REPO
        and pr["head"]["ref"].startswith("automated/tack-")
    ]


def push(branch, base, previous=None):
    """Build only from main's validated index. Never check out a PR or force push."""
    require(git("rev-parse", "HEAD") == base, "Unexpected checkout")
    parents = ["-p", base]
    if previous:
        git("fetch", "--no-tags", "origin", f"refs/heads/{branch}")
        require(git("rev-parse", "FETCH_HEAD") == previous, "Tack head moved")
        parents = ["-p", previous]
        if subprocess.run(
            ["git", "merge-base", "--is-ancestor", base, previous]
        ).returncode:
            parents.extend(["-p", base])
    head = git(
        "-c",
        f"user.name={BOT}",
        "-c",
        f"user.email=41898282+{BOT}@users.noreply.github.com",
        "commit-tree",
        git("write-tree"),
        *parents,
        "-m",
        "Refresh dependencies with Tack",
    )
    git("push", "origin", f"{head}:refs/heads/{branch}")
    return head


def publish(batch, base, run, attempt):
    require(batch in ("all", "images", "native", "system", "nixflix"), "Unknown batch")
    existing = pending()
    branch = f"automated/tack-{batch}-{run}-{attempt}"
    old = None
    if existing:
        require(len(existing) == 1 and batch == "all", "An update already needs review")
        pr = existing[0]
        branch, old = pr["head"]["ref"], pr["head"]["sha"]
        check_pr(pr, branch, old)
    # The PR's base.sha can still describe the previous day's main. Build
    # from the validated current checkout and preserve the old head as a parent.
    require(
        api("git/ref/heads/main")["object"]["sha"] == base,
        "Main moved before publication",
    )
    head = push(branch, base, old)
    body = description(batch, run, head)
    if existing:
        path = f"pulls/{pr['number']}"
        pr = api(path, "PATCH", {"body": body})
        for delay in (2, 4, 8):
            if pr["head"]["sha"] != old:
                break
            time.sleep(delay)
            pr = api(path)
    else:
        pr = api(
            "pulls",
            "POST",
            {
                "base": "main",
                "head": branch,
                "body": body,
                "title": f"Refresh {batch} dependencies with Tack",
            },
        )
    require(
        pr["head"]["sha"] == head
        and pr["base"]["ref"] == "main"
        and api("git/ref/heads/main")["object"]["sha"] == base,
        "PR changed before CI",
    )
    # A GITHUB_TOKEN-created PR may have an approval-held pull_request event.
    # Dispatch a fresh full run and bind this workflow to its returned ID.
    ci = api(
        "actions/workflows/ci.yml/dispatches",
        "POST",
        {"ref": branch, "inputs": {"full": True}},
    )["workflow_run_id"]
    require(type(ci) is int and ci > 0, "No CI run ID")
    print(
        f"https://github.com/{REPO}/pull/{pr['number']} → https://github.com/{REPO}/actions/runs/{ci}"
    )
    return dict(number=pr["number"], branch=branch, head=head, ci=ci, batch=batch)


def check_ci(ci, branch, head):
    run = api(f"actions/runs/{ci}")
    require(
        run["event"] == "workflow_dispatch"
        and run["path"] == ".github/workflows/ci.yml"
        and run["head_repository"]["full_name"] == REPO
        and run["head_branch"] == branch
        and run["head_sha"] == head
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "Expected successful full CI for this Tack commit",
    )
    jobs = [
        j
        for page in api(f"actions/runs/{ci}/jobs?per_page=100", pages=True)
        for j in page["jobs"]
    ]
    require(
        {
            "CI required",
            "Both host systems",
            "Full flake evaluation",
            "Nix checks",
            "Python tests",
            "Renovate configuration",
        }
        <= {j["name"] for j in jobs}
        and all(j["conclusion"] == "success" for j in jobs),
        "Incomplete CI jobs",
    )
    checks = [
        c
        for page in api(f"commits/{head}/check-runs?per_page=100", pages=True)
        for c in page["check_runs"]
    ]
    require(
        checks and all(c["conclusion"] == "success" for c in checks),
        "Not all checks passed",
    )
    status = api(f"commits/{head}/status")
    require(
        status["total_count"] == 0 or status["state"] == "success",
        "Pending or failed commit status",
    )


def empty_pr_trigger(ci, branch, head):
    """GitHub can hold a second, jobless CI event when Actions opens a PR."""
    runs = [
        run
        for page in api(f"actions/runs?head_sha={head}&per_page=100", pages=True)
        for run in page["workflow_runs"]
    ]
    if len(runs) != 2 or sum(run["id"] == ci for run in runs) != 1:
        return False
    duplicate = next(run for run in runs if run["id"] != ci)
    if not (
        duplicate["event"] == "pull_request"
        and duplicate["path"] == ".github/workflows/ci.yml"
        and duplicate["head_repository"]["full_name"] == REPO
        and duplicate["head_branch"] == branch
        and duplicate["head_sha"] == head
        and duplicate["actor"]["login"] == BOT
        and duplicate["status"] == "completed"
        and duplicate["conclusion"] == "action_required"
    ):
        return False
    jobs = api(f"actions/runs/{duplicate['id']}/jobs?filter=all&per_page=100")
    return jobs["total_count"] == 0 and jobs["jobs"] == []


def merge(outputs, base):
    branch, head = outputs["branch"], outputs["head"]
    require(
        outputs["batch"] == "all" and ALL_BRANCH.fullmatch(branch),
        "Only combined Tack updates can merge automatically",
    )
    number = int(outputs["number"])
    ci = int(outputs["ci"])
    check_ci(ci, branch, head)
    # GitHub computes mergeability asynchronously after a base or check change.
    for delay in (0, 3, 6, 12):
        time.sleep(delay)
        pr = api(f"pulls/{number}")
        if pr["mergeable"] is not None and pr["mergeable_state"] != "unknown":
            break
    check_pr(pr, branch, head)
    # The full dispatch, all checks and statuses must already have passed.
    # Do not approve the duplicate run or change any protection settings.
    state = pr["mergeable_state"]
    require(
        pr["mergeable"] is True
        and (
            state == "clean"
            or (state == "unstable" and empty_pr_trigger(ci, branch, head))
        ),
        "PR is not ready under branch protection",
    )
    comparison = api(f"compare/{base}...{head}?per_page=1")
    require(
        comparison["status"] == "ahead"
        and comparison["merge_base_commit"]["sha"] == base,
        "Tested head does not include the validated base",
    )
    require(api("git/ref/heads/main")["object"]["sha"] == base, "Main moved during CI")
    result = api(f"pulls/{number}/merge", "PUT", {"sha": head, "merge_method": "merge"})
    require(result["merged"] is True, "GitHub declined the merge")
    print(f"Merged Tack PR #{number} at {result['sha']}")


def main():
    env = os.environ
    require(
        env["GITHUB_REPOSITORY"] == REPO and env["GITHUB_REF"] == "refs/heads/main",
        "Run from Fateflix main only",
    )
    if sys.argv[1:] == ["publish"]:
        outputs = publish(
            env["TACK_BATCH"],
            env["GITHUB_SHA"],
            env["GITHUB_RUN_ID"],
            env["GITHUB_RUN_ATTEMPT"],
        )
        with Path(env["GITHUB_OUTPUT"]).open("a") as f:
            for key, value in outputs.items():
                print(f"{key}={value}", file=f)
    elif sys.argv[1:] == ["merge"]:
        merge(json.loads(env["TACK_PR"]), env["GITHUB_SHA"])
    else:
        raise SystemExit("Expected publish or merge")


if __name__ == "__main__":
    main()
