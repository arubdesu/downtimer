"""Pre-commit hook tools: found where the commit would find them, read without running them.

Every repo, virtualenv, search path and support directory is built under a temp directory, and
the search path is always configured, so nothing here reads the host's own `~/bin` or light 3's
real inventory. Decisions *A hook tool is looked for where its commit would find it* and *A hook
tool whose interpreter is gone fails the git light* are what these hold.
"""

import base64
import hashlib
import json
import os
import shutil
import stat
import tempfile
import unittest
from typing import Any, Dict, List, Optional
from unittest import mock

import binary_version
import checks_git
import cli_tools
import dtcommon
import hook_tool_rows
import hook_tools

DOWNTIMER_STYLE = """\
repos:
  - repo: https://github.com/pre-commit/pre-commit-hooks
    rev: v6.0.0
    hooks:
      - id: end-of-file-fixer
  # a comment with entry: nothing in it
  - repo: local
    hooks:
      - id: lint
        name: lint (daemon)
        language: system
        files: ^daemon/.*\\.py$
        entry: >-
          linttool --strict
          --flag "$@" # text inside a block scalar
      - id: wrapped
        language: system
        entry: bash -c 'exec .venv/bin/linttool "$@"  # not a comment' lint
      - id: renamed
        language: unsupported
        entry: "othertool check"
      - id: pinned-elsewhere
        language: python
        entry: ignoredtool
"""

SOFA_STYLE = """\
-   repo: local
    hooks:
    - id: pylint
      name: pylint
      entry: pylint   # trailing comment
      language: system
      args:
        [
          "--errors-only", # ignore
          "--score", "n"
        ]
"""


def record_hash(content: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip(
        "="
    )


class Fixture(unittest.TestCase):
    """A root with repos, a search path directory and a support directory, all temporary."""

    def setUp(self) -> None:
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(self.remove_scratch)
        self.root = os.path.join(self.scratch, "root")
        self.path_dir = os.path.join(self.scratch, "path-bin")
        self.support = os.path.join(self.scratch, "support")
        for directory in (self.root, self.path_dir, self.support):
            os.makedirs(directory)
        self.interpreter = self.executable(os.path.join(self.scratch, "python3"), b"\x00binary")

    def remove_scratch(self) -> None:
        shutil.rmtree(self.scratch, ignore_errors=True)

    def executable(self, path: str, content: bytes) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def script(self, path: str, interpreter: Optional[str] = None) -> str:
        shebang = "#!{}\n".format(interpreter or self.interpreter)
        return self.executable(path, (shebang + "print('x')\n").encode())

    def repo(self, name: str, config_text: str) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, ".git"))
        with open(os.path.join(path, hook_tools.CONFIG_NAME), "w") as handle:
            handle.write(config_text)
        return path

    def config(self, venvs: Optional[List[str]] = None, **git: Any) -> Dict[str, Any]:
        return {
            "status_path": os.path.join(self.support, "status.json"),
            "autopkg": {"cli_search_path": [self.path_dir]},
            # Every repo under the root ticked in the Tools column unless a test says otherwise.
            "git": dict(
                {
                    "roots": [self.root],
                    "hook_tool_virtualenvs": venvs or [],
                    "toolchain_repos": [self.root],
                },
                **git,
            ),
        }

    def survey(self, config: Dict[str, Any]) -> hook_tools.Survey:
        return hook_tools.survey(config, checks_git.hook_tool_repos(config), self.support)

    def only(self, config: Dict[str, Any], name: str) -> hook_tools.HookTool:
        (tool,) = [entry for entry in self.survey(config)["tools"] if entry["name"] == name]
        return tool


class ReadingTheConfig(unittest.TestCase):
    def test_block_hooks_with_folded_entries_and_both_language_names(self) -> None:
        mappings, why = hook_tools.parse_hooks(DOWNTIMER_STYLE)
        self.assertEqual(why, "")
        system = {
            mapping["id"]: mapping["entry"]
            for mapping in mappings
            if mapping.get("language") in hook_tools.SYSTEM_LANGUAGES
        }
        self.assertEqual(
            system,
            {
                "lint": 'linttool --strict --flag "$@" # text inside a block scalar',
                "wrapped": "bash -c 'exec .venv/bin/linttool \"$@\"  # not a comment' lint",
                "renamed": "othertool check",
            },
        )

    def test_a_dash_indented_style_with_comments_and_a_flow_list(self) -> None:
        mappings, why = hook_tools.parse_hooks(SOFA_STYLE)
        self.assertEqual(why, "")
        (hook,) = [mapping for mapping in mappings if mapping.get("id") == "pylint"]
        self.assertEqual((hook["entry"], hook["language"]), ("pylint", "system"))

    def test_a_flow_mapping_hook_makes_the_config_unread_not_empty(self) -> None:
        text = "repos:\n  - repo: local\n    hooks:\n      - {id: x, entry: y, language: system}\n"
        mappings, why = hook_tools.parse_hooks(text)
        self.assertEqual(mappings, [])
        self.assertIn("flow mapping", why)

    def test_an_entry_that_runs_a_shell_or_the_repos_script_names_no_tool(self) -> None:
        repo = "/repo"
        self.assertEqual(hook_tools.entry_command("pylint --errors-only", repo), ("pylint", ""))
        for entry in ("bash -c 'x'", "python3 scripts/check.py", "/usr/bin/env python3 a.py"):
            with self.subTest(entry=entry):
                command, why = hook_tools.entry_command(entry, repo)
                self.assertEqual(command, "")
                self.assertIn("runs", why)
        self.assertEqual(
            hook_tools.entry_command("./scripts/check.py", repo),
            ("", "its entry is the repo's own script"),
        )
        self.assertEqual(
            hook_tools.entry_command(".venv/bin/mypy", repo), ("/repo/.venv/bin/mypy", "")
        )


class WhereAToolIsFound(Fixture):
    def test_the_repos_venv_then_a_listed_virtualenv_then_the_search_path(self) -> None:
        repo = self.repo("project", SOFA_STYLE)
        listed = os.path.join(self.scratch, "listed-venv")
        self.script(os.path.join(self.path_dir, "pylint"))
        self.assertEqual(
            self.only(self.config([listed]), "pylint")["found_in"], hook_tools.FOUND_SEARCH_PATH
        )
        self.script(os.path.join(listed, "bin", "pylint"))
        self.assertEqual(
            self.only(self.config([listed]), "pylint")["found_in"],
            hook_tools.FOUND_LISTED + " " + listed,
        )
        self.script(os.path.join(repo, ".venv", "bin", "pylint"))
        found = self.only(self.config([listed]), "pylint")
        self.assertEqual(found["found_in"], hook_tools.FOUND_REPO_VENV)
        self.assertEqual(found["path"], os.path.join(repo, ".venv", "bin", "pylint"))

    def test_found_nowhere_is_missing_never_current(self) -> None:
        self.repo("project", SOFA_STYLE)
        found = self.only(self.config(), "pylint")
        self.assertEqual(found["state"], hook_tools.STATE_MISSING)
        self.assertEqual(found["path"], "")

    def test_a_link_to_nothing_is_passed_over_and_named(self) -> None:
        self.repo("project", SOFA_STYLE)
        gone = os.path.join(self.scratch, "gone", "pylint")
        os.symlink(gone, os.path.join(self.path_dir, "pylint"))
        found = self.only(self.config(), "pylint")
        self.assertEqual(found["state"], hook_tools.STATE_MISSING)
        self.assertIn("link to nothing", found["note"])


class AnInterpreterThatIsGone(Fixture):
    def test_an_absolute_interpreter_that_is_gone_is_its_own_state(self) -> None:
        self.repo("project", SOFA_STYLE)
        gone = os.path.join(self.scratch, "Python.framework", "Versions", "3.10", "bin", "python3")
        self.script(os.path.join(self.path_dir, "pylint"), gone)
        found = self.only(self.config(), "pylint")
        self.assertEqual(found["state"], hook_tools.STATE_INTERPRETER_MISSING)
        self.assertEqual(found["interpreter"], gone)
        self.assertEqual(found["version"], "")

    def test_an_env_interpreter_is_looked_up_on_the_search_path(self) -> None:
        tool = self.script(os.path.join(self.path_dir, "tool"), "/usr/bin/env fictionalpython")
        self.assertEqual(
            hook_tools.interpreter_of(tool, [self.path_dir]), ("fictionalpython", False)
        )
        self.executable(os.path.join(self.path_dir, "fictionalpython"), b"\x00")
        self.assertEqual(
            hook_tools.interpreter_of(tool, [self.path_dir]), ("fictionalpython", True)
        )

    def test_pips_sh_exec_form_names_the_real_interpreter(self) -> None:
        gone = os.path.join(self.scratch, "Application Support", "python3")
        content = "#!/bin/sh\n'''exec' \"{}\" \"$0\" \"$@\"\n' '''\nimport x\n".format(gone)
        tool = self.executable(os.path.join(self.path_dir, "tool"), content.encode())
        self.assertEqual(hook_tools.interpreter_of(tool, []), (gone, False))

    def test_a_binary_has_no_interpreter_to_lose(self) -> None:
        tool = self.executable(os.path.join(self.path_dir, "tool"), b"\xcf\xfa\xed\xfe")
        self.assertEqual(hook_tools.interpreter_of(tool, []), ("", True))


class TheVersionFromAPipRecord(Fixture):
    def install(self, prefix: str, content: bytes, recorded: str) -> str:
        tool = self.executable(os.path.join(prefix, "bin", "ty"), content)
        dist = os.path.join(prefix, "lib", "python3.14", "site-packages", "ty-0.0.9.dist-info")
        os.makedirs(dist)
        with open(os.path.join(dist, "RECORD"), "w") as handle:
            handle.write("../../../bin/ty,{},{}\nty/__init__.py,,\n".format(recorded, len(content)))
        with open(os.path.join(dist, "METADATA"), "w") as handle:
            handle.write("Metadata-Version: 2.4\nName: ty\nVersion: 0.0.9\n\nVersion: 9.9.9\n")
        return tool

    def test_a_matching_hash_answers_with_the_distributions_version(self) -> None:
        content = b"\xcf\xfa\xed\xfe compiled"
        tool = self.install(os.path.join(self.scratch, "venv"), content, record_hash(content))
        self.assertEqual(binary_version.version_from_dist_info(tool), ("0.0.9", "ty"))

    def test_a_file_rewritten_since_its_record_is_unknown(self) -> None:
        content = b"\xcf\xfa\xed\xfe compiled"
        tool = self.install(os.path.join(self.scratch, "venv"), content, record_hash(b"older"))
        self.assertEqual(binary_version.version_from_dist_info(tool), ("", ""))

    def test_a_link_into_a_prefix_is_read_at_its_target(self) -> None:
        content = b"\xcf\xfa\xed\xfe compiled"
        tool = self.install(os.path.join(self.scratch, "user-site"), content, record_hash(content))
        link = os.path.join(self.path_dir, "ty")
        os.symlink(tool, link)
        self.assertEqual(binary_version.version_from_dist_info(link), ("0.0.9", "ty"))


class TheUpstreamHalf(Fixture):
    def remember_upstream(self, name: str, version: str) -> None:
        with open(os.path.join(self.support, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {"schema": 1, "tools": {name: {"upstream_version": version, "fetched_epoch": 1}}},
                handle,
            )

    def test_behind_a_remembered_figure_and_unknown_without_one(self) -> None:
        self.repo("project", SOFA_STYLE)
        self.executable(os.path.join(self.path_dir, "pylint-1.2.0", "pylint"), b"\x00")
        os.symlink(
            os.path.join(self.path_dir, "pylint-1.2.0", "pylint"),
            os.path.join(self.path_dir, "pylint"),
        )
        found = self.only(self.config(), "pylint")
        self.assertEqual((found["version"], found["state"]), ("1.2.0", "upstream_unknown"))
        self.remember_upstream("pylint", "1.3.0")
        found = self.only(self.config(), "pylint")
        self.assertEqual((found["upstream"], found["state"]), ("1.3.0", "behind"))


class TheLightAndItsRows(Fixture):
    def broken_and_missing(self) -> Dict[str, Any]:
        self.repo("project", SOFA_STYLE)
        self.repo("other", DOWNTIMER_STYLE)
        self.script(os.path.join(self.path_dir, "pylint"), os.path.join(self.scratch, "gone"))
        return self.config()

    def test_a_gone_interpreter_is_listed_and_fails_nothing(self) -> None:
        with mock.patch.object(dtcommon, "log"):
            details, fragment = checks_git.inspect_hook_tools(
                self.broken_and_missing(), self.support
            )
        self.assertIn("1 interpreter gone", fragment)
        self.assertTrue(any("its interpreter" in line for line in details))
        self.assertTrue(any("linttool in other: missing" in line for line in details))

    def test_missing_tools_are_said_in_the_details(self) -> None:
        self.repo("other", DOWNTIMER_STYLE)
        with mock.patch.object(dtcommon, "log"):
            _, fragment = checks_git.inspect_hook_tools(self.config(), self.support)
        self.assertIn("2 missing", fragment)

    def test_no_repo_ticked_reads_nothing(self) -> None:
        config = self.broken_and_missing()
        config["git"]["toolchain_repos"] = []
        details, fragment = checks_git.inspect_hook_tools(config, self.support)
        self.assertEqual(fragment, "")
        self.assertIn("not checked", details[0])

    def test_only_a_ticked_repo_is_judged(self) -> None:
        ticked = self.repo("project", SOFA_STYLE)
        self.repo("other", DOWNTIMER_STYLE)
        self.assertEqual(
            checks_git.hook_tool_repos(self.config(toolchain_repos=[ticked])), [ticked]
        )

    def test_the_rows_show_the_gone_interpreter_and_count_the_rest(self) -> None:
        rows, hidden = hook_tool_rows.resolve(self.broken_and_missing())
        self.assertEqual(
            [row["title_key"] for row in rows], ["pre-commit.hook-tool-interpreter-missing"]
        )
        broken = rows[0]
        self.assertFalse(broken["blocks_light"])
        self.assertEqual(broken["category"], "pre-commit")
        self.assertEqual(broken["items"][0]["path"], os.path.join(self.path_dir, "pylint"))
        # Two missing linttools and the wrapped bash entry: counted, never shown as current.
        self.assertEqual(hidden, 3)

    def test_recipe_checkouts_and_parked_repos_are_not_judged(self) -> None:
        self.repo("parked", SOFA_STYLE)
        recipes = os.path.join(self.scratch, "AutoPkg", "RecipeRepos")
        os.makedirs(os.path.join(recipes, "maintainer-recipes", ".git"))
        config = self.config(ignore_repos=["parked"])
        config["git"]["roots"].append(recipes)
        self.assertEqual(checks_git.hook_tool_repos(config), [])

    def test_nothing_is_executed(self) -> None:
        config = self.broken_and_missing()
        self.script(os.path.join(self.path_dir, "linttool"))
        refuse = mock.Mock(side_effect=AssertionError("a hook tool survey ran a process"))
        with (
            mock.patch.object(dtcommon, "run", refuse),
            mock.patch("subprocess.run", refuse),
            mock.patch("subprocess.Popen", refuse),
        ):
            found = self.survey(config)
        self.assertEqual(refuse.call_count, 0)
        self.assertIn(hook_tools.STATE_VERSION_UNKNOWN, [tool["state"] for tool in found["tools"]])


if __name__ == "__main__":
    unittest.main()
