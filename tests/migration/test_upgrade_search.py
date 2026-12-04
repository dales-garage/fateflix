import importlib.util
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "upgrade_search", ROOT / "scripts/nixflix-upgrade-search.py"
)
upgrade = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upgrade)


class UpgradeSearchTests(unittest.TestCase):
    def test_score_based_upgrade_and_eligibility(self):
        record = {"monitored": True, "hasFile": True}
        profile = {"upgradeAllowed": True, "cutoffFormatScore": 3500}
        self.assertTrue(upgrade.eligible(record, profile, {"customFormatScore": 1000}))
        self.assertFalse(upgrade.eligible(record, profile, {"customFormatScore": 3500}))
        self.assertFalse(
            upgrade.eligible(
                {**record, "hasFile": False}, profile, {"qualityCutoffNotMet": True}
            )
        )
        self.assertFalse(upgrade.eligible(record, {}, {"qualityCutoffNotMet": True}))

    def test_quota_includes_rss_and_grab_reserve(self):
        queue = {
            "paused": False,
            "status": "Idle",
            "noofslots_total": 0,
            "diskspace1": "100",
            "diskspace2": "100",
        }
        stats = {
            "indexerName": "test",
            "numberOfQueries": 100,
            "numberOfRssQueries": 50,
            "numberOfGrabs": 0,
        }

        def prowlarr(endpoint, **_):
            return [] if endpoint == "/indexerstatus" else {"indexers": [stats]}

        self.assertIn(
            "quota",
            upgrade.guard_downloads(
                {"test": {"queries": 200, "grabs": 90}},
                prowlarr,
                lambda *_a, **_k: {"queue": queue},
                0,
            ),
        )

    def test_preview_and_lost_response_do_not_repeat_a_search(self):
        state = sqlite3.connect(":memory:")
        self.addCleanup(state.close)
        state.executescript("""
            CREATE TABLE attempts (instance TEXT, item INTEGER, time INTEGER);
            CREATE TABLE scans (instance TEXT PRIMARY KEY, cursor INTEGER, visits INTEGER, last INTEGER);
        """)
        config = {
            "instances": {"sonarr": {"type": "sonarr", "port": 8990, "dailyLimit": 20}},
            "dailyLimit": 50,
            "prowlarrPort": 9696,
            "sabnzbdPort": 8080,
        }
        commands = []

        def lose_response(endpoint, *, data):
            commands.append((endpoint, data))
            raise TimeoutError

        with (
            patch.object(upgrade, "api", return_value=lose_response),
            patch.object(upgrade, "guard_downloads", return_value=None),
            patch.object(upgrade, "find_candidate", return_value=(42, 0)),
        ):
            self.assertIn(
                "preview only", upgrade.run(state, config, {"indexers": {}}, True)
            )
            self.assertEqual(commands, [])
            self.assertEqual(
                state.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0
            )
            with self.assertRaises(TimeoutError):
                upgrade.run(state, config, {"indexers": {}}, False)
            self.assertEqual(
                upgrade.run(state, config, {"indexers": {}}, False),
                "Waiting between searches",
            )
        self.assertEqual(
            commands, [("/command", {"name": "EpisodeSearch", "episodeIds": [42]})]
        )


if __name__ == "__main__":
    unittest.main()
