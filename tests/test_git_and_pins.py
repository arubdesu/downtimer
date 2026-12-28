"""Repo classification and pin-report freshness.

Both are pure and both encode an ordering decision that was got wrong once already, which is
exactly the kind of thing that regresses quietly.
"""

import datetime
import json
import os
import pathlib
import shlex
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, cast

import checks_git
import dtcommon
import pin_reports
import recheck_scenes
import resolution_model
import resolutions
import resolvers_git
import toolchain_scope


def record(**overrides):
    base = {
        "is_recipe_repo": False,
        "problems": [],
        "ahead": 0,
        "behind": 0,
        "dirty_count": 0,
        "off_default": False,
        "upstream_state": "asked",
    }
    base.update(overrides)
    return base


class RepoClassification(unittest.TestCase):
    def test_no_problems_is_clean(self):
        self.assertEqual(checks_git.classify_repo(record()), checks_git.CLASS_CLEAN)

    def test_unpushed_outranks_dirty(self):
        # The ordering this function exists for: a repo that is both must report the class where
        # doing nothing can lose work, or the dirty flag hides it.
        both = record(problems=["x"], ahead=1, dirty_count=14)
        self.assertEqual(checks_git.classify_repo(both), checks_git.CLASS_UNPUSHED)

    def test_dirty_outranks_a_topic_branch(self):
        entry = record(problems=["x"], dirty_count=3, off_default=True)
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_DIRTY)

    def test_topic_branch_outranks_merely_behind(self):
        entry = record(problems=["x"], off_default=True, behind=2)
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_PUSHED_TOPIC)

    def test_behind_alone_is_its_own_class(self):
        entry = record(problems=["x"], behind=4)
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_BEHIND)

    def test_a_recipe_repo_is_classified_by_being_one(self):
        # autopkg manages these, so a clean checkout that is merely behind means repo-update has
        # not run rather than that a human left work behind.
        entry = record(is_recipe_repo=True, problems=["x"])
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_RECIPE_REPO)

    def test_a_dirty_recipe_repo_is_dirty(self):
        # `repo-update` leaves a modified checkout as it is, so handing it over would close nothing:
        # the changes are what somebody has to look at, with `git status`.
        entry = record(is_recipe_repo=True, problems=["1 dirty path(s)"], dirty_count=1)
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_DIRTY)

    def test_a_recipe_repo_holding_unpushed_commits_is_unpushed(self):
        # `repo-update` pulls and never pushes, so a commit of somebody's own in a recipe repo
        # exists on this disk alone, exactly as it would in any other checkout.
        for unpushed in ({"ahead": 2}, {"unmerged_commits": 1}):
            entry = record(is_recipe_repo=True, problems=["x"], dirty_count=9, **unpushed)
            self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_UNPUSHED)

    def test_a_record_without_an_ahead_count_still_classifies(self):
        # `ahead` is absent where no upstream was compared; `unmerged_commits` beside it was
        # already read with .get, and reading this one by index raised KeyError instead.
        entry = record(problems=["x"], dirty_count=2)
        del entry["ahead"]
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_DIRTY)

    def test_a_clean_recipe_repo_is_just_clean(self):
        entry = record(is_recipe_repo=True)
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_CLEAN)

    def test_problems_with_no_matching_flag_falls_through_rather_than_lying(self):
        entry = record(problems=["something new nobody mapped"])
        self.assertEqual(checks_git.classify_repo(entry), checks_git.CLASS_OTHER)


class ReportAge(unittest.TestCase):
    def stamp(self, **delta):
        moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**delta)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")

    def test_age_is_measured_in_hours(self):
        self.assertAlmostEqual(pin_reports.report_age_hours(self.stamp(hours=5)), 5.0, delta=0.1)

    def test_a_missing_stamp_is_negative_not_zero(self):
        # Zero would read as "written just now", which is the opposite of the truth.
        self.assertEqual(pin_reports.report_age_hours(""), -1.0)

    def test_an_unparsable_stamp_is_negative_too(self):
        self.assertEqual(pin_reports.report_age_hours("last Tuesday"), -1.0)


class ReportLoading(unittest.TestCase):
    def test_a_missing_report_is_reported_as_absent_not_as_stale_pins(self):
        # The distinction the whole module is built around.
        report, error = pin_reports.load_report("/nonexistent/audit.json")
        self.assertEqual(report, {})
        self.assertTrue(error)

    def test_a_wrong_schema_is_refused_rather_than_guessed_at(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write('{"schema": 99, "generated_utc": "2026-01-01T00:00:00Z"}')
            name = handle.name
        report, error = pin_reports.load_report(name)
        self.assertEqual(report, {})
        self.assertIn("99", error)

    def test_malformed_json_is_an_error_not_an_empty_success(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{ not json")
            name = handle.name
        report, error = pin_reports.load_report(name)
        self.assertEqual(report, {})
        self.assertTrue(error)


class Summarizing(unittest.TestCase):
    def test_an_absent_report_summarizes_without_claiming_freshness(self):
        summary = pin_reports.summarize("terraform", "/nonexistent/audit.json", 24.0)
        self.assertFalse(summary["fresh"])
        self.assertEqual(summary["age_hours"], -1.0)


if __name__ == "__main__":
    unittest.main()


class AutopkgRepoArgument(unittest.TestCase):
    """What `autopkg repo-update` is handed, which used to be `all` regardless of the finding."""

    def test_the_org_is_taken_from_the_directory_name(self):
        self.assertEqual(
            resolutions.autopkg_repo_argument("com.github.autopkg.mlbz521-recipes", "/some/path"),
            "autopkg/mlbz521-recipes",
        )

    def test_a_non_autopkg_org_survives(self):
        # A bare `mlbz521-recipes` would also resolve, but only because expand_repo_url defaults
        # to the autopkg org — somebody else's repo would silently fail to resolve.
        self.assertEqual(
            resolutions.autopkg_repo_argument("com.github.someuser.their-recipes", "/p"),
            "someuser/their-recipes",
        )

    def test_a_repo_name_containing_dots_keeps_them(self):
        self.assertEqual(
            resolutions.autopkg_repo_argument("com.github.org.recipes.v2", "/p"),
            "org/recipes.v2",
        )

    def test_an_unrecognized_shape_falls_back_to_the_path(self):
        # The path is a RECIPE_REPOS key by construction, so it always resolves; a guessed
        # org/name for a non-GitHub checkout would not.
        self.assertEqual(
            resolutions.autopkg_repo_argument("some-local-clone", "/Users/x/repo"),
            "/Users/x/repo",
        )


class OffDefaultCommand(unittest.TestCase):
    """Switching off a topic branch has to name where it is switching to."""

    def records(self, **overrides) -> dict:
        record = {
            "name": "munki",
            "path": "/r/munki",
            "branch": "main",
            "default_branch": "master",
            "off_default": True,
            "dirty_count": 0,
            "ahead": 0,
            "behind": 0,
            "also_dirty": False,
            "also_unpushed": False,
            "is_recipe_repo": False,
            "remediation_class": "pushed_topic_branch",
            "problems": ["on main not master"],
            "description": "on main, default is master",
            "fetch_age_days": None,
            "tracking_note": "",
        }
        record.update(overrides)
        return {
            "schema": checks_git.GIT_RECORDS_SCHEMA,
            "generated_utc": "2026-09-08T00:00:00Z",
            "repos": [record],
        }

    def write(self, payload: dict) -> str:
        directory = tempfile.mkdtemp(prefix="downtimer-offdefault-")
        with open(os.path.join(directory, "git-repos.json"), "w") as handle:
            json.dump(payload, handle)
        # Also needs the repo to exist, since resolutions verify against disk.
        os.makedirs("/tmp/downtimer-fake-repo", exist_ok=True)
        return os.path.join(directory, "status.json")

    def rows_for_class(self, status: str) -> list:
        """Match on the spec's own key rather than a phrase, so rewording the prose - which has
        happened - cannot silently make this test assert nothing."""
        spec = dict(resolutions.GIT_CLASS_ORDER)["pushed_topic_branch"]
        return [r for r in resolutions.resolve_git_repos(status) if r["title_key"] == spec["key"]]

    def test_a_record_of_an_older_schema_lists_nothing(self):
        records = self.records(path="/tmp/downtimer-fake-repo")
        current = self.write(records)
        self.assertEqual(len(self.rows_for_class(current)), 1)
        self.assertNotEqual(resolutions.git_records_age(os.path.dirname(current)), "")
        status = self.write(dict(records, schema=1))
        self.assertEqual(self.rows_for_class(status), [])
        self.assertEqual(resolutions.git_records_age(os.path.dirname(status)), "")

    def test_the_command_names_the_default_branch(self):
        status = self.write(self.records(path="/tmp/downtimer-fake-repo"))
        rows = self.rows_for_class(status)
        self.assertEqual(len(rows), 1)
        # `switch -` goes to the previously checked-out branch, which for a repo with five topic
        # branches is arbitrary and often still off default.
        self.assertIn("switch master", rows[0]["items"][0]["command"])
        self.assertNotIn("switch -", rows[0]["items"][0]["command"])

    def test_an_unknown_default_falls_back_rather_than_emitting_an_empty_switch(self):
        status = self.write(self.records(path="/tmp/downtimer-fake-repo", default_branch=""))
        rows = self.rows_for_class(status)
        # `git switch ` with nothing after it is an error; `-` at least does something.
        self.assertIn("switch -", rows[0]["items"][0]["command"])


class DirtyRecency(unittest.TestCase):
    """Uncommitted changes touched this week are work in progress, not rot."""

    def record(self, **overrides) -> dict:
        base = {
            "name": "r",
            "path": "/r",
            "branch": "main",
            "default_branch": "main",
            "off_default": False,
            "dirty_count": 3,
            "dirty_age_days": 1,
            "dirty_is_recent": True,
            "ahead": 0,
            "behind": 0,
            "tracking_note": "",
            "unmerged_commits": 0,
            "unmerged_measured": True,
            "is_recipe_repo": False,
            "problems": [],
            "also_dirty": True,
            "also_unpushed": False,
            "upstream_state": "asked",
        }
        base.update(overrides)
        return base

    def test_recent_changes_alone_classify_clean(self):
        # It contributed no problem, so there is nothing else wrong: the repo is somebody's
        # afternoon of work and should not appear at all.
        self.assertEqual(checks_git.classify_repo(self.record()), checks_git.CLASS_CLEAN)

    def test_stale_changes_still_decide_the_class(self):
        stale = self.record(dirty_age_days=40, dirty_is_recent=False, problems=["3 dirty path(s)"])
        self.assertEqual(checks_git.classify_repo(stale), checks_git.CLASS_DIRTY)

    def test_recent_changes_do_not_mask_a_real_finding(self):
        # The case that forced the classify change: forgiven changes were still deciding the class,
        # so a topic branch with no upstream was filed as "uncommitted changes" and handed back
        # `git status` for changes made that week.
        both = self.record(
            off_default=True,
            tracking_note="no upstream",
            problems=["on topic not main", "no upstream"],
        )
        self.assertNotEqual(checks_git.classify_repo(both), checks_git.CLASS_DIRTY)

    def test_unpushed_still_outranks_recent_changes(self):
        # Decision 35's ordering is unchanged: commits that exist nowhere else come first.
        ahead = self.record(ahead=2, problems=["2 ahead"])
        self.assertEqual(checks_git.classify_repo(ahead), checks_git.CLASS_UNPUSHED)

    def test_the_overlap_stays_visible(self):
        self.assertTrue(self.record()["also_dirty"], "forgiven is not forgotten")


class LiveWorkIsNotDrift(unittest.TestCase):
    """Decision 43 widened: a repo somebody is working in reports, and fails nothing.

    Dirt already had a grace window; a branch and its unpushed commits did not. So a topic
    branch created and committed to the same morning reddened light 2 on three counts - off
    default, no upstream, commits the remote lacks - while the twelve uncommitted files beside
    them were forgiven. Same work, opposite verdicts.
    """

    def record(self, **overrides) -> dict:
        base = {
            "name": "example-pipeline",
            "path": "/r",
            "branch": "topic",
            "default_branch": "main",
            "off_default": True,
            "dirty_count": 12,
            "dirty_age_days": 0,
            "dirty_is_recent": True,
            "ahead": 0,
            "behind": 0,
            "tracking_note": "no upstream",
            "unmerged_commits": 4,
            "unmerged_measured": True,
            "work_age_days": 0,
            "work_is_recent": True,
            "is_recipe_repo": False,
            "problems": [],
            "upstream_state": "asked",
        }
        base.update(overrides)
        return base

    def test_a_forgiven_repo_keeps_its_class_rather_than_reading_clean(self):
        # The trap: classify_repo short-circuits on an empty problem list, so forgiving the
        # findings without this would delete the row instead of making it optional.
        self.assertEqual(checks_git.classify_repo(self.record()), checks_git.CLASS_UNPUSHED)

    def test_the_same_repo_untouched_for_a_month_is_a_fault_again(self):
        stale = self.record(
            work_age_days=40,
            work_is_recent=False,
            dirty_is_recent=False,
            problems=["on topic not main", "no upstream", "4 commit(s) not on origin/main"],
        )
        self.assertEqual(checks_git.classify_repo(stale), checks_git.CLASS_UNPUSHED)
        self.assertTrue(stale["problems"], "an abandoned topic branch is drift")

    def test_advisory_findings_needs_something_to_be_advisory_about(self):
        quiet = self.record(
            off_default=False,
            tracking_note="",
            unmerged_commits=0,
            dirty_count=0,
            dirty_is_recent=False,
        )
        self.assertFalse(checks_git.advisory_findings(quiet))
        self.assertEqual(checks_git.classify_repo(quiet), checks_git.CLASS_CLEAN)

    def test_recency_alone_forgives_nothing_it_does_not_explain(self):
        # A repo committed to this morning that is also behind: recency says nothing about the
        # remote having moved, so `behind` is not among the findings it softens. The record is
        # stripped of dirt as well, since forgiven dirt *is* one of them.
        self.assertFalse(
            checks_git.advisory_findings(
                self.record(
                    off_default=False,
                    tracking_note="",
                    unmerged_commits=0,
                    dirty_count=0,
                    dirty_is_recent=False,
                    behind=40,
                )
            )
        )

    def test_the_row_says_why_it_is_optional(self):
        name = resolutions.repo_row_name(self.record(also_dirty=True))
        self.assertIn("worked on today", name)
        self.assertIn("12 uncommitted", name)


class NoUpstreamIsNotNothingUnpushed(unittest.TestCase):
    """A branch with no upstream has an unknown `ahead`, and unknown may not read as zero.

    `upstream_divergence` returns (0, 0, "no upstream") when `rev-list @{u}...HEAD` cannot run,
    so the 0 is a fallback. Classifying on it put a branch whose commits may exist on exactly
    one disk into the class whose copy says switching away loses precisely nothing.
    """

    def record(self, **overrides) -> dict:
        base = {
            "name": "r",
            "path": "/r",
            "branch": "topic",
            "default_branch": "main",
            "off_default": True,
            "dirty_count": 12,
            "dirty_age_days": 0,
            "dirty_is_recent": True,
            "ahead": 0,
            "behind": 0,
            "tracking_note": "no upstream",
            "unmerged_commits": 0,
            "unmerged_measured": False,
            "is_recipe_repo": False,
            "problems": ["on topic not main", "no upstream"],
        }
        base.update(overrides)
        return base

    def test_commits_the_remote_lacks_are_unpushed_work(self):
        holds_work = self.record(unmerged_commits=4, unmerged_measured=True)
        self.assertEqual(checks_git.classify_repo(holds_work), checks_git.CLASS_UNPUSHED)

    def test_measured_and_empty_is_safe_to_switch(self):
        nothing_local = self.record(unmerged_measured=True)
        self.assertEqual(checks_git.classify_repo(nothing_local), checks_git.CLASS_PUSHED_TOPIC)

    def test_unmeasurable_says_so_rather_than_promising(self):
        # No upstream and no origin/main to fall back on: the honest class, not the safe one.
        self.assertEqual(checks_git.classify_repo(self.record()), checks_git.CLASS_UNMEASURED_TOPIC)

    def test_an_upstream_that_measured_zero_is_still_safe(self):
        # The ordinary case must not be dragged into the unknown class: a real upstream leaves
        # no tracking note at all.
        with_upstream = self.record(tracking_note="", unmerged_measured=False)
        self.assertEqual(checks_git.classify_repo(with_upstream), checks_git.CLASS_PUSHED_TOPIC)


class BehindIsAdvisoryUnlessExecuted(unittest.TestCase):
    """Decision 88: a light is a boolean, so only real faults may turn it red.

    Being behind upstream is a fact about the remote. It only describes something wrong *here*
    when the working copy is what runs — a tfenv, an asdf plugin, a sourced shell framework.
    """

    def record(self, behind: int, executed: bool) -> dict:
        return {
            "is_recipe_repo": False,
            "problems": ["{} behind".format(behind)] if (behind and executed) else [],
            "behind_is_advisory": behind > 0 and not executed,
            "ahead": 0,
            "dirty_count": 0,
            "dirty_is_recent": False,
            "off_default": False,
            "upstream_state": "asked",
        }

    def test_a_read_only_repo_behind_upstream_contributes_no_problem(self):
        record = self.record(behind=17, executed=False)
        self.assertEqual(record["problems"], [], "advisory findings must not fail the light")
        self.assertEqual(checks_git.classify_repo(record), checks_git.CLASS_BEHIND)

    def test_an_executed_repo_behind_upstream_is_a_real_fault(self):
        record = self.record(behind=17, executed=True)
        self.assertTrue(record["problems"], "a stale checkout that runs is stale behavior")

    def test_a_repo_level_with_upstream_is_clean_either_way(self):
        for executed in (True, False):
            record = self.record(behind=0, executed=executed)
            self.assertEqual(checks_git.classify_repo(record), checks_git.CLASS_CLEAN)

    def test_unpushed_commits_still_outrank_an_advisory_behind(self):
        # Decision 26 is untouched: commits that exist nowhere else are the irreversible case.
        record = self.record(behind=3, executed=False)
        record["ahead"] = 2
        record["problems"] = ["2 ahead"]
        self.assertEqual(checks_git.classify_repo(record), checks_git.CLASS_UNPUSHED)


class LevelIsAClaimAboutARemoteNobodyAsked(unittest.TestCase):
    """The git light never fetches, so "behind" is exactly as old as the last fetch.

    Measured on a real machine: eight repos last fetched between 30 and 836 days ago all
    reported zero commits behind and landed in the verified section as "clean and level".
    That is the failure `pin_reports` names in its own docstring — an unmeasured thing and a
    current thing must not look alike — applied to git instead of to pins.
    """

    def test_a_recent_fetch_needs_no_qualification_beyond_the_method(self) -> None:
        note = resolutions.level_is_as_old_as_the_fetch([{"fetch_age_days": 1}])
        self.assertIn("last fetch", note)
        self.assertNotIn("days ago", note)

    def test_a_stale_fetch_is_counted_and_the_oldest_named(self) -> None:
        note = resolutions.level_is_as_old_as_the_fetch(
            [{"fetch_age_days": 836}, {"fetch_age_days": 2}, {"fetch_age_days": 40}]
        )
        self.assertIn("2 of them", note)
        self.assertIn("836", note, "the worst case is the one that makes the point")

    def test_repos_with_no_readable_age_are_simply_not_counted(self) -> None:
        # A fresh clone has no FETCH_HEAD; absent is not the same as old and must not inflate.
        note = resolutions.level_is_as_old_as_the_fetch(
            [{"fetch_age_days": None}, {}, {"fetch_age_days": 90}]
        )
        self.assertIn("1 of them", note)

    def test_the_boundary_counts_as_stale(self) -> None:
        self.assertIn(
            "1 of them",
            resolutions.level_is_as_old_as_the_fetch(
                [{"fetch_age_days": resolvers_git.STALE_FETCH_DAYS}]
            ),
        )


class ARecipeRepoCannotBeJudgedWithoutItsRemote(unittest.TestCase):
    """The narrowed re-check was blind to the one thing a recipe-repo row reports.

    `check_git` asks the remote what its HEAD is and compares; `repo_still_offends` re-inspected
    the same repo with no tip at all, so the comparison never ran, the repo classified clean,
    the blocking row was deleted from `resolutions.json` and the git light was promoted with
    both repos still behind. Every other knob came from the config on purpose - the docstring
    says so - and the one input that is not a knob was the one that decided this class.
    """

    def repo(self, directory, name):
        path = os.path.join(directory, "AutoPkg", "RecipeRepos", name)
        os.makedirs(os.path.join(path, ".git"))
        return path

    def test_no_cached_tip_means_unknown_which_is_not_fixed(self):
        asked = []
        with tempfile.TemporaryDirectory() as directory:
            path = self.repo(directory, "com.github.autopkg.someone-recipes")
            with unittest.mock.patch.object(
                checks_git, "inspect_repo", lambda *a, **k: asked.append(k) or ([], "", {})
            ):
                still_open = resolutions.repo_still_offends(path, "/usr/bin/git", {}, {})
        self.assertTrue(still_open, "an unmeasured repo may not be reported as fixed")
        self.assertEqual(asked, [], "and there is no point inspecting it without the tip")

    def test_a_cached_tip_is_handed_to_the_inspection(self):
        seen = {}

        def inspect(path, fetch, git_path, max_age, grace, **kwargs):
            seen.update(kwargs)
            return (
                [],
                "",
                {
                    "problems": [],
                    "is_recipe_repo": True,
                    "dirty_count": 0,
                    "behind": 0,
                    "ahead": 0,
                    "off_default": False,
                },
            )

        with tempfile.TemporaryDirectory() as directory:
            path = self.repo(directory, "com.github.autopkg.someone-recipes")
            with (
                unittest.mock.patch.object(checks_git, "inspect_repo", inspect),
                unittest.mock.patch.object(
                    checks_git, "classify_repo", lambda record: checks_git.CLASS_CLEAN
                ),
            ):
                answer = checks_git.unasked("", "", "origin", "HEAD")
                answer["sha"] = "abc123"
                still_open = resolutions.repo_still_offends(
                    path, "/usr/bin/git", {}, {path: answer}
                )
        self.assertEqual(seen.get("upstream", {}).get("sha"), "abc123")
        self.assertFalse(still_open, "with the tip in hand, a matching HEAD is genuinely clean")

    def test_an_ordinary_repo_needs_no_tip(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "Documents", "GitHub", "something")
            os.makedirs(os.path.join(path, ".git"))
            with (
                unittest.mock.patch.object(
                    checks_git, "inspect_repo", lambda *a, **k: ([], "", {})
                ),
                unittest.mock.patch.object(
                    checks_git, "classify_repo", lambda record: checks_git.CLASS_CLEAN
                ),
            ):
                self.assertFalse(resolutions.repo_still_offends(path, "/usr/bin/git", {}, {}))

    def test_whether_a_checkout_is_run_from_reaches_the_inspection(self):
        # `behind` is a problem only for a repo something is run from, and the light passes
        # that in while this did not - so one repo could be classified two ways.
        seen = {}

        def inspect(path, fetch, git_path, max_age, grace, **kwargs):
            seen.update(kwargs)
            return [], "", {}

        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "tfenv")
            os.makedirs(os.path.join(path, ".git"))
            with (
                unittest.mock.patch.object(checks_git, "inspect_repo", inspect),
                unittest.mock.patch.object(
                    checks_git, "classify_repo", lambda record: checks_git.CLASS_CLEAN
                ),
            ):
                resolutions.repo_still_offends(
                    path, "/usr/bin/git", {"git": {"executed_repos": ["tfenv"]}}, {}
                )
        self.assertTrue(seen.get("executed"))


class TheCacheIsReadFromTheDirectoryTheRecheckWasGiven(unittest.TestCase):
    """`--status` names the state being worked on, and the tips cache lives beside it.

    Re-deriving the support directory from the config meant a re-check aimed at one directory
    read another's cached remote tips - which is how a scratch run comparing seeded state
    quietly consulted the live machine instead, and reported on repositories it was not asked
    about.
    """

    def test_the_tips_come_from_beside_the_status_file_in_hand(self):
        asked = {}

        def resolve(paths, git_path, support_dir, ttl, project_remote_names=(), overridden=None):
            asked["support_dir"] = support_dir
            return {}

        row = resolution_model.make_resolution(
            "git-repos",
            "1 repo(s)",
            "x",
            count=1,
            items=[resolution_model.item("r", "/anywhere/AutoPkg/RecipeRepos/r")],
        )
        with (
            unittest.mock.patch.object(checks_git, "resolve_remote_tips", resolve),
            unittest.mock.patch.object(resolutions, "repo_standing", lambda *a, **k: (False, "")),
        ):
            resolutions.narrow_git_rows(
                [row], {"status_path": "/configured/status.json"}, "/given/status.json"
            )
        self.assertEqual(asked["support_dir"], "/given")

    def test_the_configured_path_is_the_fallback_when_none_is_given(self):
        asked = {}

        def resolve(paths, git_path, support_dir, ttl, project_remote_names=(), overridden=None):
            asked["support_dir"] = support_dir
            return {}

        row = resolution_model.make_resolution(
            "git-repos",
            "1 repo(s)",
            "x",
            count=1,
            items=[resolution_model.item("r", "/anywhere/AutoPkg/RecipeRepos/r")],
        )
        with (
            unittest.mock.patch.object(checks_git, "resolve_remote_tips", resolve),
            unittest.mock.patch.object(resolutions, "repo_standing", lambda *a, **k: (False, "")),
        ):
            resolutions.narrow_git_rows([row], {"status_path": "/configured/status.json"})
        self.assertEqual(asked["support_dir"], "/configured")


class NarrowingAReCheckMustNotLoseRepos(unittest.TestCase):
    """A re-check answers one question and writes its answer back to resolutions.json.

    That makes a narrowing bug destructive rather than cosmetic: a repo dropped from the row is
    dropped from the file, and the interface appears to have changed the set it scanned. The
    original implementation recovered names by splitting the prose detail on its last colon,
    which held only while nothing followed the list — and `git_records_age_note` appends a
    sentence the moment the evidence stops being fresh.
    """

    def row(self, names, detail_suffix=""):
        return {
            "category": "git-repos",
            "title": "{} repo(s) on the default branch but behind".format(len(names)),
            "detail": "Clean tree, right branch, just stale: " + ", ".join(names) + detail_suffix,
            "count": len(names),
            "items": [{"name": n, "path": "/repos/" + n, "command": ""} for n in names],
        }

    def narrowed(self, row, still_offending):
        def standing(path, _git, _config, _tips=None, _recorded=None, _measured=None):
            return os.path.basename(path) in still_offending, ""

        with unittest.mock.patch.object(resolutions, "repo_standing", standing):
            with unittest.mock.patch.object(
                resolutions.dependencies, "resolve_path", lambda *a, **k: "/usr/bin/git"
            ):
                return resolutions.narrow_git_rows([row], {})

    def test_a_fixed_repo_leaves_and_the_rest_stay(self) -> None:
        kept = self.narrowed(self.row(["osquery", "sofa"]), {"sofa"})
        self.assertEqual([e["name"] for e in kept[0]["items"]], ["sofa"])
        self.assertEqual(kept[0]["count"], 1)
        self.assertTrue(kept[0]["title"].startswith("1 repo(s)"))

    def test_the_last_repo_survives_a_sentence_appended_after_the_list(self) -> None:
        # The exact regression: with an age note appended, the old parse read the final name as
        # "sofa Evidence is 4.2h old ..." — which matches no directory and vanished silently.
        suffix = (
            " Evidence is 4.2h old and describes the git light's last run, not the disk;"
            " re-run it before acting."
        )
        kept = self.narrowed(self.row(["osquery", "sofa"], suffix), {"osquery", "sofa"})
        self.assertEqual([e["name"] for e in kept[0]["items"]], ["osquery", "sofa"])
        self.assertEqual(kept[0]["count"], 2, "no repo may be lost to a trailing sentence")

    def test_the_detail_keeps_its_trailing_sentence_after_narrowing(self) -> None:
        suffix = " Evidence has no timestamp, so its age is unknown."
        kept = self.narrowed(self.row(["osquery", "sofa"], suffix), {"osquery"})
        self.assertIn("osquery", kept[0]["detail"])
        self.assertNotIn("sofa", kept[0]["detail"])
        self.assertTrue(kept[0]["detail"].endswith(suffix), "the age caveat must survive")

    def test_a_row_with_nothing_left_open_is_dropped_entirely(self) -> None:
        self.assertEqual(self.narrowed(self.row(["osquery"]), set()), [])

    def test_a_repo_that_is_gone_counts_as_fixed(self) -> None:
        self.assertFalse(resolutions.repo_still_offends("/nonexistent/repo", "/usr/bin/git", {}))

    def test_an_empty_path_is_never_inspected(self) -> None:
        self.assertFalse(resolutions.repo_still_offends("", "/usr/bin/git", {}))


class ReCheckAgreesWithTheLightAboutWhatCounts(unittest.TestCase):
    """`repo_still_offends` has to use the light's own definition, not a proxy for it.

    A repo that is only *behind* has no entry in `problems`, deliberately: being behind is
    advisory for a repo nothing is run from. Testing `bool(problems)` therefore called every one
    of them fixed, and because a re-check writes its answer back, the entire "on the default
    branch but behind" finding was deleted from resolutions.json the first time anyone clicked.
    """

    def record(self, **overrides):
        base = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 12,
            "behind_is_advisory": True,
            "dirty": 0,
            "also_dirty": False,
            "upstream_state": "asked",
        }
        base.update(overrides)
        return base

    def test_an_advisory_behind_repo_is_not_clean(self) -> None:
        self.assertNotEqual(
            checks_git.classify_repo(self.record()),
            checks_git.CLASS_CLEAN,
            "behind-but-advisory still belongs in a row, which is why it has a class at all",
        )

    def test_a_repo_with_nothing_wrong_is_clean(self) -> None:
        self.assertEqual(
            checks_git.classify_repo(self.record(behind=0, behind_is_advisory=False)),
            checks_git.CLASS_CLEAN,
        )

    def test_problems_alone_would_have_disagreed(self) -> None:
        # The proxy the old code used, shown failing on the same input.
        self.assertFalse(bool(self.record()["problems"]))


class RecipeReposShareOneFetchCadence(unittest.TestCase):
    """`repo-update` moves every recipe repo together, so the whole set goes stale on one day.

    Reported per repo, that is 33 findings about one fact, under a title saying they "drifted"
    when nothing edited them. The word matters: drift means a local modification, which
    `repo-update` does not clear, so the two need different handling and different wording.
    """

    def stale(self, name, days=3):
        return {
            "name": name,
            "fetch_age_days": days,
            "problems": ["not fetched in {}d".format(days)],
        }

    def modified(self, name):
        return {"name": name, "fetch_age_days": 0, "problems": ["dirty tree"]}

    def behind(self, name):
        return {"name": name, "fetch_age_days": 0, "problems": ["behind remote"]}

    def test_a_repo_nobody_fetched_is_only_unfetched(self) -> None:
        self.assertTrue(resolvers_git.merely_unfetched(self.stale("a")))
        self.assertTrue(resolvers_git.repo_update_fixable(self.stale("a")))

    def test_a_repo_behind_its_remote_is_fixable_but_not_merely_unfetched(self) -> None:
        # The distinction that picks the wording: one is a measurement of the repo, the other
        # is a measurement of a clock, and only the second flags the whole set at once.
        self.assertTrue(resolvers_git.repo_update_fixable(self.behind("a")))
        self.assertFalse(resolvers_git.merely_unfetched(self.behind("a")))

    def test_a_locally_modified_repo_is_not_fixable_by_repo_update(self) -> None:
        self.assertFalse(resolvers_git.repo_update_fixable(self.modified("a")))

    def test_a_repo_that_is_both_cannot_be_batched(self) -> None:
        # repo-update would clear half of it and leave the edit, so it cannot share a command.
        both = {"name": "a", "fetch_age_days": 3, "problems": ["not fetched in 3d", "dirty tree"]}
        self.assertFalse(resolvers_git.repo_update_fixable(both))

    def test_a_repo_with_no_problems_is_neither(self) -> None:
        self.assertFalse(resolvers_git.repo_update_fixable({"name": "a", "problems": []}))
        self.assertFalse(resolvers_git.merely_unfetched({"name": "a", "problems": []}))

    def test_the_split_still_names_both_kinds(self) -> None:
        note = resolvers_git.recipe_repo_split([self.stale("a"), self.modified("b")])
        self.assertIn("cleared by repo-update", note)
        self.assertIn("NOT cleared by repo-update", note)


class AModifiedRecipeRepoDoesNotTakeTheOthersCommand(unittest.TestCase):
    """The finding's one command updates every repo repo-update clears, whatever else is modified.

    Measured 2026-11-17: seven recipe repos needed attention, six merely behind and one with an
    uncommitted file, and the finding's command read `autopkg repo-update autopkg/mlbz521-recipes`
    - the modified one alone, which repo-update does not fix - dropping the six it would.
    """

    def setUp(self) -> None:
        # A space in the path, so the look is asserted as quoted rather than merely as text.
        self.root = tempfile.mkdtemp(prefix="dt recipe repos-")
        self.addCleanup(shutil.rmtree, self.root)

    def record(self, short: str, problems: list) -> dict:
        path = os.path.join(self.root, "com.github.autopkg." + short)
        os.makedirs(path)
        return {
            "name": "com.github.autopkg." + short,
            "path": path,
            "is_recipe_repo": True,
            "remediation_class": "autopkg_recipe_repo",
            "problems": problems,
            "fetch_age_days": 0,
        }

    def finding(self, repos: list) -> resolution_model.Resolution:
        with open(os.path.join(self.root, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump({"schema": checks_git.GIT_RECORDS_SCHEMA, "repos": repos}, handle)
        found = resolvers_git.resolve_git_repos(os.path.join(self.root, "status.json"))
        return next(entry for entry in found if entry["category"] == "git-repos")

    def test_the_command_names_every_fixable_repo_and_not_the_modified_one(self) -> None:
        repos = [
            self.record("alpha-recipes", ["behind remote"]),
            self.record("beta-recipes", ["behind remote"]),
            self.record("edited-recipes", ["dirty tree"]),
        ]
        finding = self.finding(repos)
        self.assertEqual(
            finding["command"], "autopkg repo-update autopkg/alpha-recipes autopkg/beta-recipes"
        )
        commands = {entry["path"]: entry["command"] for entry in finding["items"]}
        edited = repos[2]["path"]
        self.assertEqual(shlex.split(commands[edited]), ["git", "-C", edited, "status", "--short"])
        self.assertTrue(commands[repos[0]["path"]].startswith("autopkg repo-update"))

    def test_only_modified_repos_get_no_batch_command(self) -> None:
        finding = self.finding([self.record("edited-recipes", ["dirty tree"])])
        self.assertEqual(finding["command"], "")


class AReCheckMustNotContradictTheLight(unittest.TestCase):
    """Both read the same four knobs, or they disagree about the same repo on the same disk.

    `repo_still_offends` used to hardcode `fetch_first=False`, `max_age=2`, the default dirty
    grace, and an empty config for resolving git itself. An operator who set `GitFetchFirst`
    got a light that fetched and a re-check that did not; one who set `GitRecipeRepoMaxAgeDays`
    to 7 got a light calling a repo fine and a re-check of that same repo calling it stale.
    """

    def captured_arguments(self, config):
        seen = {}

        def fake_inspect(path, fetch_first, git_path, max_age, grace, **kwargs):
            seen.update({"fetch_first": fetch_first, "max_age": max_age, "grace": grace})
            return (
                [],
                "",
                {
                    "is_recipe_repo": False,
                    "problems": [],
                    "ahead": 0,
                    "behind": 0,
                    "behind_is_advisory": False,
                },
            )

        with unittest.mock.patch.object(resolutions.checks_git, "inspect_repo", fake_inspect):
            with unittest.mock.patch.object(resolutions.checks_git, "is_checkout", lambda _p: True):
                resolutions.repo_still_offends("/repos/x", "/usr/bin/git", config)
        return seen

    def test_fetch_first_is_honored(self) -> None:
        self.assertTrue(self.captured_arguments({"git": {"fetch_first": True}})["fetch_first"])

    def test_fetch_first_defaults_off_like_the_light(self) -> None:
        self.assertFalse(self.captured_arguments({})["fetch_first"])

    def test_the_configured_recipe_age_is_used_not_a_literal_two(self) -> None:
        seen = self.captured_arguments({"git": {"recipe_repo_max_age_days": 7}})
        self.assertEqual(seen["max_age"], 7)

    def test_the_configured_dirty_grace_is_used(self) -> None:
        seen = self.captured_arguments({"git": {"dirty_grace_days": 9}})
        self.assertEqual(seen["grace"], 9)


class ARecipeRepoIsComparedAgainstItsRemote(unittest.TestCase):
    """ "Nobody fetched lately" is a fact about a clock; "behind its remote" is about the repo.

    `git ls-remote` answers the real question in one round trip and transfers no objects, so 33
    repos cost seconds cold and nothing at all inside the cache window. Measured here: the age
    proxy flagged all 33 in lockstep because `repo-update` moves them together, while the
    comparison found the 4 that are actually behind.
    """

    def test_a_tip_is_parsed_out_of_ls_remote_output(self) -> None:
        with unittest.mock.patch.object(
            checks_git, "git", lambda *a, **k: (0, "a1b2c3d4e5f6\tHEAD\n", "")
        ):
            self.assertEqual(checks_git.query_remote_tip("/repos/x", "git")[0], "a1b2c3d4e5f6")

    def test_an_unreachable_remote_is_unknown_rather_than_behind(self) -> None:
        # Being on a plane must not put a finding on somebody's screen.
        with unittest.mock.patch.object(
            checks_git, "git", lambda *a, **k: (128, "", "could not resolve host")
        ):
            self.assertEqual(checks_git.query_remote_tip("/repos/x", "git")[0], "")

    def test_empty_output_with_a_zero_exit_is_still_unknown(self) -> None:
        with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (0, "\n", "")):
            self.assertEqual(checks_git.query_remote_tip("/repos/x", "git")[0], "")

    def test_the_cache_expires_per_entry(self) -> None:
        import time as time_module

        with tempfile.TemporaryDirectory() as directory:
            now = int(time_module.time())
            with open(os.path.join(directory, checks_git.REMOTE_TIPS_FILENAME), "w") as handle:
                json.dump(
                    {
                        "tips": {
                            "/fresh": {
                                "sha": "aaa",
                                "checked_epoch": now,
                                "question": "origin HEAD",
                            },
                            "/stale": {
                                "sha": "bbb",
                                "checked_epoch": now - 100000,
                                "question": "origin HEAD",
                            },
                        }
                    },
                    handle,
                )
            fresh = checks_git.load_remote_tips(directory, 12)
        self.assertEqual(fresh, {"/fresh": ("aaa", now, "origin HEAD")})

    def test_a_zero_ttl_disables_the_comparison_entirely(self) -> None:
        self.assertEqual(checks_git.resolve_remote_tips(["/a"], "git", "/tmp", 0), {})

    def test_an_unreachable_remote_is_not_cached_as_empty(self) -> None:
        # Caching "" would suppress the next attempt for the whole window.
        with tempfile.TemporaryDirectory() as directory:
            checks_git.save_remote_tips(
                directory, {"/a": ("aaa", 1700000000, "origin HEAD"), "/b": ("", 0, "origin HEAD")}
            )
            self.assertEqual(
                checks_git.load_remote_tips(directory, 10**6),
                {"/a": ("aaa", 1700000000, "origin HEAD")},
            )

    def test_an_entry_nobody_re_asked_keeps_the_age_it_had(self) -> None:
        """A tip renewed without being asked is worse than one that expired.

        One expired repo triggers a save, and a save that re-stamps every entry renews the
        other 32 - so a 12-hour window never ends, and a repo `autopkg repo-update` has since
        moved is compared against a tip from days ago and reported as behind its own remote.
        """
        import time as time_module

        with tempfile.TemporaryDirectory() as directory:
            now = int(time_module.time())
            old_but_fresh = now - 6 * 3600
            with open(os.path.join(directory, checks_git.REMOTE_TIPS_FILENAME), "w") as handle:
                json.dump(
                    {
                        "tips": {
                            "/cached": {
                                "sha": "aaa",
                                "checked_epoch": old_but_fresh,
                                "question": "origin HEAD",
                            }
                        }
                    },
                    handle,
                )
            with (
                unittest.mock.patch.object(
                    checks_git, "query_remote_tip", lambda *a, **k: ("newsha", "", "")
                ),
                unittest.mock.patch.object(
                    checks_git, "upstream_question", lambda *a, **k: ("origin", "HEAD", "", "", [])
                ),
            ):
                checks_git.resolve_remote_tips(["/cached", "/new"], "git", directory, 12)
            reloaded = checks_git.load_remote_tips(directory, 12)
        self.assertEqual(
            reloaded["/cached"], ("aaa", old_but_fresh, "origin HEAD"), "renewed without asking"
        )
        self.assertEqual(reloaded["/new"][0], "newsha")
        self.assertGreaterEqual(reloaded["/new"][1], old_but_fresh, "the asked one is fresh")


def ordinary_entry(path: str, submodule: str = "N...") -> str:
    """One porcelain v2 changed entry, `-z` terminated, as `git status` prints it."""
    return "1 .M {} 160000 160000 160000 aaaa bbbb {}\0".format(submodule, path)


def tree_of(directory: str) -> tuple:
    """The dirty half of `tree_status`, failing the test if the status read failed."""
    tree = checks_git.tree_status(directory, "/usr/bin/git")
    assert tree is not None, "the fake status exited non-zero"
    return tree[2]


class TheDirtyGraceBoundary(unittest.TestCase):
    """Work in progress is forgiven for under a week; at a week it becomes a finding.

    `classify_repo` is tested against `dirty_is_recent` as an input elsewhere. This covers the
    computation that produces it, including the boundary and the sentinels, because an
    off-by-one here silently forgives a repo nobody has touched in a week or flags one somebody
    is working in right now.
    """

    def repo_with_dirty_file(self, age_days, directory):
        target = os.path.join(directory, "changed.txt")
        with open(target, "w") as handle:
            handle.write("x")
        when = time.time() - age_days * 86400 - 60  # a minute past, so // never rounds up
        os.utime(target, (when, when))
        return "# branch.oid aaaa\0# branch.head main\0" + ordinary_entry("changed.txt")

    def measured(self, age_days):
        with tempfile.TemporaryDirectory() as directory:
            porcelain = self.repo_with_dirty_file(age_days, directory)
            with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (0, porcelain, "")):
                return tree_of(directory)

    def forgiven(self, age_days):
        grace = checks_git.DIRTY_GRACE_DAYS_DEFAULT
        _, age = self.measured(age_days)
        return 0 <= age < grace

    def test_touched_today_is_forgiven(self) -> None:
        self.assertTrue(self.forgiven(0))

    def test_six_days_is_still_forgiven(self) -> None:
        self.assertTrue(self.forgiven(6), "under a week is ordinary interruption")

    def test_seven_days_is_a_finding(self) -> None:
        self.assertFalse(self.forgiven(7), "the grace window is exclusive at its upper end")

    def test_a_month_is_a_finding(self) -> None:
        self.assertFalse(self.forgiven(30))

    def test_the_count_and_age_are_both_reported(self) -> None:
        self.assertEqual(self.measured(3), (1, 3))

    def test_a_future_mtime_clamps_to_today_rather_than_going_negative(self) -> None:
        # Clock skew or a deliberately post-dated file must not read as rot.
        _, age = self.measured(-5)
        self.assertEqual(age, 0)

    def test_a_clean_repo_reports_no_files_and_an_unknown_age(self) -> None:
        with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (0, "", "")):
            self.assertEqual(tree_of("/repo"), (0, -1))

    def test_a_failed_status_answers_nothing(self) -> None:
        # None rather than an empty tree: unknown is not clean. `inspect_repo` then records -1,
        # which `dirty_count > 0` never renders as "-1 dirty paths".
        with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (128, "", "boom")):
            self.assertIsNone(checks_git.tree_status("/repo", "/usr/bin/git"))

    def test_a_renamed_path_is_dated_from_its_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "new.txt")
            with open(target, "w") as handle:
                handle.write("x")
            # `-z` puts the original path in a record of its own after the entry, so one that
            # looks like an untracked entry must not be read as a second dirty path.
            porcelain = "2 R. N... 100644 100644 100644 aaaa aaaa R100 new.txt\0? old.txt\0"
            with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (0, porcelain, "")):
                count, age = tree_of(directory)
        self.assertEqual(count, 1, "the original path is not a second entry")
        self.assertEqual(age, 0, "the destination is what exists on disk")


class ADirtySubmoduleIsNotADirtyRepo(unittest.TestCase):
    """A submodule whose contents differ is not this repository's uncommitted work.

    osquery reported one dirty path, `libraries/cmake/source/libiptables/src`, and the obvious
    remedy did nothing: `git checkout <path>` answers "Updated 0 paths from the index", because
    the parent's index contains a commit pointer and that pointer has not moved.

    The discrimination has to come from porcelain **v2**. v1 renders every submodule change as
    ` M`, identical in shape to a modified file - the lowercase `m` and `?` codes are a
    `--short` nicety that `--porcelain` does not emit, so reading v1 for them can never fire.
    v2 has a `<sub>` field: `S.M.` is submodule, commit unchanged, contents modified.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-submodule-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        with open(os.path.join(self.directory, ".gitmodules"), "w") as handle:
            handle.write('[submodule "vendor/thing"]\n\tpath = vendor/thing\n')

    def measured(self, version_two: str) -> tuple:
        """Answers only porcelain v2, so a reader asking for v1 gets nothing it can count."""

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, git_path, timeout
            if "--porcelain=v2" in arguments:
                return 0, version_two, ""
            return 0, " M vendor/thing\n", ""

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            return tree_of(self.directory)

    def test_modified_content_is_not_counted_as_dirty(self):
        count, _ = self.measured(ordinary_entry("vendor/thing", "S.M."))
        self.assertEqual(count, 0, "this repository's tracked content is as committed")

    def test_untracked_content_inside_a_submodule_counts_the_same_way(self):
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "S..U"))[0], 0)

    def test_a_moved_pointer_is_this_repos_change(self):
        # `SC..` - the commit changed. The parent now records something different, which is a
        # tracked modification here and somebody has to commit or discard it.
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SC.."))[0], 1)

    def test_both_at_once_counts_as_both(self):
        # Pointer moved *and* contents modified: a tracked change here, and content only the
        # submodule has. Counting it as the first alone is how `submodule_local_work` missed
        # the content and handed over `deinit --force`.
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SCM."))[0], 1)
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SC.U"))[0], 1)
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SCMU"))[0], 1)
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "S.MU"))[0], 0)

    def test_a_staged_or_added_pointer_is_this_repos_change(self):
        # `M. S...` is a moved pointer already staged, `A. S...` a submodule just added: both
        # are changes to this repository's index, with nothing inside the submodule.
        staged = "1 M. S... 160000 160000 160000 aaaa bbbb vendor/thing\0"
        added = "1 A. S... 000000 160000 160000 0000 bbbb vendor/thing\0"
        self.assertEqual(self.measured(staged)[0], 1)
        self.assertEqual(self.measured(added)[0], 1)

    def test_ordinary_files_beside_a_dirty_submodule_still_count(self):
        count, _ = self.measured(
            ordinary_entry("file.c") + ordinary_entry("vendor/thing", "S.M.") + "? notes.txt\0"
        )
        self.assertEqual(count, 2, "the file and the untracked note")

    def test_one_status_call_answers_the_branch_the_upstream_and_the_tree(self):
        # The submodule question used to cost a second status where `.gitmodules` exists, and
        # the branch and its upstream a launch each everywhere.
        calls = []

        def counting_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, git_path, timeout
            calls.append(arguments)
            return (
                0,
                "# branch.oid aaaa\0# branch.head topic\0# branch.upstream origin/topic\0"
                "# branch.ab +2 -3\0" + ordinary_entry("vendor/thing", "S.M."),
                "",
            )

        with unittest.mock.patch.object(checks_git, "git", counting_git):
            tree = checks_git.tree_status(self.directory, "/usr/bin/git")
        self.assertEqual(tree, ("topic", (3, 2, None), (0, -1), 0), "behind 3, ahead 2")
        self.assertEqual(len(calls), 1, "one status call, not two")


class SubmoduleLocalWorkReadsEveryState(unittest.TestCase):
    """Every state `submodule_local_work` can be handed, and what it names.

    The parent's porcelain v2 status says what only the parent knows: a commit other than the
    recorded one (`C`), a staged or unmerged pointer. Each submodule's own status, with
    `--ignore-submodules=dirty` and `--ignored=matching`, says what is inside it, and its
    `ls-files -v` which paths no status looks at. Each is answered here per directory and per
    question, so a reader asking the wrong repository, or without the flags, gets nothing it can
    count.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-submodule-work-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.modules = os.path.join(self.directory, ".git", "modules")
        self.git_dir = os.path.join(self.modules, "vendor", "thing")
        os.makedirs(os.path.join(self.git_dir, "objects"))
        with open(os.path.join(self.git_dir, "HEAD"), "w") as handle:
            handle.write("ref: refs/heads/main\n")
        self.folder = os.path.join(self.directory, "vendor", "thing")
        os.makedirs(self.folder)
        with open(os.path.join(self.folder, ".git"), "w") as handle:
            handle.write("gitdir: ../../.git/modules/vendor/thing\n")

    def work(
        self,
        parent: str = "",
        inside: Optional[str] = "",
        unreached: str = "0",
        index: Optional[str] = "H 100644 cccc 0\tsrc/a.c\x00",
        budget: Optional["checks_git.WalkBudget"] = None,
        gitlink_tag: str = "H",
    ) -> object:
        """`parent` and `inside` are the two statuses; None for `inside` is a failed read.
        `index` is the submodule's `ls-files --stage -v`."""
        gitlink = "{} 160000 aaaa 0\tvendor/thing\x00H 100644 bbbb 0\tREADME\x00".format(
            gitlink_tag
        )
        sub_flags = ("--ignore-submodules=dirty", "--ignored=matching", "--porcelain=v2")
        index_flags = ["ls-files", "--stage", "-v", "-z"]

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del git_path, timeout
            # Every read of a work tree sets `core.ignorecase` and names the work tree, a
            # submodule's status `core.fileMode` and its git dir too.
            while arguments[:1] == ["-c"] or (
                arguments[:1] and arguments[0].startswith(("--git-dir=", "--work-tree="))
            ):
                arguments = arguments[2:] if arguments[0] == "-c" else arguments[1:]
            if arguments[:1] == ["status"] and repo_path == self.directory:
                if "--ignore-submodules=dirty" not in arguments:
                    return 0, "", ""
                return 0, parent, ""
            if arguments[:1] == ["status"] and repo_path == self.folder:
                if not all(flag in arguments for flag in sub_flags):
                    return 0, "", ""
                return (128, "", "fatal") if inside is None else (0, inside, "")
            if arguments == index_flags and repo_path == self.directory:
                return 0, gitlink, ""
            if arguments == index_flags:
                return (128, "", "fatal") if index is None else (0, index, "")
            if "rev-list" in arguments and repo_path == self.git_dir:
                return 0, unreached + "\n", ""
            if "rev-list" in arguments:
                return 0, "0\n", ""
            if arguments[:2] == ["config", "--file"]:
                return 1, "", ""  # no `core.worktree` in an unused git dir
            raise AssertionError("unexpected git call in {}: {}".format(repo_path, arguments))

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            return checks_git.submodule_local_work(self.directory, "/usr/bin/git", budget)

    def test_what_only_the_parent_knows_is_named(self) -> None:
        moved = "a checked-out commit other than the recorded one"
        staged = "a staged or unmerged change to its commit"
        gone = "its folder deleted or replaced"
        cases = {
            ordinary_entry("vendor/thing", "SC.."): moved,
            ordinary_entry("vendor/thing", "SCM."): moved,
            "1 M. S... 160000 160000 160000 aaaa bbbb vendor/thing\0": staged,
            "u UU S... 160000 160000 160000 160000 aaaa bbbb cccc vendor/thing\0": staged,
            # Deleted, or a file in its place: the pointer is recorded, the folder is not.
            "1 .D S... 160000 160000 000000 aaaa aaaa vendor/thing\0": gone,
            "1 .T S... 160000 160000 100644 aaaa aaaa vendor/thing\0": gone,
        }
        for status, phrase in cases.items():
            with self.subTest(status=status):
                self.assertEqual(self.work(parent=status), ["vendor/thing ({})".format(phrase)])

    def test_what_is_inside_is_read_from_the_submodule_itself(self) -> None:
        cases = {
            ordinary_entry("src/a.c"): "modified content",
            "? scratch.txt\0": "untracked files",
            "! build/\0": "ignored files",
            # A nested submodule with modified content, whatever its own `ignore` says.
            ordinary_entry("deps/lib", "S.M."): "modified content",
            ordinary_entry("src/a.c") + "? x\0" + "! build/\0": (
                "modified content, untracked files, ignored files"
            ),
        }
        for status, phrase in cases.items():
            with self.subTest(status=status):
                self.assertEqual(self.work(inside=status), ["vendor/thing ({})".format(phrase)])

    def test_both_halves_of_scm_are_named(self) -> None:
        self.assertEqual(
            self.work(parent=ordinary_entry("vendor/thing", "SCM."), inside=ordinary_entry("a")),
            ["vendor/thing (a checked-out commit other than the recorded one, modified content)"],
        )

    def test_unreached_commits_are_named_by_the_submodule(self) -> None:
        expected = ["vendor/thing (2 commits no remote-tracking ref reaches)"]
        self.assertEqual(self.work(unreached="2"), expected)

    def test_nothing_held_is_an_empty_list(self) -> None:
        self.assertEqual(self.work(parent=ordinary_entry("file.c") + "? notes.txt\0"), [])

    def test_a_read_that_fails_is_named_and_withholds(self) -> None:
        self.assertEqual(self.work(inside=None), ["vendor/thing (its status could not be read)"])
        self.assertEqual(
            self.work(unreached="not a number"), ["vendor/thing (its commits could not be read)"]
        )

    def test_a_folder_that_is_not_initialized_counts_only_when_it_has_files(self) -> None:
        os.remove(os.path.join(self.folder, ".git"))
        self.assertEqual(self.work(), [], "an empty folder holds nothing")
        with open(os.path.join(self.folder, "notes.txt"), "w") as handle:
            handle.write("mine\n")
        self.assertEqual(
            self.work(), ["vendor/thing (files in its folder, which is not initialized)"]
        )

    def test_a_git_dir_outside_modules_is_named(self) -> None:
        elsewhere = os.path.join(self.directory, "elsewhere.git")
        os.makedirs(elsewhere)
        with open(os.path.join(self.folder, ".git"), "w") as handle:
            handle.write("gitdir: {}\n".format(elsewhere))
        self.assertEqual(self.work(), ["vendor/thing (its git dir outside .git/modules)"])
        # A `.git` directory in the folder: `deinit` moves it under `.git/modules`, and the
        # command's `rm -rf` then deletes it.
        os.remove(os.path.join(self.folder, ".git"))
        os.makedirs(os.path.join(self.folder, ".git"))
        self.assertEqual(
            self.work(), ["vendor/thing (its git dir inside its folder, not under .git/modules)"]
        )

    def test_an_unreadable_dot_git_file_is_named(self) -> None:
        with open(os.path.join(self.folder, ".git"), "w") as handle:
            handle.write("not a gitdir line\n")
        self.assertEqual(self.work(), ["vendor/thing (its .git file could not be read)"])

    def test_paths_no_status_looks_at_are_named(self) -> None:
        # `S` is skip-worktree and a lowercase tag assume-unchanged: git status never reads
        # either file, so an edit to it shows nowhere else, and `deinit --force` deletes it.
        hidden = "vendor/thing (paths marked skip-worktree or assume-unchanged)"
        for index in ("S 100644 cccc 0\tconfig.local\x00", "h 100644 cccc 0\tconfig.local\x00"):
            with self.subTest(index=index):
                self.assertEqual(self.work(index=index), [hidden])
        self.assertEqual(self.work(index="H 100644 cccc 0\tsrc/a.c\x00"), [])

    def test_an_index_that_does_not_read_is_named(self) -> None:
        self.assertEqual(self.work(index=None), ["vendor/thing (its index could not be read)"])

    def test_a_spent_budget_withholds(self) -> None:
        # One launch: the parent's status runs and nothing after it does. The row names the
        # budget the walk was given, which a whole-category Re-check sets lower than the light's.
        self.assertEqual(
            checks_git.WalkBudget().spent_phrase(),
            "the walk stopped at its budget of {} git launches or {:.0f}s, before every "
            "submodule was read".format(
                checks_git.SUBMODULE_WALK_LAUNCHES, checks_git.SUBMODULE_WALK_SECONDS
            ),
        )
        one_launch = checks_git.WalkBudget(launches=1)
        found = cast(List[str], self.work(budget=one_launch))
        self.assertEqual(
            found[0], ". (its index could not be read, {})".format(one_launch.spent_phrase())
        )
        self.assertIn("1 git launches or 60s", one_launch.spent_phrase())
        no_time = checks_git.WalkBudget(seconds=-1.0)
        timed_out = cast(List[str], self.work(budget=no_time))
        self.assertEqual(
            timed_out[0], ". (its index could not be read, {})".format(no_time.spent_phrase())
        )

    def test_a_gitlink_marked_skip_worktree_is_named_at_the_top_level(self) -> None:
        # The flag on the gitlink itself hides a moved pointer from the parent's status.
        expected = ["vendor/thing (its own entry marked skip-worktree or assume-unchanged)"]
        for tag in ("S", "h"):
            with self.subTest(tag=tag):
                self.assertEqual(self.work(gitlink_tag=tag), expected)

    def test_a_linked_worktree_listing_that_does_not_read_is_named(self) -> None:
        # A git dir whose `worktrees` folder cannot be listed may hold a linked index.
        self.assertEqual(checks_git.worktree_phrase(self.git_dir), "")
        os.makedirs(os.path.join(self.git_dir, "worktrees", "linked"))
        self.assertEqual(
            checks_git.worktree_phrase(self.git_dir), "linked worktrees registered in its git dir"
        )
        with unittest.mock.patch.object(
            checks_git.os, "listdir", side_effect=PermissionError("denied")
        ):
            self.assertEqual(
                checks_git.worktree_phrase(self.git_dir), "its linked worktrees could not be read"
            )

    def test_the_budget_clock_starts_at_its_first_launch(self) -> None:
        # The light made its budget before every fetch, so a slow fetch spent the walks' time.
        clock = [0.0]
        with unittest.mock.patch.object(checks_git.time, "monotonic", lambda: clock[0]):
            budget = checks_git.WalkBudget(seconds=5.0)
            clock[0] = 100.0
            self.assertFalse(budget.expired(), "spent before anything was walked")
            clock[0] = 104.0
            self.assertFalse(budget.expired())
            clock[0] = 106.0
            self.assertTrue(budget.expired())

    def test_the_folder_listing_stops_at_the_deadline(self) -> None:
        # Thousands of deinitialized gitlinks were listed with no look at the clock, and the
        # walk came back clean long after its budget.
        shutil.rmtree(os.path.join(self.directory, ".git"))
        names = ["vendor/s{:04d}".format(index) for index in range(200)]
        listing = "".join("H 160000 aaaa 0\t{}\x00".format(name) for name in names)
        for name in names:
            os.makedirs(os.path.join(self.directory, name))
        clock = [0.0]

        def ticking() -> float:
            clock[0] += 1.0
            return clock[0]

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, git_path, timeout
            return 0, listing if "ls-files" in arguments else "", ""

        with (
            unittest.mock.patch.object(checks_git, "git", fake_git),
            unittest.mock.patch.object(checks_git.time, "monotonic", ticking),
        ):
            found = checks_git.submodule_local_work(
                self.directory, "/usr/bin/git", checks_git.WalkBudget(seconds=50.0)
            )
        self.assertTrue(found and "stopped at its budget" in found[-1], found)

    def test_each_child_gets_no_longer_than_the_time_left(self) -> None:
        # The budget was checked only before a launch, so a child started a second before the
        # deadline could run its full 30 seconds; and the listing of `.git/modules` went on.
        timeouts: List[int] = []

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, arguments, git_path
            timeouts.append(timeout)
            return 0, "", ""

        budget = checks_git.WalkBudget(seconds=5.0)
        with unittest.mock.patch.object(checks_git, "git", fake_git):
            budget.git(self.directory, ["status"], "/usr/bin/git")
        self.assertLessEqual(timeouts[0], 5)
        self.assertGreaterEqual(timeouts[0], 1)
        spent = checks_git.WalkBudget(seconds=-1.0)
        self.assertEqual(checks_git.submodule_git_dirs(self.directory, spent), [])
        self.assertTrue(spent.spent)
        self.assertEqual(checks_git.submodule_git_dirs(self.directory), [self.git_dir])

    def test_an_unmerged_gitlink_is_walked_once(self) -> None:
        calls: List[str] = []
        stages = "".join("H 160000 aaaa {}\tvendor/thing\x00".format(stage) for stage in (1, 2, 3))

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del git_path, timeout
            if "ls-files" in arguments:
                return 0, stages if repo_path == self.directory else "", ""
            if "status" in arguments and repo_path == self.folder:
                calls.append(repo_path)
            return 0, "0\n" if "rev-list" in arguments else "", ""

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            self.assertEqual(checks_git.submodule_local_work(self.directory, "/usr/bin/git"), [])
        self.assertEqual(calls, [self.folder])

    def test_a_spent_budget_is_no_staged_change(self) -> None:
        # The budget's refusal answered exit 1, which `diff-index --quiet` means as "differs".
        with open(os.path.join(self.git_dir, "index"), "w") as handle:
            handle.write("x")
        self.assertEqual(
            checks_git.staged_phrase(
                self.git_dir, "/usr/bin/git", checks_git.WalkBudget(launches=0)
            ),
            "its saved index could not be read",
        )

    def test_the_retired_git_dirs_stop_at_a_spent_budget(self) -> None:
        # Each listed git dir was still read for its state once launches were refused.
        for index in range(50):
            extra = os.path.join(self.modules, "retired{:02d}".format(index))
            os.makedirs(os.path.join(extra, "objects"))
            with open(os.path.join(extra, "HEAD"), "w") as handle:
                handle.write("ref: refs/heads/main\n")
        looked: List[str] = []
        real = checks_git.state_phrase
        listing = checks_git.submodule_git_dirs

        def counting(git_dir: str) -> str:
            looked.append(git_dir)
            return real(git_dir)

        def listed_then_spent(repo_path: str, budget: Any, unread: Any) -> List[str]:
            # The listing finishes inside the budget and the last launch goes just after it.
            found = listing(repo_path, None, unread)
            budget.spent = True
            return found

        with (
            unittest.mock.patch.object(checks_git, "state_phrase", counting),
            unittest.mock.patch.object(checks_git, "submodule_git_dirs", listed_then_spent),
        ):
            found = cast(List[str], self.work(budget=checks_git.WalkBudget()))
        self.assertLess(len(looked), 10, "kept reading after the budget was spent")
        self.assertIn("stopped at its budget", found[-1])

    def test_a_path_with_a_parenthesis_does_not_turn_unread_into_work(self) -> None:
        # The path ends at the last ` (`, since a folder name may hold one.
        self.assertFalse(checks_git.holds_known_work(["old (copy (its status could not be read)"]))
        self.assertTrue(checks_git.holds_known_work(["old (copy (untracked files)"]))

    def test_files_left_in_a_retired_work_tree_are_unknown_not_work(self) -> None:
        # Nothing read their status: a checkout with nothing else reads `unknown`.
        left = ["vendor (files in its work tree, which no listed submodule reads)"]
        self.assertFalse(checks_git.holds_known_work(left))
        self.assertTrue(checks_git.holds_known_work(left + ["deps (untracked files)"]))

    def test_the_index_listing_stops_at_the_deadline(self) -> None:
        # Tens of thousands of gitlinks were parsed with no look at the clock.
        listing = "".join(
            "H 160000 aaaa 0\tvendor/s{:05d}\x00".format(index) for index in range(20000)
        )
        listing += "S 100644 cccc 0\tsrc/hidden.c\x00"
        clock = [0.0]

        def ticking() -> float:
            clock[0] += 0.1
            return clock[0]

        def fake_git(repo_path, arguments, git_path, timeout=30):
            del repo_path, arguments, git_path, timeout
            return 0, listing, ""

        held: Dict[str, List[str]] = {}
        with (
            unittest.mock.patch.object(checks_git, "git", fake_git),
            unittest.mock.patch.object(checks_git.time, "monotonic", ticking),
        ):
            budget = checks_git.WalkBudget(seconds=1.0)
            checks_git.submodule_findings(
                self.directory, "vendor", "/usr/bin/git", self.modules, held, set(), 0, budget
            )
        self.assertTrue(budget.spent)
        self.assertNotIn("vendor", held, "the whole listing was parsed")

    def test_the_depth_limit_withholds_only_a_repository_with_gitlinks(self) -> None:
        held: Dict[str, List[str]] = {}
        budget = checks_git.WalkBudget()
        for index, expected in (
            ("H 100644 cccc 0\tsrc/a.c\x00", {}),
            (
                "H 160000 aaaa 0\tdeeper\x00",
                {"vendor/thing": ["submodules nested deeper than were read"]},
            ),
        ):
            held = {}

            def fake_git(repo_path, arguments, git_path, timeout=30, index=index):
                del repo_path, arguments, git_path, timeout
                return 0, index, ""

            with unittest.mock.patch.object(checks_git, "git", fake_git):
                checks_git.submodule_findings(
                    self.folder,
                    "vendor/thing",
                    "/usr/bin/git",
                    self.modules,
                    held,
                    set(),
                    checks_git.SUBMODULE_DEPTH_LIMIT,
                    budget,
                )
            with self.subTest(index=index):
                self.assertEqual(held, expected)

    def test_an_unread_parent_status_is_none(self) -> None:
        def failing(repo_path, arguments, git_path, timeout=30):
            del repo_path, arguments, git_path, timeout
            return 128, "", "fatal"

        with unittest.mock.patch.object(checks_git, "git", failing):
            self.assertIsNone(checks_git.submodule_local_work(self.directory, "/usr/bin/git"))

    def test_the_shallow_command_is_handed_over_only_for_an_empty_list(self) -> None:
        held = ["vendor (modified content)"]
        for local_work, handed in (([], True), (None, False), (held, False)):
            with self.subTest(local_work=local_work):
                command = resolvers_git.reference_clone_command(
                    {"shallow": True, "path": "/r/x", "submodule_local_work": local_work}
                )
                self.assertEqual("submodule deinit" in command, handed)
        note = resolvers_git.shallow_item_note(
            {"shallow": True, "submodule_local_work": ["vendor/thing (modified content)"]}
        )
        self.assertIn("vendor/thing (modified content)", note)


class RemoteCredentialsAreNeverStoredOrHandedOver(unittest.TestCase):
    """`https://user:token@host/...` in a remote URL is left out of git-repos.json and of the
    `git clone` the reference-clone row hands over; the row says one was left out."""

    def test_the_redaction_table(self) -> None:
        cases = {
            "https://user:ghp_secret@github.com/o/r.git": ("https://github.com/o/r.git", True),
            "https://ghp_secret@github.com/o/r.git": ("https://github.com/o/r.git", True),
            "http://u:p@example.invalid/r": ("http://example.invalid/r", True),
            "ssh://git:secret@example.invalid/r.git": ("ssh://git@example.invalid/r.git", True),
            "ssh://git@example.invalid/r.git": ("ssh://git@example.invalid/r.git", False),
            "git@github.com:o/r.git": ("git@github.com:o/r.git", False),
            "https://github.com/o/r.git": ("https://github.com/o/r.git", False),
            "/srv/git/r.git": ("/srv/git/r.git", False),
            # A second userinfo: git sends everything up to the last `@` as the user.
            "https://user:A@user:B@example.invalid/r.git": ("https://example.invalid/r.git", True),
            "https://user:p@ss@example.invalid/r.git": ("https://example.invalid/r.git", True),
            "ssh://git:A@git:B@example.invalid/r.git": ("ssh://git@example.invalid/r.git", True),
            # A literal `#` or `?` is part of a local path, not a query: only http(s) has one.
            "file:///srv/archive#mirror.git": ("file:///srv/archive#mirror.git", False),
            "file:///srv/what?.git": ("file:///srv/what?.git", False),
            # A token in the query or fragment.
            "https://example.invalid/r.git?access_token=ghp_secret": (
                "https://example.invalid/r.git",
                True,
            ),
            "https://example.invalid/r.git#ghp_secret": ("https://example.invalid/r.git", True),
            # Only the start of the string is a URL: a local path containing one is left alone.
            "/srv/https://alpha@example.invalid/r": ("/srv/https://alpha@example.invalid/r", False),
            "remote-x::https://u:p@example.invalid/r": (
                "remote-x::https://example.invalid/r",
                True,
            ),
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(checks_git.redact_remote_url(url), expected)

    def test_the_clone_command_never_contains_the_token(self) -> None:
        repo = {
            "remote_url": "https://user:ghp_secret@example.invalid/x.git",
            "path": "/r/x",
            "remote_rewrite_local": False,
        }
        command = resolvers_git.reference_clone_command(repo)
        self.assertNotIn("ghp_secret", command)
        self.assertNotIn("user", command)
        self.assertIn("https://example.invalid/x.git", command)
        self.assertIn("supply it yourself", resolvers_git.credential_item_note(repo))
        redacted = {
            "remote_url": "https://example.invalid/x.git",
            "remote_credential": True,
            "remote_rewrite_local": False,
        }
        self.assertIn("supply it yourself", resolvers_git.credential_item_note(redacted))
        plain = {
            "remote_url": "https://example.invalid/x.git",
            "path": "/r/x",
            "remote_rewrite_local": False,
        }
        self.assertEqual(resolvers_git.credential_item_note(plain), "")

    def test_the_record_stores_the_redacted_url(self) -> None:
        with unittest.mock.patch.object(
            checks_git,
            "tracked_remote_url",
            return_value=("https://alice:ghp_secret@example.invalid/alice/x.git", ""),
        ):
            ownership = checks_git.checkout_ownership(
                tempfile.gettempdir(), "/usr/bin/git", "main", {}, ["ghp_secret@example"], 365, 0
            )
        self.assertEqual(ownership["remote_url"], "https://example.invalid/alice/x.git")
        self.assertTrue(ownership["remote_credential"])
        # Matched against the URL as read, in memory: the fragment names the user redacted away.
        self.assertTrue(ownership["own_remote"], "GitOwnRemotes lost a fragment naming a user")

    def test_a_url_insteadof_rewrites_is_stored_as_configured(self) -> None:
        # `url.<base>.insteadOf` can put a token in the path, where no redaction finds it:
        # `git remote get-url` answers with the rewritten URL. The configured one is stored and
        # handed over, and a failure note naming the rewritten one names the configured one.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-insteadof-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        scene.git(path, "remote", "add", "origin", "https://example.invalid/o/r.git")
        rewrite = "https://example.invalid/oauth2/ghp_secret/"
        scene.git(path, "config", "url.{}.insteadOf".format(rewrite), "https://example.invalid/")
        git_path = recheck_scenes.GIT
        config = checks_git.read_local_config(path, git_path)
        configured, effective = checks_git.tracked_remote_url(path, git_path, "main", config)
        self.assertIn("ghp_secret", effective, "the state this test is about")
        self.assertEqual(configured, "https://example.invalid/o/r.git")
        ownership = checks_git.checkout_ownership(path, git_path, "main", config, [], 365, 0)
        self.assertEqual(ownership["remote_url"], "https://example.invalid/o/r.git")
        stderr = "fatal: unable to access '{}o/r.git/': 403".format(rewrite)
        note = checks_git.remote_note(stderr, path, git_path, "origin")
        self.assertNotIn("ghp_secret", note)
        self.assertIn("'https://example.invalid/o/r.git/'", note)
        # A GitHub shorthand is a GitHub repo only in the URL git uses; `owner/name` is kept.
        scene.git(path, "remote", "set-url", "origin", "gh:octo/thing.git")
        scene.git(path, "config", "url.https://github.com/.insteadOf", "gh:")
        config = checks_git.read_local_config(path, git_path)
        ownership = checks_git.checkout_ownership(path, git_path, "main", config, [], 365, 0)
        self.assertEqual(ownership["remote_url"], "gh:octo/thing.git")
        self.assertEqual(ownership.get("remote_github"), "octo/thing")

    def test_a_remote_with_two_urls_is_the_one_git_fetches_from(self) -> None:
        # `remote.<name>.url` is multi-valued: git fetches from the first and pushes to all, so
        # the last, which a plain config read keeps, can be a push mirror.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-two-urls-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        scene.git(path, "remote", "add", "origin", "https://example.invalid/fetch.git")
        scene.git(
            path, "config", "--add", "remote.origin.url", "https://example.invalid/mirror.git"
        )
        git_path = recheck_scenes.GIT
        self.assertEqual(
            scene.git(path, "remote", "get-url", "origin").strip(),
            "https://example.invalid/fetch.git",
            "the state this test is about",
        )
        config = checks_git.read_local_config(path, git_path)
        configured, _ = checks_git.tracked_remote_url(path, git_path, "main", config)
        self.assertEqual(configured, "https://example.invalid/fetch.git")
        # A rule that rewrites only the fetch URL: the note names the configured fetch URL.
        rewrite = "https://example.invalid/oauth2/ghp_secret/"
        scene.git(path, "config", "url.{}.insteadOf".format(rewrite), "https://example.invalid/f")
        note = checks_git.remote_note(
            "fatal: unable to access '{}etch.git/'".format(rewrite), path, git_path, "origin"
        )
        self.assertIn("'https://example.invalid/fetch.git/'", note)
        self.assertNotIn("ghp_secret", note)

    def test_a_rewrite_kept_in_the_checkout_withholds_the_clone(self) -> None:
        # A clone pasted elsewhere reads only the operator's config, so `review:sample` there
        # names nothing; and the expanded URL is never printed instead.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-local-rewrite-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        scene.git(path, "remote", "add", "origin", "review:sample")
        scene.git(path, "config", "url.https://example.invalid/.insteadOf", "review:")
        git_path = recheck_scenes.GIT
        config = checks_git.read_local_config(path, git_path)
        ownership = checks_git.checkout_ownership(path, git_path, "main", config, [], 365, 0)
        self.assertTrue(ownership["remote_rewrite_local"])
        repo = {"remote_url": ownership["remote_url"], "path": path, **ownership}
        self.assertEqual(resolvers_git.reference_clone_command(repo), "")
        self.assertEqual(
            resolvers_git.credential_item_note(repo), resolvers_git.REMOTE_REWRITE_LOCAL_NOTE
        )
        # The operator's own rule is one a pasted clone reads: not withheld.
        own = os.path.join(scene.root, "global.gitconfig")
        with open(own, "w") as handle:
            handle.write('[url "https://example.invalid/"]\n\tinsteadOf = review:\n')
        with unittest.mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": own}):
            self.assertFalse(
                checks_git.rewrite_is_local(
                    git_path, "review:sample", "https://example.invalid/sample"
                )
            )
        plain = os.path.join(scene.root, "plain")
        scene.git(scene.root, "init", "--quiet", plain)
        scene.git(plain, "remote", "add", "origin", "https://example.invalid/o/r.git")
        config = checks_git.read_local_config(plain, git_path)
        ownership = checks_git.checkout_ownership(plain, git_path, "main", config, [], 365, 0)
        self.assertFalse(ownership["remote_rewrite_local"])

    def test_a_global_rule_that_applies_only_in_this_checkout_withholds_the_clone(self) -> None:
        # `includeIf "gitdir:..."` in the global config: `--show-scope` says global, and a clone
        # pasted outside the checkout does not apply the rule.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-includeif-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        scene.git(path, "remote", "add", "origin", "review:sample")
        included = os.path.join(scene.root, "review.gitconfig")
        with open(included, "w") as handle:
            handle.write('[url "https://example.invalid/"]\n\tinsteadOf = review:\n')
        conditional = os.path.join(scene.root, "global-conditional.gitconfig")
        with open(conditional, "w") as handle:
            # The real path: git matches `gitdir:` against it, and the temporary folder is a link.
            handle.write(
                '[includeIf "gitdir:{}/"]\n\tpath = {}\n'.format(os.path.realpath(path), included)
            )
        unconditional = os.path.join(scene.root, "global.gitconfig")
        with open(unconditional, "w") as handle:
            handle.write('[url "https://example.invalid/"]\n\tinsteadOf = review:\n')
        git_path = recheck_scenes.GIT
        for global_config, local in ((conditional, True), (unconditional, False)):
            with (
                self.subTest(local=local),
                unittest.mock.patch.dict(
                    os.environ, {"GIT_CONFIG_GLOBAL": global_config, "GIT_CONFIG_NOSYSTEM": "1"}
                ),
            ):
                config = checks_git.read_local_config(path, git_path)
                ownership = checks_git.checkout_ownership(
                    path, git_path, "main", config, [], 365, 0
                )
                self.assertEqual(ownership["remote_rewrite_local"], local)

    def test_a_redacted_url_that_your_own_rule_sends_elsewhere_withholds_the_clone(self) -> None:
        # The URL with its credential matched no rule, the one without it does: the clone
        # handed over would reach another host than the checkout's remote.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-redacted-rewrite-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        scene.git(path, "remote", "add", "origin", "https://user:ghp_secret@example.invalid/o/r")
        rule = os.path.join(scene.root, "global.gitconfig")
        with open(rule, "w") as handle:
            handle.write(
                '[url "https://elsewhere.invalid/"]\n\tinsteadOf = https://example.invalid/\n'
            )
        git_path = recheck_scenes.GIT
        for global_config, withheld in ((rule, True), (os.devnull, False)):
            with (
                self.subTest(withheld=withheld),
                unittest.mock.patch.dict(
                    os.environ, {"GIT_CONFIG_GLOBAL": global_config, "GIT_CONFIG_NOSYSTEM": "1"}
                ),
            ):
                config = checks_git.read_local_config(path, git_path)
                ownership = checks_git.checkout_ownership(
                    path, git_path, "main", config, [], 365, 0
                )
                self.assertTrue(ownership["remote_credential"])
                self.assertEqual(ownership["remote_rewrite_local"], withheld)

    def test_a_rule_sending_the_redacted_url_over_ssh_hands_over_the_clone_only_for_one_path(
        self,
    ) -> None:
        # https to `ssh://` on the same host and path reaches the same path; an scp-like
        # `git@host:` rule makes it a path under the login's home folder, which may be another.
        for base, withheld in (
            ("ssh://git@example.invalid/", False),
            ("git@example.invalid:", True),
        ):
            with self.subTest(base=base):
                scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-ssh-rewrite-"))
                self.addCleanup(shutil.rmtree, scene.root, True)
                path = os.path.join(scene.root, "r")
                scene.git(scene.root, "init", "--quiet", path)
                scene.git(
                    path, "remote", "add", "origin", "https://user:ghp_secret@example.invalid/o/r"
                )
                rule = os.path.join(scene.root, "global.gitconfig")
                with open(rule, "w") as handle:
                    handle.write(
                        '[url "{}"]\n\tinsteadOf = https://example.invalid/\n'.format(base)
                    )
                with unittest.mock.patch.dict(
                    os.environ, {"GIT_CONFIG_GLOBAL": rule, "GIT_CONFIG_NOSYSTEM": "1"}
                ):
                    config = checks_git.read_local_config(path, recheck_scenes.GIT)
                    ownership = checks_git.checkout_ownership(
                        path, recheck_scenes.GIT, "main", config, [], 365, 0
                    )
                self.assertEqual(ownership["remote_rewrite_local"], withheld)

    def test_a_record_from_before_the_rewrite_check_hands_over_no_clone(self) -> None:
        # Records written before `remote_rewrite_local` stored the rewritten URL, which can hold
        # a token in its path that no redaction can tell from a folder.
        repo = {"remote_url": "https://example.invalid/oauth2/ghp_secret/o/r", "path": "/r/x"}
        self.assertEqual(resolvers_git.reference_clone_command(repo), "")
        current = dict(repo, remote_url="https://example.invalid/o/r", remote_rewrite_local=False)
        self.assertIn(
            "-- https://example.invalid/o/r", resolvers_git.reference_clone_command(current)
        )

    def test_an_ipv6_host_and_a_port_are_part_of_the_destination(self) -> None:
        self.assertNotEqual(
            checks_git.url_destination("https://[2001:db8::1]/source/repo.git"),
            checks_git.url_destination("https://[2001:db8::2]/different.git"),
        )
        self.assertNotEqual(
            checks_git.url_destination("https://h.invalid:8443/o/r"),
            checks_git.url_destination("https://h.invalid/o/r"),
        )
        self.assertIsNone(checks_git.url_destination("[2001:db8::1]:o/r"))
        self.assertNotEqual(
            checks_git.url_destination("git@h.invalid:o/r.git"),
            checks_git.url_destination("https://h.invalid/o/r"),
        )

    def test_a_trailing_dot_git_is_another_path_except_on_a_forge_that_aliases_it(self) -> None:
        # Stripped everywhere, `/team/demo` and `/team/demo.git` compared equal, and a server
        # serving both as different repositories got the clone pointed at the other one.
        self.assertNotEqual(
            checks_git.url_destination("https://h.invalid/team/demo"),
            checks_git.url_destination("https://h.invalid/team/demo.git"),
        )
        for host in ("github.com", "gitlab.com", "bitbucket.org", "GitHub.com"):
            with self.subTest(host=host):
                self.assertEqual(
                    checks_git.url_destination("https://{}/o/r".format(host)),
                    checks_git.url_destination("https://{}/o/r.git".format(host)),
                )

    def test_a_rewrite_to_a_local_or_other_transport_is_another_destination(self) -> None:
        # `file://host/path` read as the same transport, host and path as `https://host/path`,
        # so a rule sending the redacted URL to a local repository handed that clone over.
        for url in ("file://h.invalid/o/r", "ftp://h.invalid/o/r", "foo+bar://h.invalid/o/r"):
            with self.subTest(url=url):
                self.assertIsNone(checks_git.url_destination(url))
                with unittest.mock.patch.object(
                    checks_git, "git", return_value=(0, url + "\n", "")
                ):
                    self.assertTrue(
                        checks_git.redacted_goes_elsewhere(
                            "/usr/bin/git", "https://h.invalid/o/r", "https://u:t@h.invalid/o/r"
                        )
                    )
        for url in ("https://h.invalid/o/r", "ssh://git@h.invalid/o/r", "git+ssh://h.invalid/o/r"):
            with self.subTest(url=url):
                self.assertIsNotNone(checks_git.url_destination(url))

    def test_a_rewrite_to_plaintext_is_another_destination(self) -> None:
        self.assertNotEqual(
            checks_git.url_destination("https://h.invalid/o/r"),
            checks_git.url_destination("http://h.invalid/o/r"),
        )
        self.assertNotEqual(
            checks_git.url_destination("ssh://git@h.invalid/o/r"),
            checks_git.url_destination("git://h.invalid/o/r"),
        )
        self.assertEqual(
            checks_git.url_destination("ssh://git@h.invalid/o/r"),
            checks_git.url_destination("https://h.invalid/o/r"),
        )

    def test_a_hash_or_question_mark_outside_http_is_compared_as_text(self) -> None:
        # Literal in an ssh or file URL, where `urlsplit` cut the path at them.
        for url in ("ssh://git@h.invalid/o/archive#mirror.git", "ssh://h.invalid/o/r?x"):
            with self.subTest(url=url):
                self.assertIsNone(checks_git.url_destination(url))
        self.assertIsNotNone(checks_git.url_destination("https://h.invalid/o/r?x=1"))

    def test_a_known_url_with_an_apostrophe_in_its_query_is_replaced_whole(self) -> None:
        # Configured and effective alike: the scrubber alone stopped at the apostrophe and kept
        # what followed it.
        url = "https://example.invalid/o/r.git?access_token=test'canary"
        said = "fatal: unable to access '{}/': The requested URL returned error: 403".format(url)
        text = checks_git.without_rewritten_url(said, url, url)
        self.assertNotIn("canary", text)
        self.assertIn("https://example.invalid/o/r.git", text)

    def test_a_login_relative_scp_path_is_not_an_absolute_one(self) -> None:
        # `git@host:srv/repo.git` is `srv/repo.git` under the login's home folder.
        self.assertNotEqual(
            checks_git.url_destination("git@h.invalid:srv/repo.git"),
            checks_git.url_destination("https://h.invalid/srv/repo.git"),
        )
        self.assertEqual(
            checks_git.url_destination("git@h.invalid:/srv/repo.git"),
            checks_git.url_destination("https://h.invalid/srv/repo.git"),
        )

    def test_an_ssh_home_folder_path_is_the_logins_own(self) -> None:
        # git passes `~/repo.git` to the ssh login, so it is under bob's home, not the web path.
        self.assertNotEqual(
            checks_git.url_destination("ssh://bob@h.invalid/~/repo.git"),
            checks_git.url_destination("https://h.invalid/~/repo.git"),
        )
        self.assertNotEqual(
            checks_git.url_destination("ssh://bob@h.invalid/~/repo.git"),
            checks_git.url_destination("ssh://ann@h.invalid/~/repo.git"),
        )
        self.assertNotEqual(
            checks_git.url_destination("git@h.invalid:o/r.git"),
            checks_git.url_destination("bob@h.invalid:o/r.git"),
        )
        self.assertEqual(
            checks_git.url_destination("bob@h.invalid:~/o/r.git"),
            checks_git.url_destination("ssh://bob@h.invalid/~/o/r.git"),
        )
        self.assertEqual(
            checks_git.url_destination("ssh://bob@h.invalid/~ann/r"),
            checks_git.url_destination("git@h.invalid:~ann/r"),
        )

    def test_a_url_set_as_a_branchs_remote_is_never_published(self) -> None:
        # git accepts a URL as `branch.<name>.remote`; it went into `upstream_remote` as is,
        # credential included, and into the preflight's missing-remote note.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-branch-url-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", "-b", "main", path)
        scene.git(path, "commit", "--quiet", "--allow-empty", "-m", "one")
        url = "https://user:ghp_secret@example.invalid/o/r.git"
        scene.git(path, "config", "branch.main.remote", url)
        scene.git(path, "config", "branch.main.merge", "refs/heads/main")
        support = os.path.join(scene.root, "support")
        os.makedirs(support, exist_ok=True)
        answer = checks_git.upstream_answers(
            [path], recheck_scenes.GIT, support, {"git": {"ask_upstream": True}}, path
        )[path]
        self.assertNotIn("ghp_secret", json.dumps(answer))
        self.assertEqual(answer["remote"], "")
        self.assertIn("not a configured remote", json.dumps(answer))

    def test_a_url_set_as_a_branchs_remote_is_never_fetched(self) -> None:
        # With `GitFetchFirst` on, `fetch_remote` passed `branch.<name>.remote` on as is: the URL
        # was fetched, and the failure note, which `remote_note` cannot resolve for a URL, kept
        # its token. The fetch is answered here; nothing reaches the network.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-branch-url-fetch-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", "-b", "main", path)
        scene.git(path, "commit", "--quiet", "--allow-empty", "-m", "one")
        url = "https://user:ghp_secret@example.invalid/o/r.git"
        scene.git(path, "config", "branch.main.remote", url)
        fetched: List[List[str]] = []
        real = checks_git.git

        def no_fetch(repo_path: str, arguments: List[str], *rest: Any, **named: Any) -> Any:
            if "fetch" in arguments:
                fetched.append(list(arguments))
                return 128, "", "fatal: unable to access '{}/': no route".format(url)
            return real(repo_path, arguments, *rest, **named)

        with unittest.mock.patch.object(checks_git, "git", no_fetch):
            _, _, record = checks_git.inspect_repo(path, True, recheck_scenes.GIT)
        self.assertEqual(fetched, [])
        self.assertNotIn("ghp_secret", json.dumps(record))
        self.assertIn("not a configured remote", record["upstream_skip_detail"])

    def test_a_branch_tracking_a_local_branch_skips_the_fetch_and_is_inspected(self) -> None:
        # `branch.<name>.remote=.` names this repository: "not a configured remote" stopped the
        # inspection on every run with `GitFetchFirst` on.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-branch-dot-fetch-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", "-b", "main", path)
        scene.git(path, "commit", "--quiet", "--allow-empty", "-m", "one")
        scene.git(path, "config", "branch.main.remote", ".")
        scene.git(path, "config", "branch.main.merge", "refs/heads/main")
        fetched: List[List[str]] = []
        real = checks_git.git

        def no_fetch(repo_path: str, arguments: List[str], *rest: Any, **named: Any) -> Any:
            if "fetch" in arguments:
                fetched.append(list(arguments))
                return 128, "", "fatal: not answered here"
            return real(repo_path, arguments, *rest, **named)

        with unittest.mock.patch.object(checks_git, "git", no_fetch):
            _, _, record = checks_git.inspect_repo(path, True, recheck_scenes.GIT)
        self.assertEqual(fetched, [])
        self.assertEqual(record["branch"], "main")
        self.assertNotIn("not a configured remote", json.dumps(record))

    def test_git_takes_no_optional_lock_and_runs_no_fsmonitor(self) -> None:
        # A background status refreshed the index and held index.lock while the person
        # committed; a repo-local `core.fsmonitor` ran its program on every status.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-fsmonitor-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        path = os.path.join(scene.root, "r")
        scene.git(scene.root, "init", "--quiet", path)
        marker = os.path.join(scene.root, "ran")
        hook = os.path.join(scene.root, "hook.sh")
        with open(hook, "w") as handle:
            handle.write("#!/bin/sh\ntouch '{}'\n".format(marker))
        os.chmod(hook, 0o755)
        scene.git(path, "config", "core.fsmonitor", hook)
        argv, environment = checks_git.hardened_command(["status"], recheck_scenes.GIT)
        self.assertEqual(environment["GIT_OPTIONAL_LOCKS"], "0")
        self.assertIsNotNone(checks_git.tree_status(path, recheck_scenes.GIT))
        self.assertFalse(os.path.exists(marker), "the fsmonitor program ran")

    def test_no_read_fetches_a_missing_object_and_a_fetch_or_pull_still_may(self) -> None:
        # In a partial clone, status's rename detection fetched a missing blob and printed the
        # rewritten URL, token in its path, into the stored description.
        for arguments, offline in (
            (["status", "--porcelain=v2"], True),
            (["-c", "core.fileMode=true", "--git-dir=/g", "status"], True),
            (["rev-list", "--count", "HEAD"], True),
            (["-c", "fetch.all=false", "pull", "--ff-only"], False),
            (["fetch", "--quiet", "origin"], False),
        ):
            with self.subTest(arguments=arguments):
                _, environment = checks_git.hardened_command(arguments, recheck_scenes.GIT)
                self.assertEqual(environment.get("GIT_NO_LAZY_FETCH") == "1", offline)

    def test_a_url_in_a_status_complaint_is_never_stored(self) -> None:
        said = "fatal: could not fetch abc from https://example.invalid/oauth2/ghp_secret/o/r"
        self.assertNotIn("ghp_secret", checks_git.status_complaint(said))
        self.assertIn("could not fetch", checks_git.status_complaint(said))

    def test_a_global_trace2_target_records_nothing(self) -> None:
        # `trace2.eventTarget` in the operator's own config wrote every command line, a
        # credential included, to a file; unsetting the environment leaves the config on.
        scratch = tempfile.mkdtemp(prefix="downtimer-trace2-")
        self.addCleanup(shutil.rmtree, scratch, True)
        target = os.path.join(scratch, "events")
        config = os.path.join(scratch, "global.gitconfig")
        with open(config, "w") as handle:
            handle.write("[trace2]\n\teventTarget = {}\n\tperfTarget = {}\n".format(target, target))
        with unittest.mock.patch.dict(
            os.environ, {"GIT_CONFIG_GLOBAL": config, "GIT_CONFIG_NOSYSTEM": "1"}
        ):
            code, _, _ = checks_git.git(
                scratch,
                ["ls-remote", "--get-url", "--", "https://user:ghp_secret@example.invalid/x"],
                recheck_scenes.GIT,
            )
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(target), "git traced the command")

    def test_an_ssh_from_line_without_its_user_is_cleaned(self) -> None:
        # git names an ssh or scp-like URL without its user on a `From` line.
        for effective, printed in (
            (
                "git@example.invalid:oauth2/ghp_secret/o/r.git",
                "example.invalid:oauth2/ghp_secret/o/r",
            ),
            (
                "ssh://git@example.invalid/oauth2/ghp_secret/o/r.git",
                "ssh://example.invalid/oauth2/ghp_secret/o/r",
            ),
        ):
            with self.subTest(effective=effective):
                text = checks_git.without_rewritten_url(
                    "From {}\n * branch main -> FETCH_HEAD\n".format(printed), "gh:o/r", effective
                )
                self.assertNotIn("ghp_secret", text)
                self.assertIn("From gh:o/r", text)

    def test_a_failed_fetch_from_the_branchs_own_remote_keeps_no_path_token(self) -> None:
        # The note replaced `origin`'s URL, but `git fetch` fetched the branch's remote.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-fetch-remote-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        with scene.isolated():
            path = scene.repository("forked", branch="main")
            # Relative, so git's message names it inside the note's first 80 characters.
            secret = "oauth2/ghp_secret/"
            scene.git(path, "remote", "add", "upstream", "review:o/r")
            scene.git(path, "config", "url.{}.insteadOf".format(secret), "review:")
            scene.git(path, "config", "branch.main.remote", "upstream")
            answer = checks_git.unasked(checks_git.SKIP_ASK_FAILED, "not asked in this test")
            _, _, record = checks_git.inspect_repo(
                path, True, recheck_scenes.GIT, 0, 7, False, answer
            )
        self.assertIn("fetch failed", record["tracking_note"])
        self.assertNotIn("ghp_secret", record["tracking_note"], record["tracking_note"])

    def test_a_fetch_with_fetch_all_set_fetches_only_the_redacted_remote(self) -> None:
        # `fetch.all` made `git fetch` fetch every remote, and the note was redacted against
        # one of them: another's rewritten URL stayed in it.
        scene = recheck_scenes.Scene(tempfile.mkdtemp(prefix="downtimer-fetch-all-"))
        self.addCleanup(shutil.rmtree, scene.root, True)
        with scene.isolated():
            path = scene.repository("forked", branch="main")
            secret = "oauth2/ghp_secret/"
            scene.git(path, "remote", "add", "upstream", "review:o/r")
            scene.git(path, "config", "url.{}.insteadOf".format(secret), "review:")
            scene.git(path, "config", "fetch.all", "true")
            scene.git(path, "config", "remote.origin.skipFetchAll", "true")
            answer = checks_git.unasked(checks_git.SKIP_ASK_FAILED, "not asked in this test")
            _, _, record = checks_git.inspect_repo(
                path, True, recheck_scenes.GIT, 0, 7, False, answer
            )
        self.assertNotIn("ghp_secret", record["tracking_note"], record["tracking_note"])

    def test_inherited_tracing_never_reaches_a_child(self) -> None:
        # `GIT_TRACE=1` writes each command, a URL's credential included, to stderr, which is
        # stored and logged; `GIT_TRACE_SETUP` stands for any other `GIT_TRACE*`.
        tracing = {"GIT_TRACE": "1", "GIT_TRACE_SETUP": "1", "GIT_CURL_VERBOSE": "1"}
        with unittest.mock.patch.dict(os.environ, tracing):
            code, _, stderr = checks_git.git(tempfile.gettempdir(), ["version"], recheck_scenes.GIT)
            _, environment = checks_git.hardened_command(["version"], recheck_scenes.GIT)
        self.assertEqual(code, 0)
        self.assertNotIn("trace", stderr)
        for name in tracing:
            self.assertEqual(environment[name], dtcommon.UNSET_ENV)

    def test_a_failed_fetch_note_never_contains_the_token(self) -> None:
        for stderr in (
            "fatal: unable to access 'https://user:ghp_secret@example.invalid/x.git/'",
            "fatal: unable to access 'https://user:A@user:ghp_secret@example.invalid/x.git/'",
            "fatal: 'https://example.invalid/x.git?access_token=ghp_secret' not found",
        ):
            with self.subTest(stderr=stderr):
                cleaned = checks_git.without_userinfo(stderr)
                self.assertNotIn("ghp_secret", cleaned)
                self.assertIn("example.invalid", cleaned)

    def test_a_failed_fetch_records_no_token(self) -> None:
        # The fetch's stderr becomes the row's note, which is written to git-repos.json.
        stderr = "fatal: unable to access 'https://user:ghp_secret@example.invalid/x.git/'"

        def fake_git(repo_path: str, arguments: List[str], *rest: Any, **keywords: Any) -> Any:
            del repo_path, rest, keywords
            if arguments[:1] == ["symbolic-ref"]:
                return 0, "main\n", ""
            if arguments[:2] == ["config", "--get"]:
                return 1, "", ""  # no branch remote: git fetches origin
            return 128, "", stderr

        for git_answer, named in ((fake_git, True), (lambda *a, **k: (128, "", stderr), False)):
            with (
                unittest.mock.patch.object(checks_git, "git", git_answer),
                unittest.mock.patch.object(checks_git, "stopped_record") as stopped,
            ):
                checks_git.inspect_repo(tempfile.gettempdir(), True, "/usr/bin/git")
            self.assertTrue(stopped.called, "the failed fetch stopped the inspection")
            # With the fetched remote unknown, git's words are dropped for the exit status.
            self.assertEqual("example.invalid" in repr(stopped.call_args), named)
            self.assertNotIn("ghp_secret", repr(stopped.call_args))


class TheLockWalkReadsOnlyTheRoots(unittest.TestCase):
    """The lock-file walk behind the Terraform topic reads each git root, bounded, and nothing
    around it."""

    def setUp(self) -> None:
        self.parent = tempfile.mkdtemp(prefix="downtimer-spread-")
        self.addCleanup(shutil.rmtree, self.parent, True)
        self.root = os.path.join(self.parent, "GitHub")

    def lock(self, *parts: str) -> str:
        directory = os.path.join(self.parent, *parts)
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, ".terraform.lock.hcl")
        with open(path, "w") as handle:
            handle.write('provider "registry.terraform.io/hashicorp/aws" {}\n')
        return path

    def test_locks_beside_the_root_or_in_dependency_trees_are_not_read(self) -> None:
        wanted = [self.lock("GitHub", "infra"), self.lock("GitHub", "deploy", "envs", "prod")]
        self.lock("Elsewhere", "infra")  # beside the root: the root's parent
        for skipped in ("node_modules", ".terraform", ".venv", "Cache", ".git"):
            self.lock("GitHub", "deploy", skipped, "module")
        self.assertEqual(toolchain_scope.terraform_lock_files([self.root]), sorted(wanted))

    def test_nested_roots_list_a_lock_once(self) -> None:
        path = self.lock("GitHub", "infra")
        found = toolchain_scope.terraform_lock_files([self.root, os.path.join(self.root, "infra")])
        self.assertEqual(found, [path])


class ReferenceCheckoutsAreASuggestion(unittest.TestCase):
    """A full clone of somebody else's project is a disk question, never a fault.

    Both halves of "not mine" are local, because push access is not knowable offline: no commit
    of yours for a year, and a remote you have not declared. The counterexample that shaped the
    first half is osquery, which has one merged README fix of this operator's from 2019 — by
    "have I ever committed here" it reads as a working repository, which it plainly is not.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-reference-")
        os.makedirs(os.path.join(self.directory, ".git", "objects", "pack"))

    def pack(self, megabytes: int, *, inside_submodule: bool = False) -> None:
        parts = [self.directory, ".git"]
        parts += (
            ["modules", "vendor", "objects", "pack"] if inside_submodule else ["objects", "pack"]
        )
        directory = os.path.join(*parts)
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "history.pack"), "wb") as handle:
            handle.write(b"\0" * megabytes * 1024 * 1024)

    def test_pack_bytes_counts_submodule_history_too(self):
        # The ratio that makes the suggestion worth making: osquery is 27MB of its own history
        # and 7808MB of its submodules'.
        self.pack(1)
        self.pack(2, inside_submodule=True)
        self.assertEqual(checks_git.pack_bytes(self.directory), 3 * 1024 * 1024)

    def test_submodule_history_needs_both_declaration_and_objects(self):
        self.assertFalse(checks_git.submodule_history_present(self.directory))
        with open(os.path.join(self.directory, ".gitmodules"), "w") as handle:
            handle.write('[submodule "vendor"]\n')
        self.assertFalse(
            checks_git.submodule_history_present(self.directory),
            "declared but never initialized reclaims nothing",
        )
        os.makedirs(os.path.join(self.directory, ".git", "modules"), exist_ok=True)
        self.assertTrue(checks_git.submodule_history_present(self.directory))

    def test_a_missing_pack_directory_is_zero_rather_than_an_error(self):
        self.assertEqual(checks_git.pack_bytes("/nonexistent/repo"), 0)

    def test_never_committed_is_distinguishable_from_unknown(self):
        # -1 is evidence; None is "no identity configured", which is not.
        self.assertEqual(checks_git.NEVER_COMMITTED, -1)

    def test_the_command_clones_beside_the_original_rather_than_over_it(self):
        command = resolvers_git.reference_clone_command(
            {
                "remote_url": "https://github.com/osquery/osquery.git",
                "path": "/r/osquery",
                "remote_rewrite_local": False,
            }
        )
        self.assertIn("--depth 1", command)
        self.assertIn("--no-recurse-submodules", command)
        self.assertIn("/r/osquery.shallow", command)
        # Decision: *Partial clone (`--filter=blob:none`) - rejected*; the wrong tool for reading.
        self.assertNotIn("--filter=blob:none", command, "a partial clone is the wrong tool")

    def test_either_arm_is_enough_rather_than_both(self):
        # Requiring both meant a large clone with no submodules stayed silent however large it
        # got, and a small clone with submodule history is the arrangement where the ratio goes
        # wrong fastest. The arms are read in checks_git; this pins the shape of the rule.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "checks_git.py")
        ).read_text()
        self.assertIn("submodule_history or (floor_bytes and packs >= floor_bytes)", source)

    def test_the_resolver_admits_either_arm_as_the_classifier_does(self):
        # A clone over the floor with no submodules was marked by the light and then dropped by
        # the resolver, which still required submodule history.
        scene = recheck_scenes.Scene(self.directory + "-scene")
        self.addCleanup(shutil.rmtree, scene.root, True)
        with scene.isolated():
            scenario = recheck_scenes.ReferenceClones()
            scenario.build(scene)
            shutil.rmtree(os.path.join(scenario.clone(scene), ".git", "modules"))
            with open(
                os.path.join(scenario.clone(scene), ".git", "objects", "pack", "big.pack"), "wb"
            ) as handle:
                handle.write(b"\0" * 2 * 1024 * 1024)
            scene.config["git"]["reference_clone_floor_mb"] = 1
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
            self.assertEqual(row["count"], 1)
            self.assertNotIn("submodule history", row["detail"])
            scene.config["git"]["reference_clone_floor_mb"] = 10
            self.assertEqual(
                resolvers_git.resolve_reference_clones(scene.status_path, scene.config),
                [],
                "under the floor with no submodule history is no longer a reference clone",
            )

    def test_submodule_history_is_listed_whatever_the_pack_size(self):
        # The light's submodule arm holds at any size, loose objects and no pack included; a
        # resolver that dropped a zero size answered the same repo differently, and a re-check
        # of it cleared a row the light would file again.
        scene = recheck_scenes.Scene(self.directory + "-scene")
        self.addCleanup(shutil.rmtree, scene.root, True)
        with scene.isolated():
            scenario = recheck_scenes.ReferenceClones()
            scenario.build(scene)
            os.remove(os.path.join(scenario.clone(scene), ".git", "objects", "pack", "pack-1.pack"))
            self.assertEqual(checks_git.pack_bytes(scenario.clone(scene)), 0)
            (row,) = resolvers_git.resolve_reference_clones(scene.status_path, scene.config)
            self.assertEqual(row["count"], 1)
            self.assertIn("submodule history", row["detail"])

    def test_a_pack_only_clone_is_filed_by_the_light_and_kept_by_a_recheck(self):
        # No submodules, packs over the floor: the light marks it, the row lists it, and a
        # re-check keeps it until the packs are gone, then clears it.
        scene = recheck_scenes.Scene(self.directory + "-scene")
        self.addCleanup(shutil.rmtree, scene.root, True)
        with scene.isolated():
            path = scene.repository("kernel", branch="main")
            big = os.path.join(path, ".git", "objects", "pack", "big.pack")
            os.makedirs(os.path.dirname(big), exist_ok=True)
            with open(big, "wb") as handle:
                handle.write(b"\0" * 2 * 1024 * 1024)
            with unittest.mock.patch.object(
                checks_git, "days_since_own_commit", return_value=checks_git.NEVER_COMMITTED
            ):
                _, _, light_record = checks_git.inspect_repo(
                    path,
                    False,
                    recheck_scenes.GIT,
                    own_remotes=[],
                    reference_floor_bytes=1024 * 1024,
                )
            self.assertTrue(light_record["reference_clone"])
            self.assertFalse(light_record["submodule_history"])
            scene.write_artifact(
                resolvers_git.GIT_RECORDS_FILENAME,
                checks_git.GIT_RECORDS_SCHEMA,
                {"repos": [light_record]},
            )
            scene.config["git"]["reference_clone_floor_mb"] = 1
            scene.publish_light_view()
            self.assertEqual(len(scene.rows("reference-clones")), 1)
            code, outcome, output = scene.recheck("reference-clones", path)
            self.assertEqual((code, outcome["outcome"]), (1, resolutions.RECHECK_OPEN), output)
            os.remove(big)
            code, outcome, output = scene.recheck("reference-clones", path)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertEqual(scene.rows("reference-clones"), [])

    def test_a_repo_with_no_remote_gets_no_command(self):
        self.assertEqual(
            resolvers_git.reference_clone_command({"remote_url": "", "path": "/r/x"}), ""
        )
