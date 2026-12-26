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
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, Sequence, Tuple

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
        # The Git light on, so every tool is one a light that is on reads.
        self.config: Dict[str, Any] = {"tool_paths": {}, "git": {"enabled": True}}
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


class OnlyWhatALightReadsIsMeasuredAndOnlyWhenItChanged(unittest.TestCase):
    """A publish runs no tool only a light that is off reads, and no tool unchanged since a kept
    verdict: every light's publish measured all five, `/usr/bin/git` with the Git light off too."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-deps-kept-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.addCleanup(dependencies._fresh_refusals.clear)
        self.support = os.path.join(self.directory, "support")
        os.makedirs(self.support)
        self.config: Dict[str, Any] = {"tool_paths": {}, "git": {"enabled": False}}
        for entry in dependencies.DEPENDENCIES:
            path = os.path.join(self.directory, entry["name"])
            with open(path, "w"):
                pass
            self.config["tool_paths"][entry["name"]] = path
        self.signed: List[str] = []
        self.versioned: List[str] = []

    def signature(self, path: str, requirement: str) -> Tuple[bool, str]:
        self.signed.append(os.path.basename(path))
        return True, "signature fixture"

    def version(self, path: str, argv: List[str]) -> str:
        self.versioned.append(os.path.basename(path))
        return "99.0.0"

    def measure(self) -> Dict[str, dependencies.Verdict]:
        with (
            unittest.mock.patch.object(dependencies, "verify_signature", self.signature),
            unittest.mock.patch.object(dependencies, "read_version", self.version),
        ):
            return dependencies.measure_all(self.config, self.support)

    def test_a_pass_that_only_reused_verdicts_takes_no_lock_and_reads_nothing_again(self) -> None:
        # Every light's publish took the state lock's exclusive hold and read the file again
        # to merge nothing.
        self.measure()
        locked: List[str] = []

        @contextlib.contextmanager
        def recording_lock(path: str) -> Generator[str, None, None]:
            locked.append(path)
            yield ""

        status_path = os.path.join(self.support, "status.json")
        with (
            unittest.mock.patch.object(dependencies, "verify_signature", self.signature),
            unittest.mock.patch.object(dependencies, "read_version", self.version),
            unittest.mock.patch.object(dependencies.artifacts, "state_lock", recording_lock),
        ):
            dependencies.measure_all(self.config, self.support, status_path)
        self.assertEqual(locked, [])

    def test_git_is_never_run_with_the_git_light_off(self) -> None:
        verdicts = self.measure()
        self.assertNotIn("git", self.signed + self.versioned)
        self.assertNotIn("git", verdicts)
        manifest = dependencies.manifest_report(self.config, verdicts)
        git = next(tool for tool in manifest["tools"] if tool["name"] == "git")
        self.assertEqual((git["ok"], git["measured"]), (False, False))
        self.assertIn("Git light is off", git["detail"])

    def test_an_unchanged_tool_is_not_run_again(self) -> None:
        first = self.measure()
        self.assertTrue(self.signed and self.versioned)
        self.signed.clear()
        self.versioned.clear()
        second = self.measure()
        self.assertEqual((self.signed, self.versioned), ([], []))
        self.assertEqual(first, second)

    def test_a_changed_tool_is_run_again(self) -> None:
        self.measure()
        self.signed.clear()
        self.versioned.clear()
        with open(self.config["tool_paths"]["osqueryi"], "w") as handle:
            handle.write("a new build")
        self.measure()
        self.assertEqual((self.signed, self.versioned), (["osqueryi"], ["osqueryi"]))

    def test_a_rewrite_that_restores_size_and_mtime_is_run_again(self) -> None:
        path = self.config["tool_paths"]["osqueryi"]
        with open(path, "w") as handle:
            handle.write("build one")
        before = os.stat(path)
        self.measure()
        self.signed.clear()
        # The same size, written in place, with the mtime set back: only the ctime moves.
        time.sleep(0.01)
        with open(path, "r+") as handle:
            handle.write("build two")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.measure()
        self.assertIn("osqueryi", self.signed)

    def test_a_changed_mode_is_run_again(self) -> None:
        self.measure()
        self.signed.clear()
        os.chmod(self.config["tool_paths"]["osqueryi"], 0o600)
        self.measure()
        self.assertIn("osqueryi", self.signed)

    def test_a_shim_is_run_again_when_the_git_it_runs_changes(self) -> None:
        developer = os.path.join(self.directory, "Developer")
        dispatched = os.path.join(developer, "usr", "bin", "git")
        os.makedirs(os.path.dirname(dispatched))
        with open(dispatched, "w") as handle:
            handle.write("git one")
        shim = self.config["tool_paths"]["git"]
        self.config["git"]["enabled"] = True
        with (
            unittest.mock.patch.object(dependencies, "XCODE_SHIMS", (os.path.realpath(shim),)),
            unittest.mock.patch.dict(os.environ, {"DEVELOPER_DIR": developer}),
        ):
            self.measure()
            self.signed.clear()
            self.measure()
            self.assertNotIn("git", self.signed)
            with open(dispatched, "w") as handle:
                handle.write("git two, longer")
            self.measure()
        self.assertIn("git", self.signed)

    def test_a_shim_whose_dispatched_git_is_a_script_run_by_the_shim_keeps_nothing(self) -> None:
        developer = os.path.join(self.directory, "Developer")
        dispatched = os.path.join(developer, "usr", "bin", "git")
        os.makedirs(os.path.dirname(dispatched))
        shim = self.config["tool_paths"]["git"]
        with open(dispatched, "w") as handle:
            handle.write("#!{}\n".format(shim))
        with (
            unittest.mock.patch.object(dependencies, "XCODE_SHIMS", (os.path.realpath(shim),)),
            unittest.mock.patch.dict(os.environ, {"DEVELOPER_DIR": developer}),
        ):
            self.assertEqual(dependencies.file_fingerprint(shim), [])

    def test_a_shim_whose_dispatched_git_links_back_to_it_keeps_nothing(self) -> None:
        # It recursed until RecursionError, raised from `measure_all` before the first status
        # write, so every light's publish failed.
        developer = os.path.join(self.directory, "Developer")
        dispatched = os.path.join(developer, "usr", "bin", "git")
        os.makedirs(os.path.dirname(dispatched))
        shim = self.config["tool_paths"]["git"]
        os.symlink(shim, dispatched)
        with (
            unittest.mock.patch.object(dependencies, "XCODE_SHIMS", (os.path.realpath(shim),)),
            unittest.mock.patch.dict(os.environ, {"DEVELOPER_DIR": developer}),
        ):
            self.assertEqual(dependencies.file_fingerprint(shim, "git"), [])

    def test_a_shim_whose_developer_dir_names_xcode_itself_keeps_its_verdict(self) -> None:
        xcode = os.path.join(self.directory, "Xcode.app")
        dispatched = os.path.join(xcode, "Contents", "Developer", "usr", "bin", "git")
        os.makedirs(os.path.dirname(dispatched))
        with open(dispatched, "w") as handle:
            handle.write("git")
        shim = self.config["tool_paths"]["git"]
        with (
            unittest.mock.patch.object(dependencies, "XCODE_SHIMS", (os.path.realpath(shim),)),
            unittest.mock.patch.dict(os.environ, {"DEVELOPER_DIR": xcode}),
        ):
            self.assertNotEqual(dependencies.file_fingerprint(shim), [])

    def test_a_script_on_the_python3_shim_follows_the_python_it_runs(self) -> None:
        # /usr/bin/python3 is an xcrun shim, like /usr/bin/git: a script naming it runs the
        # developer directory's python3, and a switch of that kept the script's verdict.
        # Stat'ed only, never run.
        if not os.path.isfile("/usr/bin/python3"):
            self.skipTest("no /usr/bin/python3 on this Mac")
        developer = os.path.join(self.directory, "Developer")
        dispatched = os.path.join(developer, "usr", "bin", "python3")
        os.makedirs(os.path.dirname(dispatched))
        with open(dispatched, "w") as handle:
            handle.write("python one")
        script = os.path.join(self.directory, "tool")
        with open(script, "w") as handle:
            handle.write("#!/usr/bin/python3\n")
        with unittest.mock.patch.dict(os.environ, {"DEVELOPER_DIR": developer}):
            before = dependencies.file_fingerprint(script)
            with open(dispatched, "w") as handle:
                handle.write("python two, longer")
            after = dependencies.file_fingerprint(script)
        self.assertNotEqual(before, [])
        self.assertNotEqual(before, after)

    def test_autopkg_is_run_again_when_its_library_version_changes(self) -> None:
        library = os.path.join(self.directory, "AutoPkgInstall")
        script = os.path.join(library, "autopkg")
        version = os.path.join(library, "autopkglib", "version.plist")
        os.makedirs(os.path.dirname(version))
        for path in (script, version):
            with open(path, "w") as handle:
                handle.write("one")
        self.config["tool_paths"]["autopkg"] = script
        self.measure()
        self.versioned.clear()
        with open(version, "w") as handle:
            handle.write("two, longer")
        self.measure()
        # Unsigned by design, so its version flag is what runs again.
        self.assertIn("autopkg", self.versioned)

    def test_a_renamed_autopkg_launcher_still_has_its_library_fingerprinted(self) -> None:
        # Named by the dependency, not the file: a launcher installed as `autopkg-stable` runs
        # the same library, whose version an upgrade rewrites.
        library = os.path.join(self.directory, "AutoPkgInstall")
        script = os.path.join(library, "autopkg-stable")
        version = os.path.join(library, "autopkglib", "version.plist")
        os.makedirs(os.path.dirname(version))
        for path in (script, version):
            with open(path, "w") as handle:
                handle.write("one")
        self.config["tool_paths"]["autopkg"] = script
        self.measure()
        self.versioned.clear()
        with open(version, "w") as handle:
            handle.write("two, longer")
        self.measure()
        # Run again under the name it was installed as.
        self.assertIn("autopkg-stable", self.versioned)

    def test_autopkg_is_run_again_when_its_interpreter_changes(self) -> None:
        # The launcher's `#!` interpreter (`/usr/local/autopkg/python` upstream) runs it:
        # removed, the kept acceptance stood while a fresh run failed.
        interpreter = os.path.join(self.directory, "python")
        with open(interpreter, "w") as handle:
            handle.write("one")
        script = os.path.join(self.directory, "autopkg-script")
        with open(script, "w") as handle:
            handle.write("#!{} -s\nprint()\n".format(interpreter))
        self.config["tool_paths"]["autopkg"] = script
        self.measure()
        self.versioned.clear()
        with open(interpreter, "w") as handle:
            handle.write("two, longer")
        self.measure()
        self.assertIn("autopkg-script", self.versioned)

    def test_a_script_whose_interpreter_does_not_read_keeps_nothing(self) -> None:
        script = os.path.join(self.directory, "autopkg-script")
        with open(script, "w") as handle:
            handle.write("#!/nonexistent/python\n")
        self.assertEqual(dependencies.file_fingerprint(script, "autopkg"), [])
        with open(script, "w") as handle:
            # Found on PATH when it runs, so which file that is is not known here.
            handle.write("#!/usr/bin/env python3\n")
        self.assertEqual(dependencies.file_fingerprint(script, "autopkg"), [])

    def test_a_shell_wrapper_keeps_nothing(self) -> None:
        # A `/bin/sh` wrapper runs whatever its body names: its target downgraded below the
        # floor, the kept acceptance of the unchanged wrapper and shell stood.
        for shell in ("/bin/sh", "/bin/zsh", "/bin/bash"):
            with self.subTest(shell=shell):
                wrapper = os.path.join(self.directory, "autopkg-wrapper")
                with open(wrapper, "w") as handle:
                    handle.write('#!{}\nexec /opt/autopkg/autopkg "$@"\n'.format(shell))
                self.assertEqual(dependencies.file_fingerprint(wrapper, "autopkg"), [])

    def test_only_a_python_launcher_keeps_a_verdict(self) -> None:
        # A denylist of shell names missed a perl exec wrapper, `arch -arm64 /bin/sh`, and a
        # link to /bin/sh named otherwise: each kept the acceptance after its target changed.
        disguised = os.path.join(self.directory, "python")
        os.symlink("/bin/sh", disguised)
        for line in ("/usr/bin/perl", "/usr/bin/arch -arm64 /bin/sh", disguised):
            with self.subTest(line=line):
                wrapper = os.path.join(self.directory, "autopkg-wrapper")
                with open(wrapper, "w") as handle:
                    handle.write("#!{}\nexec /opt/autopkg/autopkg\n".format(line))
                self.assertEqual(dependencies.file_fingerprint(wrapper, "autopkg"), [])
        framework = os.path.join(self.directory, "Python.app", "Contents", "MacOS", "Python")
        os.makedirs(os.path.dirname(framework))
        with open(framework, "w") as handle:
            handle.write("interpreter")
        launcher = os.path.join(self.directory, "autopkg-python")
        os.symlink(framework, launcher)
        script = os.path.join(self.directory, "autopkg-launcher")
        with open(script, "w") as handle:
            handle.write("#!{}\n".format(launcher))
        # autopkg's own `/usr/local/autopkg/python`, a link to the framework's `Python`.
        self.assertNotEqual(dependencies.file_fingerprint(script, "autopkg"), [])

    def test_a_named_pipe_at_a_tool_path_does_not_hang_the_fingerprint(self) -> None:
        # Opened to read its `#!` line, a FIFO with no writer blocked the publish for ever.
        pipe = os.path.join(self.directory, "autopkg-pipe")
        os.mkfifo(pipe)
        found: List[Any] = []
        worker = threading.Thread(
            target=lambda: found.append(dependencies.file_fingerprint(pipe, "autopkg")), daemon=True
        )
        worker.start()
        worker.join(3)
        if worker.is_alive():
            # Let the blocked open go, so the test's thread ends.
            with open(pipe, "w"):
                pass
            self.fail("the fingerprint blocked on the pipe")
        self.assertEqual(found, [[]])

    def test_a_script_naming_itself_as_its_interpreter_keeps_nothing(self) -> None:
        # A `#!` naming the script itself, or two scripts naming each other, recursed until
        # RecursionError and ended the publish before the first status write.
        first = os.path.join(self.directory, "first")
        second = os.path.join(self.directory, "second")
        with open(first, "w") as handle:
            handle.write("#!{}\n".format(second))
        with open(second, "w") as handle:
            handle.write("#!{}\n".format(first))
        self_named = os.path.join(self.directory, "self")
        with open(self_named, "w") as handle:
            handle.write("#!{}\n".format(self_named))
        self.assertEqual(dependencies.file_fingerprint(first, "autopkg"), [])
        self.assertEqual(dependencies.file_fingerprint(self_named, "autopkg"), [])

    def test_a_file_swapped_during_the_measurement_is_not_kept(self) -> None:
        # The tool's path is a link. It points at another file while the signature is checked and
        # back afterwards, so the file fingerprinted before is not the file measured, and is
        # unchanged afterwards: only the second fingerprint tells them apart.
        first = os.path.join(self.directory, "osqueryi-first")
        other = os.path.join(self.directory, "osqueryi-other")
        for target in (first, other):
            with open(target, "w") as handle:
                handle.write(target)
        link = os.path.join(self.directory, "osqueryi-link")
        os.symlink(first, link)
        self.config["tool_paths"]["osqueryi"] = link

        def point(target: str) -> None:
            os.unlink(link)
            os.symlink(target, link)

        def swapping(signed_path: str, requirement: str) -> Tuple[bool, str]:
            if signed_path == link:
                point(other)
            return self.signature(signed_path, requirement)

        with (
            unittest.mock.patch.object(dependencies, "verify_signature", swapping),
            unittest.mock.patch.object(dependencies, "read_version", self.version),
        ):
            dependencies.measure_all(self.config, self.support)
        point(first)
        self.signed.clear()
        self.measure()
        self.assertIn("osqueryi-link", self.signed)

    def test_the_file_fingerprinted_is_the_file_measured(self) -> None:
        # A preferred osqueryi appears after the pass picked the fallback: the verdict kept
        # under the fallback's fingerprint is the fallback's, so the newcomer is never measured.
        fallback = self.config["tool_paths"]["osqueryi"]
        newcomer = os.path.join(self.directory, "osqueryi-newcomer")
        with open(newcomer, "w") as handle:
            handle.write("newcomer")
        real = dependencies.resolve_path
        picked: List[str] = []

        def appearing(name: str, config: Dict[str, Any]) -> str:
            if name != "osqueryi":
                return real(name, config)
            picked.append(name)
            return fallback if len(picked) == 1 else newcomer

        with unittest.mock.patch.object(dependencies, "resolve_path", appearing):
            self.measure()
        self.assertIn("osqueryi", self.signed)
        self.assertNotIn("osqueryi-newcomer", self.signed)

    def test_a_kept_verdict_of_a_tool_whose_light_is_off_is_not_reported(self) -> None:
        # Settings says NOT CHECKED for git once the Git light is off, and the verdict stays on
        # disk for when it is on again.
        self.config["git"]["enabled"] = True
        self.measure()
        self.config["git"]["enabled"] = False
        self.assertNotIn("git", self.measure())
        self.assertIn("git", dependencies.read_kept_verdicts(self.support))

    def test_a_verdict_only_reused_does_not_overwrite_one_kept_meanwhile(self) -> None:
        # This pass reuses git's kept verdict and measures a changed osqueryi; meanwhile another
        # pass keeps a newer git verdict. Written back, the reused copy replaced it.
        self.config["git"]["enabled"] = True
        self.measure()
        with open(self.config["tool_paths"]["osqueryi"], "w") as handle:
            handle.write("a new build")
        real = dependencies.measure_dependency

        def meanwhile(name: str, config: Dict[str, Any], path: str = "") -> dependencies.Verdict:
            if name == "osqueryi":
                newer = dict(dependencies.read_kept_verdicts(self.support)["git"])
                # Later than the first, and not in the future, which orders before any.
                newer["measured_epoch"] = time.time()
                newer_stamps.append(newer["measured_epoch"])
                self.assertEqual(dependencies.keep_verdicts(self.support, "", [newer]), "")
            return real(name, config, path)

        newer_stamps: List[float] = []
        with unittest.mock.patch.object(dependencies, "measure_dependency", meanwhile):
            self.measure()
        kept = dependencies.read_kept_verdicts(self.support)["git"]["measured_epoch"]
        self.assertEqual(kept, newer_stamps[0])

    def test_a_lights_fresh_refusal_overrides_and_evicts_a_kept_acceptance(self) -> None:
        # The Git light measured git afresh and failed for it, while the publish after it reused
        # the kept pass: the light said git failed and Settings said it passed.
        self.config["git"]["enabled"] = True
        self.measure()
        with (
            unittest.mock.patch.object(dependencies, "verify_signature", self.signature),
            unittest.mock.patch.object(dependencies, "read_version", lambda path, argv: ""),
        ):
            _, failures = dependencies.verify_for_light("git", self.config)
        self.assertEqual([failure["reason"] for failure in failures], ["dependency_unusable"])
        verdicts = self.measure()
        self.assertFalse(verdicts["git"][0])
        self.assertNotIn("git", dependencies.read_kept_verdicts(self.support))

    def test_an_acceptance_older_than_a_refusal_kept_meanwhile_is_not_kept(self) -> None:
        # This pass accepts autopkg; before it writes, another pass refuses the same unchanged
        # file and writes. Written last, this pass's older acceptance was reused by the next
        # publish without a probe.
        self.config["git"]["enabled"] = True
        real = dependencies.measure_dependency
        refusing: List[bool] = []
        meanwhile_ran: List[bool] = []

        # managed_python3 is measured after autopkg in DEPENDENCIES' order, so the other pass
        # runs once this one has accepted autopkg.
        def measured(name: str, config: Dict[str, Any], path: str = "") -> dependencies.Verdict:
            if name == "managed_python3" and not meanwhile_ran:
                meanwhile_ran.append(True)
                refusing.append(True)
                dependencies.measure_all(self.config, self.support)
                refusing.clear()
            if name == "autopkg" and refusing:
                return False, "autopkg: refused", ""
            return real(name, config, path)

        with unittest.mock.patch.object(dependencies, "measure_dependency", measured):
            self.measure()
        self.assertNotIn("autopkg", dependencies.read_kept_verdicts(self.support))
        asked: List[str] = []

        def recording(name: str, config: Dict[str, Any], path: str = "") -> dependencies.Verdict:
            asked.append(name)
            return real(name, config, path)

        with unittest.mock.patch.object(dependencies, "measure_dependency", recording):
            self.measure()
        self.assertIn("autopkg", asked)

    def test_a_tool_decided_with_nothing_to_keep_drops_no_newer_refusal(self) -> None:
        # This pass accepts osqueryi, but the file changed during the probe, so it keeps
        # nothing. Meanwhile another pass refused the file and kept that. Treated as decided,
        # this pass's write deleted the refusal, and an older acceptance written next stood.
        real = dependencies.measure_dependency
        refusing: List[bool] = []

        def measured(name: str, config: Dict[str, Any], path: str = "") -> dependencies.Verdict:
            if name == "osqueryi" and not refusing:
                refusing.append(True)
                dependencies.measure_all(self.config, self.support)
                with open(self.config["tool_paths"]["osqueryi"], "a") as handle:
                    handle.write(" changed")
                return real(name, config, path)
            if name == "osqueryi":
                return False, "osqueryi: refused", ""
            return real(name, config, path)

        with unittest.mock.patch.object(dependencies, "measure_dependency", measured):
            self.measure()
        kept = dependencies.read_verdict_entries(self.support)
        self.assertIs(kept["osqueryi"]["accepted"], False)

    def test_a_future_dated_entry_does_not_outrank_a_fresh_one(self) -> None:
        # Kept while the clock ran ahead: once corrected, every later probe lost the ordering
        # to it, so a future acceptance was reused beside refusing lights.
        future = dependencies.refusal_entry("git", "/g", ["f"], time.time() + 86400)
        future["accepted"] = True
        fresh = dependencies.refusal_entry("git", "/g", ["f"], time.time())
        self.assertIs(dependencies.newer_entry(future, fresh), fresh)

    def test_a_tool_path_with_a_nul_has_no_fingerprint(self) -> None:
        # From JSON, a path with a NUL raised ValueError before the first status write.
        self.assertEqual(dependencies.file_fingerprint("/usr/local/bin/auto\x00pkg"), [])
        self.config["tool_paths"]["autopkg"] = "/usr/local/bin/auto\x00pkg"
        verdicts = self.measure()
        self.assertFalse(verdicts["autopkg"][0])

    def test_a_verdict_another_light_kept_meanwhile_is_not_dropped(self) -> None:
        # This pass has the Git light off and decides nothing about git. While it measures, a
        # pass with git on keeps git's verdict; this pass's write must merge into that file.
        status_path = os.path.join(self.support, "status.json")
        git_on = dict(self.config, git={"enabled": True})
        real = dependencies.measure_dependency

        def meanwhile(name: str, config: Dict[str, Any], path: str = "") -> dependencies.Verdict:
            if name == "osqueryi" and not meanwhile_ran:
                meanwhile_ran.append(True)
                dependencies.measure_all(git_on, self.support, status_path)
            return real(name, config, path)

        meanwhile_ran: List[bool] = []
        with (
            unittest.mock.patch.object(dependencies, "verify_signature", self.signature),
            unittest.mock.patch.object(dependencies, "read_version", self.version),
            unittest.mock.patch.object(dependencies, "measure_dependency", meanwhile),
        ):
            dependencies.measure_all(self.config, self.support, status_path)
        kept = dependencies.read_kept_verdicts(self.support)
        self.assertIn("git", kept)
        self.assertIn("osqueryi", kept)

    def test_an_old_verdict_is_taken_again(self) -> None:
        self.measure()
        self.signed.clear()
        later = dependencies.time.time() + dependencies.VERDICT_MAX_AGE_SECONDS + 1
        with unittest.mock.patch.object(dependencies.time, "time", lambda: later):
            self.measure()
        self.assertIn("osqueryi", self.signed)

    def test_a_refusal_is_never_kept(self) -> None:
        with (
            unittest.mock.patch.object(
                dependencies, "verify_signature", lambda path, requirement: (False, "refused")
            ),
            unittest.mock.patch.object(dependencies, "read_version", self.version),
        ):
            dependencies.measure_all(self.config, self.support)
        self.measure()
        self.assertIn("osqueryi", self.signed)

    def test_the_report_has_no_row_for_a_tool_it_did_not_measure(self) -> None:
        import resolutions

        verdicts = self.measure()
        rows = resolutions.resolve_dependencies(self.config, "", verdicts)
        self.assertEqual(rows, [])


class TheSettingsPreflightPublishes(unittest.TestCase):
    """`--publish` measures the configured tools and writes dependencies.json, under the lock."""

    def test_publish_writes_the_manifest_for_the_loaded_config(self) -> None:
        import artifacts
        import dtconfig

        directory = tempfile.mkdtemp(prefix="downtimer-deps-publish-")
        self.addCleanup(shutil.rmtree, directory, True)
        status_path = os.path.join(directory, "status.json")
        # Every tool a file in the fixture, never one installed on this Mac: with none installed
        # (a clean Mac) nothing had a fingerprint, nothing was kept, and the merge's lock was
        # not taken.
        tool_paths: Dict[str, str] = {}
        for name in dependencies.DEPENDENCIES_BY_NAME:
            tool_paths[name] = os.path.join(directory, name)
            with open(tool_paths[name], "w") as handle:
                handle.write(name)
        config = {"status_path": status_path, "tool_paths": tool_paths, "git": {"enabled": True}}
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
                lambda name, config, path="": (True, name + ": fixture", "1.2.3"),
            ),
            unittest.mock.patch.object(artifacts, "state_lock", recording_lock),
        ):
            code = dependencies.main(["--publish", "--config", "/nonexistent/config.json"])
        self.assertEqual(code, 0)
        # The verdict cache's merge, then the manifest's publish, both under the daemon's lock.
        self.assertEqual(locked, [status_path, status_path])
        manifest, error = artifacts.load(
            os.path.join(directory, "dependencies.json"), dependencies.MANIFEST_SCHEMA
        )
        self.assertFalse(error, error)
        git = next(tool for tool in manifest["tools"] if tool["name"] == "git")
        self.assertEqual((git["resolved_path"], git["found_version"]), (tool_paths["git"], "1.2.3"))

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
                dependencies,
                "measure_dependency",
                lambda name, config, path="": (True, name, "1.2.3"),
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
                dependencies,
                "measure_dependency",
                lambda name, config, path="": (True, "fixture", ""),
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
            json.dump({"tool_paths": tool_paths, "git": {"enabled": True}}, handle)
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
