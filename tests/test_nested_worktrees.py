"""A checkout's own linked worktree inside it is no uncommitted change of the checkout.

A coding agent's `git worktree add .claude/worktrees/<name>` leaves `?? .claude/` in the main
checkout's status. The Git light failed for it once it was older than the grace window, and the
finding said to commit or discard it, which would commit an embedded repository or delete work.
"""

import os
import unittest
from typing import Any, Dict

import checks_git
import resolvers_git
import test_upstream_state
from git_binary import GIT

NESTED = os.path.join(".claude", "worktrees", "topic")


class AWorktreeInsideItsCheckout(test_upstream_state.ThrowawayRepos):
    def setUp(self) -> None:
        super().setUp()
        self.work = self.remote_and_clone("recipes")
        self.run_git(self.work, "worktree", "add", "-q", "-b", "topic", NESTED)

    def write(self, relative: str) -> None:
        path = os.path.join(self.work, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("x\n")

    def dirty(self) -> int:
        tree = checks_git.tree_status(self.work, GIT)
        assert tree is not None, "status exited non-zero"
        return tree[2][0]

    def record(self) -> Dict[str, Any]:
        unasked = checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL)
        _, _, record = checks_git.inspect_repo(self.work, False, GIT, 0, 0, False, unasked)
        return record

    def test_it_is_not_counted_and_the_checkout_is_not_called_reproducible(self) -> None:
        self.assertEqual(self.run_git(self.work, "status", "--short").strip(), "?? .claude/")
        self.assertEqual(self.dirty(), 0)
        # Work in the worktree is on its own branch, and deleting the checkout deletes it.
        self.write(os.path.join(NESTED, "new"))
        record = self.record()
        self.assertEqual((record["dirty_count"], record["problems"]), (0, []))
        self.assertEqual(record["nested_worktrees"], [NESTED])
        self.assertNotEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)
        self.assertEqual(record["removal_command"], "")
        self.assertFalse(checks_git.reproducible_duplicate(record, {record["name"]}))
        self.assertIn("1 worktree inside it: " + NESTED, resolvers_git.describe_uncommitted(record))
        shown = resolvers_git.work_item(record)
        self.assertTrue(shown["command"].endswith(" worktree list"), shown)
        self.assertIn(NESTED, shown["name"])

    def test_a_file_beside_the_worktree_still_counts(self) -> None:
        self.write(os.path.join(".claude", "notes.md"))
        self.assertEqual(self.dirty(), 1)

    def test_a_repository_that_is_not_its_worktree_still_counts(self) -> None:
        self.run_git(self.work, "init", "-q", os.path.join(".claude", "worktrees", "other"))
        self.assertEqual(self.dirty(), 1)

    def test_a_worktree_folder_git_no_longer_lists_still_counts(self) -> None:
        registry = os.path.join(self.work, ".git", "worktrees")
        os.rename(registry, registry + "-gone")
        self.write(os.path.join(".claude", "worktrees", "topic", "new"))
        os.remove(os.path.join(self.work, NESTED, ".git"))
        self.assertEqual(self.dirty(), 1)

    def test_a_worktree_elsewhere_is_not_inside(self) -> None:
        self.run_git(self.work, "worktree", "add", "-q", "-b", "far", self.work + "-far")
        self.assertEqual(checks_git.nested_worktrees(self.work), [NESTED])
        self.assertEqual(checks_git.nested_worktrees(os.path.join(self.work, NESTED)), [])


if __name__ == "__main__":
    unittest.main()
