import contextlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("updates", ROOT / "scripts/update-pr.py")
updates = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updates)

REPO = "dales-garage/fateflix"
PREFIX = "automated/extra-dependencies"
BASE = "a" * 40
IMAGE = "capabilities/monitoring/notifications.nix"


class SupplementalPublisherTests(unittest.TestCase):
    def test_only_an_open_pr_for_this_updater_blocks_discovery(self):
        with patch.object(updates, "run") as run:
            run.return_value.stdout = "renovate/ci-tooling\nautomated/tack-system-24\n"
            self.assertFalse(updates.pending(REPO, PREFIX))
            self.assertIn("--paginate", run.call_args.args)
            self.assertIn("state=open&base=main", run.call_args.args[3])
            self.assertIn(
                ".head.repo.full_name == .base.repo.full_name", run.call_args.args[-1]
            )
            for name in (PREFIX, PREFIX + "-42-1"):
                run.return_value.stdout += name + "\n"
                self.assertTrue(updates.pending(REPO, PREFIX))
                run.return_value.stdout = ""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in (
            "scripts/dependency-coverage.json",
            IMAGE,
            "pkgs/plex-pass/sources.json",
        ):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, self.root / name)
        self.original = (ROOT / IMAGE).read_text()
        self.updated = updates_image(self.original)
        self.payload = {"base": BASE, "files": {IMAGE: self.updated}}
        self.path = self.root / "update.json"
        self.path.write_text(json.dumps(self.payload))
        modules = patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path])
        modules.start()
        self.addCleanup(modules.stop)

    def test_stale_or_unexpected_artifacts_do_not_modify_checkout(self):
        for invalid in (
            {"base": "b" * 40},
            {"files": {"../workflow.yml": "bad"}},
            {"files": {IMAGE: self.updated + "\n# changed outside the digest\n"}},
            {"files": {IMAGE: self.updated, "pkgs/plex-pass/sources.json": "{}"}},
        ):
            with self.assertRaises((ValueError, RuntimeError)):
                updates.apply_supplemental(self.payload | invalid, BASE, self.root)
            self.assertEqual((self.root / IMAGE).read_text(), self.original)

    def test_publisher_uses_unique_branch_and_dispatches_full_ci_on_that_branch(self):
        branch = PREFIX + "-123-2"
        env = {
            "GITHUB_REPOSITORY": REPO,
            "GITHUB_RUN_ID": "123",
            "GITHUB_RUN_ATTEMPT": "2",
        }
        with (
            contextlib.chdir(self.root),
            patch.dict(os.environ, env),
            patch.object(
                sys,
                "argv",
                ["update-pr.py", "extra-dependencies", "--publish", str(self.path)],
            ),
            patch.object(updates, "pending", return_value=False),
            patch.object(updates, "changed_files", side_effect=[[], [IMAGE]]),
            patch.object(updates, "run") as run,
        ):
            run.return_value.stdout = BASE
            updates.main()
        self.assertEqual((self.root / IMAGE).read_text(), self.updated)
        calls = [c.args for c in run.call_args_list]
        self.assertFalse(any(c[0] == "nix" or "--force" in c for c in calls))
        self.assertIn(("git", "push", "origin", "HEAD:refs/heads/" + branch), calls)
        self.assertEqual(calls[-2][:3], ("gh", "pr", "create"))
        self.assertIn(branch, calls[-2])
        self.assertEqual(
            calls[-1],
            (
                "gh",
                "workflow",
                "run",
                "ci.yml",
                "--repo",
                REPO,
                "--ref",
                branch,
                "-f",
                "full=true",
            ),
        )

    def test_discovery_never_pushes_and_skips_empty_artifacts(self):
        for paths in ([], [IMAGE]):
            self.path.unlink(missing_ok=True)
            with (
                contextlib.chdir(self.root),
                patch.dict(
                    os.environ, {"GITHUB_REPOSITORY": REPO, "GH_TOKEN": "canary"}
                ),
                patch.object(
                    sys,
                    "argv",
                    ["update-pr.py", "extra-dependencies", "--prepare", str(self.path)],
                ),
                patch.object(updates, "pending", return_value=False),
                patch.object(updates, "changed_files", return_value=[]),
                patch.object(updates, "formatted_changes", return_value=paths),
                patch.object(updates, "run") as run,
            ):
                run.return_value.stdout = BASE
                updates.main()
                self.assertNotIn("GH_TOKEN", os.environ)
            self.assertEqual(
                [c.args[:2] for c in run.call_args_list],
                [("git", "rev-parse"), ("nix", "develop")],
            )
            self.assertEqual(self.path.exists(), bool(paths))
            if paths:
                self.assertEqual(
                    json.loads(self.path.read_text()),
                    {"base": BASE, "files": {IMAGE: self.original}},
                )

    def test_only_trusted_main_discovers_and_publisher_has_no_plex_token(self):
        jobs = yaml.load(
            (ROOT / ".github/workflows/update-packages.yml").read_text(),
            Loader=yaml.BaseLoader,
        )["jobs"]
        discovery = jobs["extra-dependencies"]
        publish = jobs["publish-supplemental"]
        self.assertIn("github.ref == 'refs/heads/main'", discovery["if"])
        self.assertEqual(set(discovery["permissions"].values()), {"read"})
        self.assertEqual(discovery["steps"][0]["with"]["persist-credentials"], "false")
        self.assertEqual(publish["needs"], "extra-dependencies")
        self.assertEqual(publish["steps"][0]["with"]["ref"], "main")
        self.assertIn("--publish", publish["steps"][-1]["run"])
        self.assertNotIn("PLEX_PASS_TOKEN", str(publish))


def updates_image(text):
    import re

    return re.sub("sha256:[0-9a-f]{64}", "sha256:" + "f" * 64, text, count=1)


if __name__ == "__main__":
    unittest.main()
