import contextlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "artifacts", ROOT / "scripts/renovate-artifacts.py"
)
artifacts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(artifacts)


@patch.object(artifacts, "run")
class RouteTests(unittest.TestCase):
    def setUp(self):
        repo = {"full_name": artifacts.REPO}
        bot = {"login": "renovate[bot]"}
        head = {"repo": repo, "ref": "renovate/media+apps", "sha": "a" * 40}
        self.pr = {
            "number": 123,
            "state": "open",
            "user": bot,
            "head": head,
            "base": {"repo": repo, "ref": "main"},
        }
        self.ci = {
            "event": "pull_request",
            "actor": bot,
            "head_repository": repo,
            "head_branch": head["ref"],
            "head_sha": head["sha"],
        }
        self.push = {"ref": "refs/heads/main", "after": "b" * 40}

    def test_manual_and_scheduled_updates_need_no_lookup(self, run):
        for event in ("workflow_dispatch", "schedule"):
            self.assertEqual(artifacts.route(event, {}), "supplemental")
        self.assertEqual(artifacts.route("pull_request", {}), "")
        self.assertEqual(
            artifacts.route("push", self.push | {"ref": "refs/heads/dev"}), ""
        )
        self.assertEqual(artifacts.route("push", self.push | {"after": "invalid"}), "")
        run.assert_not_called()

    def test_push_requires_the_exact_renovate_merge(self, run):
        sha = self.push["after"]
        merged = self.pr | {
            "state": "closed",
            "merged_at": "2026-12-26T00:00:00Z",
            "merge_commit_sha": sha,
        }
        run.return_value = json.dumps([merged])
        self.assertEqual(artifacts.route("push", self.push), "supplemental")
        run.assert_called_once_with(
            "gh", "api", f"repos/{artifacts.REPO}/commits/{sha}/pulls", capture=True
        )
        for change in (
            {"merged_at": None},
            {"merge_commit_sha": "c" * 40},
            {"user": {"login": "other"}},
            {"head": merged["head"] | {"repo": {"full_name": "fork/fateflix"}}},
        ):
            with self.subTest(change=change):
                run.return_value = json.dumps([merged | change])
                self.assertEqual(artifacts.route("push", self.push), "")

    def test_ci_routes_to_the_live_matching_pr(self, run):
        run.return_value = json.dumps([self.pr])
        self.assertEqual(
            artifacts.route("workflow_run", {"workflow_run": self.ci}), "123"
        )
        endpoint = urlsplit(run.call_args.args[2])
        self.assertEqual(endpoint.path, f"repos/{artifacts.REPO}/pulls")
        self.assertEqual(
            parse_qs(endpoint.query),
            {
                "base": ["main"],
                "state": ["open"],
                "head": ["dales-garage:renovate/media+apps"],
            },
        )

    def test_ci_rejects_other_workflow_origins_before_lookup(self, run):
        for change in (
            {"event": "push"},
            {"actor": {"login": "other"}},
            {"head_repository": {"full_name": "fork/fateflix"}},
            {"head_branch": "feature/media"},
        ):
            with self.subTest(change=change):
                payload = {"workflow_run": self.ci | change}
                self.assertEqual(artifacts.route("workflow_run", payload), "")
        run.assert_not_called()

    def test_ci_rechecks_trust_state_and_head_after_the_run(self, run):
        head, base = self.pr["head"], self.pr["base"]
        fork = {"full_name": "fork/fateflix"}
        for change in (
            {"state": "closed"},
            {"user": {"login": "other"}},
            {"head": head | {"sha": "d" * 40}},
            {"head": head | {"ref": "renovate/other"}},
            {"head": head | {"repo": fork}},
            {"head": head | {"repo": None}},
            {"base": base | {"repo": fork}},
            {"base": base | {"ref": "dev"}},
        ):
            with self.subTest(change=change):
                run.return_value = json.dumps([self.pr | change])
                self.assertEqual(
                    artifacts.route("workflow_run", {"workflow_run": self.ci}), ""
                )


class ArtifactTests(unittest.TestCase):
    def baseline(self):
        return {
            "packages": {
                "Notifiarr/notifiarr": "0.9.7",
                "Maintainerr/Maintainerr": "3.31.0",
                "Whisparr/Whisparr": "2.2.0-release.231",
                "caddyserver/replace-response": "master@" + "a" * 40,
            },
            "nixpkgs": {"rev": "old"},
            "containers": {"stash": "old"},
        }

    def test_unchanged_inputs_do_not_run_updaters(self):
        self.assertEqual(artifacts.commands(self.baseline(), self.baseline()), [])

    def test_media_group_uses_exact_version_and_leaves_catalog_to_supplemental(self):
        old, new = self.baseline(), self.baseline()
        new["packages"]["Maintainerr/Maintainerr"] = "3.32.0"
        self.assertEqual(
            artifacts.commands(old, new),
            [
                ["bash", "pkgs/maintainerr/update.sh", "3.32.0"],
            ],
        )

    def test_independent_update_owners_can_merge_fingerprints(self):
        before = self.baseline()
        old = artifacts.fingerprint(before)
        before["containers"]["tracearr"] = "new"
        before["nixpkgs"]["rev"] = "new"
        current = artifacts.fingerprint(before)
        self.assertEqual(old["packages"], current["packages"])
        self.assertEqual(old["containers"]["stash"], current["containers"]["stash"])
        self.assertIn("tracearr", current["containers"])
        self.assertNotEqual(old["nixpkgs"], current["nixpkgs"])

    def test_major_upgrade_does_not_bundle_unrelated_plugin_refresh(self):
        old, new = self.baseline(), self.baseline()
        new["packages"]["Notifiarr/notifiarr"] = "1.0.0"
        self.assertEqual(
            artifacts.commands(old, new),
            [
                ["python3", "pkgs/notifiarr/update.py", "1.0.0"],
            ],
        )

    def test_whisparr_release_updates_use_exact_version(self):
        old, new = self.baseline(), self.baseline()
        new["packages"]["Whisparr/Whisparr"] = "2.2.1-release.240"
        self.assertEqual(
            artifacts.commands(old, new),
            [["python3", "pkgs/whisparr/update.py", "2.2.1-release.240"]],
        )
        for invalid in [
            "2.2.0-release.230",
            "2.2.1-develop.400",
            "3.0.0-release.1",
            "2.2.1-release.240;echo nope",
        ]:
            with self.subTest(version=invalid), self.assertRaises(ValueError):
                artifacts.validate_versions(
                    old["packages"], {**old["packages"], "Whisparr/Whisparr": invalid}
                )
        artifacts.validate_versions(old["packages"], new["packages"])

    def test_every_flake_input_is_fingerprinted(self):
        import contextlib

        with tempfile.TemporaryDirectory() as folder, contextlib.chdir(folder):
            Path(".github").mkdir()
            Path("hosts/nixflix").mkdir(parents=True)
            Path(artifacts.VERSIONS).write_text("{}")
            Path("hosts/nixflix/containers.json").write_text("{}")
            lock = {
                "nodes": {
                    name: {"locked": {"rev": "a" * 40}}
                    for name in ["nixpkgs", "nixpkgs-host", "nixpkgs-media", "comin"]
                }
            }
            Path("flake.lock").write_text(json.dumps(lock))
            before = artifacts.fingerprint(artifacts.inputs())
            for name in lock["nodes"]:
                changed = json.loads(json.dumps(lock))
                changed["nodes"][name]["locked"]["rev"] = "b" * 40
                Path("flake.lock").write_text(json.dumps(changed))
                self.assertNotEqual(
                    before, artifacts.fingerprint(artifacts.inputs()), name
                )

    def test_nixpkgs_refresh_regenerates_caddy_hash_even_with_same_plugin_commit(self):
        old, new = self.baseline(), self.baseline()
        new["nixpkgs"]["rev"] = "new"
        self.assertEqual(
            artifacts.commands(old, new),
            [
                [
                    "bash",
                    "integrations/nixflix/compatibility/caddy/update.sh",
                    "a" * 40,
                    "--force",
                ],
                [
                    "bash",
                    "integrations/nixflix/plugins/navidrome/update.sh",
                ],
            ],
        )

    def test_generate_and_publish_on_an_actual_git_branch(self):
        # Exercise data import, file generation, a fast-forward push and dispatch
        # together; substitute only GitHub metadata and the expensive Nix updater.
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):

            def git(*args):
                return subprocess.check_output(
                    ["git", *args], text=True, stderr=subprocess.DEVNULL
                )

            git("init", "--bare", "remote.git")
            git("init", "-b", "main", "checkout")
            with contextlib.chdir("checkout"):
                git("config", "user.name", "Fixture")
                git("config", "user.email", "fixture@example.invalid")
                git("remote", "add", "origin", "../remote.git")
                baseline = self.baseline()
                files = {
                    artifacts.VERSIONS: json.dumps(baseline["packages"]),
                    "flake.lock": json.dumps(
                        {"nodes": {"nixpkgs": {"locked": {"rev": "a" * 40}}}}
                    ),
                    "hosts/nixflix/containers.json": json.dumps(baseline["containers"]),
                    "pkgs/notifiarr/default.nix": 'version = "0.9.7";',
                    "pkgs/whisparr/default.nix": 'version = "2.2.0-release.231";',
                    "pkgs/maintainerr/default.nix": 'version = "3.31.0";',
                    "integrations/nixflix/compatibility/caddy/default.nix": "replace-response@"
                    + "a" * 12,
                }
                for name, content in files.items():
                    Path(name).parent.mkdir(parents=True, exist_ok=True)
                    Path(name).write_text(content)
                Path(artifacts.STATE).write_text(
                    json.dumps({"inputs": artifacts.fingerprint(artifacts.inputs())})
                )
                git("add", ".")
                git("commit", "-qm", "Base")
                base = git("rev-parse", "HEAD").strip()
                branch = "renovate/media-applications"
                git("checkout", "-b", branch)
                versions = baseline["packages"]
                versions["Maintainerr/Maintainerr"] = "3.32.0"
                Path(artifacts.VERSIONS).write_text(json.dumps(versions))
                git("add", ".")
                git("commit", "-qm", "Requested update")
                head = git("rev-parse", "HEAD").strip()
                git("push", "origin", branch)
                git("checkout", "main")
                pr = {"head": {"sha": head, "ref": branch}, "base": {"sha": base}}
                dispatched = []

                def run(*args, capture=False):
                    if args[:2] == ("nix", "develop"):
                        if "pkgs/maintainerr/update.sh" in args:
                            self.assertEqual(args[-1], "3.32.0")
                            Path("pkgs/maintainerr/default.nix").write_text(
                                'version = "3.32.0";'
                            )
                        return
                    if args[:2] == ("nix", "fmt"):
                        return
                    if args[:2] == ("gh", "workflow"):
                        dispatched.append(args)
                        return
                    return subprocess.check_output(
                        args, text=True, stderr=subprocess.DEVNULL
                    )

                payload = str(Path(directory) / "payload.json")
                with patch.object(artifacts, "pr_info", return_value=pr), patch.object(
                    artifacts, "run", side_effect=run
                ):
                    with self.assertRaisesRegex(ValueError, "verified CI request"):
                        artifacts.generate(123, payload, base)
                    artifacts.generate(123, payload, head)
                    generated = json.loads(Path(payload).read_text())["files"]
                    self.assertEqual(
                        set(generated),
                        {artifacts.STATE, "pkgs/maintainerr/default.nix"},
                    )
                    # The write job starts with a clean reviewed base checkout.
                    git("reset", "--hard", base)
                    artifacts.publish(payload)
                self.assertEqual(git("rev-parse", "HEAD^").strip(), head)
                self.assertEqual(
                    git("ls-remote", "origin", branch).split()[0],
                    git("rev-parse", "HEAD").strip(),
                )
                self.assertEqual(len(dispatched), 1)
                artifacts.check()

    def test_renovate_cannot_modify_lock_or_scripts(self):
        pr = {"head": {"sha": "head"}, "base": {"sha": "base"}}
        for path in ("flake.lock", ".github/workflows/ci.yml", "scripts/update-pr.py"):
            files = artifacts.VERSIONS + "\0" + path + "\0"
            with self.subTest(path=path), patch.object(
                artifacts, "pr_info", return_value=pr
            ), patch.object(artifacts, "run", side_effect=["base", None, files]):
                with self.assertRaisesRegex(ValueError, "Unexpected files"):
                    artifacts.generate(123, "unused", "head")

    def test_package_requests_reject_downgrades_and_shell_strings(self):
        old = {
            "Notifiarr/notifiarr": "0.9.7",
            "caddyserver/replace-response": "master@" + "a" * 40,
        }
        for value in ["0.9.6", "1.0.0; echo nope", "1.0.0-beta.1"]:
            with self.assertRaises(ValueError):
                artifacts.validate_versions(old, {**old, "Notifiarr/notifiarr": value})
        artifacts.validate_versions(old, {**old, "Notifiarr/notifiarr": "1.0.0"})

    def test_state_is_order_independent_but_changes_with_inputs(self):
        self.assertEqual(
            artifacts.fingerprint({"a": 1, "b": 2}),
            artifacts.fingerprint({"b": 2, "a": 1}),
        )
        self.assertNotEqual(
            artifacts.fingerprint({"a": 1}), artifacts.fingerprint({"a": 2})
        )

    def test_publisher_rejects_unrelated_files_before_accessing_github(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory) / "payload.json"
            payload.write_text(
                json.dumps({"files": {".github/workflows/ci.yml": "bad"}})
            )
            with patch.object(artifacts, "pr_info") as github:
                with self.assertRaisesRegex(ValueError, "allowlist"):
                    artifacts.publish(payload)
                github.assert_not_called()

    def test_publisher_rejects_a_race_without_touching_the_branch(self):
        with tempfile.TemporaryDirectory() as directory:
            payload = Path(directory) / "payload.json"
            payload.write_text(
                json.dumps({"pr": 1, "head": "old", "files": {artifacts.STATE: "{}"}})
            )
            with patch.object(
                artifacts, "pr_info", return_value={"head": {"sha": "new"}}
            ), patch.object(artifacts, "run") as run:
                with self.assertRaisesRegex(ValueError, "changed during generation"):
                    artifacts.publish(payload)
                run.assert_not_called()

    def test_required_check_rejects_pending_artifacts(self):
        with patch.object(
            artifacts, "inputs", return_value={"version": "new"}
        ), patch.object(artifacts.Path, "read_text", return_value='{"inputs":"old"}'):
            with self.assertRaisesRegex(ValueError, "pending"):
                artifacts.check()

    def test_publisher_does_not_allow_traversal(self):
        self.assertFalse(
            artifacts.output_allowed(
                "integrations/nixflix/plugins/navidrome/gen/../../../../flake.nix"
            )
        )
        self.assertFalse(artifacts.output_allowed("scripts/renovate-artifacts.py"))
        self.assertTrue(
            artifacts.output_allowed(
                "integrations/nixflix/plugins/navidrome/gen/lyrics-plugin.nix"
            )
        )


if __name__ == "__main__":
    unittest.main()
