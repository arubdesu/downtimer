"""The dependency manifest: path resolution and the verify branches.

Nothing here runs codesign or a candidate: trust evaluation is a property of the host, so each
spawn is answered by a runner scripted per question. What is worth pinning is the manifest's own
consistency and the resolution order, since a preference that silently fails to override would
send every light at the wrong tool.
"""

import contextlib
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Sequence, Tuple

import dependencies


class ManifestConsistency(unittest.TestCase):
    def test_every_entry_has_the_full_field_set(self):
        required = {
            "name",
            "default_path",
            "preferred_path",
            "preference_key",
            "minimum_version",
            "version_argv",
            "codesign_requirement",
            "provider",
            "required_by",
            "notes",
        }
        for entry in dependencies.DEPENDENCIES:
            self.assertEqual(set(entry), required, entry["name"])

    def test_names_are_unique(self):
        names = [entry["name"] for entry in dependencies.DEPENDENCIES]
        self.assertEqual(len(names), len(set(names)))

    def test_a_version_floor_comes_with_a_way_to_read_the_version(self):
        # A floor with no argv can never be satisfied, which would fail a light forever.
        for entry in dependencies.DEPENDENCIES:
            if entry["minimum_version"]:
                self.assertTrue(entry["version_argv"], entry["name"])

    def test_an_unsigned_tool_says_so_rather_than_carrying_an_empty_pin_silently(self):
        unsigned = [e for e in dependencies.DEPENDENCIES if not e["codesign_requirement"]]
        for entry in unsigned:
            self.assertIn("unsigned", entry["notes"].lower(), entry["name"])

    def test_every_required_by_names_a_real_light_or_the_daemon(self):
        import downtimer

        allowed = set(downtimer.LIGHT_ORDER) | {"the daemon itself"}
        for entry in dependencies.DEPENDENCIES:
            self.assertIn(entry["required_by"], allowed, entry["name"])


class PathResolution(unittest.TestCase):
    """A preference, else the preferred path when a file exists there, else the default."""

    def setUp(self) -> None:
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch)
        self.tools_git = os.path.join(scratch, "CommandLineTools", "usr", "bin", "git")

    def preferred(self, present: bool) -> Any:
        """The git entry with its preferred path at a fixture that exists or does not."""
        if present:
            os.makedirs(os.path.dirname(self.tools_git), exist_ok=True)
            with open(self.tools_git, "w"):
                pass
        elif os.path.exists(self.tools_git):
            os.unlink(self.tools_git)
        return unittest.mock.patch.dict(
            dependencies.DEPENDENCIES_BY_NAME["git"], {"preferred_path": self.tools_git}
        )

    def test_git_prefers_the_command_line_tools_copy(self):
        entry = dependencies.DEPENDENCIES_BY_NAME["git"]
        self.assertEqual(entry["preferred_path"], dependencies.COMMAND_LINE_TOOLS_GIT)
        self.assertEqual(entry["default_path"], "/usr/bin/git")
        # Every other tool has one default.
        others = [e["name"] for e in dependencies.DEPENDENCIES if e["preferred_path"]]
        self.assertEqual(others, ["git"])

    def test_the_preferred_path_is_used_when_it_exists_and_nothing_overrides(self):
        with self.preferred(present=True):
            self.assertEqual(dependencies.resolve_path("git", {}), self.tools_git)
            self.assertEqual(dependencies.default_path("git"), self.tools_git)

    def test_the_manifest_default_is_used_when_the_preferred_path_is_absent(self):
        with self.preferred(present=False):
            self.assertEqual(dependencies.resolve_path("git", {}), "/usr/bin/git")

    def test_a_preference_overrides_the_default(self):
        config = {"tool_paths": {"git": "/opt/custom/git"}}
        with self.preferred(present=True):
            self.assertEqual(dependencies.resolve_path("git", config), "/opt/custom/git")

    def test_an_override_is_tilde_expanded(self):
        config = {"tool_paths": {"git": "~/bin/git"}}
        self.assertNotIn("~", dependencies.resolve_path("git", config))

    def test_an_empty_override_falls_back_rather_than_resolving_to_nothing(self):
        # An empty string in a preference is a common accident; it must not become the path.
        config = {"tool_paths": {"git": ""}}
        for present, expected in ((True, self.tools_git), (False, "/usr/bin/git")):
            with self.subTest(present=present), self.preferred(present=present):
                self.assertEqual(dependencies.resolve_path("git", config), expected)

    def test_the_manifest_reports_this_macs_default_and_no_override(self):
        verdicts = {entry["name"]: (True, "", "") for entry in dependencies.DEPENDENCIES}
        with self.preferred(present=True):
            report = dependencies.manifest_report({}, verdicts)
        # A dict comprehension: each tool's manifest row by name.
        tools = {tool["name"]: tool for tool in report["tools"]}
        self.assertEqual(tools["git"]["default_path"], self.tools_git)
        self.assertEqual(tools["git"]["resolved_path"], self.tools_git)
        self.assertFalse(tools["git"]["path_overridden"])


class VerifyForLight(unittest.TestCase):
    def test_a_light_with_no_dependencies_reports_nothing_and_fails_nothing(self):
        details, failures = dependencies.verify_for_light("nonexistent-light", {})
        self.assertEqual(details, [])
        self.assertEqual(failures, [])

    def test_a_missing_tool_fails_the_light_that_needs_it(self):
        config = {"tool_paths": {"git": "/nonexistent/git"}}
        details, failures = dependencies.verify_for_light("git", config)
        self.assertTrue(failures)
        self.assertIn("missing", failures[0]["text"])
        # Its own key: degraded mode excuses absence and never a tool its pin refused.
        self.assertEqual(failures[0]["reason"], "dependency_missing")
        self.assertEqual(
            failures[0]["category"],
            "dependencies",
            "the light names what would clear it, so closing the row can clear the square",
        )
        self.assertTrue(any("DEPENDENCY FAILED" in line for line in details))

    def test_verify_dependency_reports_the_provider_when_absent(self):
        # The provider name is what tells somebody where to get it, so it must survive the
        # failure path rather than only appearing on success.
        ok, detail = dependencies.verify_dependency(
            "autopkg", {"tool_paths": {"autopkg": "/nonexistent/autopkg"}}
        )
        self.assertFalse(ok)
        self.assertIn(dependencies.DEPENDENCIES_BY_NAME["autopkg"]["provider"], detail)


if __name__ == "__main__":
    unittest.main()


class VerifyingACandidateBeforeItIsConfigured(unittest.TestCase):
    """The Settings window needs an answer about a path that is not configured yet.

    Writing the preference and then re-running the preflight meant a path failing its signature
    pin or version floor was already live, and every scheduled run until somebody noticed used
    it. Asking about a candidate changes nothing on the machine.
    """

    def test_a_good_path_is_accepted_and_says_what_it_found(self):
        # Both halves are stubbed rather than run against this machine's /usr/bin/git. Trust
        # evaluation is not a property of the code under test: it depends on the keychain, on
        # whether an OCSP responder answers, and on which user the suite runs as - and a real
        # run of it here has already reported CSSMERR_TP_NOT_TRUSTED on a Mac where the daemon
        # works. What this asserts is the shape of an acceptance.
        with (
            unittest.mock.patch.object(
                dependencies,
                "verify_signature",
                lambda path, requirement: (True, "signature pinned"),
            ),
            unittest.mock.patch.object(dependencies, "read_version", lambda path, argv: "2.54.0"),
        ):
            ok, detail = dependencies.verify_candidate("git", "/usr/bin/git")
        self.assertTrue(ok, detail)
        self.assertIn("/usr/bin/git", detail)
        self.assertIn("2.54.0", detail)

    def test_a_candidate_below_the_floor_is_refused_by_version(self):
        with (
            unittest.mock.patch.object(
                dependencies,
                "verify_signature",
                lambda path, requirement: (True, "signature pinned"),
            ),
            unittest.mock.patch.object(dependencies, "read_version", lambda path, argv: "0.0.1"),
        ):
            ok, detail = dependencies.verify_candidate("git", "/usr/bin/git")
        self.assertFalse(ok)
        self.assertIn("below the required", detail)

    def test_a_candidate_failing_its_signature_pin_is_refused(self):
        with unittest.mock.patch.object(
            dependencies,
            "verify_signature",
            lambda path, requirement: (False, "signature check failed: unsatisfied"),
        ):
            ok, detail = dependencies.verify_candidate("git", "/usr/bin/git")
        self.assertFalse(ok)
        self.assertIn("signature check failed", detail)

    def apple_false(self) -> Tuple[str, List[List[str]], Any]:
        """(path, argv asked, runner) for a binary that passes its signature and prints no version.

        /usr/bin/false is that binary only where trust evaluation passes. Where it fails
        (`CSSMERR_TP_NOT_TRUSTED`), the refusal comes from the host rather than the code.
        """
        directory = tempfile.mkdtemp(prefix="downtimer-candidate-")
        self.addCleanup(shutil.rmtree, directory)
        path = os.path.join(directory, "false")
        with open(path, "w") as handle:
            handle.write("")
        asked: List[List[str]] = []

        def run(argv: Sequence[str], *arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            del arguments, keywords
            asked.append(list(argv))
            if argv[0] == dependencies.CODESIGN and argv[-1] == path:
                return 0, "", ""
            if list(argv) == [path, "--version"]:
                return 1, "", ""
            raise AssertionError("unscripted subprocess: " + " ".join(argv))

        return path, asked, run

    def test_a_wrong_binary_is_refused_with_a_reason(self):
        path, asked, run = self.apple_false()
        with unittest.mock.patch.object(dependencies.dtcommon, "run", run):
            ok, detail = dependencies.verify_candidate("git", path)
        self.assertFalse(ok)
        self.assertEqual(detail, "git: could not read version at {}".format(path))
        self.assertEqual([argv[0] for argv in asked], [dependencies.CODESIGN, path])

    def test_git_is_pinned_to_apples_git_or_its_shim_and_not_any_platform_binary(self):
        # What the pin accepts is codesign's to evaluate, so this asserts what it is handed:
        # `anchor apple` alone took /bin/zsh as git.
        path, asked, run = self.apple_false()
        with unittest.mock.patch.object(dependencies.dtcommon, "run", run):
            dependencies.verify_candidate("git", path)
        requirement = next(argv for argv in asked if argv[0] == dependencies.CODESIGN)
        pinned = " ".join(requirement)
        self.assertIn('identifier "com.apple.git"', pinned)
        self.assertIn('identifier "com.apple.dt.xcode_select.tool-shim-public"', pinned)
        self.assertIn("anchor apple and (", pinned)

    def test_a_missing_path_is_refused(self):
        ok, detail = dependencies.verify_candidate("git", "/nonexistent/git")
        self.assertFalse(ok)
        self.assertIn("missing", detail)

    def test_asking_changes_no_configuration(self):
        # The candidate goes into a throwaway config; nothing is written anywhere.
        before = dependencies.resolve_path("git", {})
        path, _, run = self.apple_false()
        with unittest.mock.patch.object(dependencies.dtcommon, "run", run):
            dependencies.verify_candidate("git", path)
        self.assertEqual(dependencies.resolve_path("git", {}), before)

    def test_an_unknown_dependency_name_is_refused_rather_than_raising(self):
        ok, detail = dependencies.verify_candidate("not-a-tool", "/usr/bin/git")
        self.assertFalse(ok)
        self.assertIn("not a dependency", detail)


class OnlyAVerifiedDependencyIsExecuted(unittest.TestCase):
    """A binary refused for its signature is never run, and an accepted one runs once."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-deps-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.config: Dict[str, Any] = {"tool_paths": {}}
        for entry in dependencies.DEPENDENCIES:
            path = os.path.join(self.directory, entry["name"])
            with open(path, "w"):
                pass
            self.config["tool_paths"][entry["name"]] = path
        self.executed: List[str] = []

    def read_version(self, path: str, argv: List[str]) -> str:
        self.executed.append(os.path.basename(path))
        return "99.0.0"

    def manifest(self, signature_ok: bool) -> dict:
        with (
            unittest.mock.patch.object(
                dependencies,
                "verify_signature",
                lambda path, requirement: (signature_ok, "signature fixture"),
            ),
            unittest.mock.patch.object(dependencies, "read_version", self.read_version),
        ):
            return dependencies.manifest_report(self.config)

    def test_a_binary_refused_for_its_signature_is_never_run(self) -> None:
        report = self.manifest(signature_ok=False)
        signed = {e["name"] for e in dependencies.DEPENDENCIES if e["codesign_requirement"]}
        self.assertFalse(signed & set(self.executed), self.executed)
        for tool in report["tools"]:
            if tool["name"] in signed:
                self.assertEqual((tool["ok"], tool["found_version"]), (False, ""), tool["name"])

    def test_each_accepted_tool_is_run_once_and_its_version_reported(self) -> None:
        report = self.manifest(signature_ok=True)
        floored = sorted(e["name"] for e in dependencies.DEPENDENCIES if e["minimum_version"])
        self.assertEqual(sorted(self.executed), floored)
        found = {tool["name"]: tool["found_version"] for tool in report["tools"]}
        self.assertEqual({found[name] for name in floored}, {"99.0.0"})


class TheSettingsPreflightPublishes(unittest.TestCase):
    """`--publish` measures the configured tools and writes dependencies.json, under the lock."""

    def test_publish_writes_the_manifest_for_the_loaded_config(self) -> None:
        import artifacts
        import dtconfig

        directory = tempfile.mkdtemp(prefix="downtimer-deps-publish-")
        self.addCleanup(shutil.rmtree, directory, True)
        status_path = os.path.join(directory, "status.json")
        config = {"status_path": status_path, "tool_paths": {"git": "/opt/apple-git/bin/git"}}
        locked: List[str] = []
        real_lock = artifacts.state_lock

        @contextlib.contextmanager
        def recording_lock(path: str) -> Any:
            with real_lock(path) as error:
                locked.append(path)
                yield error

        with (
            unittest.mock.patch.object(dtconfig, "load_config", lambda path: (config, None)),
            unittest.mock.patch.object(
                dependencies,
                "measure_dependency",
                lambda name, config: (True, name + ": fixture", "1.2.3"),
            ),
            unittest.mock.patch.object(artifacts, "state_lock", recording_lock),
        ):
            code = dependencies.main(["--publish", "--config", "/nonexistent/config.json"])
        self.assertEqual(code, 0)
        self.assertEqual(locked, [status_path])
        manifest, error = artifacts.load(
            os.path.join(directory, "dependencies.json"), dependencies.MANIFEST_SCHEMA
        )
        self.assertFalse(error, error)
        git = next(tool for tool in manifest["tools"] if tool["name"] == "git")
        self.assertEqual(
            (git["resolved_path"], git["found_version"]), ("/opt/apple-git/bin/git", "1.2.3")
        )

    def test_a_lock_not_taken_writes_nothing_and_says_so(self) -> None:
        # Unlocked, a light finishing mid-write can put back the manifest from before the save.
        import artifacts
        import dtconfig

        directory = tempfile.mkdtemp(prefix="downtimer-deps-nolock-")
        self.addCleanup(shutil.rmtree, directory, True)
        config = {"status_path": os.path.join(directory, "status.json")}

        @contextlib.contextmanager
        def refused_lock(path: str) -> Any:
            yield path + ".lock: [Errno 13] Permission denied"

        with (
            unittest.mock.patch.object(dtconfig, "load_config", lambda path: (config, None)),
            unittest.mock.patch.object(
                dependencies, "measure_dependency", lambda name, config: (True, name, "1.2.3")
            ),
            unittest.mock.patch.object(artifacts, "state_lock", refused_lock),
        ):
            code = dependencies.main(["--publish", "--config", "/nonexistent/config.json"])
        self.assertEqual(code, dependencies.EXIT_LOCK_NOT_TAKEN)
        self.assertFalse(os.path.exists(os.path.join(directory, "dependencies.json")))

    def test_each_publication_is_told_apart_within_one_second(self) -> None:
        # generated_utc has whole seconds, so two publications in one second read as one.
        # A dict comprehension: one fixture verdict per tool, so nothing on this Mac is run.
        verdicts = {name: (True, name, "1.2.3") for name in dependencies.DEPENDENCIES_BY_NAME}
        first = dependencies.manifest_report({}, verdicts)
        second = dependencies.manifest_report({}, verdicts)
        self.assertRegex(first["publication_id"], "^[0-9a-f]{32}$")
        self.assertNotEqual(first["publication_id"], second["publication_id"])


class AnOlderMeasurementNeverPublishesOverANewerOne(unittest.TestCase):
    """Measuring runs outside the state lock, so two writers finish in either order.

    Ordered by when each writer loaded its config: a daemon run that loaded before a Settings
    save must not put the old path back over the manifest `--publish` wrote for the new one.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-deps-order-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.status_path = os.path.join(self.directory, "status.json")
        self.manifest_path = os.path.join(self.directory, "dependencies.json")

    def publish(self, git_path: str, as_of: float) -> str:
        config = {"tool_paths": {"git": git_path}}
        verdicts = {entry["name"]: (True, "fixture", "") for entry in dependencies.DEPENDENCIES}
        return dependencies.publish_manifest(self.status_path, config, verdicts, as_of)

    def git_path(self) -> str:
        import artifacts

        manifest, error = artifacts.load(self.manifest_path, dependencies.MANIFEST_SCHEMA)
        self.assertFalse(error, error)
        return next(t["resolved_path"] for t in manifest["tools"] if t["name"] == "git")

    def test_an_older_config_is_refused_and_a_newer_one_replaces(self) -> None:
        self.assertEqual(self.publish("/opt/new/git", 2000.0), "")
        self.assertEqual(self.publish("/opt/old/git", 1000.0), "", "refused is not an error")
        self.assertEqual(self.git_path(), "/opt/new/git")
        self.assertEqual(self.publish("/opt/newer/git", 3000.0), "")
        self.assertEqual(self.git_path(), "/opt/newer/git")

    def test_the_same_config_republishes(self) -> None:
        # A daemon publishes after every light, all against the config it loaded once.
        self.publish("/opt/a/git", 2000.0)
        self.publish("/opt/b/git", 2000.0)
        self.assertEqual(self.git_path(), "/opt/b/git")

    def test_a_manifest_with_no_stamp_refuses_nothing(self) -> None:
        import artifacts

        report = dependencies.manifest_report(
            {}, {entry["name"]: (True, "x", "") for entry in dependencies.DEPENDENCIES}
        )
        del report["as_of_epoch"]
        self.assertEqual(artifacts.publish(self.manifest_path, 1, report), "")
        self.publish("/opt/a/git", 1.0)
        self.assertEqual(self.git_path(), "/opt/a/git")

    def test_a_daemon_pass_passes_the_time_its_config_was_loaded(self) -> None:
        import downtimer
        import dtcommon
        import resolutions

        self.publish("/opt/saved/git", 2000.0)
        with (
            unittest.mock.patch.object(
                dependencies, "measure_dependency", lambda name, config: (True, "fixture", "")
            ),
            unittest.mock.patch.object(resolutions, "publish", return_value=None),
        ):
            downtimer.publish_pass(
                self.status_path,
                {"tool_paths": {"git": "/opt/stale/git"}},
                [dtcommon.make_light("apple", "Apple", True, "done", [])],
                dtcommon.utc_now(),
                1000.0,
            )
        self.assertEqual(self.git_path(), "/opt/saved/git")


class PublishEndToEnd(unittest.TestCase):
    """`--publish` against a config file on disk: the real loader, the real measurement.

    Every tool path points into a temp directory where nothing exists, so measuring spawns
    nothing, and the preference domain is a fixture that sets nothing.
    """

    def test_a_configured_path_override_reaches_the_written_manifest(self) -> None:
        import json

        import artifacts
        import dtcommon

        directory = tempfile.mkdtemp(prefix="downtimer-deps-e2e-")
        self.addCleanup(shutil.rmtree, directory, True)
        status_path = os.path.join(directory, "support", "status.json")
        os.makedirs(os.path.dirname(status_path))
        # A dict comprehension: every tool at a missing fixture path, git at the override.
        tool_paths = {
            entry["name"]: os.path.join(directory, "absent", entry["name"])
            for entry in dependencies.DEPENDENCIES
        }
        tool_paths["git"] = os.path.join(directory, "apple-git", "bin", "git")
        config_path = os.path.join(directory, "config.json")
        with open(config_path, "w") as handle:
            json.dump({"tool_paths": tool_paths}, handle)
        with unittest.mock.patch.object(
            dtcommon, "effective_preferences", lambda keys, domain="": ({}, {})
        ):
            code = dependencies.main(
                ["--publish", "--config", config_path, "--status", status_path]
            )
        self.assertEqual(code, 0)
        manifest, error = artifacts.load(
            os.path.join(directory, "support", "dependencies.json"), dependencies.MANIFEST_SCHEMA
        )
        self.assertFalse(error, error)
        git = next(tool for tool in manifest["tools"] if tool["name"] == "git")
        self.assertEqual(git["resolved_path"], tool_paths["git"])
        self.assertTrue(git["path_overridden"])
        self.assertFalse(git["ok"])
        self.assertIn(tool_paths["git"], git["detail"])
        self.assertIsInstance(manifest["as_of_epoch"], float)
