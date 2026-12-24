"""Light 3's GitHub budget: a GitHub-backed check is asked at most every six hours, and not at all
while GitHub's limit stands.

Measured on 2026-12-13, read-only: GitHub allows 60 anonymous API calls an hour from one address,
there is no autopkg token, light 3 runs every three hours, and four of its recipe checks
(MunkiAdmin, Pique, Secretive, Zed) resolve through GitHubReleasesInfoProvider, asked on every
run and refused in every rate-limit episode. Every autopkg answer and every GitHub answer here
is scripted; a check nobody scripted raises, so one that should not have run cannot pass.
"""

import contextlib
import io
import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple, cast

import artifacts
import checks_autopkg
import cli_tools
import dependencies
import github_budget
import github_forks
import pkg_receipts
import resolutions
import test_rate_limit
from test_light_promise import disagreements
from test_rate_limit import MEASURED_403, ScriptedAutopkg, ready_entry

HOUR = 3600
GITHUB_TARGET = "local.install.MunkiAdmin"
OTHER_TARGET = "local.install.Secretive"
REFUSED_RESET_DETAIL = github_budget.RATE_LIMIT_NOTE + " (resets 2026-12-13T12:00:00Z)"


def ago(seconds: int) -> str:
    return github_budget.stamp(int(time.time()) - seconds)


def github_receipt(cache: str, folder: str, name: str = "local.install-receipt-1.plist") -> None:
    """A receipt the way autopkg writes one for a recipe whose release comes from GitHub.

    Dated a day back, so no check in the test reads it as the one its own run wrote.
    """
    receipts = os.path.join(cache, folder, "receipts")
    os.makedirs(receipts, exist_ok=True)
    path = os.path.join(receipts, name)
    steps: List[Dict[str, Any]] = [
        {"Recipe input": {}},
        {"Processor": github_budget.GITHUB_PROCESSOR, "Input": {}, "Output": {}},
        {"Processor": "URLDownloader", "Input": {}, "Output": {}},
        {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
    ]
    with open(path, "wb") as handle:
        plistlib.dump(steps, handle)
    stale = time.time() - 24 * HOUR
    os.utime(path, (stale, stale))


def earlier_record(verdict: str, measured_utc: str, **fields: Any) -> Dict[str, Any]:
    record: Dict[str, Any] = {
        "app": "MunkiAdmin",
        "target": GITHUB_TARGET,
        "installed_version": "1.9",
        "verdict": verdict,
        "note": "",
        "measured_utc": measured_utc,
    }
    record.update(fields)
    return record


class Detection(unittest.TestCase):
    """Which checks are GitHub-backed, read from what autopkg recorded."""

    def setUp(self) -> None:
        self.cache = tempfile.mkdtemp(prefix="downtimer-budget-detect-")
        self.addCleanup(shutil.rmtree, self.cache)

    def test_a_receipt_naming_the_processor_is_github_backed(self) -> None:
        github_receipt(self.cache, GITHUB_TARGET)
        self.assertTrue(github_budget.recipe_uses_github(self.cache, GITHUB_TARGET))
        self.assertFalse(github_budget.recipe_uses_github(self.cache, OTHER_TARGET))

    def test_a_refused_run_lacking_the_step_does_not_hide_an_earlier_one(self) -> None:
        # autopkg records a step once it finishes, so the refused run's receipt omits it.
        github_receipt(self.cache, GITHUB_TARGET, "local.install-receipt-1.plist")
        refused = os.path.join(
            self.cache, GITHUB_TARGET, "receipts", "local.install-receipt-2.plist"
        )
        with open(refused, "wb") as handle:
            plistlib.dump([{"Recipe input": {}}, {"RecipeError": MEASURED_403}], handle)
        self.assertTrue(github_budget.recipe_uses_github(self.cache, GITHUB_TARGET))

    def test_a_download_ask_is_found_by_its_receipt_name(self) -> None:
        github_receipt(
            self.cache, "com.github.homebysix.download.GitHubCLI", "GitHubCLI-receipt-1.plist"
        )
        self.assertTrue(github_budget.download_uses_github(self.cache, "GitHubCLI"))
        self.assertFalse(github_budget.download_uses_github(self.cache, "jq"))


class TheInterval(unittest.TestCase):
    """`plan_github_checks`, with the clock passed in."""

    def setUp(self) -> None:
        self.cache = tempfile.mkdtemp(prefix="downtimer-budget-plan-")
        self.addCleanup(shutil.rmtree, self.cache)
        github_receipt(self.cache, GITHUB_TARGET)
        self.ready = [
            ready_entry("MunkiAdmin", GITHUB_TARGET, "1.9"),
            ready_entry("Secretive", OTHER_TARGET, "2.4"),
        ]
        # Whole seconds, so a measurement exactly six hours back is due to the second.
        self.now = float(int(time.time()))

    def plan(
        self, previous: List[Dict[str, Any]], gate: Optional[github_budget.Gate] = None
    ) -> Tuple[List[str], List[Tuple[str, str, str]]]:
        to_run, settled, labels = checks_autopkg.plan_github_checks(
            self.ready, previous, self.cache, gate, self.now
        )
        self.assertEqual(labels, {GITHUB_TARGET})
        return [entry["override_identifier"] for entry in to_run], settled

    def test_inside_six_hours_it_is_kept_with_its_age(self) -> None:
        measured = github_budget.stamp(int(self.now) - 5 * HOUR)
        to_run, settled = self.plan([earlier_record("current", measured)])
        self.assertEqual(to_run, [OTHER_TARGET])
        ((label, verdict, note),) = settled
        self.assertEqual((label, verdict), (GITHUB_TARGET, checks_autopkg.VERDICT_NOT_ASKED))
        self.assertIn("next after " + github_budget.stamp(int(self.now) + HOUR), note)
        (record,) = [
            record
            for record in checks_autopkg.settle_recipe_checks(
                self.ready, settled, [earlier_record("current", measured)], ""
            )
        ]
        self.assertEqual(record["verdict"], "current")
        self.assertEqual(record["measured_utc"], measured)
        self.assertEqual(record["carried_from_utc"], measured)
        self.assertEqual(record["not_asked"], note)
        self.assertFalse(record["rate_limited"])

    def test_after_six_hours_it_is_asked(self) -> None:
        measured = github_budget.stamp(int(self.now) - 6 * HOUR)
        to_run, settled = self.plan([earlier_record("current", measured)])
        self.assertEqual(to_run, [GITHUB_TARGET, OTHER_TARGET])
        self.assertEqual(settled, [])

    def test_with_no_measurement_it_is_asked(self) -> None:
        for previous in (
            [],
            [earlier_record("unknown", "")],
            [earlier_record("seeded", ago(HOUR))],
        ):
            to_run, settled = self.plan(previous)
            self.assertEqual(to_run, [GITHUB_TARGET, OTHER_TARGET], previous)
            self.assertEqual(settled, [])

    def test_an_answer_about_another_install_is_asked_again(self) -> None:
        to_run, _ = self.plan([earlier_record("current", ago(HOUR), installed_version="1.8")])
        self.assertIn(GITHUB_TARGET, to_run)

    def test_a_kept_failure_stays_a_failure(self) -> None:
        previous = [earlier_record("error", ago(HOUR), note="Error in local.install.MunkiAdmin")]
        _, settled = self.plan(previous)
        (record,) = checks_autopkg.settle_recipe_checks(self.ready[:1], settled, previous, "")
        self.assertEqual(record["verdict"], "error")
        self.assertTrue(record["not_asked"])


class LightThreeWithTheBudget(unittest.TestCase):
    """The whole light, as test_rate_limit's LightThree runs it, with one GitHub-backed recipe."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-budget-light-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.entries = [
            ready_entry("MunkiAdmin", GITHUB_TARGET, "1.9"),
            ready_entry("Secretive", OTHER_TARGET, "2.4"),
        ]
        github_receipt(os.path.join(self.root, "cache"), GITHUB_TARGET)

    def earlier(self, records: List[Dict[str, Any]]) -> None:
        test_rate_limit.LightThree.earlier(cast(Any, self), records)

    def run_light(self, answers: Dict[str, str]) -> Tuple[Dict[str, Any], ScriptedAutopkg]:
        return test_rate_limit.LightThree.run_light(cast(Any, self), answers)

    def published(self) -> Dict[str, Dict[str, Any]]:
        return test_rate_limit.LightThree.published(cast(Any, self))

    def rows(self) -> List[Dict[str, Any]]:
        return test_rate_limit.LightThree.rows(cast(Any, self))

    def recorded_reset(self, detail: str = REFUSED_RESET_DETAIL) -> None:
        github_forks.save_cache(
            self.support,
            {
                "repos": {},
                "compares": {},
                "limit": {"reset_epoch": int(time.time()) + HOUR, "detail": detail},
            },
        )

    def test_inside_six_hours_the_light_keeps_it_dated_and_never_as_a_clean_pass(self) -> None:
        measured = ago(HOUR)
        self.earlier([earlier_record("current", measured)])
        light, autopkg = self.run_light({OTHER_TARGET: ""})
        self.assertEqual(autopkg.calls, [OTHER_TARGET])
        record = self.published()["MunkiAdmin"]
        self.assertEqual(record["verdict"], "current")
        self.assertEqual(record["carried_from_utc"], measured)
        self.assertTrue(record["not_asked"].startswith("not asked: GitHub-backed"))
        self.assertTrue(light["passed"], light["summary"])
        self.assertIn("1 current as last measured", light["summary"])
        self.assertIn("1 GitHub-backed not asked, re-asked every 6h", light["summary"])
        self.assertIn(
            "{}: current as measured {} (not asked: GitHub-backed".format(GITHUB_TARGET, measured),
            "\n".join(light["details"]),
        )
        rows = self.rows()
        deferred = [row for row in rows if "not asked this run" in row["title"]]
        self.assertEqual(len(deferred), 1)
        self.assertFalse(deferred[0]["blocks_light"])
        self.assertIn("current, measured " + measured, deferred[0]["items"][0]["name"])
        confirmed = [
            entry["name"]
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
            for entry in row["items"]
        ]
        self.assertFalse([name for name in confirmed if name.startswith("MunkiAdmin")], confirmed)
        self.assertEqual(disagreements([light], rows), [])

    def test_a_manual_rescan_inside_the_interval_asks_github_nothing(self) -> None:
        self.earlier([])
        _, first = self.run_light({GITHUB_TARGET: "", OTHER_TARGET: ""})
        self.assertEqual(sorted(first.calls), [GITHUB_TARGET, OTHER_TARGET])
        light, second = self.run_light({OTHER_TARGET: ""})
        self.assertEqual(second.calls, [OTHER_TARGET])
        record = self.published()["MunkiAdmin"]
        self.assertTrue(record["not_asked"])
        self.assertTrue(record["carried_from_utc"])
        self.assertNotEqual(record["verdict"], "error", "it was never run")

    def test_a_kept_update_still_blocks(self) -> None:
        measured = ago(2 * HOUR)
        self.earlier(
            [
                earlier_record(
                    "update-available",
                    measured,
                    note="installed 1.9; the recipe offers 2.0 (recipe)",
                    offered_version="2.0",
                    offered_source="recipe",
                    offered_path="/cache/MunkiAdmin-2.0.dmg",
                )
            ]
        )
        light, autopkg = self.run_light({OTHER_TARGET: ""})
        self.assertEqual(autopkg.calls, [OTHER_TARGET])
        self.assertFalse(light["passed"])
        self.assertEqual(
            [(failure["reason"], failure["text"]) for failure in light["failures"]],
            [("updates_available", "1 update available (1 as last measured)")],
        )
        rows = self.rows()
        update = next(row for row in rows if row["category"] == "autopkg-updates")
        self.assertTrue(update["blocks_light"])
        self.assertEqual(update["items"][0]["path"], "/cache/MunkiAdmin-2.0.dmg")
        self.assertIn(
            "as measured {}; not asked: GitHub-backed".format(measured), update["items"][0]["name"]
        )
        self.assertEqual(disagreements([light], rows), [])

    def test_a_recorded_reset_in_the_future_stops_the_ask_and_keeps_the_answer(self) -> None:
        measured = ago(7 * HOUR)
        self.earlier([earlier_record("current", measured)])
        self.recorded_reset()
        light, autopkg = self.run_light({OTHER_TARGET: ""})
        self.assertEqual(autopkg.calls, [OTHER_TARGET], "a GitHub-backed check waits out the reset")
        record = self.published()["MunkiAdmin"]
        self.assertEqual(record["verdict"], "current")
        self.assertEqual(record["carried_from_utc"], measured)
        self.assertTrue(record["rate_limited"])
        self.assertTrue(record["refusal"].startswith("not asked until "), record["refusal"])
        self.assertIn("(GitHub rate limit)", record["refusal"])
        self.assertTrue(light["passed"], light["summary"])
        (row,) = resolutions.resolve_recipe_checks(self.status_path)
        self.assertIn("not asked until ", row["items"][0]["name"])

    def test_the_fork_checks_own_reserve_is_not_a_refusal(self) -> None:
        # That budget was kept for light 3; honoring it as a reset would leave it unspent.
        self.earlier([earlier_record("current", ago(7 * HOUR))])
        self.recorded_reset("GitHub's anonymous budget is down to 15, kept for light 3's checks")
        _, autopkg = self.run_light({GITHUB_TARGET: "", OTHER_TARGET: ""})
        self.assertEqual(sorted(autopkg.calls), [GITHUB_TARGET, OTHER_TARGET])


class TheFirstRefusal(unittest.TestCase):
    """After the first refusal in a run, nothing GitHub-backed is asked again in it."""

    def test_the_rest_of_the_recipe_checks_are_not_run(self) -> None:
        root = tempfile.mkdtemp(prefix="downtimer-budget-refusal-")
        self.addCleanup(shutil.rmtree, root)
        targets = ["local.install.A", "local.install.B", "local.install.C"]
        entries = [ready_entry(target.rsplit(".", 1)[-1], target, "1.0") for target in targets]
        asked: List[str] = []

        def refused(entry: Any, *_: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            asked.append(entry["override_identifier"])
            return "rate-limited", MEASURED_403, checks_autopkg.no_figures("")

        gate = github_budget.open_gate({})
        config = {"autopkg": {"cache_dir": os.path.join(root, "cache"), "max_parallel_checks": 1}}
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", refused),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: root),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            outcomes, _, _, _ = checks_autopkg.run_checks(
                entries, config, {}, gate=gate, github_labels=set(targets)
            )
        self.assertEqual(asked, ["local.install.A"])
        notes = {label: note for label, _, note in outcomes}
        self.assertEqual(notes["local.install.A"], MEASURED_403)
        for target in targets[1:]:
            self.assertTrue(notes[target].startswith("not asked: GitHub refused"), notes[target])

    def test_a_cli_refusal_closes_the_gate_for_the_recipe_checks(self) -> None:
        cache = tempfile.mkdtemp(prefix="downtimer-budget-cli-")
        self.addCleanup(shutil.rmtree, cache)
        github_receipt(
            cache, "com.github.homebysix.download.GitHubCLI", "GitHubCLI-receipt-1.plist"
        )
        github_receipt(cache, GITHUB_TARGET)
        gate = github_budget.open_gate({})

        def refused(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            return 1, "Processor: GitHubReleasesInfoProvider: Error: " + MEASURED_403, ""

        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream(
                [cli_tool("gh", "GitHubCLI")], "/x/autopkg", cache, refused, gate=gate
            )
        _, settled, _ = checks_autopkg.plan_github_checks(
            [ready_entry("MunkiAdmin", GITHUB_TARGET, "1.9")], [], cache, gate
        )
        self.assertEqual(
            settled,
            [
                (
                    GITHUB_TARGET,
                    "rate-limited",
                    "not asked: GitHub refused an earlier ask this run (GitHub rate limit)",
                )
            ],
        )


def cli_tool(name: str, recipe: str) -> cli_tools.CliTool:
    return cast(
        cli_tools.CliTool,
        {
            "name": name,
            "path": "/usr/local/bin/" + name,
            "version": "2.80.0",
            "version_source": "flag",
            "recipe": recipe,
            "recipe_types": ["download", "install"],
            "recipe_available": True,
            "signing": "ABCDE12345",
            "upstream_version": "",
            "currency": "",
            "upstream_refused": "",
            "upstream_carried_from_utc": "",
        },
    )


class TheCliAsksAndTheReset(unittest.TestCase):
    """A recorded reset closes a GitHub-backed CLI ask; one that asks elsewhere still runs."""

    def test_a_github_backed_ask_keeps_its_figure_and_says_until_when(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-budget-cli-reset-")
        self.addCleanup(shutil.rmtree, support)
        cache = os.path.join(support, "cache")
        github_receipt(
            cache, "com.github.homebysix.download.GitHubCLI", "GitHubCLI-receipt-1.plist"
        )
        with open(os.path.join(support, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "tools": {"gh": {"upstream_version": "2.81.0", "fetched_epoch": 1761300000}},
                },
                handle,
            )
        asked: List[str] = []

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            target = argv[argv.index("--check") + 1]
            if target != "jq.download":
                raise AssertionError("asked while GitHub's limit stands: " + target)
            asked.append(target)
            return 0, "{'version': '1.8.1'}\n", ""

        reset = int(time.time()) + HOUR
        gate = github_budget.open_gate({"reset_epoch": reset, "detail": REFUSED_RESET_DETAIL})
        gh, jq = cli_tool("gh", "GitHubCLI"), cli_tool("jq", "jq")
        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream([gh, jq], "/x/autopkg", cache, runner, support, gate=gate)
        self.assertEqual(asked, ["jq.download"])
        self.assertEqual(gh["upstream_version"], "2.81.0")
        self.assertEqual(
            gh["upstream_refused"],
            "not asked until {} (GitHub rate limit)".format(github_budget.stamp(reset)),
        )
        self.assertEqual(gh["upstream_carried_from_utc"], "2025-10-24T10:00:00Z")
        line = "\n".join(cli_tools.describe([gh]))
        self.assertIn("not asked until ", line)
        self.assertIn("upstream as fetched 2025-10-24T10:00:00Z", line)


class UnresolvedReceiptAsks(unittest.TestCase):
    """VirtualBuddy's case: a receipt's `.download` that never resolves is not asked every run."""

    def setUp(self) -> None:
        self.support = tempfile.mkdtemp(prefix="downtimer-budget-receipts-")
        self.addCleanup(shutil.rmtree, self.support)
        self.asked: List[str] = []

    def record(self) -> pkg_receipts.ReceiptRecord:
        record = pkg_receipts.new_record(
            {
                "package_id": "com.example.virtualbuddy",
                "version": "2.1",
                "location": "/",
                "install_epoch": 0,
                "receipt_path": "/nonexistent/com.example.virtualbuddy.plist",
                "installer": "installer",
            }
        )
        record["recipe"] = "VirtualBuddy"
        record["recipe_types"] = ["download"]
        record["recipe_available"] = True
        record["disposition"] = pkg_receipts.DISPOSITION_COMPARED
        return record

    def compare(self) -> pkg_receipts.ReceiptRecord:
        def unresolved(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            self.asked.append(argv[argv.index("--check") + 1])
            return 1, "Processing VirtualBuddy.download...\nFailed.\n", ""

        record = self.record()
        with contextlib.redirect_stdout(io.StringIO()):
            pkg_receipts.compare_upstream([record], "/x/autopkg", "", self.support, unresolved)
        return record

    def test_kept_as_unknown_for_six_hours_and_never_as_current(self) -> None:
        first = self.compare()
        self.assertEqual(first["currency"], cli_tools.CURRENCY_UNKNOWN)
        second = self.compare()
        self.assertEqual(self.asked, ["VirtualBuddy.download"], "not asked again inside six hours")
        self.assertEqual(second["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertEqual(second["upstream_version"], "")
        self.assertIn("not asked again before", second["note"])
        with open(os.path.join(self.support, pkg_receipts.UPSTREAM_CACHE_FILENAME)) as handle:
            stored = json.load(handle)
        self.assertEqual(stored["tools"], {}, "an unresolved ask is never a figure")
        self.assertIn("com.example.virtualbuddy", stored["unresolved"])

    def test_asked_again_after_six_hours(self) -> None:
        self.compare()
        path = os.path.join(self.support, pkg_receipts.UPSTREAM_CACHE_FILENAME)
        with open(path) as handle:
            stored = json.load(handle)
        stored["unresolved"]["com.example.virtualbuddy"]["fetched_epoch"] -= 6 * HOUR
        with open(path, "w") as handle:
            json.dump(stored, handle)
        self.compare()
        self.assertEqual(self.asked, ["VirtualBuddy.download", "VirtualBuddy.download"])


class ForkCompareExpiry(unittest.TestCase):
    """Compares renewed together do not all expire together."""

    FORKS = ["me/repo{}".format(number) for number in range(15)]

    def test_each_window_is_inside_three_quarters_and_all_of_the_ttl(self) -> None:
        hours = [github_forks.compare_ttl_hours(fork, 12.0) for fork in self.FORKS]
        for value in hours:
            self.assertGreaterEqual(value, 9.0)
            self.assertLessEqual(value, 12.0)
        self.assertGreater(len(set(hours)), 10, "not all equal")
        self.assertEqual(
            github_forks.compare_ttl_hours("me/repo1", 12.0),
            github_forks.compare_ttl_hours("me/repo1", 12.0),
            "the same every run",
        )

    def test_a_batch_renewed_at_once_is_asked_over_several_runs(self) -> None:
        now = int(time.time())
        checked = now - int(10.5 * HOUR)
        repos: Dict[str, Any] = {}
        compares: Dict[str, Any] = {}
        answers: Dict[str, github_forks.Response] = {}
        for fork in self.FORKS:
            repos[fork] = {
                "checked_epoch": now,
                "fork": True,
                "default": "main",
                "parent": "them/" + fork.split("/")[1],
                "parent_default": "main",
            }
            compares[fork] = {
                "checked_epoch": checked,
                "behind": 1,
                "ahead": 0,
                "fork_tip": "abc",
                "question": github_forks.compare_question(repos[fork]),
            }
            url = "{}/repos/{}/compare/main...them:main".format(github_forks.GITHUB_API, fork)
            answers[url] = (
                200,
                {"x-ratelimit-remaining": "59", "x-ratelimit-reset": str(now + HOUR)},
                json.dumps({"ahead_by": 1, "behind_by": 0, "base_commit": {"sha": "abc"}}),
                "",
            )
        asked: List[str] = []

        def fetch(url: str) -> github_forks.Response:
            asked.append(url)
            return answers[url]

        cache = {"repos": repos, "compares": compares, "limit": {}}
        with contextlib.redirect_stdout(io.StringIO()):
            github_forks.ask_forks(self.FORKS, cache, 12.0, fetch)
        self.assertGreater(len(asked), 0, "some windows are shorter than 10.5h")
        self.assertLess(len(asked), len(self.FORKS), "and some are not")


class TheGateItself(unittest.TestCase):
    def test_a_past_reset_or_none_leaves_it_open(self) -> None:
        past = {"reset_epoch": int(time.time()) - 1, "detail": REFUSED_RESET_DETAIL}
        for limit in ({}, None, past):
            self.assertEqual(github_budget.closed_note(github_budget.open_gate(limit)), "")

    def test_an_artifact_written_through_artifacts_is_read_as_the_fork_check_wrote_it(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-budget-gate-")
        self.addCleanup(shutil.rmtree, support)
        reset = int(time.time()) + HOUR
        artifacts.publish(
            os.path.join(support, github_forks.FORKS_FILENAME),
            github_forks.FORKS_SCHEMA,
            {
                "repos": {},
                "compares": {},
                "limit": {"reset_epoch": reset, "detail": REFUSED_RESET_DETAIL},
            },
        )
        gate = github_budget.open_gate(github_forks.load_cache(support).get("limit"))
        self.assertEqual(gate["reset_epoch"], reset)
        self.assertIn(github_budget.stamp(reset), github_budget.closed_note(gate))


if __name__ == "__main__":
    unittest.main()
