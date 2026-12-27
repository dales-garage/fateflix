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
BOT = (os.getenv("TACK_APP_SLUG") or "github-actions") + "[bot]"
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
    # The optional publishing App has no Actions permissions. Only read
    # workflow metadata with the runner token when refreshing an existing PR.
    env = os.environ.copy()
    runner = env.pop("TACK_ACTIONS_TOKEN", None)
    if runner and path.startswith("actions/") and method == "GET":
        env["GH_TOKEN"] = runner
    return json.loads(
        subprocess.check_output(
            args,
            input=json.dumps(data) if data is not None else None,
            env=env,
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
    return int(source[1])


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
    author_id = 41898282
    if BOT != "github-actions[bot]":
        author_id = int(
            subprocess.check_output(
                ["gh", "api", f"users/{BOT}", "--jq", ".id"], text=True, timeout=30
            )
        )
    head = git(
        "-c",
        f"user.name={BOT}",
        "-c",
        f"user.email={author_id}+{BOT}@users.noreply.github.com",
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
        publication = check_pr(pr, branch, old)
        check_publication(publication, pr["number"], old)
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
        and pr["user"]["login"] == BOT
        and pr["base"]["ref"] == "main"
        and api("git/ref/heads/main")["object"]["sha"] == base,
        "PR changed before CI",
    )
    print(f"https://github.com/{REPO}/pull/{pr['number']} at {head}")
    return dict(number=pr["number"], branch=branch, head=head, batch=batch)


def check_publication(run_id, number, head, base=None):
    """Bind the PR to the trusted publisher, independently of editable PR text."""
    run = api(f"actions/runs/{run_id}")
    require(
        run["event"] in ("schedule", "workflow_dispatch")
        and run["path"] == ".github/workflows/tack.yml"
        and run["head_repository"]["full_name"] == REPO
        and run["head_branch"] == "main"
        and (base is None or run["head_sha"] == base)
        and run["status"] == "completed"
        and run["conclusion"] == "success",
        "Expected successful Tack publication from the trusted main branch",
    )
    # Only the validated all-batch publisher can issue this receipt. Never
    # download artifacts or execute code from a pull request in the merge job.
    name = f"tack-pr-{number}-{head}"
    receipts = api(f"actions/runs/{run_id}/artifacts?name={name}")["artifacts"]
    require(
        len(receipts) == 1
        and receipts[0]["name"] == name
        and receipts[0]["expired"] is False,
        "Missing or expired Tack publication receipt",
    )


def ready_ci(base):
    """Find the current PR's latest CI run when a completion event was missed."""
    updates = pending()
    if len(updates) != 1:
        return None
    candidate = updates[0]
    branch = candidate["head"]["ref"]
    if not ALL_BRANCH.fullmatch(branch) or candidate["user"]["login"] != BOT:
        return None
    pr = api(f"pulls/{candidate['number']}")
    if pr["state"] != "open" or pr["draft"] or pr["mergeable_state"] != "clean":
        return None
    head = pr["head"]["sha"]
    runs = api(
        f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&per_page=1"
    )["workflow_runs"]
    if not runs:
        return None
    run = runs[0]
    if (
        run["status"] == "completed"
        and run["conclusion"] == "success"
        and run["head_branch"] == branch
        and run["head_sha"] == head
        and len(run["pull_requests"]) == 1
        and run["pull_requests"][0]["number"] == pr["number"]
        and run["pull_requests"][0]["base"]["sha"] == base
    ):
        return int(run["id"])
    return None


def check_ci(ci, base):
    run = api(f"actions/runs/{ci}")
    branch, head = run["head_branch"], run["head_sha"]
    require(
        run["event"] == "pull_request"
        and run["path"] == ".github/workflows/ci.yml"
        and run["head_repository"]["full_name"] == REPO
        and ALL_BRANCH.fullmatch(branch)
        and re.fullmatch(r"[0-9a-f]{40}", head)
        and run["status"] == "completed"
        and run["conclusion"] == "success"
        and len(run["pull_requests"]) == 1
        and run["pull_requests"][0]["base"]["ref"] == "main"
        and run["pull_requests"][0]["base"]["sha"] == base
        and run["pull_requests"][0]["head"]["ref"] == branch
        and run["pull_requests"][0]["head"]["sha"] == head,
        "Expected successful pull request CI for this combined Tack commit",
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
    return int(run["pull_requests"][0]["number"]), branch, head


def merge(ci, base):
    number, branch, head = check_ci(ci, base)
    # Allow GitHub to settle protection and mergeability after CI finishes.
    for delay in (0, 3, 6, 12, 24):
        time.sleep(delay)
        pr = api(f"pulls/{number}")
        if pr["mergeable_state"] == "clean" or pr["mergeable"] is False:
            break
    publication = check_pr(pr, branch, head)
    require(
        pr["mergeable"] is True and pr["mergeable_state"] == "clean",
        f"PR is not ready under branch protection ({pr['mergeable_state']})",
    )
    check_publication(publication, number, head, base)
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
        if env["GITHUB_EVENT_NAME"] == "workflow_run":
            ci = int(env["TACK_CI"])
        else:
            require(
                env["GITHUB_EVENT_NAME"] in ("schedule", "workflow_dispatch"),
                "Unexpected merge event",
            )
            ci = ready_ci(env["GITHUB_SHA"])
            if ci is None:
                print("No combined Tack PR with successful current CI is ready.")
                return
        merge(ci, env["GITHUB_SHA"])
    else:
        raise SystemExit("Expected publish or merge")


if __name__ == "__main__":
    main()
