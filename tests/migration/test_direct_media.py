import base64
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
import tomllib
import unittest
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "direct_media", ROOT / "scripts/direct_media.py"
)
media = importlib.util.module_from_spec(spec)
spec.loader.exec_module(media)


class DirectMediaTests(unittest.TestCase):
    def setUp(self):
        self.pins = tomllib.loads((ROOT / media.PINS).read_text())["inputs"]
        self.lock = json.loads((ROOT / media.LOCK).read_text())

    def test_checked_in_locks_match_the_declarations(self):
        media.validate(self.pins, self.lock)
        media.validate(self.pins, self.lock, deepcopy(self.lock))

    def test_cannot_add_or_drop_a_locked_package(self):
        for key in ("$declared", "recyclarr", "homepage"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                media.validate(
                    self.pins, {k: v for k, v in self.lock.items() if k != key}
                )
        with self.assertRaises(ValueError):
            media.validate(self.pins, self.lock | {"other": self.lock["kavita"]})

    def test_lock_cannot_extend_or_relax_the_file_pin(self):
        for change in (
            {"extra": "unexpected"},
            {"unpack": "tarball"},
            {"version": "1.2.3-beta"},
            {"sha256": "sha256-" + "A" * 43 + "="},
        ):
            candidate = self.lock | {"radarr": self.lock["radarr"] | change}
            with self.subTest(change=change), self.assertRaises(ValueError):
                media.validate(self.pins, candidate)

    def test_rewriting_both_declaration_and_lock_cannot_authorize_a_fork(self):
        pin = self.pins["homepage"]
        pin["tags_from"] = "github:fork/homepage"
        pin["url"] = pin["url"].replace("gethomepage/", "fork/")
        self.lock["$declared"]["homepage"] = pin["url"]
        resolved = self.lock["homepage"]
        resolved["url"] = pin["url"].format(tag=resolved["tag"])
        with self.assertRaises(ValueError):
            media.validate(self.pins, self.lock)

    def test_lock_cannot_substitute_an_asset_or_repository(self):
        for old, new in (("linux-x64", "linux-arm64"), ("Kareadita/", "fork/")):
            candidate = deepcopy(self.lock)
            pin = candidate["kavita"]
            pin["url"] = pin["url"].replace(old, new)
            with self.subTest(change=new), self.assertRaises(ValueError):
                media.validate(self.pins, candidate)
        self.lock["$declared"]["homepage"] = self.pins["tautulli"]["url"]
        with self.assertRaises(ValueError):
            media.validate(self.pins, self.lock)

    def test_rejects_downgrade_and_republished_version(self):
        candidate = deepcopy(self.lock)
        pin = candidate["recyclarr"]
        pin["sha256"] = self.lock["kavita"]["sha256"]
        with self.assertRaises(ValueError):
            media.validate(self.pins, candidate, self.lock)
        parts = pin["version"].split(".")
        version = ".".join(parts[:-1] + [str(int(parts[-1]) + 1)])
        tag = "v" + version
        pin.update(version=version, tag=tag, url=pin["url"].replace(pin["tag"], tag))
        media.validate(self.pins, candidate, self.lock)
        with self.assertRaises(ValueError):
            media.validate(self.pins, self.lock, candidate)

    @staticmethod
    def release(pin):
        release = {
            "tag_name": pin["tag"],
            "draft": False,
            "prerelease": False,
            "assets": [],
        }
        if "/releases/download/" in pin["url"]:
            digest = base64.b64decode(pin["sha256"].removeprefix("sha256-"))
            release["assets"].append(
                {
                    "name": pin["url"].rsplit("/", 1)[1],
                    "state": "uploaded",
                    "browser_download_url": pin["url"],
                    "digest": "sha256:" + digest.hex(),
                }
            )
        return release

    def test_release_must_be_stable_and_match_the_pin(self):
        for name in self.pins:
            pin = self.lock[name]
            release = self.release(pin)
            media.verify_release(name, pin, release)
            for change in (
                {"draft": True},
                {"prerelease": True},
                {"tag_name": "v0.0.0"},
            ):
                with self.subTest(name=name, change=change), self.assertRaises(
                    ValueError
                ):
                    media.verify_release(name, pin, release | change)

    def test_binary_releases_require_the_exact_asset_and_digest(self):
        for name in ("kavita", "recyclarr", "radarr"):
            pin = self.lock[name]
            release = self.release(pin)
            asset = release["assets"][0]
            for assets in (
                [],
                [asset, asset],
                [asset | {"state": "new"}],
                [asset | {"browser_download_url": pin["url"] + ".other"}],
                [asset | {"digest": None}],
                [asset | {"digest": "sha256:" + "0" * 64}],
            ):
                with self.subTest(name=name, assets=assets), self.assertRaises(
                    ValueError
                ):
                    media.verify_release(name, pin, release | {"assets": assets})

    def test_unchanged_releases_do_not_require_network_during_ci(self):
        with patch.object(media, "urlopen") as request:
            media.verify(self.lock, previous=self.lock)
            request.assert_not_called()

    def test_native_workflow_covers_weekly_and_manual_updates(self):
        def workflow(name):
            path = ROOT / ".github/workflows" / (name + ".yml")
            return yaml.load(path.read_text(), Loader=yaml.BaseLoader)

        tack = workflow("tack")
        self.assertIn(
            "native", tack["on"]["workflow_dispatch"]["inputs"]["batch"]["options"]
        )
        steps = tack["jobs"]["resolve"]["steps"]
        resolve = next(
            step for step in steps if "direct_media.py update" in step.get("run", "")
        )
        for batch in ("all", "native"):
            self.assertIn(f"env.TACK_BATCH == '{batch}'", resolve["if"])
        self.assertIn("nixpkgs#tack", resolve["run"])
        for job in ("resolve", "publish"):
            self.assertIn(
                "direct_media.py check --base HEAD",
                tack["jobs"][job]["steps"][-2 if job == "resolve" else -1]["run"],
            )
        checks = workflow("ci")["jobs"]["evaluate"]["steps"]
        self.assertTrue(
            any(
                "direct_media.py verify --base" in step.get("run", "")
                for step in checks
            )
        )
