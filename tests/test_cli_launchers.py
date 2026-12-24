"""Launchers a manager writes are not tools: discovery leaves them to that manager.

JetBrains Toolbox puts `gateway`, `goland`, `idea` and `pycharm` on the path as generated scripts,
and the window offered `autopkg repo-add` to version-check them. Every directory, file and helper
here is a fixture or a stub, so nothing on the host is read or run.
"""

import contextlib
import os
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, ContextManager, List

import cli_tools


class ManagerLaunchers(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-launchers-")
        self.addCleanup(shutil.rmtree, self.root)
        self.launchers = os.path.join(self.root, "Toolbox", "scripts")
        self.ordinary = os.path.join(self.root, "bin")
        for directory, name in ((self.launchers, "pycharm"), (self.ordinary, "mytool")):
            os.makedirs(directory)
            path = os.path.join(directory, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)

    def inventory(self, named: list) -> list:
        config = {
            "autopkg": {
                "cli_tools": named,
                "cli_discovery": True,
                "cli_search_path": [self.launchers, self.ordinary],
            }
        }
        stubs: List[ContextManager[Any]] = [
            unittest.mock.patch.object(
                cli_tools, "MANAGER_LAUNCHER_DIRS", {self.launchers: "JetBrains Toolbox"}
            ),
            unittest.mock.patch.object(cli_tools, "buildinfo_only", return_value=("", "", "")),
            unittest.mock.patch.object(cli_tools, "read_version", return_value=("1.0", "flag", "")),
            unittest.mock.patch.object(cli_tools, "signing_for", return_value=({}, {})),
            unittest.mock.patch.object(cli_tools, "resolve_unknown_versions"),
            unittest.mock.patch.object(cli_tools, "annotate_recipe"),
            unittest.mock.patch.object(cli_tools, "other_copies_on_path", return_value=[]),
            unittest.mock.patch.object(cli_tools, "os_bundled_copy", return_value=""),
        ]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for stub in stubs:
            stack.enter_context(stub)
        return [tool["name"] for tool in cli_tools.inventory(config)]

    def test_a_discovered_launcher_in_a_manager_directory_is_not_inventoried(self) -> None:
        names = self.inventory([])
        self.assertNotIn("pycharm", names)
        self.assertIn("mytool", names, "an ordinary discovered tool still is")

    def test_a_launcher_the_operator_named_is_still_tracked(self) -> None:
        self.assertIn("pycharm", self.inventory(["pycharm"]))


if __name__ == "__main__":
    unittest.main()
