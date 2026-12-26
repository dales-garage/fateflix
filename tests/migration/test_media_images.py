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

    def test_one_weekly_review_and_read_only_resolution(self):
        workflow = yaml.load(
            (ROOT / ".github/workflows/tack.yml").read_text(), Loader=yaml.BaseLoader
        )
        self.assertEqual(len(workflow["on"]["schedule"]), 1)
        self.assertEqual(
            workflow["on"]["workflow_dispatch"]["inputs"]["batch"]["default"], "all"
        )
        resolver = workflow["jobs"]["resolve"]
        self.assertNotIn("write", resolver["permissions"].values())
        steps = "\n".join(s.get("run", "") for s in resolver["steps"])
        self.assertIn("scripts/tack_inputs.py update", steps)
        self.assertIn("scripts/media_versions.py", steps)
        self.assertIn("automated/tack-", steps)
        publish = workflow["jobs"]["publish"]["steps"][-1]["run"]
        self.assertIn("media_images.py publish --base HEAD", publish)
        self.assertIn('gh workflow run ci.yml --ref "$branch" -f full=true', publish)
