"""Policy stages split out of light 3's and the Git light's long functions, pinned where nothing
else reached them.

`check_autopkg` and `inspect_repo` are characterized end to end elsewhere, but changes injected
into four arms went unnoticed by the whole suite: an app set to Open using Rosetta stopped failing
the light; a bulky checkout on the operator's own remote was called a reference clone; a dirty
submodule went unmentioned; and the inspection asked for divergence again after `tree_status` had
answered it. Each is asked directly here, with every reader the stage calls answered, or against
a throwaway repo, as is which packages a suite component owns.
"""

import os
import time
import unittest
import unittest.mock
from typing import Any, Dict, List

import checks_autopkg
import checks_git
import resolvers_git
import rosetta
import test_upstream_state
from git_binary import GIT

MEGABYTE = 1024 * 1024


class RosettaFailures(unittest.TestCase):
    def test_each_blocking_state_is_its_own_reason_and_no_fix_is_none(self) -> None:
        records: List[Dict[str, Any]] = [
            {"name": "Old Tool", "state": rosetta.STATE_FIXABLE},
            {"name": "Forced App", "state": rosetta.STATE_FORCED},
            {"name": "Other Forced", "state": rosetta.STATE_FORCED},
            {"name": "Intel Only", "state": rosetta.STATE_NO_FIX},
        ]
        failures = checks_autopkg.rosetta_failures(records)
        self.assertEqual(
            [(entry["reason"], entry["count"], entry["category"]) for entry in failures],
            [("rosetta_fixable", 1, rosetta.CATEGORY), ("rosetta_forced", 2, rosetta.CATEGORY)],
        )
        self.assertIn("Forced App, Other Forced", failures[1]["text"])

    def test_nothing_blocking_fails_nothing(self) -> None:
        records = [{"name": "Intel Only", "state": rosetta.STATE_NO_FIX}]
        self.assertEqual(checks_autopkg.rosetta_failures(records), [])


class CheckoutOwnership(unittest.TestCase):
    def ownership(self, remote_url: str, own_commit_age: Any) -> checks_git.CheckoutOwnership:
        # Every reader the stage calls, answered, so no git runs and no disk is read.
        with (
            unittest.mock.patch.object(
                checks_git, "tracked_remote_url", return_value=(remote_url, remote_url)
            ),
            unittest.mock.patch.object(
                checks_git, "days_since_own_commit", return_value=own_commit_age
            ),
            unittest.mock.patch.object(checks_git, "pack_bytes", return_value=500 * MEGABYTE),
            unittest.mock.patch.object(checks_git, "submodule_history_present", return_value=False),
        ):
            return checks_git.checkout_ownership(
                "/src/project",
                "/usr/bin/git",
                "main",
                {},
                ["github.com/operator/"],
                365,
                200 * MEGABYTE,
            )

    def test_a_cold_bulky_clone_of_somebody_elses_project_is_a_reference_checkout(self) -> None:
        found = self.ownership("https://github.com/upstream/project.git", 400)
        self.assertTrue(found["reference_clone"])
        self.assertEqual(found["descriptions"], ["reference checkout, 500MB of packs"])

    def test_the_operators_own_remote_is_never_a_reference_checkout(self) -> None:
        found = self.ownership("https://github.com/operator/project.git", 400)
        self.assertEqual((found["own_remote"], found["reference_clone"]), (True, False))
        self.assertEqual(found["descriptions"], [])

    def test_an_unknown_commit_age_is_not_evidence_the_project_is_somebody_elses(self) -> None:
        found = self.ownership("https://github.com/upstream/project.git", None)
        self.assertFalse(found["reference_clone"])

    def test_cold_work_is_unknown_without_an_identity_and_never_read_as_yours(self) -> None:
        # A list of (commit age, what own_work_cold records) at the 365-day threshold.
        cases = [(400, True), (checks_git.NEVER_COMMITTED, True), (10, False), (None, None)]
        for age, cold in cases:
            self.assertIs(
                self.ownership("https://github.com/upstream/project.git", age)["own_work_cold"],
                cold,
                age,
            )


class TreeFindings(unittest.TestCase):
    def activity(self, dirty_count: int) -> checks_git.WorkActivity:
        return {
            "dirty_count": dirty_count,
            "dirty_age_days": 30,
            "commit_age_days": 30,
            "session_age_days": None,
            "work_age_days": 30,
            "work_source": checks_git.WORK_SOURCE_COMMIT,
            "work_is_recent": False,
        }

    def test_a_clean_tree_is_described_and_no_problem(self) -> None:
        found = checks_git.tree_findings("main", "main", self.activity(0))
        self.assertEqual(found["problems"], [])
        self.assertEqual(found["descriptions"], ["on main"])

    def test_an_unread_tree_is_a_problem_not_clean(self) -> None:
        found = checks_git.tree_findings("main", "main", self.activity(-1))
        self.assertEqual(found["problems"], [checks_git.STATUS_UNREAD_PROBLEM])

    def test_an_unresolved_default_branch_is_advisory_while_somebody_works_here(self) -> None:
        # The VM repo of 2026-12-27: `git init`, one commit, no remote. Its row called its
        # findings advisory while this one problem failed the square.
        recent: checks_git.WorkActivity = {**self.activity(0), "work_is_recent": True}
        found = checks_git.tree_findings("main", None, recent)
        self.assertEqual(found["problems"], [])
        self.assertIn("default branch unknown", found["descriptions"])
        quiet = checks_git.tree_findings("main", None, self.activity(0))
        self.assertEqual(quiet["problems"], [checks_git.NO_DEFAULT_BRANCH_PROBLEM])


class ANewLocalRepoDoesNotFailTheLight(test_upstream_state.ThrowawayRepos):
    def test_a_repo_with_no_remote_committed_to_today_counts_nowhere(self) -> None:
        work = os.path.join(self.root, "example")
        self.run_git(self.root, "init", "-q", work)
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "first")
        problems, description, record = checks_git.inspect_repo(work, False, GIT)
        self.assertEqual(problems, [], description)
        self.assertIn("so its findings are advisory", description)
        self.assertFalse(checks_git.counts_toward_light(record, set()))
        self.assertTrue(checks_git.advisory_findings(record), "its row stays, as optional")
        self.assertEqual(record["remediation_class"], checks_git.CLASS_OTHER)
        rows = resolvers_git.git_rows_from_records([record], "")
        self.assertEqual(
            [(row["title_key"], row["blocks_light"]) for row in rows], [("git-repos.other", False)]
        )
        # The row names the cause the record has, not the four the class can stand for.
        self.assertTrue(
            rows[0]["detail"].endswith(
                "example: default branch unknown, no upstream (advisory while worked on)"
            ),
            rows[0]["detail"],
        )


class ABranchWithNoCommitIsJudgedByItsTree(test_upstream_state.ThrowawayRepos):
    def unborn_repo(self, files: int, age_days: int = 0) -> str:
        work = os.path.join(self.root, "fresh")
        self.run_git(self.root, "init", "-q", "-b", "main", work)
        stamp = time.time() - age_days * checks_git.SECONDS_PER_DAY
        for index in range(files):
            path = os.path.join(work, "note{}.txt".format(index))
            with open(path, "w") as handle:
                handle.write("draft\n")
            os.utime(path, (stamp, stamp))
        return work

    def test_an_empty_repo_is_no_problem(self) -> None:
        problems, description, record = checks_git.inspect_repo(self.unborn_repo(0), False, GIT)
        self.assertEqual(problems, [], description)
        self.assertEqual(description, "on main, no commits yet, empty")
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertFalse(checks_git.counts_toward_light(record, set()))

    def test_recent_files_are_advisory(self) -> None:
        problems, description, record = checks_git.inspect_repo(self.unborn_repo(2), False, GIT)
        self.assertEqual(problems, [], description)
        self.assertNotIn("detached", description)
        self.assertIn("no commits yet, 2 paths never committed", description)
        self.assertTrue(checks_git.advisory_findings(record))
        self.assertEqual(record["remediation_class"], checks_git.CLASS_OTHER)
        rows = resolvers_git.git_rows_from_records([record], "")
        self.assertTrue(
            rows[0]["detail"].endswith(
                "fresh: no commits yet, 2 paths never committed (advisory while worked on)"
            ),
            rows[0]["detail"],
        )
        self.assertFalse(rows[0]["blocks_light"])

    def test_old_files_fail_the_light(self) -> None:
        work = self.unborn_repo(1, age_days=30)
        problems, description, record = checks_git.inspect_repo(work, False, GIT)
        self.assertEqual(problems, ["no commits yet, 1 path never committed"], description)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_DIRTY)
        self.assertTrue(checks_git.counts_toward_light(record, set()))
        self.assertNotEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)

    def test_a_detached_head_is_still_detached(self) -> None:
        work = self.unborn_repo(0)
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "first")
        self.run_git(work, "checkout", "-q", "--detach")
        problems, description, record = checks_git.inspect_repo(work, False, GIT)
        self.assertEqual((problems, description), (["detached HEAD"], "detached HEAD"))
        self.assertNotIn("unborn", record)


class OneStatusIsAskedOnce(test_upstream_state.ThrowawayRepos):
    def test_the_inspection_takes_its_divergence_from_tree_status(self) -> None:
        work = self.remote_and_clone("once")
        self.advance_remote("once")
        self.run_git(work, "fetch", "-q")
        # Asking again is the fallback for a status that failed, and this one did not.
        with unittest.mock.patch.object(
            checks_git, "upstream_divergence", side_effect=AssertionError("asked twice")
        ):
            _, _, record = checks_git.inspect_repo(work, False, GIT)
        self.assertEqual((record["behind"], record["ahead"]), (1, 0))


class SuiteReceiptOwners(unittest.TestCase):
    def test_every_package_of_a_component_suite_is_that_components(self) -> None:
        entries: List[Any] = [
            {
                "state": checks_autopkg.STATE_SUITE_COMPONENT,
                "bundle_id": "org.gpgtools.gpgkeychain",
                "path": "/Applications/GPG Keychain.app",
            },
            {
                "state": checks_autopkg.STATE_READY,
                "bundle_id": "org.gpgtools.other",
                "path": "/Applications/Other.app",
            },
        ]
        suites: Dict[str, Any] = {
            "org.gpgtools.gpgkeychain": {"package_ids": ["org.gpgtools.a", "org.gpgtools.b"]},
            "org.gpgtools.other": {"package_ids": ["org.gpgtools.c"]},
        }
        self.assertEqual(
            checks_autopkg.suite_receipt_owners(entries, suites),
            {
                "org.gpgtools.a": "/Applications/GPG Keychain.app",
                "org.gpgtools.b": "/Applications/GPG Keychain.app",
            },
        )


if __name__ == "__main__":
    unittest.main()
