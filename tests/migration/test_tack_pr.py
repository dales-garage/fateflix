from contextlib import chdir
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import call, patch

from scripts import tack_pr as tack

BASE, HEAD, OTHER = "a" * 40, "b" * 40, "c" * 40
BRANCH = "automated/tack-all-230-1"
REPO = {"full_name": tack.REPO}
RECEIPT = f"tack-pr-7-{HEAD}"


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
        self.publisher = dict(
            event="schedule",
            path=".github/workflows/tack.yml",
            head_repository=REPO,
            head_branch="main",
            head_sha=BASE,
            status="completed",
            conclusion="success",
        )
        self.link = dict(
            number=7, head=dict(sha=HEAD, ref=BRANCH), base=dict(sha=BASE, ref="main")
        )
        self.run = dict(
            event="pull_request",
            pull_requests=[self.link],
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
            "actions/runs/230": self.publisher,
            f"actions/runs/230/artifacts?name={RECEIPT}": {
                "artifacts": [dict(name=RECEIPT, expired=False)]
            },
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

    def test_publish_opens_one_pr_without_a_second_ci_dispatch(self):
        with patch.object(tack, "push", return_value=HEAD):
            outputs = tack.publish("all", BASE, 230, 1)
        self.assertEqual(outputs, dict(number=7, branch=BRANCH, head=HEAD, batch="all"))
        self.assertFalse(
            any("dispatches" in c.args[0] for c in self.api.call_args_list)
        )

    def test_successful_pr_ci_merges_exactly_the_published_commit(self):
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event), patch.dict(self.publisher, event=event):
                self.api.reset_mock()
                tack.merge(12, BASE)
                self.assertEqual(
                    [
                        c
                        for c in self.api.call_args_list
                        if c.args[0].endswith("/merge")
                    ],
                    [
                        call(
                            "pulls/7/merge",
                            "PUT",
                            {"sha": HEAD, "merge_method": "merge"},
                        )
                    ],
                )

    def test_app_mode_rejects_the_default_bot_and_accepts_only_the_app(self):
        with patch.object(tack, "BOT", "fixture-app[bot]"):
            with self.assertRaises(ValueError):
                tack.merge(12, BASE)
            self.pr["user"]["login"] = "fixture-app[bot]"
            tack.merge(12, BASE)
        self.assertEqual(self.api.call_args.args[0], "pulls/7/merge")

    def test_recovery_only_considers_the_latest_matching_complete_ci(self):
        listing = "pulls?state=open&base=main&per_page=100"
        path = f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={HEAD}&per_page=1"
        self.assertIsNone(tack.ready_ci(BASE))
        self.routes[listing] = [[self.pr, self.pr]]
        self.assertIsNone(tack.ready_ci(BASE))
        self.routes[listing] = [[self.pr]]
        self.routes[path] = {"workflow_runs": []}
        self.assertIsNone(tack.ready_ci(BASE))
        self.routes[path]["workflow_runs"] = [self.run]
        self.run["id"] = 12
        for target, changes in (
            (self.pr, {"user": {"login": "alice"}}),
            (self.pr, {"draft": True}),
            (self.pr, {"state": "closed"}),
            (self.pr, {"mergeable_state": "blocked"}),
            (self.pr["head"], {"ref": "automated/tack-images-230-1"}),
            (self.run, {"status": "in_progress"}),
            (self.run, {"conclusion": "action_required"}),
            (self.run, {"conclusion": "failure"}),
            (self.run, {"head_sha": OTHER}),
            (self.run, {"head_branch": "another"}),
            (self.run, {"pull_requests": []}),
            (self.link, {"number": 99}),
            (self.link["base"], {"sha": OTHER}),
        ):
            with self.subTest(changes=changes), patch.dict(target, changes):
                self.assertIsNone(tack.ready_ci(BASE))
        self.assertEqual(tack.ready_ci(BASE), 12)

    def test_recovery_requires_all_the_same_merge_checks(self):
        env = {
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_SHA": BASE,
            "GITHUB_REPOSITORY": tack.REPO,
            "TACK_CI": "",
        }
        self.enterContext(patch("sys.argv", ["tack_pr.py", "merge"]))
        for event in ("schedule", "workflow_dispatch"):
            with self.subTest(event=event), patch.dict(
                os.environ, env, GITHUB_EVENT_NAME=event
            ), patch.object(tack, "ready_ci") as ready:
                self.api.reset_mock()
                ready.return_value = None
                tack.main()
                self.api.assert_not_called()
                ready.return_value = 12
                with patch.dict(self.run, conclusion="failure"), self.assertRaises(
                    ValueError
                ):
                    tack.main()
                with patch.dict(self.publisher, head_sha=OTHER), self.assertRaises(
                    ValueError
                ):
                    tack.main()
                self.assertFalse(
                    any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
                )
                tack.main()
                self.api.assert_called_with(
                    "pulls/7/merge", "PUT", {"sha": HEAD, "merge_method": "merge"}
                )

    def test_only_a_successful_publisher_on_the_current_main_can_attest(self):
        for change in (
            {"event": "pull_request"},
            {"path": ".github/workflows/other.yml"},
            {"head_repository": {"full_name": "other/fork"}},
            {"head_branch": "release"},
            {"head_sha": OTHER},
            {"status": "in_progress"},
            {"conclusion": "failure"},
        ):
            with self.subTest(change=change), patch.dict(
                self.publisher, change
            ), self.assertRaises(ValueError):
                tack.merge(12, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )

    def test_receipt_must_be_present_unexpired_and_bound_to_this_pr_and_sha(self):
        key = f"actions/runs/230/artifacts?name={RECEIPT}"
        for artifacts in (
            [],
            [dict(name=RECEIPT, expired=False)] * 2,
            [dict(name=RECEIPT, expired=True)],
            [dict(name=f"tack-pr-8-{HEAD}", expired=False)],
            [dict(name=f"tack-pr-7-{OTHER}", expired=False)],
        ):
            with self.subTest(artifacts=artifacts), patch.dict(
                self.routes[key], artifacts=artifacts
            ), self.assertRaises(ValueError):
                tack.merge(12, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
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
            {"mergeable_state": "unstable"},
        ):
            with self.subTest(changes=changes), patch.dict(
                self.pr, changes
            ), self.assertRaises(ValueError):
                tack.merge(12, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )

    def test_only_completed_pr_ci_on_the_right_branch_and_head_counts(self):
        for changes in (
            {"event": "workflow_dispatch"},
            {"pull_requests": []},
            {"pull_requests": [self.link, self.link | {"number": 8}]},
            {"pull_requests": [self.link | dict(head=dict(sha=OTHER, ref=BRANCH))]},
            {"pull_requests": [self.link | dict(head=dict(sha=HEAD, ref="other"))]},
            {"pull_requests": [self.link | dict(base=dict(sha=OTHER, ref="main"))]},
            {"pull_requests": [self.link | dict(base=dict(sha=BASE, ref="other"))]},
            {"head_branch": "automated/tack-native-230-1"},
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
                tack.merge(12, BASE)
        self.assertFalse(
            any(c.args[0].endswith("/merge") for c in self.api.call_args_list)
        )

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
                tack.merge(12, BASE)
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
            tack.merge(12, BASE)
        reviews.append({"state": "APPROVED", "user": {"id": 1}})
        tack.merge(12, BASE)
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
        self.publisher["head_sha"] = "d" * 40  # previous main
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

    def test_forged_pr_marker_without_a_receipt_cannot_be_refreshed(self):
        self.routes["pulls?state=open&base=main&per_page=100"] = [[self.pr]]
        self.routes[f"actions/runs/230/artifacts?name={RECEIPT}"] = {"artifacts": []}
        with patch.object(tack, "push") as push, self.assertRaisesRegex(
            ValueError, "receipt"
        ):
            tack.publish("all", BASE, 300, 1)
        push.assert_not_called()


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
