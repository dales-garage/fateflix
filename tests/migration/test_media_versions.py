import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "media_versions", ROOT / "scripts/media_versions.py"
)
media = importlib.util.module_from_spec(spec)
spec.loader.exec_module(media)


class MediaVersionTests(unittest.TestCase):
    def test_numeric_and_four_part_versions(self):
        self.assertEqual(media.version("v3.1.6.5079"), "3.1.6.5079")
        self.assertEqual(media.status("1.10", "1.10.0"), "Current")
        self.assertEqual(media.status("3.1.6.9", "3.1.6.10"), "**Review update**")
        self.assertEqual(media.status("2.10.0", "2.9.1"), "Ahead of stable")
        self.assertEqual(media.status(None, "1.0"), "Review missing version")

    @patch.object(subprocess, "check_output")
    def test_rejects_nonstable_or_malformed_releases(self, run):
        for change in (
            {"draft": True},
            {"prerelease": True},
            {"tag_name": "v1.0.0-rc1"},
            {"tag_name": "1.0|\n# untrusted"},
            {"tag_name": 4},
        ):
            release = {"draft": False, "prerelease": False, "tag_name": "v1.0"}
            run.return_value = json.dumps(release | change)
            self.assertIsNone(media.latest("example/test"))

    @patch.dict(os.environ, GH_TOKEN="private-token")
    @patch.object(subprocess, "check_output")
    @patch("sys.stdout", new_callable=io.StringIO)
    def test_single_eval_and_partial_feed_outage(self, output, run):
        run.side_effect = [
            '{"SABnzbd":"4.2.0","Komga":"1.0.1"}',
            subprocess.TimeoutExpired("private-token", 15),
            '{"draft":false,"prerelease":false,"tag_name":"v4.3.0"}',
        ]
        with patch.object(
            media, "APPS", {k: media.APPS[k] for k in ("Komga", "SABnzbd")}
        ):
            media.main()
        self.assertEqual(run.call_count, 3)
        evaluation = run.call_args_list[0]
        command = evaluation.args[0]
        self.assertEqual(command[:3], ["nix", "eval", "--json"])
        self.assertIn("host.pkgs.komga.version", command[-1])
        self.assertIn("nixflix.usenetClients.sabnzbd.package.version", command[-1])
        self.assertNotIn("GH_TOKEN", evaluation.kwargs["env"])
        self.assertEqual(
            run.call_args.args[0],
            ["gh", "api", "repos/sabnzbd/sabnzbd/releases/latest"],
        )
        self.assertNotIn("private-token", output.getvalue())
        self.assertIn("1.0.1 | — | Review missing version", output.getvalue())
        self.assertIn("4.2.0 | 4.3.0 | **Review update**", output.getvalue())
