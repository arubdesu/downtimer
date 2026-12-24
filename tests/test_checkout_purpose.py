"""A repo behind upstream is handed one command, chosen by why the checkout exists.

T3's recommendation: the removal for a reproducible duplicate of a recipe repo, `git pull
--ff-only` for a repo you only read (or commit to), and `gh repo sync` before the pull for a fork
GitHub measured behind its parent and would sync. When nothing measured says why the checkout
exists, rule 2 holds: the repo is filed in a row of its own with no command, so no item inherits a
guessed pull from its row.
"""

import json
import os
import shlex
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import checks_git
import github_forks
import resolvers_git


def behind(name: str, **fields: Any) -> Dict[str, Any]:
    """A clean checkout on its default branch, behind the remote it tracks, from a light 2 run."""
    record: Dict[str, Any] = {
        "name": name,
        "path": "/src/" + name,
        "remediation_class": checks_git.CLASS_BEHIND,
        "problems": [],
        "branch": "main",
        "default_branch": "main",
        "behind": 3,
        "upstream_state": checks_git.UPSTREAM_ASKED,
        "own_remote": False,
        "own_commit_age_days": checks_git.NEVER_COMMITTED,
        "own_work_cold": True,
    }
    record.update(fields)
    return record


def items_by_path(rows: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {entry["path"]: entry for row in rows for entry in row["items"]}


class WhyTheCheckoutExists(unittest.TestCase):
    def test_each_kind_of_checkout_is_named(self) -> None:
        # A list of (record fields, purpose) covering every answer and its precedence.
        cases: List[Tuple[Dict[str, Any], str]] = [
            ({"fork_state": github_forks.STATE_ASKED, "fork_parent": "org/thing"}, "fork"),
            ({"project_remote": "upstream"}, "fork"),
            # A fork stays a fork when you never committed to it: it is the copy you send from.
            ({"project_remote": "upstream", "own_work_cold": True}, "fork"),
            ({"own_remote": True, "own_work_cold": True}, "yours"),
            ({"own_work_cold": False, "own_commit_age_days": 4}, "yours"),
            ({"own_work_cold": True}, "read"),
            ({"own_work_cold": None, "own_commit_age_days": None}, ""),
            # GitHub not answering says nothing about fork-ness.
            ({"fork_state": github_forks.STATE_NOT_ASKED, "own_work_cold": None}, ""),
        ]
        for fields, purpose in cases:
            self.assertEqual(resolvers_git.checkout_purpose(behind("r", **fields)), purpose, fields)

    def test_a_record_from_before_the_field_is_unknown_and_says_why(self) -> None:
        record = behind("old")
        del record["own_work_cold"]
        self.assertEqual(resolvers_git.checkout_purpose(record), resolvers_git.PURPOSE_UNKNOWN)
        self.assertIn("recorded before", resolvers_git.purpose_phrase(record))


class OneCommandPerKind(unittest.TestCase):
    def rows(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [dict(row) for row in resolvers_git.git_rows_from_records(records, "")]

    def test_a_repo_you_only_read_or_commit_to_is_pulled(self) -> None:
        rows = self.rows([behind("reader"), behind("mine", own_remote=True)])
        self.assertEqual(len(rows), 1, rows)
        found = items_by_path(rows)
        self.assertEqual(found["/src/reader"]["command"], "git -C /src/reader pull --ff-only")
        self.assertIn("you only read it", found["/src/reader"]["name"])
        self.assertEqual(found["/src/mine"]["command"], "git -C /src/mine pull --ff-only")
        self.assertIn("yours", found["/src/mine"]["name"])
        self.assertFalse(rows[0]["spends_credentials"])

    def test_a_fork_github_would_sync_is_synced_then_pulled(self) -> None:
        fork = behind(
            "fork",
            fork_state=github_forks.STATE_ASKED,
            fork_repo="me/fork",
            fork_parent="org/fork",
            fork_behind=7,
            fork_default="main",
            fork_parent_default="main",
        )
        rows = self.rows([fork])
        entry = items_by_path(rows)["/src/fork"]
        self.assertEqual(
            entry["command"], "gh repo sync me/fork && git -C /src/fork pull --ff-only"
        )
        self.assertIn("a fork of org/fork", entry["name"])
        # `gh repo sync` signs in as the operator, said on the row that hands it over.
        self.assertTrue(rows[0]["spends_credentials"])

    def test_a_fork_github_would_refuse_is_only_pulled(self) -> None:
        fork = behind(
            "fork",
            fork_state=github_forks.STATE_ASKED,
            fork_repo="me/fork",
            fork_parent="org/fork",
            fork_behind=7,
            fork_ahead=2,
            fork_default="main",
            fork_parent_default="main",
        )
        entry = items_by_path(self.rows([fork]))["/src/fork"]
        self.assertEqual(entry["command"], "git -C /src/fork pull --ff-only")

    def test_an_unknown_purpose_gets_a_row_of_its_own_with_no_command(self) -> None:
        unknown = behind("who", own_work_cold=None, own_commit_age_days=None)
        rows = self.rows([behind("reader"), unknown])
        self.assertEqual(len(rows), 2, rows)
        without = [row for row in rows if "unknown" in row["title"]]
        self.assertEqual(len(without), 1, rows)
        # No item command and no row command, so the window's fallback has nothing to inherit.
        self.assertEqual(without[0]["command"], "")
        self.assertEqual([entry.get("command", "") for entry in without[0]["items"]], [""])
        self.assertIn("could not be looked up", without[0]["items"][0]["name"])
        self.assertEqual(without[0]["walkthrough"], "git-default-branch")

    def test_a_path_with_shell_characters_reaches_git_as_one_word(self) -> None:
        odd = behind("odd", path="/src/a b/$(touch x)")
        entry = items_by_path(self.rows([odd]))["/src/a b/$(touch x)"]
        self.assertEqual(
            shlex.split(entry["command"]), ["git", "-C", "/src/a b/$(touch x)", "pull", "--ff-only"]
        )


class AReproducibleDuplicateIsHandedTheRemoval(unittest.TestCase):
    def test_the_command_moves_the_copy_to_the_trash(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            checkout = os.path.join(directory, "fixture recipes")
            os.makedirs(checkout)
            with open(os.path.join(directory, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
                json.dump(
                    {
                        "schema": checks_git.GIT_RECORDS_SCHEMA,
                        "repos": [
                            {
                                "name": "fixture recipes",
                                "path": checkout,
                                "is_recipe_repo": False,
                                "local_work": checks_git.LOCAL_WORK_NONE,
                            }
                        ],
                    },
                    handle,
                )
            with unittest.mock.patch.object(
                resolvers_git, "autopkg_repo_names", return_value={"fixture recipes"}
            ):
                rows = resolvers_git.resolve_duplicate_recipe_repos(
                    os.path.join(directory, "status.json")
                )
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("safely reproducible", rows[0]["title"])
        command = rows[0]["items"][0]["command"]
        # The path quoted as one word, and the Trash left bare so zsh expands the `~`.
        self.assertEqual(shlex.split(command)[:2], ["mv", checkout])
        self.assertTrue(command.endswith(" ~/.Trash/"), command)
        self.assertEqual(rows[0]["command"], "mv <repo> ~/.Trash/")


if __name__ == "__main__":
    unittest.main()
