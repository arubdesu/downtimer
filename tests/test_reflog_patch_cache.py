"""The reflog patch comparison streams its patch text and keeps its answer by content.

`patches_a_remote_has` ran `git log -p` over every reflog-only commit and held the text as `str`
to hand it to `git patch-id`: one checkout's 2,970 commits peaked the daemon at 2.2 GB. The text
now goes from one git to the other through a pipe (`dtcommon.run_piped`), and the answer is kept
in `reflog-patch-matches.json` under a key of the commits and the remote tips, so a run with
neither changed runs no `log -p` at all. Real git where the answer matters, fakes where only the
plumbing does.
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, List, Tuple

import checks_git
import child_usage
import dtcommon
from test_upstream_state import GIT, ThrowawayRepos

# A character above U+FFFF, which widened the old `str` to four bytes per character.
NON_BMP = "\U0001f600"
# Larger than any pipe buffer, so a run that held it would show it.
LARGE_BYTES = 20_000_000


def python_argv(source: str) -> List[str]:
    """This interpreter running `source`: a child the host guard allows, unlike `yes` or `cat`."""
    return [sys.executable, "-I", "-c", source]


class ThePipeKeepsTheTextOutOfThisProcess(unittest.TestCase):
    """`run_piped` joins two children by an OS pipe and returns only the second's output."""

    def test_a_large_binary_non_bmp_output_reaches_the_second_child_whole(self) -> None:
        # Bytes no UTF-8 decode would survive, a NUL and the non-BMP character's encoding.
        writer = "import sys; sys.stdout.buffer.write(b'\\x00\\xff\\xf0\\x9f\\x98\\x80' * {})"
        reader = "import sys; data = sys.stdin.buffer.read(); print(len(data))"
        code, stdout, _ = dtcommon.run_piped(
            python_argv(writer.format(LARGE_BYTES // 6)), python_argv(reader), timeout=60
        )
        self.assertEqual((code, stdout), (0, "{}\n".format(LARGE_BYTES // 6 * 6)))

    def test_stdin_text_goes_to_the_first_child(self) -> None:
        first = python_argv("import sys; sys.stdout.write(sys.stdin.read().upper())")
        second = python_argv("import sys; sys.stdout.write(sys.stdin.read()[::-1])")
        code, stdout, _ = dtcommon.run_piped(first, second, stdin_text="abc" + NON_BMP)
        self.assertEqual((code, stdout), (0, NON_BMP + "CBA"))

    def test_either_childs_failure_is_the_answer(self) -> None:
        cases = {
            "first fails": ("import sys; sys.stderr.write('one'); sys.exit(3)", "pass", 3),
            "second fails": ("pass", "import sys; sys.stdin.read(); sys.exit(5)", 5),
        }
        for label, (first, second, expected) in cases.items():
            with self.subTest(label):
                code, _, stderr = dtcommon.run_piped(python_argv(first), python_argv(second))
                self.assertEqual(code, expected)
                if expected == 3:
                    self.assertIn("one", stderr)

    def test_a_timeout_stops_both_and_leaves_no_group_recorded(self) -> None:
        started = time.monotonic()
        code, _, stderr = dtcommon.run_piped(
            python_argv("import time; time.sleep(60)"),
            python_argv("import sys; sys.stdin.read()"),
            timeout=1,
        )
        self.assertEqual(code, 124)
        self.assertIn("timed out after 1s", stderr)
        self.assertLess(time.monotonic() - started, 30)
        with child_usage._live_groups_lock:
            self.assertEqual(child_usage._live_groups, set())

    def test_a_program_that_cannot_start_is_127(self) -> None:
        # Refused before Popen: the host guard rightly refuses a program it does not know.
        missing = "/nonexistent/downtimer-test-program"
        real_spawn = child_usage.spawn

        def spawn(argv: List[str], *arguments: Any, **keywords: Any) -> Any:
            if argv[0] == missing:
                raise FileNotFoundError(2, "No such file or directory", missing)
            return real_spawn(argv, *arguments, **keywords)

        with unittest.mock.patch.object(dtcommon.child_usage, "spawn", spawn):
            code, _, stderr = dtcommon.run_piped(python_argv("pass"), [missing])
        self.assertEqual(code, 127)
        self.assertIn(missing, stderr)
        with child_usage._live_groups_lock:
            self.assertEqual(child_usage._live_groups, set(), "the first child is stopped")


def write_file(path: str, content: bytes) -> None:
    with open(path, "wb") as handle:
        handle.write(content)


class TheComparisonAgainstRealGit(ThrowawayRepos):
    """A rebased commit with a large, binary and non-BMP patch is still recognized, and none of
    its patch text comes back into this process."""

    def rebased_with_a_heavy_patch(self, name: str) -> str:
        """A clone whose pre-rebase original is reachable only from HEAD's reflog."""
        work = self.remote_and_clone(name)
        lines = "".join("line {} {}\n".format(number, NON_BMP) for number in range(100_000))
        write_file(os.path.join(work, "wide.txt"), lines.encode("utf-8"))
        write_file(os.path.join(work, "blob.bin"), bytes(range(256)) * 4096)
        self.run_git(work, "add", "wide.txt", "blob.bin")
        self.run_git(work, "commit", "-q", "-m", "heavy, before the rebase " + NON_BMP)
        self.advance_remote(name)
        self.run_git(work, "pull", "-q", "--rebase")
        self.run_git(work, "push", "-q")
        return work

    def reflog_commits(self, work: str) -> List[str]:
        listed = self.run_git(work, "rev-list", "--reflog", "--not", "--branches", "--remotes")
        return listed.split()

    def test_the_copy_is_found_and_only_patch_ids_come_back(self) -> None:
        work = self.rebased_with_a_heavy_patch("heavy")
        commits = self.reflog_commits(work)
        self.assertEqual(len(commits), 1, "the pre-rebase original")
        returned: List[str] = []
        real_run, real_piped = dtcommon.run, dtcommon.run_piped

        def recording_run(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            answer = real_run(*arguments, **keywords)
            returned.append(answer[1])
            return answer

        def recording_piped(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            answer = real_piped(*arguments, **keywords)
            returned.append(answer[1])
            return answer

        with (
            unittest.mock.patch.object(checks_git.dtcommon, "run", recording_run),
            unittest.mock.patch.object(checks_git.dtcommon, "run_piped", recording_piped),
        ):
            matched = checks_git.patches_a_remote_has(work, GIT, commits)
        self.assertEqual(matched, set(commits))
        # The patch is over 2 MB of text; what reached this process is ids and refs.
        self.assertTrue(all("diff --git" not in stdout for stdout in returned))
        self.assertLess(sum(len(stdout) for stdout in returned), 4096)

    def test_the_key_moves_with_the_commits_and_the_remote_tips_alone(self) -> None:
        work = self.rebased_with_a_heavy_patch("keyed")
        commits = self.reflog_commits(work)
        key = checks_git.patch_match_key(work, GIT, commits)
        self.assertRegex(key, "^[0-9a-f]{64}$")
        self.assertEqual(key, checks_git.patch_match_key(work, GIT, list(reversed(commits))))
        head = self.run_git(work, "rev-parse", "HEAD")
        self.assertNotEqual(key, checks_git.patch_match_key(work, GIT, commits + [head]))
        self.advance_remote("keyed")
        self.run_git(work, "fetch", "-q")
        self.assertNotEqual(key, checks_git.patch_match_key(work, GIT, commits))

    def test_an_unchanged_repeat_runs_no_log_and_a_moved_tip_runs_it_again(self) -> None:
        work = self.rebased_with_a_heavy_patch("cached")
        commits = self.reflog_commits(work)
        support = os.path.join(self.root, "support")
        os.makedirs(support)
        piped: List[List[str]] = []
        real_piped = checks_git.git_piped

        def counting(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            piped.append(arguments[1])
            return real_piped(*arguments, **keywords)

        with unittest.mock.patch.object(checks_git, "git_piped", counting):
            first = checks_git.load_patch_matches(support)
            self.assertEqual(
                checks_git.patches_a_remote_has(work, GIT, commits, first), set(commits)
            )
            self.assertEqual(len(piped), 2, "a cold run pipes both sides")
            # The same run again, as a linked worktree's `--reflog` set asks it.
            self.assertEqual(
                checks_git.patches_a_remote_has(work, GIT, commits, first), set(commits)
            )
            checks_git.save_patch_matches(support, first)
            second = checks_git.load_patch_matches(support)
            self.assertEqual(
                checks_git.patches_a_remote_has(work, GIT, commits, second), set(commits)
            )
            self.assertEqual(len(piped), 2, "a warm run, in this run or the next, pipes nothing")
            self.advance_remote("cached")
            self.run_git(work, "fetch", "-q")
            checks_git.patches_a_remote_has(work, GIT, commits, second)
            self.assertEqual(len(piped), 4, "a moved remote tip is a new question")

    def test_a_failed_comparison_is_not_kept(self) -> None:
        work = self.rebased_with_a_heavy_patch("failing")
        commits = self.reflog_commits(work)
        matches = checks_git.load_patch_matches("")
        with unittest.mock.patch.object(checks_git, "git_piped", return_value=(124, "", "late")):
            self.assertEqual(checks_git.patches_a_remote_has(work, GIT, commits, matches), set())
        self.assertEqual(matches["used"], {})


class TheCacheFileIsReadWithSuspicion(unittest.TestCase):
    """A missing, torn or foreign `reflog-patch-matches.json` is no answers, never an error."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-patch-matches-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.path = os.path.join(self.directory, checks_git.PATCH_MATCHES_FILENAME)
        self.key = "a" * 64

    def stored(self, document: Any) -> None:
        with open(self.path, "w") as handle:
            json.dump(document, handle)

    def test_the_file_name(self) -> None:
        self.assertEqual(checks_git.PATCH_MATCHES_FILENAME, "reflog-patch-matches.json")

    def test_missing_torn_or_foreign_reads_as_none(self) -> None:
        self.assertEqual(checks_git.load_patch_matches(self.directory)["known"], {})
        self.assertEqual(checks_git.load_patch_matches("")["known"], {})
        with open(self.path, "w") as handle:
            handle.write('{"schema": 1, "matches": {')
        self.assertEqual(checks_git.load_patch_matches(self.directory)["known"], {})
        foreign: List[Any] = [
            [],
            {"schema": 2, "matches": {self.key: []}},
            {"schema": 1, "matches": 3},
        ]
        for document in foreign:
            with self.subTest(document=document):
                self.stored(document)
                self.assertEqual(checks_git.load_patch_matches(self.directory)["known"], {})

    def test_a_malformed_entry_is_skipped_and_the_rest_kept(self) -> None:
        good = ["0123456789abcdef0123456789abcdef01234567"]
        self.stored(
            {
                "schema": 1,
                "matches": {
                    self.key: good,
                    "not-a-key": good,
                    "b" * 64: "not a list",
                    "c" * 64: ["not hex"],
                    "d" * 64: [7],
                },
            }
        )
        self.assertEqual(checks_git.load_patch_matches(self.directory)["known"], {self.key: good})

    def test_only_this_runs_answers_are_saved_and_an_unchanged_run_writes_nothing(self) -> None:
        self.stored({"schema": 1, "matches": {self.key: [], "e" * 64: []}})
        matches = checks_git.load_patch_matches(self.directory)
        matches["used"][self.key] = []
        checks_git.save_patch_matches(self.directory, matches)
        self.assertEqual(checks_git.load_patch_matches(self.directory)["known"], {self.key: []})
        before = os.stat(self.path).st_mtime_ns
        unchanged = checks_git.load_patch_matches(self.directory)
        unchanged["used"][self.key] = []
        with unittest.mock.patch.object(checks_git.artifacts, "write_json_atomically") as write:
            checks_git.save_patch_matches(self.directory, unchanged)
        write.assert_not_called()
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)

    def test_no_support_folder_writes_nothing(self) -> None:
        matches = checks_git.load_patch_matches("")
        matches["used"][self.key] = []
        with unittest.mock.patch.object(checks_git.artifacts, "write_json_atomically") as write:
            checks_git.save_patch_matches("", matches)
        write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
