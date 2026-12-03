import importlib.util
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "prepare_media_app", ROOT / "scripts/prepare-media-app.py"
)
APP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(APP)


class MediaAppCredentials(unittest.TestCase):
    def test_database_credentials_survive_runtime_recreation(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            runtime = state / "runtime"
            runtime.mkdir()
            for name in ("ryot", "tracearr"):
                with self.subTest(name=name):
                    APP.prepare_stack(name, state, runtime)
                    database = runtime / f"{name}-db.env"
                    initial = database.read_text()
                    password = initial.strip().removeprefix("POSTGRES_PASSWORD=")
                    self.assertEqual(len(password), 64)
                    self.assertIn(
                        f":{password}@{name}-db", (runtime / f"{name}.env").read_text()
                    )
                    for path in (database, state / f"{name}.json"):
                        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    database.unlink()
                    APP.prepare_stack(name, state, runtime)
                    self.assertEqual(database.read_text(), initial)

    def test_ryot_registration_requires_a_local_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            env = state / "ryot.env"
            APP.prepare_stack("ryot", state, state)
            self.assertIn("USERS_ALLOW_REGISTRATION=false", env.read_text())
            (state / "ryot-registration").touch()
            APP.prepare_stack("ryot", state, state)
            self.assertIn("USERS_ALLOW_REGISTRATION=true", env.read_text())

    def test_ryot_tmdb_token_goes_only_to_private_app_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            token = state / "ryot-tmdb"
            app_env = state / "ryot.env"
            variable = "MOVIES_AND_SHOWS_TMDB_ACCESS_TOKEN"
            APP.prepare_stack("ryot", state, state, token)
            self.assertNotIn(variable, app_env.read_text())
            token.write_text("header.payload.signature\n")
            APP.prepare_stack("ryot", state, state, token)
            self.assertIn(f"{variable}=header.payload.signature\n", app_env.read_text())
            self.assertEqual(stat.S_IMODE(app_env.stat().st_mode), 0o600)
            self.assertNotIn(variable, (state / "ryot-db.env").read_text())

    def test_kometa_limits_changes_to_configured_libraries(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            (state / "libraries.json").write_text('["Pilot Movies"]')
            plex = state / "preferences"
            plex.write_text('<Preferences PlexOnlineToken="fake-plex-token"/>')
            tmdb = state / "tmdb"
            tmdb.write_text("fake-tmdb-key")
            notifiarr = state / "notifiarr"
            notifiarr.write_text("fake-notifiarr-key")
            args = SimpleNamespace(
                state=state,
                runtime=state,
                plex_preferences=plex,
                plex_url="http://plex.internal",
                tmdb_key=tmdb,
                notifiarr_key=notifiarr,
            )
            APP.prepare_kometa(args)
            path = state / "config.yml"
            config = json.loads(path.read_text())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(config["webhooks"], {"error": ["notifiarr"]})
            self.assertEqual(list(config["libraries"]), ["Pilot Movies"])
            self.assertFalse(config["libraries"]["Pilot Movies"]["remove_overlays"])
            (state / "restore-overlays").touch()
            APP.prepare_kometa(args)
            self.assertTrue(
                json.loads(path.read_text())["libraries"]["Pilot Movies"][
                    "remove_overlays"
                ]
            )
