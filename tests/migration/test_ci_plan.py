import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest
import tempfile
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ci_plan", ROOT / "scripts/ci-plan.py")
ci = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
    spec.loader.exec_module(ci)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.names = ci.catalog(ROOT)

    def select(self, *paths):
        return ci.select(self.names, list(paths))

    def test_host_change_runs_host_checks_and_production_without_vms(self):
        for path in ["hosts/nixflix/network.nix", "scripts/nixflix_remux.py"]:
            with self.subTest(path=path):
                plan = self.select(path)
                self.assertTrue(plan["production"])
                self.assertTrue(self.names["host"] <= set(plan["checks"]))
                self.assertFalse(set(plan["checks"]) & self.names["vm"])

    def test_shared_inputs_cover_all_transitive_dependents(self):
        for path in [
            "flake.nix",
            "flake.lock",
            "integrations/nixflix/compatibility/arr-common/default.nix",
            "integrations/nixflix/vendor/modules/jellyfin/plugins/options.nix",
            "capabilities/freecore/nas.nix",
            "modules/capabilities/downloads.nix",
            "lib/secrets/default.nix",
            "pkgs/notifiarr/default.nix",
        ]:
            with self.subTest(path=path):
                plan = self.select(path)
                self.assertEqual(set(plan["checks"]), self.names["all"])
                self.assertTrue(plan["production"])

    def test_navidrome_generated_plugin_is_scoped(self):
        plan = self.select("integrations/nixflix/plugins/navidrome/gen/plugin.nix")
        self.assertEqual(
            set(plan["checks"]),
            self.names["host"]
            | {"formatting", "docs-build", "unit-tests", "navidrome-basic"},
        )
        self.assertTrue(plan["production"])

    def test_grouped_changes_take_the_union(self):
        plan = self.select(
            "integrations/nixflix/plugins/navidrome/gen/plugin.nix",
            "capabilities/media/services.nix",
            "renovate.json",
        )
        self.assertTrue(
            self.names["host"] | {"navidrome-basic", "unit-tests", "docs-build"}
            <= set(plan["checks"])
        )
        self.assertTrue(plan["production"])
        self.assertTrue(plan["renovate"])

    def test_docs_changes_select_docs_and_formatting(self):
        plan = self.select("README.md", "docs/operations.md")
        self.assertEqual(plan["checks"], ["docs-build", "formatting"])
        self.assertFalse(plan["production"])
        self.assertTrue(plan["gitops"])
        self.assertFalse(plan["renovate"])

    def test_python_test_changes_need_no_production_or_vm_build(self):
        plan = self.select("tests/migration/test_ci_plan.py")
        self.assertEqual(plan["checks"], ["formatting"])
        self.assertTrue(plan["gitops"])
        self.assertFalse(plan["production"])

    def test_ci_changes_validate_production_without_app_vm_tests(self):
        for path in [
            "scripts/ci-plan.py",
            ".github/requirements-ci.txt",
            ".github/workflows/ci.yml",
            "tests/check-names.nix",
        ]:
            plan = self.select(path)
            self.assertTrue(plan["production"])
            self.assertTrue(plan["renovate"])
            self.assertIn("unit-tests", plan["checks"])
            self.assertFalse(set(plan["checks"]) & self.names["vm"])

    def test_isolated_tool_runtime_edits_do_not_select_host_or_vm_builds(self):
        workflow = (ROOT / ci.ci_reuse.WORKFLOW).read_text()
        for expected, runner_changed, pattern, replacement in [
            ({"gitops"}, False, r"python-version: '[\d.]+'", "python-version: '0.0'"),
            ({"renovate"}, False, r"node-version: '[\d.]+'", "node-version: '0.0.0'"),
            (None, True, re.escape("kvm: ${{ matrix.vm }}"), "kvm: false"),
            (None, False, "needs: prepare", "needs: evaluate"),
        ]:
            with self.subTest(pattern=pattern):
                edited, substitutions = re.subn(pattern, replacement, workflow, count=1)
                self.assertEqual(substitutions, 1)
                self.assertNotEqual(edited, workflow)
                with tempfile.TemporaryDirectory() as directory:
                    path = Path(directory) / "ci.yml"
                    path.write_text(edited)
                    with (
                        patch.object(
                            ci.ci_reuse, "git", return_value=workflow.encode()
                        ),
                        patch.object(ci.ci_reuse, "WORKFLOW", str(path)),
                    ):
                        jobs, shared_runner = ci.ci_reuse.workflow_impact("base")
                    self.assertEqual((jobs, shared_runner), (expected, runner_changed))
                if shared_runner:
                    plan = ci.select(
                        self.names, [ci.ci_reuse.WORKFLOW], jobs, shared_runner
                    )
                    self.assertEqual(set(plan["checks"]), self.names["all"])
                    self.assertTrue(plan["production"])
                if jobs is not None:
                    plan = ci.select(self.names, [ci.ci_reuse.WORKFLOW], jobs)
                    self.assertEqual(plan["checks"], ["formatting"])
                    self.assertEqual(plan["renovate"], "renovate" in jobs)
                    self.assertFalse(plan["production"])

    def test_isolated_tool_edits_do_not_drop_other_changed_paths(self):
        plan = ci.select(self.names, [ci.ci_reuse.WORKFLOW, "flake.lock"], {"renovate"})
        self.assertEqual(set(plan["checks"]), self.names["all"])
        self.assertTrue(plan["production"])
        self.assertTrue(plan["renovate"])

    def test_individual_fixture_is_scoped_and_shared_fixture_is_broad(self):
        plan = self.select("tests/vm-tests/navidrome-basic.nix")
        self.assertEqual(plan["checks"], ["formatting", "navidrome-basic"])
        plan = self.select("tests/lib/mk-reverse-proxy-test.nix")
        self.assertTrue(self.names["vm"] <= set(plan["checks"]))
        self.assertTrue(plan["production"])

    def test_unknown_paths_and_test_framework_changes_run_everything(self):
        for path in [
            "new-directory/file",
            "tests/default.nix",
            "tests/vm-tests/default.nix",
            "tests/migration/new-fixture.json",
        ]:
            plan = self.select(path)
            self.assertEqual(set(plan["checks"]), self.names["all"])
            self.assertTrue(plan["production"])

    def test_renovate_validation_is_monotonic_in_grouped_changes(self):
        for paths in [
            ["renovate.json", ".github/FUNDING.yml"],
            [".github/FUNDING.yml", "renovate.json"],
        ]:
            self.assertTrue(self.select(*paths)["renovate"])

    def test_unavailable_base_runs_full_suite_without_nix(self):
        with patch.object(
            ci, "run", side_effect=subprocess.CalledProcessError(1, "git")
        ):
            plan = ci.make_plan("missing")
        self.assertEqual(set(plan["checks"]), self.names["all"])
        self.assertTrue(plan["production"])

    def test_full_or_absent_base_never_executes_any_tool(self):
        with patch.object(
            ci, "run", side_effect=AssertionError("must not execute Nix or Git")
        ):
            for base, full in [(None, False), ("000000", False), ("abc", True)]:
                self.assertEqual(
                    set(ci.make_plan(base, full)["checks"]), self.names["all"]
                )

    def test_planning_only_calls_git_and_detects_both_sides_of_renames(self):
        with patch.object(
            ci,
            "run",
            side_effect=["abc", "capabilities/playback/gpu.nix\0README.md\0"],
        ) as run:
            plan = ci.make_plan("abc")
        self.assertTrue(plan["production"])
        self.assertIn("docs-build", plan["checks"])
        self.assertTrue(all(call.args[0] == "git" for call in run.call_args_list))
        self.assertIn("--no-renames", run.call_args_list[1].args)

    def test_catalog_discovers_new_test_filenames_and_rejects_missing_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaises(ValueError):
                ci.catalog(root)
            (root / "tests/vm-tests").mkdir(parents=True)
            (root / "tests/migration").mkdir(parents=True)
            (root / "tests/vm-tests/new-vm.nix").write_text("{}")
            (root / "tests/migration/new-eval.nix").write_text("{}")
            self.assertEqual(
                ci.catalog(root)["all"],
                {
                    "formatting",
                    "check-flake-file",
                    "docs-build",
                    "unit-tests",
                    "new-vm",
                    "new-eval",
                },
            )

    def test_matrix_network_and_kvm_flags_are_computed_without_nix(self):
        result = ci.matrix(ROOT, sorted(self.names["all"]))["include"]
        self.assertEqual(
            set(name for entry in result for name in entry["checks"]), self.names["all"]
        )
        self.assertEqual(sum(not entry["vm"] for entry in result), 1)
        for entry in result:
            self.assertTrue(
                all(
                    (name in self.names["vm"]) == entry["vm"]
                    for name in entry["checks"]
                )
            )
            if entry["vm"]:
                self.assertEqual(len(entry["checks"]), 1)
                text = (
                    ROOT / "tests/vm-tests" / (entry["checks"][0] + ".nix")
                ).read_text()
                self.assertEqual(
                    entry["network"],
                    bool(ci.re.search(r"networking\.useDHCP\s*=\s*true\b", text)),
                )
            else:
                self.assertFalse(entry["network"])

    def test_every_selection_keeps_formatting_and_python_tests(self):
        for path in [
            "README.md",
            "renovate.json",
            "hosts/nixflix/default.nix",
            "tests/migration/test_gitops.py",
            ".github/FUNDING.yml",
        ]:
            plan = self.select(path)
            self.assertIn("formatting", plan["checks"])
            self.assertTrue(plan["gitops"])


class RequiredCheckTests(unittest.TestCase):
    def results(self):
        result = {
            "prepare": {
                "result": "success",
                "outputs": {
                    "checks": json.dumps(["navidrome-basic"]),
                    "has_checks": "true",
                    "production": "false",
                    "gitops": "false",
                    "renovate": "false",
                },
            },
            "evaluate": {"result": "success"},
            "graph": {"result": "success"},
            "checks": {"result": "success"},
            "production": {"result": "skipped"},
            "gitops": {"result": "skipped"},
            "renovate": {"result": "skipped"},
        }
        self.graph(result, ["navidrome-basic"])
        return result

    def graph(
        self, result, fresh, reused=(), production=False, reused_production=False
    ):
        reused = list(reused)
        result["graph"]["outputs"] = {
            "has_checks": str(bool(fresh)).lower(),
            "production": str(production).lower(),
            "matrix": json.dumps(ci.matrix(ROOT, fresh)),
            "builds": json.dumps(
                {
                    "fresh": fresh,
                    "reused": reused,
                    "production": production,
                    "reused_production": reused_production,
                    "source_run": 42 if reused or reused_production else 0,
                    "identities": {
                        "checks": dict.fromkeys(reused, "id"),
                        "production": "host" if reused_production else None,
                    },
                }
            ),
        }

    def test_reuse_still_requires_fresh_evaluation_python_and_renovate(self):
        result = self.results()
        result["prepare"]["outputs"].update(
            production="true", gitops="true", renovate="true"
        )
        self.graph(result, [], ["navidrome-basic"], reused_production=True)
        result["checks"]["result"] = "skipped"
        result["gitops"]["result"] = "success"
        result["renovate"]["result"] = "success"
        ci.verify(result)
        for job in ("evaluate", "graph", "gitops", "renovate"):
            with self.subTest(job=job):
                result[job]["result"] = "skipped"
                with self.assertRaises(ValueError):
                    ci.verify(result)
                result[job]["result"] = "success"

    def test_reuse_needs_complete_coverage_and_current_matrix(self):
        result = self.results()
        self.graph(result, [], ["another-check"])
        with self.assertRaises(ValueError):
            ci.verify(result)
        self.graph(result, ["navidrome-basic"])
        result["graph"]["outputs"]["matrix"] = '{"include":[]}'
        with self.assertRaises(ValueError):
            ci.verify(result)

    def test_only_planned_skips_are_accepted(self):
        ci.verify(self.results())
        for outcome in ["skipped", "failure", "cancelled", None]:
            with self.subTest(outcome=outcome):
                result = self.results()
                result["checks"]["result"] = outcome
                with self.assertRaises(ValueError):
                    ci.verify(result)

    def test_full_evaluation_cannot_be_skipped(self):
        for outcome in ["skipped", "failure", "cancelled", None]:
            result = self.results()
            result["evaluate"]["result"] = outcome
            with self.assertRaises(ValueError):
                ci.verify(result)

    def test_failed_planning_is_never_accepted(self):
        result = self.results()
        result["prepare"]["result"] = "failure"
        with self.assertRaises(ValueError):
            ci.verify(result)

    def test_empty_matrix_can_skip_checks(self):
        result = self.results()
        result["prepare"]["outputs"].update(checks="[]", has_checks="false")
        self.graph(result, [])
        result["checks"]["result"] = "skipped"
        ci.verify(result)

    def test_inconsistent_or_missing_plan_is_rejected(self):
        result = self.results()
        result["prepare"]["outputs"]["has_checks"] = "false"
        with self.assertRaises(ValueError):
            ci.verify(result)

    def test_each_selected_job_must_succeed(self):
        for job in ("checks", "production", "gitops", "renovate"):
            for outcome in ("skipped", "failure", "cancelled", None):
                with self.subTest(job=job, outcome=outcome):
                    result = self.results()
                    flag = "has_checks" if job == "checks" else job
                    result["prepare"]["outputs"][flag] = "true"
                    result[job]["result"] = outcome
                    with self.assertRaises(ValueError):
                        ci.verify(result)

    def test_missing_job_selection_is_rejected(self):
        result = self.results()
        del result["prepare"]["outputs"]["production"]
        with self.assertRaises(ValueError):
            ci.verify(result)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.jobs = self.workflow["jobs"]

    def test_prepare_installs_no_nix_and_executes_no_evaluation(self):
        steps = self.jobs["prepare"]["steps"]
        self.assertFalse(any("nix" in step.get("uses", "").lower() for step in steps))
        self.assertFalse(any("nix eval" in step.get("run", "") for step in steps))
        self.assertEqual(self.jobs["prepare"]["timeout-minutes"], 3)

    def test_required_gate_covers_every_job(self):
        self.assertEqual(
            set(self.jobs["required"]["needs"]), set(self.jobs) - {"required"}
        )
        self.assertEqual(self.jobs["required"]["if"], "always()")
        self.assertTrue(all("timeout-minutes" in job for job in self.jobs.values()))
        self.assertFalse(
            any(job.get("continue-on-error") for job in self.jobs.values())
        )

    def test_full_evaluation_and_both_host_builds_are_required(self):
        evaluate = self.jobs["evaluate"]
        self.assertNotIn("if", evaluate)
        commands = "\n".join(step.get("run", "") for step in evaluate["steps"])
        self.assertIn("nix flake check --no-build", commands)
        self.assertIn("--show-trace", commands)
        builds = "\n".join(
            step.get("run", "") for step in self.jobs["production"]["steps"]
        )
        for role in ["production", "staging"]:
            target = (
                f".#nixosConfigurations.nixflix-{role}.config.system.build.toplevel"
            )
            self.assertIn(target + ".drvPath", commands)
            self.assertIn(target, builds)
        self.assertIn("check-secret-canary.py", builds)

    def test_graph_planning_does_not_hold_up_full_evaluation(self):
        self.assertNotIn("needs", self.jobs["evaluate"])
        self.assertEqual(self.jobs["graph"]["needs"], "prepare")
        for job in ("checks", "production"):
            self.assertEqual(self.jobs[job]["needs"], "graph")

    def test_renovate_is_separate_from_python_tests(self):
        self.assertFalse(
            any(
                "setup-node" in step.get("uses", "")
                for step in self.jobs["gitops"]["steps"]
            )
        )
        self.assertIn("renovate", self.jobs["renovate"]["if"])

    def test_validator_and_python_dependencies_are_pinned_and_owned(self):
        steps = self.jobs["renovate"]["steps"]
        node = next(s for s in steps if "setup-node" in s.get("uses", ""))
        self.assertRegex(node["with"]["node-version"], r"^24\.\d+\.\d+$")
        command = next(
            s["run"] for s in steps if "renovate-config-validator" in s.get("run", "")
        )
        version = ci.re.search(r"--package renovate@(\d+\.\d+\.\d+) ", command)
        self.assertIsNotNone(version)
        self.assertIn("--strict renovate.json", command)
        requirements = ROOT / ".github/requirements-ci.txt"
        self.assertRegex(requirements.read_text().strip(), r"^PyYAML==\d+\.\d+\.\d+$")
        self.assertTrue(
            any(
                "-r .github/requirements-ci.txt" in s.get("run", "")
                for s in self.jobs["gitops"]["steps"]
            )
        )
        config = json.loads((ROOT / "renovate.json").read_text())
        self.assertIn("pip_requirements", config["enabledManagers"])
        self.assertIn("baseBranchPatterns", config)
        self.assertTrue(
            all(
                "managerFilePatterns" in manager for manager in config["customManagers"]
            )
        )
        validator = next(
            m
            for m in config["customManagers"]
            if m.get("depNameTemplate") == "renovate"
        )
        # Renovate uses RE2 named captures; Python uses an equivalent spelling.
        pattern = validator["matchStrings"][0].replace(
            "(?<currentValue>", "(?P<currentValue>"
        )
        match = ci.re.search(pattern, (ROOT / ".github/workflows/ci.yml").read_text())
        self.assertEqual(match.group("currentValue"), version.group(1))
        rule = next(
            r for r in config["packageRules"] if r.get("matchDepNames") == ["node"]
        )
        self.assertEqual(rule["matchFileNames"], [".github/workflows/ci.yml"])
        self.assertEqual(rule["allowedVersions"], "/^24\\./")

    def test_tack_owns_inputs_and_renovate_owns_actions(self):
        self.assertFalse((ROOT / ".github/dependabot.yml").exists())
        self.assertFalse((ROOT / ".github/workflows/upstream-sync.yml").exists())
        config = json.loads((ROOT / "renovate.json").read_text())
        self.assertIn("github-actions", config["enabledManagers"])
        self.assertNotIn("nix", config["enabledManagers"])
        self.assertFalse(config["lockFileMaintenance"]["enabled"])
        for rule in config["packageRules"]:
            if rule.get("enabled") is False:
                self.assertNotIn("nixflix", rule.get("matchDepNames", []))
        workflows = "\n".join(
            p.read_text() for p in (ROOT / ".github/workflows").glob("*.yml")
        )
        self.assertNotIn("update-pr.py upstream", workflows)
        self.assertIn("update-pr.py extra-dependencies", workflows)
        self.assertIn("scripts/tack_inputs.py update", workflows)
        self.assertIn("scripts/tack_inputs.py check", workflows)

    def test_media_group_does_not_override_action_runtime_ownership(self):
        config = json.loads((ROOT / "renovate.json").read_text())
        media = next(
            rule
            for rule in config["packageRules"]
            if rule.get("groupName") == "Media applications"
        )
        # setup-node/setup-python versions use github-releases too. Restrict
        # this later rule to custom application managers, not CI runtimes.
        self.assertEqual(media["matchManagers"], ["custom.regex"])
        self.assertNotIn("github-actions", media["matchManagers"])
        majors = next(
            rule
            for rule in config["packageRules"]
            if rule.get("matchUpdateTypes") == ["major"]
        )
        self.assertIsNone(majors["groupName"])

    def test_docs_publication_covers_generated_option_sources(self):
        workflow = yaml.safe_load((ROOT / ".github/workflows/docs.yml").read_text())
        # PyYAML's YAML 1.1 loader treats the GitHub Actions key `on` as true.
        paths = workflow[True]["push"]["paths"]
        for source in ("modules/**", "capabilities/**", "integrations/**", "lib/**"):
            self.assertIn(source, paths)

    def test_nix_check_runs_once_and_matrix_is_bounded(self):
        self.assertEqual(self.jobs["checks"]["strategy"]["max-parallel"], 4)
        scripts = "\n".join(s.get("run", "") for s in self.jobs["checks"]["steps"])
        self.assertNotIn("nix eval", scripts)
        self.assertEqual(scripts.count("nix build"), 1)

    def test_all_workflows_keep_bounded_jobs_and_no_cachix_or_devenv(self):
        for path in (ROOT / ".github/workflows").glob("*.yml"):
            workflow = yaml.safe_load(path.read_text())
            for name, job in workflow["jobs"].items():
                with self.subTest(workflow=path.name, job=name):
                    self.assertIn("timeout-minutes", job)
                    for step in job.get("steps", []):
                        self.assertNotIn("cachix", step.get("uses", "").lower())
                        self.assertNotIn("devenv", step.get("uses", "").lower())


if __name__ == "__main__":
    unittest.main()
