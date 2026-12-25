"""Lights 1 and 2 fan out; the property under test is that their output does not.

Both checks were serial and both were dominated by waiting - the git walk on ~5 subprocess
spawns per repo, the apple light on two independent network calls taken one after the other.
Overlapping them is easy to get right on the happy path and easy to get silently wrong in one
specific way: results published in completion order rather than in the order the walk found
them, which reshuffles a light's details, git-repos.json and every comparison with a kept verdict
whenever the machine is busy. A suite that only checked contents would pass anyway.

So every fake here finishes in the exact reverse of the order it was handed out, and the
assertions are about order. Nothing spawns git, curl or osqueryi: the per-item work is stubbed,
because the concurrency is what is under test and the work is covered elsewhere.
"""

import contextlib
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import checks_apple
import checks_git
import dtcommon
import progress

# Reverse-ordered delays: the first item handed to the pool finishes last. Small enough that the
# suite stays fast, far enough apart that the interleaving is not a coin toss.
SLOWEST_DELAY_SECONDS = 0.18
DELAY_STEP_SECONDS = 0.03


def delays_for(names: List[str]) -> Dict[str, float]:
    """Longest delay to the first name, so completion order is the reverse of plan order."""
    return {
        name: max(0.01, SLOWEST_DELAY_SECONDS - index * DELAY_STEP_SECONDS)
        for index, name in enumerate(names)
    }


def silently(work: Any) -> Tuple[Any, str]:
    """(return value, captured stdout). The checks log, and a test suite should not."""
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        returned = work()
    return returned, buffer.getvalue()


class GitWalkPlanning(unittest.TestCase):
    """The stat-only pass that fixes the reporting order before any git runs."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = self.temporary.name

    def make(self, name: str, is_repo: bool = True) -> None:
        os.makedirs(
            os.path.join(self.root, name, ".git") if is_repo else os.path.join(self.root, name)
        )

    def kinds(self, plan: List[checks_git.WalkEntry]) -> List[Tuple[str, str]]:
        return [(entry["kind"], entry["name"]) for entry in plan]

    def test_children_are_planned_in_sorted_order_under_a_root_header(self):
        for name in ("zulu", "alpha", "mike"):
            self.make(name)
        plan = checks_git.plan_repo_walk([self.root], [])
        self.assertEqual(
            self.kinds(plan),
            [
                (checks_git.ENTRY_ROOT, self.root),
                (checks_git.ENTRY_REPO, "alpha"),
                (checks_git.ENTRY_REPO, "mike"),
                (checks_git.ENTRY_REPO, "zulu"),
            ],
        )

    def test_a_missing_root_is_planned_rather_than_dropped(self):
        plan = checks_git.plan_repo_walk(["/nonexistent/root"], [])
        self.assertEqual(self.kinds(plan), [(checks_git.ENTRY_MISSING_ROOT, "/nonexistent/root")])

    def test_non_git_and_ignored_and_hidden_are_told_apart(self):
        self.make("a-repo")
        self.make("just-a-folder", is_repo=False)
        self.make("skipme")
        self.make(".hidden")
        plan = checks_git.plan_repo_walk([self.root], ["SkipMe"])
        self.assertEqual(
            self.kinds(plan)[1:],
            [
                (checks_git.ENTRY_REPO, "a-repo"),
                (checks_git.ENTRY_NON_GIT, "just-a-folder"),
                (checks_git.ENTRY_IGNORED, "skipme"),
            ],
        )

    def test_an_ignored_directory_that_is_not_a_repo_is_reported_as_not_a_repo(self):
        # The order the single loop used to check in; swapping it would change what the details
        # say about a directory somebody both ignored and never cloned.
        self.make("skipme", is_repo=False)
        plan = checks_git.plan_repo_walk([self.root], ["skipme"])
        self.assertEqual(plan[1]["kind"], checks_git.ENTRY_NON_GIT)

    def test_a_path_entry_parks_one_repo_and_not_its_namesake_in_another_root(self):
        # The Repositories tab writes paths so that two checkouts sharing a folder name can be
        # parked one at a time; a name entry would catch both.
        other_root = os.path.join(self.root, "other")
        self.make("first")
        os.makedirs(os.path.join(self.root, "first", "project", ".git"))
        os.makedirs(os.path.join(other_root, "project", ".git"))
        parked_path = os.path.join(self.root, "first", "project")
        plan = checks_git.plan_repo_walk(
            [os.path.join(self.root, "first"), other_root], [parked_path]
        )
        self.assertEqual(
            [(entry["kind"], entry["path"]) for entry in plan if entry["name"] == "project"],
            [
                (checks_git.ENTRY_IGNORED, parked_path),
                (checks_git.ENTRY_REPO, os.path.join(other_root, "project")),
            ],
        )

    def test_a_tilde_entry_is_expanded_before_it_is_compared(self):
        self.make("tilde-repo")
        with unittest.mock.patch.dict(os.environ, {"HOME": self.root}):
            is_parked = checks_git.parked_matcher(["~/tilde-repo"])
            self.assertTrue(is_parked(os.path.join(self.root, "tilde-repo")))
            self.assertFalse(is_parked(os.path.join(self.root, "elsewhere", "tilde-repo")))

    def test_a_name_entry_still_parks_every_repo_of_that_name(self):
        is_parked = checks_git.parked_matcher(["Project", "  "])
        self.assertTrue(is_parked("/one/project"))
        self.assertTrue(is_parked("/two/PROJECT/"))
        self.assertFalse(is_parked("/one/projects"))

    def test_a_bare_string_is_one_entry_not_its_characters(self):
        # `defaults write ... GitIgnoreRepos -string x` arrives as a string; iterated, it would
        # park a repo named "x" for every character of every entry.
        is_parked = checks_git.parked_matcher("project")
        self.assertTrue(is_parked("/one/project"))
        self.assertFalse(is_parked("/one/p"))
        self.assertFalse(checks_git.parked_matcher(7)("/one/7"))


class GitWalkConcurrency(unittest.TestCase):
    """Repos are inspected concurrently and reported in the order the walk found them."""

    NAMES = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = self.temporary.name
        for name in self.NAMES:
            os.makedirs(os.path.join(self.root, name, ".git"))
        os.makedirs(os.path.join(self.root, "not-a-repo"))
        self.delays = delays_for(self.NAMES)
        self.finished: List[str] = []

    def fake_inspect(
        self,
        repo_path,
        fetch_first,
        git_path,
        max_age=0,
        dirty_grace_days=7,
        executed=False,
        remote_tip="",
        *rest,
        **keywords,
    ):
        # `*rest` rather than naming every argument: this fake exists to time the fan-out, and
        # restating `inspect_repo`'s whole signature makes it fail whenever that grows.
        name = os.path.basename(repo_path)
        time.sleep(self.delays[name])
        self.finished.append(name)
        problems = ["3 dirty path(s)"] if name == "charlie" else []
        record = {
            "name": name,
            "path": repo_path,
            "problems": problems,
            "remediation_class": (checks_git.CLASS_DIRTY if problems else checks_git.CLASS_CLEAN),
        }
        return problems, "on main, clean @ HEAD", record

    def run_check(self, **git_overrides):
        config: Dict[str, Any] = {
            # Asking upstream off: the fake repos are empty `.git` directories, and git run in
            # one looks for a repository in every directory above it. Pin reports off, stated:
            # they are on by default, and reading them asks autopkg's preferences.
            "git": dict(
                {"roots": [self.root], "ask_upstream": False, "pin_reports": {"enabled": False}},
                **git_overrides,
            ),
            "status_path": os.path.join(self.root, "status.json"),
        }
        # No recipe repos configured, so no repo of these is a duplicate of one.
        with (
            unittest.mock.patch.object(
                checks_git.dependencies, "verify_for_light", lambda key, cfg: ([], [])
            ),
            unittest.mock.patch.object(checks_git, "autopkg_repo_names", return_value=set()),
        ):
            with unittest.mock.patch.object(checks_git, "inspect_repo", self.fake_inspect):
                started = time.perf_counter()
                light, output = silently(lambda: checks_git.check_git(config))
                elapsed = time.perf_counter() - started
        return light, output, elapsed

    def test_every_inspection_shares_one_walk_budget(self):
        # Each walk had its own 60 seconds, so a light run with several checkouts to walk had
        # no limit at all.
        budgets = []
        fake = self.fake_inspect

        def inspect(*arguments, **keywords):
            budgets.append(keywords.get("walk_budget"))
            return fake(*arguments)

        self.fake_inspect = inspect  # type: ignore[method-assign]
        self.run_check()
        self.assertEqual(len(budgets), len(self.NAMES))
        self.assertIsInstance(budgets[0], checks_git.WalkBudget)
        self.assertTrue(all(budget is budgets[0] for budget in budgets))

    def test_the_shared_budget_counts_launches_across_threads(self):
        budget = checks_git.WalkBudget(launches=1000, seconds=60.0)
        ran = []

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, arguments, git_path, timeout
            ran.append(1)
            return 0, "", ""

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            threads = [
                threading.Thread(
                    target=lambda: [budget.git("/r", ["status"], "/git") for _ in range(300)]
                )
                for _ in range(8)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(len(ran), 1000)
        self.assertTrue(budget.spent)

    def test_the_fakes_really_do_finish_in_the_opposite_order(self):
        # Guards the guard: if the delays stopped inverting completion order, every ordering
        # assertion below would still pass while testing nothing.
        self.run_check()
        self.assertEqual(self.finished, list(reversed(self.NAMES)))

    def test_details_stay_in_walk_order_however_the_threads_finish(self):
        light, _, _ = self.run_check()
        reported = [
            line.strip().split(":")[0]
            for line in light["details"]
            if line.startswith("  ") and "not a git repo" not in line
        ]
        self.assertEqual(reported, self.NAMES)

    def test_published_records_stay_in_walk_order_too(self):
        # git-repos.json is what resolutions read; a file that reshuffled run to run would make
        # every diff of it noise.
        self.run_check()
        with open(os.path.join(self.root, "git-repos.json")) as handle:
            payload = json.load(handle)
        self.assertEqual([repo["name"] for repo in payload["repos"]], self.NAMES)

    def test_the_repos_are_actually_inspected_at_the_same_time(self):
        _, _, elapsed = self.run_check()
        serial = sum(self.delays.values())
        # Six sleeps against a ceiling of six workers: the span should be the longest sleep, not
        # their sum. The bound is loose enough to survive a busy machine and tight enough that a
        # silent fall back to sequential inspection fails it.
        self.assertLess(elapsed, serial * 0.7)

    def test_the_slowest_repo_is_still_named_correctly_once_timings_overlap(self):
        _, output, _ = self.run_check()
        walk_line = next(line for line in output.splitlines() if "git: repo walk" in line)
        self.assertIn("slowest alpha at 0.2s", walk_line)
        self.assertIn("6 repos concurrently", walk_line)

    def test_the_stage_line_separates_the_span_from_the_work_it_covers(self):
        _, output, _ = self.run_check()
        walk_line = next(line for line in output.splitlines() if "git: repo walk" in line)
        span = float(walk_line.split("git: repo walk: ")[1].split("s")[0])
        worked = float(walk_line.split(", ")[1].split("s of git work")[0])
        # Reporting the span alone would read as the walk having got cheaper per repo, and
        # reporting the sum alone would inflate the run. Both are stated, and they differ.
        self.assertLess(span, worked)
        self.assertAlmostEqual(worked, sum(self.delays.values()), delta=0.15)

    def test_the_offender_summary_survives_the_restructure(self):
        light, _, _ = self.run_check()
        self.assertFalse(light["passed"])
        self.assertEqual(light["summary"], "1 of 6 repos need attention")
        self.assertIn("Totals: 6 inspected, 5 clean, 1 offending, 1 non-git", light["details"])

    def test_an_ignored_repo_is_never_handed_to_a_worker(self):
        self.run_check(ignore_repos=["Bravo"])
        self.assertNotIn("bravo", self.finished)
        self.assertEqual(len(self.finished), 5)

    def test_a_parked_repo_is_published_apart_and_claims_nothing(self):
        # Listed so the Repositories tab can show it and tick it again; outside `repos` so no
        # reader that counts findings counts it; name and path alone, because nothing was looked at.
        bravo = os.path.join(self.root, "bravo")
        light, _, _ = self.run_check(ignore_repos=[bravo])
        with open(os.path.join(self.root, "git-repos.json")) as handle:
            payload = json.load(handle)
        self.assertNotIn("bravo", [repo["name"] for repo in payload["repos"]])
        # Name, path and topics alone: the topics are a stat of the checkout, not an inspection.
        self.assertEqual(payload["parked"], [{"name": "bravo", "path": bravo, "topics": []}])
        self.assertIn("  bravo: parked (GitIgnoreRepos)", light["details"])
        totals = next(line for line in light["details"] if line.startswith("Totals:"))
        self.assertTrue(totals.endswith(", 1 parked"), totals)
        self.assertEqual(light["summary"], "1 of 5 repos need attention")

    def test_parking_the_only_offender_passes_the_light(self):
        light, _, _ = self.run_check(ignore_repos=["charlie"])
        self.assertTrue(light["passed"])


class AppleSignalConcurrency(unittest.TestCase):
    """The four Apple signals overlap, and merge back in a fixed order."""

    LABELS = ["sofa", "xprotect", "softwareupdate", "mac app store"]

    def setUp(self):
        self.delays = delays_for(self.LABELS)
        self.finished: List[str] = []
        self.calls: List[str] = []

    def record(self, label: str) -> None:
        self.calls.append(label)
        time.sleep(self.delays[label])
        self.finished.append(label)

    def fake_sofa(self, *arguments):
        self.record("sofa")
        return (
            ["SOFA latest on train: 26.6.2"],
            [dtcommon.failure("macos_behind", "macOS 26.6.1 < 26.6.2")],
        )

    def fake_xprotect(self, *arguments):
        self.record("xprotect")
        return ["XProtect config: local 5300, feed 5300"], [], "cache hit, verified 3m ago"

    def fake_softwareupdate(self, *arguments):
        self.record("softwareupdate")
        return ["softwareupdate: no updates offered"], []

    def fake_store(self, *arguments):
        self.record("mac app store")
        return (
            ["Mac App Store: 2 app(s) with receipts"],
            [
                dtcommon.failure(
                    "store_apps_outdated",
                    "1 App Store app(s) outdated",
                    category="mac-app-store",
                    count=1,
                )
            ],
            "2/2",
        )

    def run_check(self, dependency_failures=None, apple_config=None):
        config: Dict[str, Any] = {"apple": apple_config or {}, "retry": {}, "status_path": ""}
        failures = list(dependency_failures or [])
        patches = [
            unittest.mock.patch.object(
                checks_apple.dependencies,
                "verify_for_light",
                lambda key, cfg: (["dependency ok - osqueryi"], list(failures)),
            ),
            unittest.mock.patch.object(
                checks_apple.dtcommon,
                "sw_vers",
                lambda: {"ProductVersion": "26.6.1", "BuildVersion": "25G84"},
            ),
            unittest.mock.patch.object(checks_apple, "evaluate_sofa_light", self.fake_sofa),
            unittest.mock.patch.object(checks_apple, "check_xprotect", self.fake_xprotect),
            unittest.mock.patch.object(
                checks_apple, "check_softwareupdate", self.fake_softwareupdate
            ),
            unittest.mock.patch.object(checks_apple, "check_mac_app_store", self.fake_store),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            started = time.perf_counter()
            light, output = silently(lambda: checks_apple.check_apple(config))
            elapsed = time.perf_counter() - started
        return light, output, elapsed

    def test_a_comparison_against_an_unverified_feed_is_in_the_summary(self):
        verified = "verified 30h ago"

        def unverified_xprotect(*arguments):
            self.record("xprotect")
            return ["XProtect config: local 5300, feed 5300"], [], "unverified cache, " + verified

        self.fake_xprotect = unverified_xprotect  # type: ignore[method-assign]
        light, _, _ = self.run_check()
        self.assertIn("cached SOFA feed ({})".format(verified), light["summary"])
        # Apart from the summary too, which a snooze rewrites from the light's reasons.
        self.assertIn("cached SOFA feed ({})".format(verified), light["caveat"])

    def test_a_beta_build_compared_with_an_unverified_beta_feed_says_so_when_it_passes(self):
        verified = "verified 30h ago"
        feed = {
            "items": [
                {"platform": "macOS", "version": "26.7 beta", "build": "25H5", "released": "x"}
            ]
        }

        def beta_sofa(*arguments):
            self.record("sofa")
            with unittest.mock.patch.object(
                checks_apple,
                "fetch_sofa_feed",
                return_value=(feed, None, checks_apple.UNVERIFIED_CACHE + verified),
            ):
                return checks_apple.evaluate_beta_track(
                    "26.6.1", "25H5", "https://example.com/beta.json", "/nonexistent", {}
                )

        self.fake_sofa = beta_sofa  # type: ignore[method-assign]
        self.fake_store = lambda *arguments: (  # type: ignore[method-assign]
            self.record("mac app store") or ([], [], "0/0")
        )
        light, _, _ = self.run_check()
        self.assertTrue(light["passed"], light["summary"])
        self.assertIn("cached SOFA beta feed ({})".format(verified), light["summary"])

    def stage_line(self, output: str) -> str:
        return next(line for line in output.splitlines() if "apple: signals" in line)

    def test_the_fakes_really_do_finish_in_the_opposite_order(self):
        self.run_check()
        self.assertEqual(self.finished, list(reversed(self.LABELS)))

    def test_details_merge_in_signal_order_not_completion_order(self):
        light, _, _ = self.run_check()
        # The running-OS line is written before the fan-out and must stay first.
        self.assertTrue(light["details"][1].startswith("Running macOS 26.6.1"))
        self.assertEqual(
            light["details"][2:-1],
            [
                "SOFA latest on train: 26.6.2",
                "XProtect config: local 5300, feed 5300",
                "softwareupdate: no updates offered",
                "Mac App Store: 2 app(s) with receipts",
            ],
        )
        # After the signals, so none of them moves: how a missing tool would have been treated.
        self.assertTrue(light["details"][-1].startswith("check mode: full"), light["details"])

    def test_failures_merge_in_signal_order_too(self):
        # The summary shows only the first three, so their order decides what the menubar says.
        light, _, _ = self.run_check()
        self.assertEqual(light["summary"], "macOS 26.6.1 < 26.6.2; 1 App Store app(s) outdated")

    def test_the_signals_actually_overlap(self):
        _, _, elapsed = self.run_check()
        self.assertLess(elapsed, sum(self.delays.values()) * 0.7)

    def test_one_stage_line_carries_every_signals_own_cost(self):
        _, output, _ = self.run_check()
        line = self.stage_line(output)
        for label in self.LABELS:
            self.assertIn(label + " ", line)
        self.assertIn("(sofa feed cache hit, verified 3m ago)", line)
        self.assertIn("(1 detail, 2/2)", line)

    def test_the_span_is_smaller_than_the_costs_it_reports(self):
        # The honesty property: four sequential stage lines would each have claimed part of a
        # clock the others were spending too, so the light would have looked slower than it was.
        _, output, _ = self.run_check()
        line = self.stage_line(output)
        span = float(line.split("apple: signals: ")[1].split("s")[0])
        # Every "<label> 1.2s" in the line, so a note containing prose cannot be mistaken for one.
        reported = [float(seconds) for seconds in re.findall(r"[a-z] (\d+\.\d)s", line)]
        self.assertEqual(len(reported), len(self.LABELS), "one cost per signal")
        self.assertLess(span, sum(reported))

    def test_unsatisfied_dependencies_skip_sofa_and_say_so_without_stopping_the_rest(self):
        light, output, _ = self.run_check(
            dependency_failures=[
                dtcommon.failure(
                    "dependency_unusable", "osqueryi: missing at /usr/bin", category="dependencies"
                )
            ]
        )
        self.assertNotIn("sofa", self.calls)
        # In its usual slot, ahead of XProtect, rather than hoisted somewhere else because it
        # was the branch that did no work.
        self.assertEqual(light["details"][2], "SOFA: skipped, dependencies unsatisfied")
        # Named rather than absent: a missing entry cannot distinguish skipped from instant.
        self.assertIn("sofa 0.0s (skipped)", self.stage_line(output))
        self.assertEqual(self.finished, ["mac app store", "softwareupdate", "xprotect"])

    def test_a_disabled_softwareupdate_scan_is_named_in_the_stage_line(self):
        light, output, _ = self.run_check(apple_config={"scan_softwareupdate": False})
        self.assertNotIn("softwareupdate", self.calls)
        self.assertEqual(light["details"][4], "softwareupdate: scan disabled by preference")
        self.assertIn("softwareupdate 0.0s (disabled by preference)", self.stage_line(output))


if __name__ == "__main__":
    unittest.main()


class ALongStageSaysHowFarAlongItIs(unittest.TestCase):
    """A working light and a hung one look identical from outside, and one of them was.

    Light 3 went ninety-seven seconds between two log lines while it ran one `autopkg run
    --check` per uncached tool. The count is published from inside the pool because that is the
    only place that knows an item has landed, and `in_parallel` owns the counter so no caller
    has to invent a lock for it.
    """

    def test_every_item_reports_once_and_the_last_one_reports_the_total(self):
        seen: List[Tuple[int, int]] = []
        outcomes = dtcommon.in_parallel(
            lambda item: item * 2,
            [1, 2, 3, 4],
            on_complete=lambda done, total: seen.append((done, total)),
        )
        self.assertEqual(outcomes, [2, 4, 6, 8], "order still follows the arguments")
        self.assertEqual(sorted(count for count, _ in seen), [1, 2, 3, 4])
        self.assertEqual({total for _, total in seen}, {4})

    def test_one_item_reports_too(self):
        # It runs inline rather than in a pool, and a stage of one that stayed silent would be
        # the only one that never explains itself.
        seen: List[Tuple[int, int]] = []
        dtcommon.in_parallel(
            lambda item: item, ["only"], on_complete=lambda done, total: seen.append((done, total))
        )
        self.assertEqual(seen, [(1, 1)])

    def test_nothing_to_do_reports_nothing(self):
        seen: List[int] = []
        dtcommon.in_parallel(lambda item: item, [], on_complete=lambda *_: seen.append(1))
        self.assertEqual(seen, [])

    def test_an_exception_still_propagates_in_argument_order(self):
        # The pool is drained before results are read, so the raised one is the first *listed*
        # failure rather than whichever thread happened to finish first.
        def work(item: int) -> int:
            raise ValueError("item {}".format(item))

        with self.assertRaises(ValueError) as raised:
            dtcommon.in_parallel(work, [1, 2, 3], on_complete=lambda *_: None)
        self.assertEqual(str(raised.exception), "item 1")


class ProgressIsNeverEvidence(unittest.TestCase):
    """Deleted when the light lands, ignored when it is old, read by nothing that decides."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-progress-")

    def test_a_published_count_reads_back(self) -> None:
        progress.publish(self.directory, "thirdparty", "upstream versions", 7, 18)
        row = progress.read(self.directory, "thirdparty")
        assert row is not None
        self.assertEqual((row["done"], row["total"]), (7, 18))
        self.assertEqual(row["stage"], "upstream versions")

    def test_one_light_does_not_read_another_lights_count(self) -> None:
        # Three processes, three files: a shared one would need a lock to do what three atomic
        # replaces do for free.
        progress.publish(self.directory, "git", "repos", 3, 84)
        self.assertIsNone(progress.read(self.directory, "thirdparty"))

    def test_a_finished_light_leaves_nothing_behind(self) -> None:
        progress.publish(self.directory, "thirdparty", "recipe checks", 7, 7)
        progress.clear(self.directory, "thirdparty")
        self.assertIsNone(progress.read(self.directory, "thirdparty"))

    def test_clearing_a_light_that_never_published_is_not_an_error(self) -> None:
        progress.clear(self.directory, "apple")  # a check that failed before its first item

    def test_a_count_from_a_killed_process_is_ignored(self) -> None:
        # The file outlives the process that wrote it. A count that stopped moving an hour ago
        # must not read as work in flight.
        progress.publish(self.directory, "thirdparty", "upstream versions", 4, 18)
        path = progress.path_for(self.directory, "thirdparty")
        with open(path) as handle:
            document = json.load(handle)
        document["generated_utc"] = "2020-01-01T00:00:00Z"
        with open(path, "w") as handle:
            json.dump(document, handle)
        self.assertIsNone(progress.read(self.directory, "thirdparty"))

    def test_an_unwritable_directory_costs_a_number_and_nothing_else(self) -> None:
        # The one artifact whose whole purpose is to be nice to have.
        progress.publish("/nonexistent/downtimer", "thirdparty", "upstream versions", 1, 2)
