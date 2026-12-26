import importlib.util
import json
from pathlib import Path
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "tack_inputs", ROOT / "scripts/tack_inputs.py"
)
tack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tack)


class TackInputsTests(unittest.TestCase):
    def setUp(self):
        self.flake = json.loads((ROOT / tack.FLAKE).read_text())
        self.pins = tomllib.loads((ROOT / tack.PINS).read_text())["inputs"]
        self.lock = json.loads((ROOT / tack.LOCK).read_text())

    def project(self):
        return tack.project(self.flake, self.pins, self.lock)

    def test_all_inputs_match_including_transitive(self):
        self.assertEqual(self.flake, self.project())
        del self.lock["flake-compat"]
        with self.assertRaises(ValueError):
            self.project()

    def test_weekly_run_covers_every_pin_and_manual_batches_can_isolate_the_patched_source(
        self,
    ):
        self.assertEqual(tack.selection("all", []), [])
        self.assertEqual(tack.selection("system", []), ["--exclude=nixflix"])
        self.assertEqual(tack.selection("nixflix", []), ["nixflix"])
        self.assertEqual(tack.selection(None, []), [])
        with self.assertRaises(ValueError):
            tack.selection("system", ["nixflix"])

    def test_only_locked_data_moves(self):
        self.lock["nixpkgs-host"]["rev"] = "a" * 40
        self.lock["nixpkgs-host"]["public"] = True
        projected = self.project()
        self.flake["nodes"]["nixpkgs-host"]["locked"]["rev"] = "a" * 40
        self.assertEqual(projected, self.flake)

    def test_no_source_channel_or_policy_substitution(self):
        for name, key, value in (
            ("den", "repo", "other"),
            ("trash-guides", "rev", "b" * 40),
            ("recyclarr-templates", "rev", "b" * 40),
            ("nixflix", "narHash", "invalid"),
        ):
            with self.subTest(name=name):
                old = self.lock[name][key]
                self.lock[name][key] = value
                with self.assertRaises(ValueError):
                    self.project()
                self.lock[name][key] = old
        self.pins["nixpkgs-host"]["url"] = self.lock["$declared"]["nixpkgs-host"] = (
            "github:NixOS/nixpkgs/master"
        )
        with self.assertRaises(ValueError):
            self.project()
