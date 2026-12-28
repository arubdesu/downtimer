"""A name differing from a tracked path only in case is no uncommitted change on a volume that
ignores case.

Measured on this Mac: autopkg/novaksam-recipes tracks `HandBrake/Handbrake.jamf.recipe` and
`Handbrake/HandBrake.png`, which APFS holds in one folder. `CASE_EXACT_READ` listed the second
as untracked, the Git light failed with *2 uncommitted*, and the row's `git status --short`
showed nothing. Each test builds that layout in a real repository, and skips where the temporary
volume tells case apart, since such a volume holds both folders and nothing is a twin there.
"""

import os
import shlex
import unittest
from typing import Any, Dict

import checks_git
import test_upstream_state
from git_binary import GIT


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)


def tree(work: str) -> checks_git.TreeStatus:
    """`tree_status`, failing the test if the status read failed."""
    answer = checks_git.tree_status(work, GIT)
    assert answer is not None, "status exited non-zero"
    return answer


class CaseTwinsAreNotUncommitted(test_upstream_state.ThrowawayRepos):
    def setUp(self) -> None:
        super().setUp()
        if not checks_git.case_insensitive_volume(self.remote_and_clone("probe")):
            self.skipTest("the temporary volume tells case apart")

    def twin_folders(self, name: str) -> str:
        """A pushed clone tracking `HandBrake/a.recipe` and `Handbrake/b.png`, in one folder."""
        work = self.remote_and_clone(name)
        write(os.path.join(work, "HandBrake", "a.recipe"), "a\n")
        write(os.path.join(work, "HandBrake", "b.png"), "b\n")
        self.run_git(work, "add", "HandBrake/a.recipe")
        # Exact case, as the upstream's index has it: the folder on disk is `HandBrake`.
        self.run_git(work, "-c", "core.ignorecase=false", "add", "Handbrake/b.png")
        self.run_git(work, "commit", "-q", "-m", "twins")
        self.run_git(work, "push", "-q")
        return work

    def record(self, work: str) -> Dict[str, Any]:
        _, _, record = checks_git.inspect_repo(
            work,
            False,
            GIT,
            0,
            7,
            False,
            checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL),
        )
        return record

    def test_upstream_folders_differing_in_case_read_clean(self) -> None:
        work = self.twin_folders("folders")
        self.assertEqual(self.run_git(work, "status", "--short"), "", "git reads it clean")
        self.assertEqual(tree(work), ("main", (0, 0, None), (0, -1), 1))
        record = self.record(work)
        self.assertEqual((record["dirty_count"], record["also_dirty"]), (0, False))
        self.assertEqual(record["problems"], [])
        note = checks_git.CASE_TWINS_NOTE.format("1 path")
        self.assertIn(note, record["description"], "said, not failed")
        # A removal reads names exactly, so the twin withholds it.
        self.assertEqual(record["local_work"], "unknown")
        self.assertIn(note, record["local_work_detail"])
        self.assertEqual(record["removal_command"], "")

    def test_a_new_file_beside_the_twins_still_counts(self) -> None:
        work = self.twin_folders("new-file")
        write(os.path.join(work, "HandBrake", "new.recipe"), "c\n")
        self.assertEqual(tree(work), ("main", (0, 0, None), (1, 0), 1))
        record = self.record(work)
        self.assertEqual(record["dirty_count"], 1)
        self.assertEqual(record["local_work"], "uncommitted changes")
        # The command the row hands over shows the one path counted.
        argv = shlex.split(record["status_command"])
        self.assertIn("HandBrake/new.recipe", self.run_git(work, *argv[3:]))

    def test_an_edit_to_a_twin_is_the_tracked_paths_change(self) -> None:
        work = self.twin_folders("edited")
        write(os.path.join(work, "HandBrake", "b.png"), "changed\n")
        self.assertEqual(tree(work)[2:], ((1, 0), 1))

    def test_a_folder_renamed_by_case_alone(self) -> None:
        work = self.remote_and_clone("renamed")
        write(os.path.join(work, "Dir", "f"), "f\n")
        write(os.path.join(work, "Lone"), "l\n")
        self.run_git(work, "add", "Dir/f", "Lone")
        self.run_git(work, "commit", "-q", "-m", "files")
        # Two steps, since a rename by case alone is refused on such a volume.
        os.rename(os.path.join(work, "Dir"), os.path.join(work, "tmp"))
        os.rename(os.path.join(work, "tmp"), os.path.join(work, "dir"))
        os.rename(os.path.join(work, "Lone"), os.path.join(work, "tmp"))
        os.rename(os.path.join(work, "tmp"), os.path.join(work, "LONE"))
        self.assertEqual(tree(work)[2:], ((0, -1), 2), "`? dir/`, `? LONE`")
        write(os.path.join(work, "dir", "g"), "g\n")
        self.assertEqual(tree(work)[2:], ((1, 0), 1), "a folder with a new file counts")

    def test_an_untracked_file_whose_name_matches_nothing_tracked_counts(self) -> None:
        work = self.remote_and_clone("plain")
        write(os.path.join(work, "Readme"), "r\n")
        self.assertEqual(tree(work)[2:], ((1, 0), 0))


if __name__ == "__main__":
    unittest.main()
