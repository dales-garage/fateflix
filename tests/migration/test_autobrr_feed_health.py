import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "feed_health",
    Path(__file__).resolve().parents[2] / "scripts/autobrr-feed-health.py",
)
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)


class AutobrrFeedHealthTests(unittest.TestCase):
    def test_freshness_uses_each_feed_interval(self):
        metrics = """
autobrr_feed_last_run_timestamp_seconds{feed="Fast"} 4e3
autobrr_feed_next_run_timestamp_seconds{feed="Fast"} 5800
autobrr_feed_last_run_timestamp_seconds{feed="Slow"} 4e3
autobrr_feed_next_run_timestamp_seconds{feed="Slow"} 5800
"""
        self.assertEqual(
            health.feed_problems(metrics, {"Fast": 15, "Slow": 30}, 7000),
            ["Fast: last successful poll outside its freshness window"],
        )

    def test_disabled_missing_and_never_polled_feeds_are_reported(self):
        metrics = """
autobrr_feed_last_run_timestamp_seconds{feed="Disabled"} 6500
autobrr_feed_next_run_timestamp_seconds{feed="New"} 8000
"""
        self.assertEqual(
            health.feed_problems(
                metrics, {"Disabled": 15, "Missing": 15, "New": 30}, 7000
            ),
            [
                "Disabled: no scheduled poll",
                "Missing: no scheduled poll",
                "New: no successful poll",
            ],
        )

    def test_invalid_timestamps_fail_closed(self):
        metrics = 'autobrr_feed_last_run_timestamp_seconds{feed="Broken"} NaN'
        with self.assertRaisesRegex(ValueError, "Invalid feed timestamp"):
            health.feed_problems(metrics, {"Broken": 30}, 7000)

    def test_startup_grace_only_covers_recently_successful_feeds(self):
        metrics = """
process_start_time_seconds 6990
autobrr_feed_last_run_timestamp_seconds{feed="Recent"} 6700
autobrr_feed_last_run_timestamp_seconds{feed="Idle"} 1000
"""
        self.assertEqual(
            health.feed_problems(metrics, {"Recent": 15, "Idle": 30}, 7000),
            ["Idle: no scheduled poll"],
        )
        self.assertEqual(
            health.feed_problems(metrics, {"Recent": 15}, 7110),
            ["Recent: no scheduled poll"],
        )
