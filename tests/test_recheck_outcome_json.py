"""The `--outcome-json` line the window parses, pinned key by key and type by type.

`dtcommon.log` writes to stdout, so the contract is about position: with the flag, the last
non-empty line of stdout is exactly one JSON object with these keys and no others. The window
compares `category` and `path` against what it sent and sets the report aside if either
differs, and it lets the exit code win over `outcome` - so both echoes are exact, and the two
answers come from one value and cannot disagree.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, Tuple

import dtconfig
import resolutions
from recheck_scenes import SCENARIOS, Scene

KEY_TYPES: Dict[str, Tuple[type, ...]] = {
    "schema": (int,),
    "category": (str,),
    "path": (str,),
    "outcome": (str,),
    "note": (str,),
    "summary": (str,),
    "items_cleared": (int,),
    "items_left": (int,),
    "open_rows": (int,),
    "light": (str,),
    "light_reasons_open": (int,),
    "light_passed": (bool, type(None)),
    "checked_utc": (str,),
}
EXIT_FOR = {
    resolutions.RECHECK_CLEARED: 0,
    resolutions.RECHECK_OPEN: 1,
    resolutions.RECHECK_UNKNOWN: 2,
}
UTC = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
LOG_LINE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ ")
DAEMON = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")


class OutcomeCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-outcome-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def scene(self, name: str) -> Scene:
        root = os.path.join(self.root, name)
        os.makedirs(root)
        return Scene(root)

    def assert_contract(self, code: int, document: Dict[str, Any], output: str) -> None:
        self.assertEqual(set(document), set(KEY_TYPES), "keys added or dropped")
        for key, allowed in KEY_TYPES.items():
            # `type(...) in`, not isinstance: a bool is an int to isinstance, and a count that
            # arrives as `true` is not a count.
            self.assertIn(type(document[key]), allowed, "{} is {!r}".format(key, document[key]))
        self.assertEqual(document["schema"], resolutions.OUTCOME_SCHEMA)
        self.assertEqual(resolutions.OUTCOME_SCHEMA, 1)
        self.assertRegex(document["checked_utc"], UTC)
        self.assertIn(document["outcome"], EXIT_FOR)
        self.assertEqual(code, EXIT_FOR[document["outcome"]], "the exit code and outcome disagree")
        lines = [line for line in output.splitlines() if line.strip()]
        self.assertEqual(json.loads(lines[-1]), document)
        for line in lines[:-1]:
            self.assertRegex(line, LOG_LINE, "only log lines come before the object")


class TheLastLineIsTheObject(OutcomeCase):
    def test_every_outcome_carries_exactly_these_keys_and_types(self) -> None:
        cli_tools_scenario = SCENARIOS["cli-tools"]
        seen = set()
        for name, prepare in (
            ("cleared", cli_tools_scenario.remedy),
            ("open", lambda scene: None),
            ("unknown", cli_tools_scenario.blindfolds()["cli-tools.json missing"]),
        ):
            with self.subTest(outcome=name):
                scene = self.scene(name)
                with scene.isolated():
                    cli_tools_scenario.build(scene)
                    prepare(scene)
                    code, document, output = scene.recheck("cli-tools")
                self.assert_contract(code, document, output)
                self.assertEqual(document["outcome"], name)
                self.assertEqual(document["light"], "thirdparty")
                seen.add(document["outcome"])
        self.assertEqual(seen, set(EXIT_FOR), "all three answers were exercised")

    def test_the_light_fields_follow_the_answer(self) -> None:
        scenario = SCENARIOS["cli-tools"]
        scene = self.scene("light")
        with scene.isolated():
            scenario.build(scene)
            code, document, _ = scene.recheck("cli-tools")
            self.assertEqual((code, document["light_passed"]), (1, False))
            self.assertEqual(document["light_reasons_open"], 1)
            self.assertEqual(document["open_rows"], 1)
            scenario.remedy(scene)
            code, document, _ = scene.recheck("cli-tools")
            self.assertEqual((code, document["light_passed"]), (0, True))
            self.assertEqual((document["light_reasons_open"], document["open_rows"]), (0, 0))

    def test_without_the_flag_nothing_but_the_log_is_printed(self) -> None:
        scenario = SCENARIOS["cli-tools"]
        scene = self.scene("bare")
        with scene.isolated():
            scenario.build(scene)
            code, _, output = scene.recheck("cli-tools", json_line=False)
        self.assertEqual(code, 1)
        for line in output.splitlines():
            if line.strip():
                self.assertRegex(line, LOG_LINE)
                self.assertNotIn('"schema":', line)


class TheAppDecodesEveryKey(unittest.TestCase):
    """The keys written here and the keys `RecheckReport` decodes, compared in both directions."""

    SWIFT = os.path.join(
        os.path.dirname(DAEMON), "app", "Sources", "Downtimer", "RecheckOutcome.swift"
    )

    def test_the_swift_coding_keys_match_the_published_keys(self) -> None:
        with open(self.SWIFT, encoding="utf-8") as handle:
            source = handle.read()
        block = re.search(
            r"struct RecheckReport\b.*?enum CodingKeys: String, CodingKey \{(.*?)\n    \}",
            source,
            re.S,
        )
        self.assertIsNotNone(block, "RecheckReport.CodingKeys not found")
        assert block is not None
        # Each `case name` decodes "name"; `case name = "raw"` decodes "raw".
        decoded = {
            raw or name for name, raw in re.findall(r'case (\w+)(?: = "([^"]+)")?', block.group(1))
        }
        self.assertEqual(decoded, set(KEY_TYPES))


class TheSummaryIsForAPerson(OutcomeCase):
    """`summary` is what the window shows: counts in words, never a key or the log's note."""

    INTERNAL = ("re-derived", "still open", "rows remain")

    def test_every_category_says_what_moved_without_its_key(self) -> None:
        for category, scenario in sorted(SCENARIOS.items()):
            with self.subTest(category=category):
                scene = self.scene(category)
                with scene.isolated():
                    scenario.build(scene)
                    before = sum(len(row["items"]) or 1 for row in scene.rows(category))
                    _, still, still_output = scene.recheck(category)
                    scenario.remedy(scene)
                    _, cleared, output = scene.recheck(category)
                for document, log in ((still, still_output), (cleared, output)):
                    self.assertNotIn(category, document["summary"], log)
                    for internal in self.INTERNAL:
                        self.assertNotIn(internal, document["summary"], log)
                if still["outcome"] != resolutions.RECHECK_UNKNOWN:
                    self.assertRegex(still["summary"], r"^\d+ cleared, (\d+|none) left")
                self.assertEqual(cleared["outcome"], resolutions.RECHECK_CLEARED, output)
                self.assertEqual((cleared["items_cleared"], cleared["items_left"]), (before, 0))
                self.assertTrue(
                    cleared["summary"].startswith("{} cleared, none left.".format(before)),
                    cleared["summary"],
                )

    def test_a_pin_recheck_says_the_report_was_read_not_measured(self) -> None:
        for category in ("terraform", "pre-commit"):
            with self.subTest(category=category):
                scene = self.scene(category)
                with scene.isolated():
                    SCENARIOS[category].build(scene)
                    _, document, output = scene.recheck(category)
                self.assertIn("read again, not measured again", document["summary"], output)
                self.assertIn("autopkg ", document["summary"], "names the audit to run")


class TheWindowCanMatchTheReportToItsRequest(OutcomeCase):
    def test_category_and_path_are_echoed_exactly_as_passed(self) -> None:
        scene = self.scene("echo")
        awkward_path = os.path.join(scene.binaries, "two words", "naïve 'quoted' \"tool\"")
        with scene.isolated():
            SCENARIOS["cli-tools"].build(scene)
            for category, path in (
                ("cli-tools", ""),
                ("cli-tools", awkward_path),
                ("Not-A-Category ✓", ""),
                ("Not-A-Category ✓", "  leading and trailing spaces  "),
            ):
                with self.subTest(category=category, path=path):
                    code, document, output = scene.recheck(category, path)
                    self.assert_contract(code, document, output)
                    self.assertEqual(document["category"], category)
                    self.assertEqual(document["path"], path)

    def test_an_unknown_category_is_unknown_and_says_so(self) -> None:
        scene = self.scene("unknown-category")
        with scene.isolated():
            SCENARIOS["cli-tools"].build(scene)
            code, document, output = scene.recheck("cli-tool")
        self.assert_contract(code, document, output)
        self.assertEqual((code, document["outcome"]), (2, resolutions.RECHECK_UNKNOWN))
        self.assertIn("not a category this daemon knows", document["note"])
        self.assertEqual(document["light"], "")


class EveryWayOfNotLookingIsTwo(OutcomeCase):
    """Python exits 1 on an uncaught exception, and 1 is *Still open* to the window."""

    def test_an_exception_while_rechecking_is_unknown_not_open(self) -> None:
        scene = self.scene("exception")
        with scene.isolated():
            SCENARIOS["cli-tools"].build(scene)
            snapshot = scene.snapshot()
            with unittest.mock.patch.object(
                resolutions, "recheck_category", side_effect=RuntimeError("disk vanished")
            ):
                code, document, output = scene.recheck("cli-tools")
            self.assert_contract(code, document, output)
            self.assertEqual((code, document["outcome"]), (2, resolutions.RECHECK_UNKNOWN))
            self.assertIn("RuntimeError", document["note"])
            self.assertIn("disk vanished", document["note"])
            self.assertEqual(scene.snapshot(), snapshot)

    def test_a_config_that_will_not_load_is_unknown_not_open(self) -> None:
        scene = self.scene("config")
        with scene.isolated():
            SCENARIOS["cli-tools"].build(scene)
            with unittest.mock.patch.object(
                dtconfig, "load_config", return_value=(dict(scene.config), "config.json: bad")
            ):
                code, document, output = scene.recheck("cli-tools")
        self.assert_contract(code, document, output)
        self.assertEqual((code, document["outcome"]), (2, resolutions.RECHECK_UNKNOWN))
        self.assertIn("config.json: bad", document["note"])

    def test_counts_that_could_not_be_read_are_minus_one_not_zero(self) -> None:
        scene = self.scene("unread")
        with scene.isolated():
            code, document, output = scene.recheck("cli-tools")
        self.assert_contract(code, document, output)
        self.assertEqual((document["open_rows"], document["light_reasons_open"]), (-1, -1))
        self.assertIsNone(document["light_passed"])


class TheRealEntryPoint(OutcomeCase):
    def test_the_script_ends_stdout_with_the_object(self) -> None:
        # Through `__main__` in a separate interpreter, with a scratch config and support
        # directory. A needs-light category answers before reading any state. The child still
        # loads configuration, so it reads this Mac's downtimer preference domain - a patch
        # cannot reach another process - and no value there changes a needs-light answer.
        status_path = os.path.join(self.root, "status.json")
        completed = subprocess.run(
            [
                sys.executable,
                os.path.join(DAEMON, "resolutions.py"),
                "--recheck",
                "apple-bundled",
                "--status",
                status_path,
                "--config",
                os.path.join(self.root, "config.json"),
                "--outcome-json",
            ],
            capture_output=True,
            text=True,
            timeout=120,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )
        lines = [line for line in completed.stdout.splitlines() if line.strip()]
        self.assertTrue(lines, completed.stderr)
        document = json.loads(lines[-1])
        self.assert_contract(completed.returncode, document, completed.stdout)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(document["category"], "apple-bundled")
        self.assertEqual(os.listdir(self.root), [], "a needs-light answer wrote something")


if __name__ == "__main__":
    unittest.main()
