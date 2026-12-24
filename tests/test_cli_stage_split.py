"""Light 3's CLI stage timed as two halves, and the upstream half's count of what it really asked.

One `autopkg: cli tools` timer used to cover the inventory and the network loop together. It
measured 8.6s and 96.6s on one machine and nothing said which half moved. These pin the split:
the inventory logs on its own, the upstream line says how many tools reached autopkg against how
many the cache answered, and a run with currency off still logs the second stage and says so.

Nothing runs autopkg. The inventory is replaced by fixture records, and the runner answers per
recipe and raises on any question it was not given an answer for, so a count cannot come out
right because every call got the same reply.
"""

import contextlib
import io
import os
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple, cast

import checks_autopkg
import cli_tools
import dtcommon
import munki_managed

# Handed over as a path and never executed: every call goes through the fixture runner.
AUTOPKG = "/usr/local/bin/autopkg"
# The upstream version each `.download` target resolves to; empty means the check printed none,
# which is what a timed-out `--check` looks like.
ANSWERS = {"glab.download": "2.0.0", "GitHubCLI.download": "2.93.0", "Broken.download": ""}


def tool(name: str, recipe: str, signing: str = "ABCDE12345") -> cli_tools.CliTool:
    return {
        "name": name,
        "path": "/usr/local/bin/" + name,
        "version": "1.0.0",
        "version_source": cli_tools.SOURCE_BUILDINFO,
        "module": "",
        "recipe": recipe,
        "install_recipe": "",
        "recipe_types": ["download"] if recipe else [],
        "self_update": "",
        "signing": signing,
        "aliases": [],
        "other_copies": [],
        "os_bundled_at": "",
        "os_bundled_version": "",
        "path_precedence": 0,
        # Empty, so nothing behind is closable and install_takes_effect is never consulted.
        "installable_types": [],
        "buildable_types": [],
        "recipe_available": bool(recipe),
        "recipe_note": "",
        "upstream_version": "",
        "currency": "",
        "upstream_refused": "",
        "upstream_carried_from_utc": "",
        "receipt_refused": "",
        "receipt_package": "",
        "download_identifier": "",
        "upstream_source": "",
        "upstream_unread": "",
        "upstream_memo_utc": "",
        "owner": "",
        "recipe_match": "",
        "manager": None,
        "architectures": [],
    }


def answering_runner() -> Tuple[cli_tools.Runner, List[str]]:
    """A dtcommon.run stand-in that answers by recipe and records which recipes it was asked."""
    asked: List[str] = []

    def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        target = argv[argv.index("--check") + 1]
        if target not in ANSWERS:
            raise AssertionError("asked about {}, which no fixture answers".format(target))
        asked.append(target)
        version = ANSWERS[target]
        if not version:
            return 1, "", "Failed."
        return 0, "{'Output': {'version': '%s'}}" % version, ""

    return runner, asked


# Far enough above a fixture answer's cost that the ranking is not a coin toss under load.
SLOW_SECONDS = 0.3


def sleeping_runner(slow_target: str) -> cli_tools.Runner:
    """answering_runner, with `slow_target` taking SLOW_SECONDS before it answers."""
    answer, _ = answering_runner()

    def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
        if argv[argv.index("--check") + 1] == slow_target:
            time.sleep(SLOW_SECONDS)
        return answer(argv, timeout)

    return runner


def refusing_runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
    raise AssertionError("currency is off, yet autopkg was asked: {}".format(argv))


class CliStageSplit(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory)
        # A scratch support directory, so the upstream cache and the progress rows land here.
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.directory, "status.json"),
            "tool_paths": {"autopkg": AUTOPKG},
            "autopkg": {
                "cli_currency_enabled": True,
                "cache_dir": os.path.join(self.directory, "autopkg-cache"),
            },
        }

    def survey(
        self, tools: List[cli_tools.CliTool], runner: cli_tools.Runner
    ) -> Tuple[List[str], List[cli_tools.CliTool]]:
        """(the stage lines logged, the stale-and-closable list) for one pass over `tools`."""
        buffer = io.StringIO()
        inventory = unittest.mock.patch.object(cli_tools, "inventory", return_value=tools)
        # An inherited subsystem filter would drop the lines this reads.
        unfiltered = unittest.mock.patch.dict(os.environ, {dtcommon.LOG_SUBSYSTEM_ENV: ""})
        with inventory, unfiltered, contextlib.redirect_stdout(buffer):
            # Empty lookup and munki index: the inventory that reads them is replaced.
            _, stale, _ = checks_autopkg.survey_cli_tools(
                self.config,
                {},
                cast(munki_managed.ManagedIndex, {}),
                dtcommon.stage_mark(),
                runner,
            )
        stages = [line for line in buffer.getvalue().splitlines() if "autopkg: cli " in line]
        return stages, stale

    def upstream_line(self, stages: List[str]) -> str:
        lines = [line for line in stages if "autopkg: cli upstream:" in line]
        self.assertEqual(len(lines), 1, stages)
        return lines[0]

    def test_the_inventory_and_the_upstream_half_are_timed_as_two_stages(self) -> None:
        runner, _ = answering_runner()
        stages, _ = self.survey([tool("glab", "glab")], runner)
        self.assertEqual(len(stages), 2, stages)
        self.assertIn("autopkg: cli inventory:", stages[0])
        self.assertIn("(1 found)", stages[0])
        self.assertIn("autopkg: cli upstream:", stages[1])

    def test_a_cold_cache_counts_every_ask_and_every_tool_with_nothing_to_ask(self) -> None:
        runner, asked = answering_runner()
        tools = [
            tool("glab", "glab"),
            tool("gh", "GitHubCLI"),
            tool("munkipkg", ""),  # no recipe in the org, so nothing to ask
            tool("jq", "jq", signing=cli_tools.SIGNING_APPLE_OS),  # never compared
        ]
        stages, _ = self.survey(tools, runner)
        self.assertEqual(sorted(asked), ["GitHubCLI.download", "glab.download"])
        self.assertIn(
            "2 asked over the network (0 unresolved), 0 from cache, 2 with nothing to ask; "
            "2 behind",
            self.upstream_line(stages),
        )

    def test_a_warm_cache_asks_nothing_and_says_the_cache_answered(self) -> None:
        runner, asked = answering_runner()
        self.survey([tool("glab", "glab"), tool("gh", "GitHubCLI")], runner)
        self.assertEqual(len(asked), 2)
        stages, _ = self.survey([tool("glab", "glab"), tool("gh", "GitHubCLI")], runner)
        self.assertEqual(len(asked), 2, "the second pass reached autopkg")
        self.assertIn(
            "0 asked over the network (0 unresolved), 2 from cache, 0 with nothing to ask",
            self.upstream_line(stages),
        )

    def test_a_partly_warm_cache_names_both_halves(self) -> None:
        runner, asked = answering_runner()
        self.survey([tool("glab", "glab")], runner)
        stages, _ = self.survey([tool("glab", "glab"), tool("gh", "GitHubCLI")], runner)
        self.assertEqual(asked, ["glab.download", "GitHubCLI.download"])
        self.assertIn(
            "1 asked over the network (0 unresolved), 1 from cache, 0 with nothing to ask",
            self.upstream_line(stages),
        )

    def test_an_ask_that_resolves_nothing_is_counted_as_asked_and_unresolved(self) -> None:
        # The timeout case: the call was made and paid for, and nothing came back to cache.
        runner, asked = answering_runner()
        stages, _ = self.survey([tool("broken", "Broken")], runner)
        self.assertEqual(asked, ["Broken.download"])
        self.assertIn(
            "1 asked over the network (1 unresolved), 0 from cache, 0 with nothing to ask",
            self.upstream_line(stages),
        )

    def test_the_slowest_ask_is_named_first_and_marked_unresolved(self) -> None:
        # The ask that ran longest is the one that came back empty, as a timed-out check does.
        tools = [tool("glab", "glab"), tool("broken", "Broken"), tool("gh", "GitHubCLI")]
        stages, _ = self.survey(tools, sleeping_runner("Broken.download"))
        line = self.upstream_line(stages)
        self.assertRegex(line, r"; slowest broken \(unresolved\) 0\.[3-9]s, ")
        # The two that answered are named after it, neither marked.
        self.assertRegex(line, r", (glab|gh) \d+\.\ds, (glab|gh) \d+\.\ds\)$")

    def test_a_tool_the_cache_answered_is_not_named_among_the_slowest(self) -> None:
        self.survey([tool("glab", "glab")], sleeping_runner("glab.download"))
        stages, _ = self.survey(
            [tool("glab", "glab"), tool("gh", "GitHubCLI")], sleeping_runner("glab.download")
        )
        line = self.upstream_line(stages)
        self.assertRegex(line, r"; slowest gh \d+\.\ds\)$")
        self.assertNotIn("glab", line)

    def test_check_upstream_returns_each_asks_own_seconds(self) -> None:
        tools = [tool("glab", "glab"), tool("gh", "GitHubCLI")]
        with contextlib.redirect_stdout(io.StringIO()):
            seconds = cli_tools.check_upstream(tools, AUTOPKG, "", sleeping_runner("glab.download"))
        self.assertEqual(sorted(seconds), ["gh", "glab"])
        self.assertGreaterEqual(seconds["glab"], SLOW_SECONDS)
        self.assertLess(seconds["gh"], SLOW_SECONDS)

    def test_currency_off_still_logs_the_upstream_stage_and_asks_nothing(self) -> None:
        self.config["autopkg"]["cli_currency_enabled"] = False
        stages, stale = self.survey([tool("glab", "glab")], refusing_runner)
        self.assertIn("(1 found)", stages[0])
        self.assertIn("(currency off, nothing asked)", self.upstream_line(stages))
        self.assertEqual(stale, [])


if __name__ == "__main__":
    unittest.main()
