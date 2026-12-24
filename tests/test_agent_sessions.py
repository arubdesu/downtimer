"""A coding agent session launched in a repo is activity, beside dirty mtimes and HEAD's date.

Fixtures only: a projects directory per test laid out as Claude Code lays out
`~/.claude/projects`, one directory per launch directory and one `.jsonl` per session whose lines
have `cwd`, and real git repositories with a bare origin, committed to with back-dated clocks.
The rows half needs no git: git-repos.json records written as the light writes them.
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, cast

import agent_sessions
import checks_git
import resolutions
import resolvers_git
from git_binary import GIT
from recheck_scenes import GIT_ENVIRONMENT

DAY = 86400.0


class SessionsCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-sessions-")
        self.addCleanup(shutil.rmtree, self.root)
        self.projects = os.path.join(self.root, "projects")
        os.makedirs(self.projects)
        self.github = os.path.join(self.root, "GitHub")
        os.makedirs(self.github)

    def session(self, launched: str, age_days: float = 0.0, name: str = "") -> str:
        """A transcript launched at `launched`, last written `age_days` ago.

        The project directory is named the way Claude Code names it, which is lossy and is not
        what the reader trusts; a later line moves the session elsewhere, which must not count.
        """
        project = os.path.join(self.projects, name or launched.replace(os.sep, "-"))
        os.makedirs(project, exist_ok=True)
        transcript = os.path.join(project, "session-{}.jsonl".format(len(os.listdir(project))))
        lines: List[Dict[str, Any]] = [
            {"type": "summary", "summary": "private words the reader never keeps"},
            {"type": "user", "cwd": launched, "message": {"content": "private"}},
            {"type": "user", "cwd": os.path.join(self.github, "elsewhere")},
        ]
        with open(transcript, "w") as handle:
            handle.write("\n".join(json.dumps(line) for line in lines) + "\n")
        written = time.time() - age_days * DAY
        os.utime(transcript, (written, written))
        return transcript


class LaunchDirectories(SessionsCase):
    def test_a_session_launched_inside_the_repo_counts(self) -> None:
        repo = os.path.join(self.github, "osquery-extension")
        self.session(os.path.join(repo, "docs"))
        sessions = agent_sessions.launch_dirs(self.projects)
        self.assertIsNotNone(agent_sessions.newest_session(sessions, repo))

    def test_a_session_launched_at_the_root_counts(self) -> None:
        repo = os.path.join(self.github, "osquery-extension")
        self.session(repo)
        sessions = agent_sessions.launch_dirs(self.projects)
        self.assertIsNotNone(agent_sessions.newest_session(sessions, repo))

    def test_a_session_in_a_parent_directory_does_not_count(self) -> None:
        # It touched many repos and says nothing about which, the decided answer.
        self.session(self.github)
        sessions = agent_sessions.launch_dirs(self.projects)
        repo = os.path.join(self.github, "osquery-extension")
        self.assertIsNone(agent_sessions.newest_session(sessions, repo))

    def test_a_sibling_checkout_sharing_a_prefix_does_not_count(self) -> None:
        # `-bump` is another checkout: its encoded name reads as a subdirectory, its cwd does not.
        self.session(os.path.join(self.github, "osquery-extension-bump"))
        sessions = agent_sessions.launch_dirs(self.projects)
        repo = os.path.join(self.github, "osquery-extension")
        self.assertIsNone(agent_sessions.newest_session(sessions, repo))
        bump = os.path.join(self.github, "osquery-extension-bump")
        self.assertIsNotNone(agent_sessions.newest_session(sessions, bump))

    def test_only_the_launch_directory_counts_not_where_the_session_moved(self) -> None:
        self.session(self.github)
        sessions = agent_sessions.launch_dirs(self.projects) or {}
        self.assertNotIn(os.path.join(self.github, "elsewhere"), sessions)

    def test_the_directory_name_is_not_trusted(self) -> None:
        # `work_repos` and `work-repos` encode alike; each transcript's cwd decides.
        first = os.path.join(self.root, "work_repos", "repo")
        second = os.path.join(self.root, "work-repos", "repo")
        self.session(first, age_days=0, name="collided")
        self.session(second, age_days=9, name="collided")
        sessions = agent_sessions.launch_dirs(self.projects) or {}
        self.assertLess(sessions[second], sessions[first])

    def test_the_newest_transcript_wins(self) -> None:
        repo = os.path.join(self.github, "downtimer")
        self.session(repo, age_days=20)
        self.session(repo, age_days=1)
        newest = agent_sessions.newest_session(agent_sessions.launch_dirs(self.projects), repo)
        assert newest is not None
        self.assertAlmostEqual(newest, time.time() - DAY, delta=60)

    def test_a_transcript_with_no_cwd_is_skipped(self) -> None:
        project = os.path.join(self.projects, "no-cwd")
        os.makedirs(project)
        with open(os.path.join(project, "one.jsonl"), "w") as handle:
            handle.write('{"type": "summary"}\nnot json at all\n')
        self.assertEqual(agent_sessions.launch_dirs(self.projects), {})

    def test_an_unreadable_projects_directory_is_unknown_not_empty(self) -> None:
        self.assertIsNone(agent_sessions.launch_dirs(os.path.join(self.root, "absent")))
        locked = os.path.join(self.root, "locked")
        os.makedirs(locked)
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        self.assertIsNone(agent_sessions.launch_dirs(locked))
        self.assertIsNone(agent_sessions.newest_session(None, self.github))


class InspectionCountsSessions(SessionsCase):
    """`inspect_repo` with the measured case: a topic branch committed to 8 days ago, unpushed."""

    def setUp(self) -> None:
        super().setUp()
        environment = unittest.mock.patch.dict(os.environ, GIT_ENVIRONMENT)
        environment.start()
        self.addCleanup(environment.stop)
        self.repo = os.path.join(self.github, "osquery-extension")
        origin = os.path.join(self.root, "origin.git")
        self.git(self.root, "init", "--quiet", "--bare", "-b", "main", origin)
        self.git(self.root, "init", "--quiet", "-b", "main", self.repo)
        self.commit("seed")
        self.git(self.repo, "remote", "add", "origin", origin)
        self.git(self.repo, "push", "--quiet", "-u", "origin", "main")
        self.git(self.repo, "remote", "set-head", "origin", "main")
        self.git(self.repo, "checkout", "--quiet", "-b", "fix/topic")
        self.commit("work")

    def git(self, where: str, *arguments: str) -> None:
        subprocess.run([GIT, "-C", where, *arguments], check=True, capture_output=True)

    def commit(self, message: str) -> None:
        with open(os.path.join(self.repo, message), "w") as handle:
            handle.write(message + "\n")
        stamp = "@{} +0000".format(int(time.time() - 8 * DAY))
        dated = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        dated.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com")
        dated.update(GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
        for arguments in (["add", message], ["commit", "--quiet", "-m", message]):
            subprocess.run([GIT, "-C", self.repo, *arguments], check=True, env=dated)
        # The file's own mtime too, so nothing here is newer than the commit.
        dated_at = time.time() - 8 * DAY
        os.utime(os.path.join(self.repo, message), (dated_at, dated_at))

    def inspect(self, sessions: Optional[Dict[str, float]]) -> Dict[str, Any]:
        _, _, record = checks_git.inspect_repo(self.repo, False, GIT, 0, 7, sessions=sessions)
        return record

    def test_without_a_session_the_quiet_topic_branch_is_a_fault(self) -> None:
        record = self.inspect(None)
        self.assertFalse(record["work_is_recent"])
        self.assertEqual(record["work_source"], checks_git.WORK_SOURCE_COMMIT)
        self.assertTrue(record["problems"])

    def test_a_session_inside_the_repo_makes_its_findings_advisory(self) -> None:
        self.session(os.path.join(self.repo, "docs"))
        record = self.inspect(agent_sessions.launch_dirs(self.projects))
        self.assertEqual(record["problems"], [])
        self.assertTrue(record["work_is_recent"])
        self.assertEqual(record["work_age_days"], 0)
        self.assertEqual(record["work_source"], agent_sessions.SOURCE)
        self.assertEqual(checks_git.classify_repo(record), checks_git.CLASS_UNPUSHED)
        self.assertIn("worked on today (agent session)", resolvers_git.repo_row_name(record))

    def test_a_parent_directory_session_changes_nothing(self) -> None:
        self.session(self.github)
        self.assertTrue(self.inspect(agent_sessions.launch_dirs(self.projects))["problems"])

    def test_a_sibling_session_changes_nothing(self) -> None:
        self.session(self.repo + "-bump")
        self.assertTrue(self.inspect(agent_sessions.launch_dirs(self.projects))["problems"])

    def test_a_stale_session_changes_nothing(self) -> None:
        self.session(self.repo, age_days=7.5)
        record = self.inspect(agent_sessions.launch_dirs(self.projects))
        self.assertTrue(record["problems"])
        self.assertEqual(record["session_age_days"], 7)
        # Newer than the commit, so it is the repo's newest activity, and still too old.
        self.assertEqual(record["work_source"], agent_sessions.SOURCE)

    def test_an_unreadable_projects_directory_changes_nothing(self) -> None:
        unread = agent_sessions.launch_dirs(os.path.join(self.root, "absent"))
        self.assertEqual(self.inspect(unread)["problems"], self.inspect(None)["problems"])

    def test_a_recipe_repo_is_not_forgiven_by_a_session(self) -> None:
        recipes = os.path.join(self.root, checks_git.RECIPE_REPO_MARKER.strip(os.sep), "x")
        os.makedirs(os.path.dirname(recipes))
        shutil.copytree(self.repo, recipes)
        self.session(recipes)
        _, _, record = checks_git.inspect_repo(
            recipes, False, GIT, 0, 7, sessions=agent_sessions.launch_dirs(self.projects)
        )
        self.assertFalse(record["work_is_recent"])

    def test_a_recheck_reads_the_same_sessions_the_light_does(self) -> None:
        self.session(self.repo)
        with unittest.mock.patch.object(agent_sessions, "CLAUDE_PROJECTS_DIR", self.projects):
            fresh = checks_git.reinspect(self.repo, GIT, {"git": {"dirty_grace_days": 7}})
        self.assertEqual(fresh["problems"], [])
        self.assertEqual(fresh["work_source"], agent_sessions.SOURCE)


def item_paths(rows: List[Dict[str, Any]]) -> List[List[str]]:
    """Each row's item paths, a nested list comprehension."""
    return [[str(item["path"]) for item in row["items"]] for row in rows]


class AdvisoryReposHaveTheirOwnRow(unittest.TestCase):
    """The measured case: two repos with unpushed commits, one live and one abandoned.

    One row listed both and blocked for the abandoned one, so the window drew the live repo as work
    to fix and the sidebar said "2 to fix" beside a light that counted one.
    """

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-split-")
        self.addCleanup(shutil.rmtree, self.root)
        self.status_path = os.path.join(self.root, "status.json")
        self.live = os.path.join(self.root, "downtimer")
        self.stale = os.path.join(self.root, "osquery-extension")
        for path in (self.live, self.stale):
            os.makedirs(path)
        self.records = [
            self.record(self.live, [], work_is_recent=True, work_age_days=0, ahead=5),
            self.record(
                self.stale,
                ["on fix/x not main", "no upstream", "1 commit(s) not on origin/main"],
                work_is_recent=False,
                work_age_days=8,
                unmerged_commits=1,
            ),
        ]
        with open(os.path.join(self.root, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump({"schema": checks_git.GIT_RECORDS_SCHEMA, "repos": self.records}, handle)

    def record(self, path: str, problems: List[str], **fields: Any) -> Dict[str, Any]:
        base: Dict[str, Any] = {
            "name": os.path.basename(path),
            "path": path,
            "branch": "topic",
            "default_branch": "main",
            "remediation_class": checks_git.CLASS_UNPUSHED,
            "problems": problems,
            "work_source": agent_sessions.SOURCE,
        }
        base.update(fields)
        return base

    def rows(self) -> List[Dict[str, Any]]:
        built = resolvers_git.resolve_git_repos(self.status_path)
        return [dict(row) for row in built if row["category"] == "git-repos"]

    def test_the_blocking_row_holds_only_the_repo_that_blocks(self) -> None:
        rows = self.rows()
        blocking = [row for row in rows if row["blocks_light"]]
        optional = [row for row in rows if not row["blocks_light"]]
        self.assertEqual(item_paths(blocking), [[self.stale]])
        self.assertEqual(item_paths(optional), [[self.live]])
        self.assertEqual(blocking[0]["count"], 1)
        self.assertTrue(blocking[0]["title"].startswith("1 repo "))
        self.assertIn("osquery-extension", blocking[0]["detail"])
        self.assertNotIn("downtimer", blocking[0]["detail"])
        self.assertIn("worked on today (agent session)", optional[0]["items"][0]["name"])

    def mixed(self) -> Dict[str, Any]:
        """One row listing both, as a report from before the split or a later re-read lists it."""
        built = resolvers_git.resolve_git_repos(self.status_path)
        rows = [dict(row) for row in built if row["category"] == "git-repos"]
        merged = dict(rows[0], blocks_light=True, count=2)
        # Every row's items in one list, sorted by path as the report sorts them by name.
        items: List[Dict[str, Any]] = [
            item for row in rows for item in cast(List[Dict[str, Any]], row["items"])
        ]
        merged["items"] = sorted(items, key=lambda entry: str(entry["path"]))
        merged["title"] = "2 repo(s) have commits that exist nowhere else"
        merged["detail"] = "On a topic branch: downtimer, osquery-extension"
        return merged

    def test_a_recheck_finding_one_repo_no_longer_blocking_moves_it(self) -> None:
        standing: Dict[str, Dict[str, Any]] = {
            self.live: {"problems": []},
            self.stale: {"problems": ["no upstream"]},
        }
        rows = resolvers_git.separate_optional([self.mixed()], standing)
        self.assertEqual(
            [(row["blocks_light"], row["count"], row["detail"]) for row in rows],
            [
                (True, 1, "On a topic branch: osquery-extension"),
                (False, 1, "On a topic branch: downtimer"),
            ],
        )

    def test_a_republish_honoring_a_lowered_repo_moves_it(self) -> None:
        # The stale repo was recorded blocking; a re-check found it live and recorded so.
        self.records[1]["problems"] = ["no upstream"]
        self.records[0]["problems"] = ["5 ahead"]
        with open(os.path.join(self.root, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump({"schema": checks_git.GIT_RECORDS_SCHEMA, "repos": self.records}, handle)
        standing = [{"category": "git-repos", "paths": [], "unblocked_paths": [self.live]}]
        rows = resolutions.without_cleared_items([self.mixed()], standing, self.status_path)
        self.assertEqual(
            [([item["path"] for item in row["items"]], row["blocks_light"]) for row in rows],
            [([self.stale], True), ([self.live], False)],
        )

    def test_a_row_whose_repos_all_block_is_left_whole(self) -> None:
        standing: Dict[str, Dict[str, Any]] = {
            self.live: {"problems": ["5 ahead"]},
            self.stale: {"problems": ["x"]},
        }
        self.assertEqual(resolvers_git.separate_optional([self.mixed()], standing), [self.mixed()])


if __name__ == "__main__":
    unittest.main()
