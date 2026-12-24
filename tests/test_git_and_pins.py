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

import checks_git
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
        return {"schema": 1, "generated_utc": "2026-09-08T00:00:00Z", "repos": [record]}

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
            json.dump({"repos": repos}, handle)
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
        _, age, _ = self.measured(age_days)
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
        count, age, submodules = self.measured(3)
        self.assertEqual((count, age, submodules), (1, 3, 0))

    def test_a_future_mtime_clamps_to_today_rather_than_going_negative(self) -> None:
        # Clock skew or a deliberately post-dated file must not read as rot.
        _, age, _ = self.measured(-5)
        self.assertEqual(age, 0)

    def test_a_clean_repo_reports_no_files_and_an_unknown_age(self) -> None:
        with unittest.mock.patch.object(checks_git, "git", lambda *a, **k: (0, "", "")):
            self.assertEqual(tree_of("/repo"), (0, -1, 0))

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
                count, age, _ = tree_of(directory)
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
        count, _, submodules = self.measured(ordinary_entry("vendor/thing", "S.M."))
        self.assertEqual(count, 0, "this repository's tracked content is as committed")
        self.assertEqual(submodules, 1, "and the fact is kept rather than dropped")

    def test_untracked_content_inside_a_submodule_counts_the_same_way(self):
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "S..U"))[0::2], (0, 1))

    def test_a_moved_pointer_is_this_repos_change(self):
        # `SC..` - the commit changed. The parent now records something different, which is a
        # tracked modification here and somebody has to commit or discard it.
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SC.."))[0::2], (1, 0))

    def test_both_at_once_counts_as_this_repos_change(self):
        # Pointer moved *and* contents modified: the tracked change dominates, because that is
        # the part somebody here has to resolve.
        self.assertEqual(self.measured(ordinary_entry("vendor/thing", "SCM."))[0::2], (1, 0))

    def test_ordinary_files_beside_a_dirty_submodule_still_count(self):
        count, _, submodules = self.measured(
            ordinary_entry("file.c") + ordinary_entry("vendor/thing", "S.M.") + "? notes.txt\0"
        )
        self.assertEqual(count, 2, "the file and the untracked note")
        self.assertEqual(submodules, 1)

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
        self.assertEqual(tree, ("topic", (3, 2, None), (0, -1, 1)), "behind 3, ahead 2")
        self.assertEqual(len(calls), 1, "one status call, not two")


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
            {"remote_url": "https://github.com/osquery/osquery.git", "path": "/r/osquery"}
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
