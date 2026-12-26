"""The opt-in Git light, and the app's tool probe agreeing with the daemon's tool list.

The Git light runs only when `GitLightEnabled` is true: a fresh install checks no repositories
because a folder exists. The app decides whether to draw the setup triangle from its own probe,
since with `managed_python3` missing no daemon runs, so the paths it probes are parsed out of
`ToolProbe.swift` and compared with `dependencies.DEPENDENCIES`, the way the sidebar's categories
are compared with `categories.py`.
"""

import contextlib
import inspect
import io
import os
import pathlib
import re
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import artifacts
import categories
import checks_autopkg
import dependencies
import downtimer
import dtcommon
import dtconfig
import resolutions
import snoozes
from recheck_scenes import Scene, failure

SOURCES = pathlib.Path(__file__).resolve().parent.parent / "app" / "Sources" / "Downtimer"
# A `Tool(` call's first four arguments, across the lines the Swift formatter splits them over.
SWIFT_TOOL = re.compile(
    r'Tool\(\s*name: "([^"]+)",\s*defaultPath: "([^"]+)",\s*'
    r'preferenceKey: "([^"]+)",\s*requiredBy: "([^"]+)"'
)


def ran_lights(config: Dict[str, Any], only: Any = None) -> Tuple[List[str], str]:
    """The keys `iter_checks` ran, with each light's check replaced, and what it logged."""
    ran: List[str] = []

    def stub(light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
        ran.append(light_key)
        return dtcommon.make_light(light_key, light_key, True, "stub", [])

    output = io.StringIO()
    with unittest.mock.patch.object(downtimer, "run_one_check", stub):
        with contextlib.redirect_stdout(output):
            list(downtimer.iter_checks(config, only, False))
    return ran, output.getvalue()


class GitLightIsOptIn(unittest.TestCase):
    def test_off_by_default(self) -> None:
        self.assertIs(dtconfig.FALLBACK_DEFAULTS["git"]["enabled"], False)
        self.assertEqual(dtconfig.PREFERENCE_KEY_MAP["GitLightEnabled"], ("git", "enabled"))

    def test_a_full_run_skips_the_git_light_while_it_is_off(self) -> None:
        ran, output = ran_lights({})
        self.assertEqual(ran, ["apple", "thirdparty"])
        self.assertIn("git: off (GitLightEnabled is not true); not run", output)

    def test_the_git_agent_does_nothing_while_the_light_is_off(self) -> None:
        # The agent's own invocation, `--only git`, on a schedule that keeps firing.
        ran, _ = ran_lights({"git": {"enabled": False}}, ["git"])
        self.assertEqual(ran, [])

    def test_on_it_runs_in_square_order(self) -> None:
        ran, _ = ran_lights({"git": {"enabled": True}})
        self.assertEqual(ran, ["apple", "git", "thirdparty"])


# Every category the Git light owns, from the registry rather than a hand list.
GIT_CATEGORIES = categories.keys_of_lights([categories.LIGHT_GIT])


class OffDropsTheGitLightsWork(unittest.TestCase):
    """With the light off, nothing it found is listed and nothing it measured is counted.

    A scene publishes with the light on first, so every Git artifact is on disk when it is
    switched off: what is under test is that a publish drops them, not that none were written.
    """

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-git-off-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.scene = Scene(self.root)

    def published_on(self) -> None:
        scene = self.scene
        scene.inspect_into_records([scene.repository("alpha"), scene.repository("beta")], {})
        scene.fail("git", failure("repos_need_attention", "git-repos", 2))
        scene.publish_light_view()
        self.assertTrue(scene.rows("git-repos"), "the scene has no Git rows to drop")

    def publish_pass(self) -> Dict[str, Any]:
        """A light 1 pass with the light off, through the publish every light makes."""
        scene = self.scene
        scene.config["git"]["enabled"] = False
        apple = dtcommon.make_light("apple", "Apple", True, "fine", [])
        with unittest.mock.patch.object(downtimer, "publish_dependency_manifest"):
            _, stop_code = downtimer.publish_pass(
                scene.status_path, scene.config, [apple], dtcommon.utc_now()
            )
        self.assertIsNone(stop_code)
        status, error = artifacts.load(scene.status_path, resolutions.STATUS_SCHEMA)
        self.assertFalse(error, error)
        return status

    def test_a_published_report_has_no_git_category_rows(self) -> None:
        with self.scene.isolated():
            self.published_on()
            self.publish_pass()
        report, error = artifacts.load(self.scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
        self.assertFalse(error, error)
        self.assertEqual(
            [row["title"] for row in report["resolutions"] if row["category"] in GIT_CATEGORIES],
            [],
        )
        self.assertEqual(
            [entry for entry in report["verifications"] if entry["category"] in GIT_CATEGORIES],
            [],
        )
        self.assertEqual(sorted(set(report["checked"]) & GIT_CATEGORIES), [])
        # Nothing persistent is deleted: the next Git run with the light on lists them again.
        self.assertTrue(
            os.path.exists(os.path.join(self.scene.support, resolutions.GIT_RECORDS_FILENAME))
        )

    def test_status_records_the_git_light_as_off_not_its_last_verdict(self) -> None:
        with self.scene.isolated():
            self.published_on()
            status = self.publish_pass()
        git = next(light for light in status["lights"] if light["key"] == "git")
        self.assertIs(git.get("off"), True)
        self.assertEqual(git["failures"], [])
        self.assertNotIn(downtimer.CARRIED_NOTE, git["details"])
        self.assertTrue(status["all_pass"], "a Git verdict nobody asked for was counted")

    def test_a_recheck_of_a_git_category_answers_not_checked(self) -> None:
        with self.scene.isolated():
            self.published_on()
            self.scene.config["git"]["enabled"] = False
            before = self.scene.snapshot()
            code, outcome, _ = self.scene.recheck("git-repos")
            self.assertEqual(self.scene.snapshot(), before, "a re-check that looked at nothing")
            for category in sorted(GIT_CATEGORIES):
                rows, note, verified = resolutions.recheck_category(
                    category, self.scene.config, self.scene.status_path
                )
                self.assertEqual((rows, verified), ([], False), category)
                self.assertIn("light is off", note)
        self.assertEqual(code, 2, "exit 2 is could not tell; 0 would be cleared")
        self.assertEqual(outcome["outcome"], resolutions.RECHECK_UNKNOWN)
        self.assertIsNone(outcome["light_passed"])

    def test_a_recheck_of_another_category_drops_the_git_rows_too(self) -> None:
        # The re-check merges into the published report and keeps every category it did not
        # ask about, so with the light off it has to drop Git's as a light's publish does.
        with self.scene.isolated():
            self.published_on()
            self.scene.config["git"]["enabled"] = False
            self.scene.recheck("dependencies")
        report, _ = artifacts.load(self.scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
        self.assertEqual(
            [row["title"] for row in report["resolutions"] if row["category"] in GIT_CATEGORIES],
            [],
        )


class AllPassCountsOnlyTheLightsThatAreOn(unittest.TestCase):
    def lights(self, git: dtcommon.Light) -> List[dtcommon.Light]:
        apple = dtcommon.make_light("apple", "Apple", True, "fine", [])
        third = dtcommon.make_light("thirdparty", "Third-party", True, "fine", [])
        return [apple, git, third]

    def test_every_aggregate_ignores_the_git_light_while_it_is_off(self) -> None:
        lights = self.lights(dtcommon.off_light("git", "Git"))
        self.assertTrue(downtimer.build_status(lights, dtcommon.utc_now(), 0.0)["all_pass"])
        document: Dict[str, Any] = {"all_pass": False, "lights": [dict(light) for light in lights]}
        resolutions.refresh_all_pass(document)
        self.assertTrue(document["all_pass"], "a re-check's aggregate")
        snoozes.mark_lights(document, [])
        self.assertTrue(document["all_pass"], "a snooze's aggregate")

    def test_a_failing_git_light_that_is_on_still_counts(self) -> None:
        lights = self.lights(dtcommon.failed_light("git", "Git", "1 repo"))
        self.assertFalse(downtimer.build_status(lights, dtcommon.utc_now(), 0.0)["all_pass"])

    def test_no_light_on_is_not_everything_passing(self) -> None:
        self.assertFalse(dtcommon.lights_all_pass([dtcommon.off_light("git", "Git")]))


class ProbeAgreesWithTheDaemon(unittest.TestCase):
    def swift_tools(self) -> List[Tuple[str, str, str, str]]:
        source = (SOURCES / "ToolProbe.swift").read_text()
        block = source.split("static let tools: [Tool] = [", 1)[1].split("\n    ]", 1)[0]
        # One tuple of the four captured arguments per `Tool(` call.
        return [
            (match.group(1), match.group(2), match.group(3), match.group(4))
            for match in SWIFT_TOOL.finditer(block)
        ]

    def test_the_app_probes_every_dependency_where_the_daemon_looks(self) -> None:
        # In order, and every field: a tool moved, renamed or reassigned to another light on one
        # side alone is a triangle that disagrees with the lights.
        expected = [
            (
                entry["name"],
                entry["default_path"],
                entry["preference_key"],
                entry["required_by"],
            )
            for entry in dependencies.DEPENDENCIES
        ]
        self.assertEqual(self.swift_tools(), expected)

    def test_the_interpreter_phrase_matches(self) -> None:
        source = (SOURCES / "ToolProbe.swift").read_text()
        python_entry = dependencies.DEPENDENCIES_BY_NAME["managed_python3"]
        self.assertIn(
            'static let pythonRequiredBy = "{}"'.format(python_entry["required_by"]), source
        )

    def test_the_hints_read_the_kinds_the_daemon_counts(self) -> None:
        # `ToolProbe.WouldAddKind`'s raw values against the kinds light 3's autopkg gap writes: a
        # kind renamed on one side alone would leave every hint without its number, silently.
        source = (SOURCES / "ToolProbe.swift").read_text()
        block = source.split("enum WouldAddKind: String, CaseIterable {", 1)[1].split("}", 1)[0]
        swift_kinds = re.findall(r'case \w+ = "([^"]+)"', block)
        gaps, _ = checks_autopkg.coverage_without_autopkg([], 0, [], [], [])
        self.assertEqual(len(swift_kinds), 3, block)
        self.assertLessEqual(set(swift_kinds), set(gaps[0]["would_add_detail"]))

    def test_the_settings_tab_shows_the_daemon_default_roots(self) -> None:
        source = (SOURCES / "SetupModel.swift").read_text()
        line = re.search(r"static let defaultRoots = \[(.*)\]", source)
        assert line is not None
        swift_roots = re.findall(r'"([^"]+)"', line.group(1))
        self.assertEqual(swift_roots, dtconfig.FALLBACK_DEFAULTS["git"]["roots"])

    def test_setup_complete_counts_what_the_setup_bar_counts(self) -> None:
        # The daemon starts the out-of-scope sweep when the bar would be full, so the tools, the
        # interpreter floor and the Command Line Tools' path must be the bar's, in its order.
        progress = (SOURCES / "SetupProgress.swift").read_text()
        block = progress.split("var toolName: String? {", 1)[1].split("\n        }", 1)[0]
        bar_tools = re.findall(r'return "([^"]+)"', block)
        self.assertEqual(tuple(bar_tools), dependencies.SETUP_TOOLS)
        probe = (SOURCES / "ToolProbe.swift").read_text()
        self.assertIn(
            'static let commandLineToolsGit = "{}"'.format(dependencies.COMMAND_LINE_TOOLS_GIT),
            probe,
        )
        floor = ".".join(str(part) for part in dependencies.SETUP_PYTHON_MINIMUM)
        self.assertIn('static let fullPowerPythonMinimum = "{}"'.format(floor), probe)

    def test_the_app_prefers_the_same_git(self) -> None:
        # git's `preferred_path` is the only one, and the probe names it in git's `Tool(`.
        source = (SOURCES / "ToolProbe.swift").read_text()
        block = source.split('name: "git"', 1)[1].split("),", 1)[0]
        self.assertIn("preferredPath: ToolProbe.commandLineToolsGit", block)
        self.assertEqual(
            dependencies.DEPENDENCIES_BY_NAME["git"]["preferred_path"],
            dependencies.COMMAND_LINE_TOOLS_GIT,
        )

    def test_the_app_reads_the_same_key(self) -> None:
        source = (SOURCES / "AppConfig.swift").read_text()
        self.assertIn('static let gitLightPreferenceKey = "GitLightEnabled"', source)
        self.assertIn("static let defaultGitLightEnabled = false", source)


class ScopeSweepWaitsForSetup(unittest.TestCase):
    """The all-disk sweep for apps outside app_dirs starts on a new Mac only once setup is done."""

    def setUp(self) -> None:
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch)

    def present(self, name: str) -> str:
        path = os.path.join(self.scratch, name)
        with open(path, "w"):
            pass
        return path

    def config(self, missing: Tuple[str, ...] = (), scope: Any = None) -> Dict[str, Any]:
        # A dict comprehension: every setup tool at a fixture path, absent for those `missing`.
        tool_paths = {
            name: os.path.join(self.scratch, "absent-" + name)
            if name in missing
            else self.present(name)
            for name in dependencies.SETUP_TOOLS
        }
        return {"tool_paths": tool_paths, "autopkg": {"scope_check": scope}}

    def tools_git(self, present: bool) -> Any:
        path = self.present("git") if present else os.path.join(self.scratch, "absent-git")
        return unittest.mock.patch.object(dependencies, "COMMAND_LINE_TOOLS_GIT", path)

    def test_setup_is_complete_when_every_milestone_is_present(self) -> None:
        with self.tools_git(present=True):
            self.assertEqual(dependencies.setup_missing(self.config()), [])
            self.assertEqual(checks_autopkg.scope_check_decision(self.config()), (True, []))

    def test_unset_it_waits_and_says_so_rather_than_counting_nothing(self) -> None:
        config = self.config(missing=("osqueryi", "managed_python3", "autopkg"))
        with self.tools_git(present=False):
            self.assertEqual(
                dependencies.setup_missing(config),
                ["Command Line Tools", "autopkg", "managed_python3", "osqueryi"],
            )
            runs, lines = checks_autopkg.scope_check_decision(config)
        self.assertFalse(runs)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("waiting on setup", lines[0])
        self.assertIn(
            "Command Line Tools, autopkg, managed_python3, osqueryi are present", lines[0]
        )
        self.assertNotIn(" 0 ", lines[0], "waiting must not read as a count of none")

    def test_an_interpreter_below_the_bar_floor_is_not_setup_complete(self) -> None:
        with (
            self.tools_git(present=True),
            unittest.mock.patch.object(dependencies.sys, "version_info", (3, 14, 5)),
        ):
            self.assertEqual(dependencies.setup_missing(self.config()), ["managed_python3"])

    def test_a_value_set_by_the_operator_or_a_profile_decides_outright(self) -> None:
        with self.tools_git(present=False):
            for scope in (True, False):
                with self.subTest(scope=scope):
                    config = self.config(missing=dependencies.SETUP_TOOLS, scope=scope)
                    self.assertEqual(checks_autopkg.scope_check_decision(config), (scope, []))

    def test_the_light_details_carry_the_waiting_line(self) -> None:
        # Read from the light itself: the waiting line replaces the sweep's lines in its details.
        source = inspect.getsource(checks_autopkg.check_autopkg)
        self.assertIn('details.extend(evidence["unscanned"] or scope_waiting)', source)


if __name__ == "__main__":
    unittest.main()
