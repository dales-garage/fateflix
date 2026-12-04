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
    @staticmethod
    def file(identifier, name, resolution, score):
        return {
            "quality": {
                "quality": {"id": identifier, "name": name, "resolution": resolution}
            },
            "customFormatScore": score,
        }

    def test_never_trades_score_resolution_or_remux_for_a_higher_tier(self):
        bluray = self.file(7, "Bluray-1080p", 1080, 2000)
        web = self.file(15, "WEBRip-1080p", 1080, 1000)
        four_k = self.file(19, "Bluray-2160p", 2160, 0)
        remux = self.file(20, "Remux-1080p", 1080, -8999)
        ranks = {7: (1, True), 15: (2, True), 19: (0, True), 20: (0, True)}
        self.assertFalse(upgrade.improves_file(bluray, web, ranks))
        self.assertFalse(upgrade.improves_file(four_k, bluray, ranks))
        self.assertFalse(upgrade.improves_file(remux, bluray, ranks))
        self.assertFalse(upgrade.improves_file(bluray, bluray, ranks))
        self.assertFalse(
            upgrade.improves_file(bluray, {**bluray, "customFormatScore": None}, ranks)
        )
        self.assertTrue(
            upgrade.improves_file(bluray, {**web, "customFormatScore": 2001}, ranks)
        )

    def test_checked_search_requires_an_independent_title_match(self):
        current = {**self.file(7, "Bluray-1080p", 1080, 1000), "seriesId": 10}
        profile = {
            "items": [{"quality": current["quality"]["quality"], "allowed": True}]
        }
        release = {
            **current,
            "approved": True,
            "downloadAllowed": True,
            "temporarilyRejected": False,
            "rejected": False,
            "episodeRequested": True,
            "fullSeason": False,
            "mappedEpisodeInfo": [{"id": 42}],
            "indexerId": 1,
            "customFormatScore": 2000,
            "guid": "bad",
            "title": "Wrong series",
        }
        good = {**release, "guid": "good", "title": "Correct series"}

        def call(endpoint, **params):
            if endpoint == "/release":
                return [
                    {
                        **good,
                        "guid": "other-indexer",
                        "indexerId": 2,
                        "title": "Blocked Release",
                    },
                    {**release, "fullSeason": True},
                    release,
                    {**good, "title": "Score only from indexer metadata"},
                    good,
                ]
            if endpoint == "/blocklist":
                self.assertEqual(params, {"page": 1, "pageSize": 100, "seriesIds": 10})
                return {
                    "records": [{"sourceTitle": "blocked release"}],
                    "totalRecords": 1,
                }
            self.assertEqual(endpoint, "/parse")
            self.assertNotEqual(params["title"], "Blocked Release")
            episode = 43 if params["title"] == "Wrong series" else 42
            score = (
                1000 if params["title"] == "Score only from indexer metadata" else 2000
            )
            return {
                "episodes": [{"id": episode}],
                "customFormatScore": score,
                "parsedEpisodeInfo": {"quality": current["quality"]},
            }

        self.assertEqual(
            upgrade.checked_search(call, "sonarr", 42, current, profile, {1, 2}), good
        )
        self.assertFalse(
            upgrade.matches_target(
                {"mappedMovieId": 43, "movieRequested": True}, "radarr", 42
            )
        )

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

        def lose_response(endpoint, **params):
            if endpoint == "/indexer":
                return [
                    {
                        "id": 5,
                        "enableAutomaticSearch": True,
                        "enableInteractiveSearch": True,
                    }
                ]
            commands.append((endpoint, params))
            raise TimeoutError

        with (
            patch.object(upgrade, "api", return_value=lose_response),
            patch.object(upgrade, "guard_downloads", return_value=None),
            patch.object(upgrade, "find_candidate", return_value=(42, 0)),
            patch.object(upgrade, "current_file", return_value=({}, {})),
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
        self.assertEqual(commands, [("/release", {"timeout": 90, "episodeId": 42})])

    def test_grab_rechecks_file_and_passes_only_the_selected_release(self):
        for changed in (False, True):
            with self.subTest(changed=changed):
                self.check_grab(changed)

    def check_grab(self, changed):
        state = sqlite3.connect(":memory:")
        self.addCleanup(state.close)
        state.executescript("""
            CREATE TABLE attempts (instance TEXT, item INTEGER, time INTEGER);
            CREATE TABLE scans (instance TEXT PRIMARY KEY, cursor INTEGER, visits INTEGER, last INTEGER);
        """)
        instance = {"type": "radarr", "port": 7879, "dailyLimit": 10}
        config = {
            "dailyLimit": 50,
            "prowlarrPort": 9696,
            "sabnzbdPort": 8080,
            "instances": {"radarr": instance},
        }
        current = ({"id": 5, "customFormatScore": 1000}, {"id": 1})
        later = (
            ({"id": 6, "customFormatScore": 2000}, {"id": 1}) if changed else current
        )
        release = {"guid": "exact", "indexerId": 6, "customFormatScore": 1500}
        sent = []

        def call(endpoint, **params):
            if endpoint == "/indexer":
                return [
                    {
                        "id": 6,
                        "enableAutomaticSearch": True,
                        "enableInteractiveSearch": True,
                    }
                ]
            if endpoint == "/queue":
                return {"records": [], "totalRecords": 0}
            sent.append((endpoint, params))
            return {}

        with (
            patch.object(upgrade, "api", return_value=call),
            patch.object(upgrade, "guard_downloads", return_value=None),
            patch.object(upgrade, "find_candidate", return_value=(42, 0)),
            patch.object(upgrade, "current_file", side_effect=[current, later]),
            patch.object(upgrade, "checked_search", return_value=release),
        ):
            result = upgrade.run(state, config, {"indexers": {}}, False)
        if changed:
            self.assertIn("changed during search", result)
            self.assertEqual(sent, [])
        else:
            self.assertIn("grabbed verified upgrade", result)
            self.assertEqual(
                sent, [("/release", {"data": {"guid": "exact", "indexerId": 6}})]
            )


if __name__ == "__main__":
    unittest.main()
