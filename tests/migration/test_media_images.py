import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "images", ROOT / "scripts/media_images.py"
)
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)


class MediaImagesTests(unittest.TestCase):
    def setUp(self):
        self.pins = json.loads((ROOT / images.MANIFEST).read_text())
        self.owners = json.loads((ROOT / images.COVERAGE).read_text())["containers"]

    def test_every_track_has_one_owner_and_a_deployable_pin(self):
        images.validate(self.pins, self.owners)
        with self.assertRaises(ValueError):
            images.validate(self.pins, self.owners | {"stash": "tack-images"})
        with self.assertRaises(ValueError):
            images.validate(
                self.pins | {"stash": "changed"}, self.owners, self.pins, publisher=True
            )

    def test_no_tag_only_repository_swaps_major_upgrades_or_platform_changes(self):
        for name, tag in (
            ("ryot", "latest"),
            ("ryot", "v11.0.1"),
            ("tracearr", "3.4.1-beta"),
            ("kometa", "v3.0.0"),
            ("tracearr-db", "pg18.5-ts2.29.2"),
            ("tracearr-db", "pg19.1-ts2.29.1"),
            ("tracearr-redis", "8.13.0-alpine3.23"),
            ("ryot-db", "18.8-alpine3.25"),
        ):
            with self.subTest(name=name, tag=tag), self.assertRaises(ValueError):
                images.version(name, tag)
        for pin in (
            "ghcr.io/ignisda/ryot:v10.9.1",
            self.pins["ryot"].replace("ghcr.io", "example.net"),
        ):
            with self.assertRaises(ValueError):
                images.parse("ryot", pin)
        data = {"Os": "linux", "Architecture": "amd64", "Digest": "sha256:" + "a" * 64}
        for invalid in (
            {"Architecture": "arm64"},
            {"Os": "windows"},
            {"Digest": "bad"},
            {"Env": ["PG_VERSION=17.1"]},
        ):
            with patch.object(
                images, "registry", return_value=data | invalid
            ), self.assertRaises(ValueError):
                images.resolve("ryot-db", "18.7-alpine3.24")

    def test_discovery_uses_numeric_stable_tags_and_rejects_rollback(self):
        repo = "ghcr.io/ignisda/ryot"
        digest = "sha256:" + "b" * 64
        pins = {"ryot": repo + ":v10.9.1@" + digest}

        def registry(command, reference):
            if command == "list-tags":
                return {
                    "Tags": ["latest", "v10.9.1", "v10.10.1", "v11.0.0", "v10.10.2-rc1"]
                }
            self.assertEqual(reference, repo + ":v10.10.1")
            return {"Digest": digest, "Os": "linux", "Architecture": "amd64"}

        with patch.dict(
            images.TRACKS, {"ryot": images.TRACKS["ryot"]}, clear=True
        ), patch.object(images, "registry", side_effect=registry):
            updated = images.refresh(pins)
            self.assertEqual(updated["ryot"], repo + ":v10.10.1@" + digest)
            with self.assertRaisesRegex(ValueError, "downgrade"):
                images.refresh({"ryot": repo + ":v10.10.3@" + digest})
            with self.assertRaisesRegex(ValueError, "downgrade"):
                images.validate(pins, {"ryot": "tack-images"}, updated)

    def test_ci_checks_only_changed_releases_and_rejects_digest_mismatch(self):
        with patch.object(images, "resolve", return_value="wrong") as resolve:
            images.validate(self.pins, self.owners, self.pins, verify=True)
            resolve.assert_not_called()
            prior = {
                **self.pins,
                "ryot": self.pins["ryot"].split("@")[0] + "@sha256:" + "a" * 64,
            }
            with self.assertRaisesRegex(ValueError, "registry"):
                images.validate(self.pins, self.owners, prior, verify=True)
            resolve.assert_called_once()


class TackWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.load(
            (ROOT / ".github/workflows/tack.yml").read_text(), Loader=yaml.BaseLoader
        )
        self.jobs = self.workflow["jobs"]
        self.merger = yaml.load(
            (ROOT / ".github/workflows/tack-merge.yml").read_text(),
            Loader=yaml.BaseLoader,
        )

    def commands(self, job):
        return "\n".join(step.get("run", "") for step in self.jobs[job]["steps"])

    def test_daily_combined_update_resolves_even_with_a_pending_pr(self):
        events = self.workflow["on"]
        self.assertEqual(events["schedule"], [{"cron": "15 11 * * *"}])
        self.assertEqual(
            events["workflow_dispatch"]["inputs"]["batch"]["default"], "all"
        )
        self.assertIn("inputs.batch || 'all'", self.workflow["env"]["TACK_BATCH"])
        resolver = self.jobs["resolve"]
        self.assertEqual(resolver["permissions"], {"contents": "read"})
        self.assertIn("github.ref == 'refs/heads/main'", resolver["if"])
        self.assertNotIn("pending", [step.get("id") for step in resolver["steps"]])
        for script in ("tack_inputs.py update", "direct_media.py update"):
            step = next(s for s in resolver["steps"] if script in s.get("run", ""))
            self.assertIn("nixpkgs#tack", step["run"])
            self.assertIn("env -u GH_TOKEN -u GITHUB_TOKEN nix shell", step["run"])
            self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")
        self.assertIn("scripts/media_versions.py", self.commands("resolve"))
        publish = self.commands("publish")
        self.assertIn("media_images.py publish --base HEAD", publish)
        self.assertIn("python3 scripts/tack_pr.py publish", publish)

    def test_only_combined_updates_issue_merge_receipts(self):
        self.assertEqual(set(self.jobs), {"resolve", "publish"})
        publisher = self.jobs["publish"]
        self.assertEqual(publisher["permissions"]["actions"], "read")
        receipt = publisher["steps"][-1]
        self.assertEqual(receipt["if"], "env.TACK_BATCH == 'all'")
        self.assertTrue(receipt["uses"].startswith("actions/upload-artifact@"))
        self.assertEqual(
            receipt["with"]["name"],
            "tack-pr-${{ steps.pr.outputs.number }}-${{ steps.pr.outputs.head }}",
        )
        self.assertEqual(receipt["with"]["if-no-files-found"], "error")

    def test_optional_federated_publisher_uses_one_identity_for_push_and_pr(self):
        job = self.jobs["publish"]
        self.assertEqual(job["permissions"]["id-token"], "write")
        self.assertEqual(job["steps"][0]["with"]["persist-credentials"], "false")
        app, publish = job["steps"][-3:-1]
        self.assertEqual(app["if"], "vars.TACK_APP_CLIENT_ID != ''")
        self.assertRegex(app["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")
        self.assertEqual(
            app["with"],
            {
                "client-id": "${{ vars.TACK_APP_CLIENT_ID }}",
                "permission-contents": "write",
                "permission-pull-requests": "write",
            },
        )
        self.assertEqual(
            publish["env"]["GH_TOKEN"], "${{ steps.app.outputs.token || github.token }}"
        )
        self.assertIn('test "$ACTUAL_SLUG" = "$TACK_APP_SLUG"', publish["run"])
        self.assertIn("gh auth git-credential", publish["run"])
        merge = self.merger["jobs"]["merge"]["steps"][-1]
        self.assertEqual(merge["env"]["TACK_APP_SLUG"], publish["env"]["TACK_APP_SLUG"])
        self.assertEqual(merge["env"]["GH_TOKEN"], "${{ github.token }}")

    def test_tack_prs_request_full_ci_in_both_planning_stages(self):
        ci = yaml.load(
            (ROOT / ".github/workflows/ci.yml").read_text(), Loader=yaml.BaseLoader
        )
        full = ci["env"]["CI_FULL"]
        self.assertIn("inputs.full", full)
        self.assertIn("github.event_name == 'pull_request'", full)
        self.assertIn(
            "github.event.pull_request.head.repo.full_name == github.repository", full
        )
        self.assertIn("startsWith(github.head_ref, 'automated/tack-')", full)
        for job in ("prepare", "graph"):
            steps = ci["jobs"][job]["steps"]
            self.assertTrue(any('"$CI_FULL"' in s.get("run", "") for s in steps))
            self.assertFalse(any("CI_FULL" in s.get("env", {}) for s in steps))

    def test_merge_only_follows_successful_same_repo_pr_ci(self):
        self.assertEqual(
            self.merger["on"],
            {
                "workflow_run": {
                    "workflows": ["CI"],
                    "types": ["completed"],
                },
                "schedule": [{"cron": "7,37 * * * *"}],
                "workflow_dispatch": "",
            },
        )
        merge = self.merger["jobs"]["merge"]
        self.assertEqual(
            self.merger["concurrency"],
            {"group": "tack-merge", "cancel-in-progress": "false"},
        )
        for guard in (
            "github.ref == 'refs/heads/main'",
            "github.event_name == 'schedule'",
            "github.event_name == 'workflow_dispatch'",
            "startsWith(github.event.workflow_run.head_branch, 'automated/tack-all-')",
            "github.event.workflow_run.head_repository.full_name == github.repository",
            "github.event.workflow_run.event == 'pull_request'",
            "github.event.workflow_run.conclusion == 'success'",
        ):
            self.assertIn(guard, merge["if"])
        self.assertEqual(len(merge["steps"]), 2)
        step = merge["steps"][-1]
        self.assertEqual(step["env"]["TACK_CI"], "${{ github.event.workflow_run.id }}")
        self.assertEqual(step["run"], "python3 scripts/tack_pr.py merge")

    def test_merge_uses_the_trusted_workflow_commit_and_minimal_permissions(self):
        merge = self.merger["jobs"]["merge"]
        self.assertEqual(
            merge["permissions"],
            {
                "contents": "write",
                "pull-requests": "read",
                "checks": "read",
                "statuses": "read",
                "actions": "read",
            },
        )
        (checkout,) = [
            step["with"]
            for step in merge["steps"]
            if step.get("uses", "").startswith("actions/checkout@")
        ]
        self.assertEqual(checkout["ref"], "${{ github.sha }}")
        self.assertEqual(checkout["persist-credentials"], "false")
