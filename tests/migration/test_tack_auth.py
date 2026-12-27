from contextlib import chdir
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import yaml

from scripts import direct_media, tack_inputs

ROOT = Path(__file__).resolve().parents[2]
RUNNER = {
    "GITHUB_ACTIONS": "true",
    "GH_TOKEN": "runner-read-only",
    "GITHUB_TOKEN": "unexpected-higher-priority-token",
    "PLEX_PASS_TOKEN": "unrelated",
    "NIX_CONFIG": "max-jobs = 1",
}


class TackAuthTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, RUNNER, clear=True))
        self.enterContext(chdir(self.enterContext(tempfile.TemporaryDirectory())))
        for path in (
            tack_inputs.FLAKE,
            tack_inputs.PINS,
            tack_inputs.LOCK,
            direct_media.PINS,
            direct_media.LOCK,
            direct_media.DEPS,
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, path)

    def check_children(self, run, git):
        commands = run.call_args_list + git.call_args_list
        self.assertEqual(sum(c.args[0][0] == "tack" for c in commands), 1)
        for call in commands:
            argv = call.args[0]
            env = call.kwargs["env"]
            self.assertEqual(env["NIX_CONFIG"], RUNNER["NIX_CONFIG"])
            self.assertNotIn("GITHUB_TOKEN", env)
            self.assertNotIn("PLEX_PASS_TOKEN", env)
            self.assertNotIn(RUNNER["GH_TOKEN"], str(argv))
            if argv[0] == "tack":
                self.assertEqual(env["GH_TOKEN"], RUNNER["GH_TOKEN"])
                self.assertNotEqual(call.kwargs["cwd"], Path.cwd())
            else:
                self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(dict(os.environ), RUNNER)

    def test_input_token_does_not_reach_git_images_artifacts_or_nix(self):
        with (
            patch("sys.argv", ["tack_inputs.py", "update", "--batch", "all"]),
            patch.object(
                subprocess, "check_output", side_effect=[b"", b"M images"]
            ) as git,
            patch.object(subprocess, "run") as run,
        ):
            tack_inputs.main()
        self.check_children(run, git)
        self.assertEqual(
            [c.args[0][0] for c in run.call_args_list],
            ["python3", "tack", "python3", "nix"],
        )

    def test_native_token_does_not_reach_git_or_homepage(self):
        with (
            patch("sys.argv", ["direct_media.py", "update", "--base", "HEAD"]),
            patch.object(
                subprocess,
                "check_output",
                side_effect=[str(direct_media.LOCK), direct_media.LOCK.read_bytes()],
            ) as git,
            patch.object(subprocess, "run") as run,
            patch.object(direct_media, "verify") as verify,
        ):
            direct_media.main()
        self.check_children(run, git)
        verify.assert_called_once_with(
            json.loads(direct_media.LOCK.read_text()), latest=True
        )
        self.assertEqual(run.call_args_list[-1].args[0][-1], "--check")

    def test_runner_missing_read_only_token_does_not_fall_back(self):
        del os.environ["GH_TOKEN"]
        with self.assertRaisesRegex(RuntimeError, "GH_TOKEN"):
            tack_inputs.resolver_env()

    def test_local_input_updates_keep_optional_tack_credentials(self):
        del os.environ["GITHUB_ACTIONS"]
        env = tack_inputs.resolver_env()
        for key in ("GITHUB_TOKEN", "GH_TOKEN"):
            self.assertEqual(env[key], RUNNER[key])
            del os.environ[key]
        self.assertEqual(
            tack_inputs.resolver_env(), {"NIX_CONFIG": RUNNER["NIX_CONFIG"]}
        )

    def test_local_native_update_preserves_anonymous_resolver(self):
        del os.environ["GITHUB_ACTIONS"]
        with (
            patch("sys.argv", ["direct_media.py", "update"]),
            patch.object(subprocess, "run") as run,
            patch.object(direct_media, "verify"),
        ):
            direct_media.main()
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"], {"NIX_CONFIG": RUNNER["NIX_CONFIG"]})

    def test_actions_supplies_read_only_token_at_both_resolution_steps(self):
        workflow = yaml.load(
            (ROOT / ".github/workflows/tack.yml").read_text(), Loader=yaml.BaseLoader
        )
        job = workflow["jobs"]["resolve"]
        self.assertEqual(set(job["permissions"].values()), {"read"})
        for script in ("tack_inputs", "direct_media"):
            step = next(
                s
                for s in job["steps"]
                if f"scripts/{script}.py update" in s.get("run", "")
            )
            self.assertEqual(step["env"]["GH_TOKEN"], "${{ github.token }}")
