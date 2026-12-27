from contextlib import chdir
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from scripts import tack_pr as tack

BASE, HEAD, OTHER = "a" * 40, "b" * 40, "c" * 40
BRANCH = "automated/tack-all-230-1"
REPO = {"full_name": tack.REPO}
OUTPUTS = dict(number="7", ci="12", head=HEAD, branch=BRANCH, batch="all")


class TackPRTests(unittest.TestCase):
    def setUp(self):
        self.pr = dict(
            number=7,
            state="open",
            draft=False,
            user={"login": tack.BOT},
            base=dict(repo=REPO, ref="main", sha=BASE),
            head=dict(repo=REPO, ref=BRANCH, sha=HEAD),
            title="Refresh all dependencies with Tack",
            body=tack.description("all", 230, HEAD),
            mergeable=True,
            mergeable_state="clean",
        )
        self.run = dict(
            event="workflow_dispatch",
            path=".github/workflows/ci.yml",
            head_repository=REPO,
            head_branch=BRANCH,
            head_sha=HEAD,
            status="completed",
            conclusion="success",
        )
        self.jobs = [
            dict(name=name, conclusion="success")
            for name in (
                "Both host systems",
                "Full flake evaluation",
                "Nix checks",
                "Python tests",
                "Renovate configuration",
                "radarr-basic",
                "CI required",
            )
        ]
        self.routes = {
            "pulls?state=open&base=main&per_page=100": [[]],
            "pulls": self.pr,
            "pulls/7": self.pr,
            "pulls/7/reviews?per_page=100": [[]],
            "actions/workflows/ci.yml/dispatches": {"workflow_run_id": 12},
            "actions/runs/12": self.run,
            "actions/runs/12/jobs?per_page=100": [{"jobs": self.jobs}],
            f"commits/{HEAD}/check-runs?per_page=100": [{"check_runs": self.jobs}],
            f"commits/{HEAD}/status": {"state": "pending", "total_count": 0},
            "git/ref/heads/main": {"object": {"sha": BASE}},
            f"compare/{BASE}...{HEAD}?per_page=1": {
                "status": "ahead",
                "merge_base_commit": {"sha": BASE},
            },
            "pulls/7/merge": {"merged": True, "sha": OTHER},
        }
        self.api = self.enterContext(
            patch.object(
                tack, "api", side_effect=lambda path, *args, **kw: self.routes[path]
            )
        )
        self.enterContext(patch.object(tack.time, "sleep"))

    def test_publish_dispatches_full_ci_and_merges_once_by_sha(self):
        with patch.object(tack, "push", return_value=HEAD):
            outputs = tack.publish("all", BASE, 230, 1)
        self.assertEqual({k: str(v) for k, v in outputs.items()}, OUTPUTS)
        self.api.assert_called_with(
            "actions/workflows/ci.yml/dispatches",
            "POST",
            {"ref": BRANCH, "inputs": {"full": True}},
        )
        tack.merge(OUTPUTS, BASE)
        self.api.assert_called_with(
            "pulls/7/merge", "PUT", {"sha": HEAD, "merge_method": "merge"}
        )

    def test_only_jobless_duplicate_bot_event_can_explain_unstable_state(self):
        self.pr["mergeable_state"] = "unstable"
        duplicate = self.run | dict(
            id=13,
            event="pull_request",
            actor={"login": tack.BOT},
            conclusion="action_required",
        )
        runs = [self.run | {"id": 12}, duplicate]
        self.routes[f"actions/runs?head_sha={HEAD}&per_page=100"] = [
            {"workflow_runs": runs}
        ]
        jobs = {"total_count": 0, "jobs": []}
        self.routes["actions/runs/13/jobs?filter=all&per_page=100"] = jobs
        for target, changes in (
            (duplicate, {"actor": {"login": "someone"}}),
            (duplicate, {"event": "workflow_dispatch"}),
            (duplicate, {"conclusion": "failure"}),
            (duplicate, {"head_sha": OTHER}),
            (duplicate, {"path": ".github/workflows/other.yml"}),
            (jobs, {"total_count": 1}),
            (self.jobs[0], {"conclusion": "failure"}),
            (self.pr, {"mergeable_state": "blocked"}),
        ):
            with self.subTest(changes=changes), patch.dict(
                target, changes
            ), self.assertRaises(ValueError):
                tack.merge(OUTPUTS, BASE)
        runs.append({"id": 14})
        with self.assertRaises(ValueError):
            tack.merge(OUTPUTS, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )
        runs.pop()
        tack.merge(OUTPUTS, BASE)
        self.api.assert_called_with(
            "pulls/7/merge", "PUT", {"sha": HEAD, "merge_method": "merge"}
        )

    def test_untrusted_paused_or_stale_updates_do_not_merge(self):
        for changes in (
            {"draft": True},
            {"state": "closed"},
            {"user": {"login": "alice"}},
            {"body": "manual edit"},
            {"title": "hold"},
            {"head": self.pr["head"] | {"sha": OTHER}},
            {"head": self.pr["head"] | {"repo": {"full_name": "other/fork"}}},
            {"base": self.pr["base"] | {"ref": "release"}},
            {"mergeable": None},
            {"mergeable_state": "blocked"},
        ):
            with self.subTest(changes=changes), patch.dict(
                self.pr, changes
            ), self.assertRaises(ValueError):
                tack.merge(OUTPUTS, BASE)
        for changes in ({"batch": "native"}, {"branch": "renovate/package"}):
            with self.assertRaises(ValueError):
                tack.merge(OUTPUTS | changes, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )

    def test_only_a_completed_dispatch_on_the_right_branch_and_head_counts(self):
        for changes in (
            {"event": "pull_request"},
            {"path": "another.yml"},
            {"head_sha": OTHER},
            {"head_branch": "main"},
            {"status": "in_progress"},
            {"conclusion": "cancelled"},
            {"conclusion": "failure"},
            {"head_repository": {"full_name": "other/fork"}},
        ):
            with self.subTest(changes=changes), patch.dict(
                self.run, changes
            ), self.assertRaises(ValueError):
                tack.merge(OUTPUTS, BASE)

    def test_any_failed_pending_absent_or_skipped_check_stops_merge(self):
        for path, value in (
            ("git/ref/heads/main", {"object": {"sha": OTHER}}),
            (f"compare/{BASE}...{HEAD}?per_page=1", {"status": "diverged"}),
            (
                f"compare/{BASE}...{HEAD}?per_page=1",
                {"status": "ahead", "merge_base_commit": {"sha": OTHER}},
            ),
            (
                "pulls/7/reviews?per_page=100",
                [[], [{"state": "CHANGES_REQUESTED", "user": {"id": 1}}]],
            ),
            ("actions/runs/12/jobs?per_page=100", [{"jobs": self.jobs[:-1]}]),
            (
                "actions/runs/12/jobs?per_page=100",
                [
                    {"jobs": self.jobs},
                    {"jobs": [{"name": "extra", "conclusion": "skipped"}]},
                ],
            ),
            (
                f"commits/{HEAD}/check-runs?per_page=100",
                [{"check_runs": self.jobs}, {"check_runs": [{"conclusion": None}]}],
            ),
            (f"commits/{HEAD}/status", {"state": "failure", "total_count": 1}),
        ):
            with self.subTest(path=path), patch.dict(
                self.routes, {path: value}
            ), self.assertRaises(ValueError):
                tack.merge(OUTPUTS, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )

    def test_only_the_requesting_reviewer_can_clear_a_hold(self):
        reviews = [
            {"state": "CHANGES_REQUESTED", "user": {"id": 1}},
            {"state": "APPROVED", "user": {"id": 2}},
            {"state": "COMMENTED", "user": {"id": 1}},
        ]
        self.routes["pulls/7/reviews?per_page=100"] = [reviews]
        with self.assertRaises(ValueError):
            tack.merge(OUTPUTS, BASE)
        reviews.append({"state": "APPROVED", "user": {"id": 1}})
        tack.merge(OUTPUTS, BASE)
        self.assertEqual(self.api.call_args.args[0], "pulls/7/merge")

    def test_main_moving_before_publication_never_pushes(self):
        self.routes["git/ref/heads/main"] = {"object": {"sha": OTHER}}
        with patch.object(tack, "push") as push, self.assertRaisesRegex(
            ValueError, "Main moved"
        ):
            tack.publish("all", BASE, 300, 1)
        push.assert_not_called()

    def test_refresh_one_bot_pr_but_never_replace_a_human_commit(self):
        self.pr["base"]["sha"] = "f" * 40  # stale API snapshot
        self.routes["pulls?state=open&base=main&per_page=100"] = [[], [self.pr]]
        self.routes["pulls/7"] = self.pr | {"head": self.pr["head"] | {"sha": OTHER}}
        with patch.object(tack, "push", return_value=OTHER) as push:
            outputs = tack.publish("all", BASE, 300, 1)
            push.assert_called_once_with(BRANCH, BASE, HEAD)
            self.assertEqual(outputs["number"], 7)
            self.assertIn(
                call("pulls/7", "PATCH", {"body": tack.description("all", 300, OTHER)}),
                self.api.call_args_list,
            )
            self.pr["head"]["sha"] = OTHER
            with self.assertRaises(ValueError):
                tack.publish("all", BASE, 301, 1)
            push.assert_called_once()


class TackGitTests(unittest.TestCase):
    def test_fast_forward_keeps_latest_main_and_replaces_only_generated_data(self):
        git = tack.git
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            git("init", "-q", "--bare", "origin.git")
            git("init", "-q", "-b", "main", "checkout")
            with chdir("checkout"):
                git("remote", "add", "origin", "../origin.git")
                git("config", "user.name", "Fixture")
                git("config", "user.email", "fixture@example.org")
                Path("base").write_text("first")
                git("add", "base")
                git("commit", "-qm", "base")
                base = git("rev-parse", "HEAD")
                Path("generated").write_text("old")
                git("add", "generated")
                first = tack.push(BRANCH, base)
                Path("base").write_text("second")
                git("commit", "-qm", "advance", "--only", "base")
                updated = git("rev-parse", "HEAD")
                Path("generated").write_text("new")
                git("add", "generated")
                second = tack.push(BRANCH, updated, first)
                self.assertEqual(git("rev-parse", second + "^1"), first)
                self.assertEqual(git("rev-parse", second + "^2"), updated)
                self.assertEqual(
                    git("rev-parse", second + "^{tree}"), git("write-tree")
                )
                with self.assertRaisesRegex(ValueError, "head moved"):
                    tack.push(BRANCH, updated, first)
