"""Light 3's recipe checks name the members that spent their time, with each one's own seconds.

`autopkg: recipe checks` overlaps its members, so the stage's span is the longest member's and
one long pole reads the same as several evenly slow ones. These pin the ranking helper and the
per-recipe seconds `run_checks` returns, with an unmeasured check left out rather than ranked at
0.0s. The CLI upstream stage's half is in test_cli_stage_split.

Nothing runs autopkg. The recipe check is replaced by a fixture that sleeps a fixed time for the
slow recipe, so the ranking is decided by the work each did and not by which thread won.
"""

import contextlib
import io
import os
import re
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple, cast

import checks_autopkg
import dependencies
import dtcommon
import resolutions
import test_offered_version
import test_rate_limit

# Far enough above the fast members' cost that the ranking is not a coin toss under load.
SLOW_SECONDS = 0.3
SLOW_PATTERN = r"0\.[3-9]s"


class SlowestNamesTheLongestFirst(unittest.TestCase):
    def test_members_are_ranked_longest_first_with_their_seconds(self) -> None:
        line = dtcommon.slowest({"Zed": 227.0, "ChatGPT": 264.0, "SuspiciousPackage": 236.0})
        self.assertEqual(line, "slowest ChatGPT 264.0s, SuspiciousPackage 236.0s, Zed 227.0s")

    def test_only_the_named_count_is_listed(self) -> None:
        line = dtcommon.slowest({"a": 1.0, "b": 2.0, "c": 3.0, "d": 4.0, "e": 5.0}, count=2)
        self.assertEqual(line, "slowest e 5.0s, d 4.0s")

    def test_a_tie_reads_the_same_on_every_run(self) -> None:
        self.assertEqual(dtcommon.slowest({"b": 1.0, "a": 1.0}), "slowest a 1.0s, b 1.0s")

    def test_nothing_measured_says_nothing(self) -> None:
        self.assertEqual(dtcommon.slowest({}), "")


class RecipeChecksReturnEachRecipesOwnSeconds(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-stage-costs-")
        self.addCleanup(shutil.rmtree, self.directory)
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.directory, "status.json"),
            "autopkg": {"cache_dir": os.path.join(self.directory, "private")},
        }

    def run_checks(self, entries: List[checks_autopkg.MapEntry]) -> Tuple[Dict[str, float], str]:
        def one_recipe(*arguments: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            label = cast(checks_autopkg.MapEntry, arguments[0])["override_identifier"]
            if label == "local.Raising":
                raise RuntimeError("fixture")
            if label == "local.Slow":
                time.sleep(SLOW_SECONDS)
            return "current", "fixture", checks_autopkg.no_figures("")

        buffer = io.StringIO()
        unfiltered = unittest.mock.patch.dict(os.environ, {dtcommon.LOG_SUBSYSTEM_ENV: ""})
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", one_recipe),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: ""),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            unfiltered,
            contextlib.redirect_stdout(buffer),
        ):
            _, _, seconds, _ = checks_autopkg.run_checks(
                entries, self.config, test_offered_version.SINGLE_ATTEMPT
            )
        return seconds, buffer.getvalue()

    def test_each_recipe_has_its_own_seconds_and_the_slow_one_ranks_first(self) -> None:
        entries = [
            test_rate_limit.ready_entry(app, "local." + app, "1.0") for app in ("Fast", "Slow")
        ]
        seconds, _ = self.run_checks(entries)
        self.assertEqual(sorted(seconds), ["local.Fast", "local.Slow"])
        self.assertGreaterEqual(seconds["local.Slow"], SLOW_SECONDS)
        self.assertTrue(dtcommon.slowest(seconds).startswith("slowest local.Slow 0."))

    def test_a_check_that_raised_states_no_time(self) -> None:
        entries = [
            test_rate_limit.ready_entry(app, "local." + app, "1.0") for app in ("Fast", "Raising")
        ]
        seconds, output = self.run_checks(entries)
        self.assertEqual(sorted(seconds), ["local.Fast"])
        raised = [line for line in output.splitlines() if "local.Raising -> error" in line]
        self.assertEqual(len(raised), 1, output)
        self.assertIsNone(re.search(r"\d+\.\ds", raised[0].split("local.Raising")[1]), raised[0])


if __name__ == "__main__":
    unittest.main()
