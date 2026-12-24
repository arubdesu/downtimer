"""A tool whose real file is in a version manager's tree is the manager's, never a recipe's.

`~/bin/node` and `~/bin/npm` link into nvm's `versions/node/v26.13.1`; a recipe matched by name
would install a second copy beside the operator's. Two halves are checked here: a discrepancy is
flagged with both figures and their sources, and the only command is the manager's own. Every
tree is a fixture under a temporary home, never the host's.
"""

import contextlib
import io
import json
import os
import shlex
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple, cast

import checks_autopkg
import cli_tools
import dtcommon
import munki_managed
import resolutions
import test_launcher_ownership
import typed_fixtures

VETTED = "com.github.smithjw.download.node"
LTS = "com.github.autopkg.dataJAR-recipes.download.nodejslts"


class Fixture(unittest.TestCase):
    """A home with nvm's layout, `~/bin` links into it, and a lookup reaching two node recipes."""

    def setUp(self) -> None:
        self.home = tempfile.mkdtemp(prefix="dt-managers-")
        self.addCleanup(shutil.rmtree, self.home)
        self.nvm = os.path.join(self.home, ".nvm")
        self.version_dir = os.path.join(self.nvm, "versions", "node", "v26.13.1")
        self.touch(self.nvm, "nvm.sh")
        self.touch(self.version_dir, "bin", "node")
        self.touch(self.version_dir, "lib", "node_modules", "npm", "bin", "npm-cli.js")
        os.symlink("../lib/node_modules/npm/bin/npm-cli.js", self.at("bin", "npm"))
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        for name in ("node", "npm"):
            os.symlink(self.at("bin", name), os.path.join(self.bin, name))
        self.version_dir = os.path.realpath(self.version_dir)

    def touch(self, *parts: str) -> str:
        path = os.path.join(*parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(path, 0o755)  # executable, so the search path resolves it
        return path

    def at(self, *parts: str) -> str:
        return os.path.join(self.version_dir, *parts)

    def lookup(self) -> Dict[str, Dict[str, List[Any]]]:
        def option(identifier: str, shortname: str) -> Dict[str, Any]:
            return {
                "identifier": identifier,
                "shortname": shortname,
                "repo_configured": True,
                "repo": "fixture-recipes",
            }

        # The name reaches an LTS download first and an install; neither is the comparison.
        return {
            "node": {
                "download": [option(LTS, "nodejslts"), option(VETTED, "node")],
                "install": [option("com.example.install.node", "node")],
            },
            "npm": {"download": [option(LTS, "nodejslts")]},
        }

    def owned(self, name: str, **fields: Any) -> cli_tools.CliTool:
        entry = typed_fixtures.cli_tool(name=name, path=os.path.join(self.bin, name), **fields)
        self.assertTrue(cli_tools.take_manager_owner(entry, self.lookup(), self.home))
        return entry

    def behind(self, version: str = "26.13.1") -> List[cli_tools.CliTool]:
        node = self.owned("node", version=version, version_source="path-token")
        node["upstream_version"] = "26.14.0"
        node["upstream_source"] = cli_tools.UPSTREAM_FROM_CHECK_OUTPUT
        node["currency"] = cli_tools.tool_currency(version, "26.14.0", node)
        return [node, self.owned("npm")]


class AToolInAManagersTreeIsTheManagers(Fixture):
    def test_a_link_into_nvm_is_owned_and_reaches_only_the_vetted_download(self) -> None:
        node = self.owned("node")
        self.assertEqual(node["owner"], "nvm")
        self.assertEqual(
            (node["recipe"], node["recipe_types"], node["recipe_match"]),
            ("node", ["download"], cli_tools.MATCH_MANAGER),
            "the release-line download by identifier, not the LTS one the name reaches first",
        )
        self.assertEqual((node["install_recipe"], node["installable_types"]), ("", []))
        manager = node["manager"]
        assert manager is not None
        self.assertEqual(manager["version_dir"], self.version_dir)
        self.assertEqual(manager["links"], [{"link": node["path"], "within": "bin/node"}])

    def test_npm_is_owned_and_asks_nothing_upstream(self) -> None:
        npm = self.owned("npm")
        self.assertEqual((npm["owner"], npm["recipe"]), ("nvm", ""))
        self.assertEqual(cli_tools.download_check_argv(npm, "autopkg", ""), [])
        manager = npm["manager"]
        assert manager is not None
        # The first hop's name, not npm-cli.js, which is where it resolves today.
        self.assertEqual(manager["links"], [{"link": npm["path"], "within": "bin/npm"}])

    def test_a_tool_merely_named_node_outside_a_tree_keeps_its_recipe(self) -> None:
        elsewhere = self.touch(self.home, "usr", "local", "bin", "node")
        entry = typed_fixtures.cli_tool(name="node", path=elsewhere)
        self.assertFalse(cli_tools.take_manager_owner(entry, self.lookup(), self.home))
        cli_tools.annotate_recipe(entry, self.lookup())
        self.assertEqual((entry["owner"], entry["installable_types"]), ("", ["install"]))

    def test_a_tfenv_shim_in_its_tree_is_tfenvs(self) -> None:
        shim = self.touch(self.home, ".tfenv", "bin", "terraform")
        link = os.path.join(self.bin, "terraform")
        os.symlink(shim, link)
        entry = typed_fixtures.cli_tool(name="terraform", path=link, installable_types=["install"])
        self.assertTrue(cli_tools.take_manager_owner(entry, {}, self.home))
        self.assertEqual((entry["owner"], entry["recipe"]), ("tfenv", ""))
        manager = entry["manager"]
        assert manager is not None
        self.assertEqual(manager["version_dir"], os.path.dirname(os.path.realpath(shim)))


class TheManagersCommand(Fixture):
    def steps(self, command: str) -> List[List[str]]:
        argv = shlex.split(command)
        found: List[List[str]] = [[]]
        for word in argv:
            if word == "&&":
                found.append([])
            else:
                found[-1].append(word)
        return found

    def test_the_command_sources_nvm_installs_and_repoints_every_link(self) -> None:
        tools = self.behind()
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_BEHIND)
        command = resolutions.manager_update_command(tools[0], tools)
        next_dir = os.path.join(os.path.dirname(self.version_dir), "v26.14.0")
        self.assertEqual(
            self.steps(command),
            [
                [".", os.path.join(self.nvm, "nvm.sh")],
                ["nvm", "install", "26.14.0", "--reinstall-packages-from=26.13.1"],
                ["ln", "-sfn", os.path.join(next_dir, "bin", "node"), tools[0]["path"]],
                ["ln", "-sfn", os.path.join(next_dir, "bin", "npm"), tools[1]["path"]],
            ],
        )

    def test_a_named_mirror_prefixes_the_install_and_none_means_no_command(self) -> None:
        mirror = "https://mirror.example.com/node dist"
        node = typed_fixtures.cli_tool(
            name="node",
            path=os.path.join(self.bin, "node"),
            version="26.13.1",
            upstream_version="26.14.0",
            currency=cli_tools.CURRENCY_BEHIND,
        )
        self.assertTrue(
            cli_tools.take_manager_owner(
                node, self.lookup(), self.home, lambda: (mirror, "preference")
            )
        )
        tools = [node, self.owned("npm")]
        install = self.steps(resolutions.manager_update_command(tools[0], tools, mirror))[1]
        self.assertEqual(install[0], "NVM_NODEJS_ORG_MIRROR=" + mirror)
        self.assertEqual(install[1:3], ["nvm", "install"])
        # Without the mirror read back, the install would download from nodejs.org.
        self.assertEqual(resolutions.manager_update_command(tools[0], tools), "")

    def test_the_lights_own_environment_is_not_the_mirror(self) -> None:
        # launchd hands the light no terminal environment; the login shell and the setting are
        # where the mirror is read, so a variable in this process says nothing.
        with unittest.mock.patch.dict(os.environ, {"NVM_NODEJS_ORG_MIRROR": "https://x/"}):
            tools = self.behind()
        manager = tools[0]["manager"]
        assert manager is not None
        self.assertEqual((manager["mirror"], manager["mirror_source"]), ("", ""))

    def test_another_release_line_is_compared_and_never_behind(self) -> None:
        tools = self.behind(version="24.18.0")
        self.assertEqual(tools[0]["currency"], cli_tools.CURRENCY_OTHER_LINE)
        self.assertEqual(resolutions.manager_update_command(tools[0], tools), "")


class TheRows(Fixture):
    """Half one: the discrepancy is flagged with both figures. Half two: no recipe command."""

    def setUp(self) -> None:
        super().setUp()
        self.support = os.path.join(self.home, "support")
        os.makedirs(self.support)
        for target in ("resolvable_override_stems", "read_autopkg_preferences"):
            patcher = unittest.mock.patch.object(resolutions, target, return_value={})
            patcher.start()
            self.addCleanup(patcher.stop)

    def rows(self, tools: List[cli_tools.CliTool]) -> List[resolutions.Resolution]:
        with open(os.path.join(self.support, cli_tools.INVENTORY_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": cli_tools.INVENTORY_SCHEMA,
                    "search_path": [resolutions.CLI_INSTALL_DIR_DEFAULT, self.bin],
                    "tools": tools,
                },
                handle,
            )
        return resolutions.resolve_cli_tools(os.path.join(self.support, "status.json"))

    def commands(self, rows: List[resolutions.Resolution]) -> List[str]:
        # Every command a row or an item hands over, for the no-recipe assertion.
        return [row["command"] for row in rows] + [
            entry["command"] for row in rows for entry in row["items"]
        ]

    def test_behind_within_the_line_blocks_with_both_figures_and_the_managers_command(self) -> None:
        rows = self.rows(self.behind())
        (row,) = [row for row in rows if any("node" in entry["name"] for entry in row["items"])]
        self.assertIn("version manager", row["title"], "one row for node, the manager's")
        self.assertTrue(row["blocks_light"])
        self.assertIn(resolutions.NO_MIRROR_SENTENCE, row["detail"])
        (entry,) = row["items"]
        for figure in ("26.13.1", "path-token", "26.14.0", "node.download"):
            self.assertIn(figure, entry["name"])
        self.assertTrue(entry["command"].startswith(". "), entry["command"])
        self.assertFalse(
            [command for command in self.commands(rows) if "autopkg" in command],
            "no recipe command for a manager's tool",
        )

    def test_another_release_line_is_flagged_without_blocking_or_a_command(self) -> None:
        rows = self.rows(self.behind(version="24.18.0"))
        (row,) = [row for row in rows if "version manager" in row["title"]]
        self.assertFalse(row["blocks_light"])
        (entry,) = row["items"]
        self.assertIn("24.18.0", entry["name"])
        self.assertIn("26.14.0", entry["name"])
        self.assertEqual(entry["command"], "")

    def test_the_managers_copy_is_never_offered_for_removal(self) -> None:
        # A stale duplicate whose not-running copy is in the manager's tree, and a later copy.
        other = self.touch(self.home, "opt", "bin", "node")
        tools = self.behind()
        tools[0]["currency"] = cli_tools.CURRENCY_CURRENT
        installed = {"path": self.at("bin", "node"), "version": "26.13.1", "owner": "nvm"}
        plain = {"path": other, "version": "20.0.0"}
        tools[0]["other_copies"] = [installed, plain]
        rows = self.rows(tools)
        removals = [command for command in self.commands(rows) if command.startswith("rm ")]
        self.assertEqual(removals, [shlex.join(["rm", other])])
        self.assertFalse([command for command in self.commands(rows) if "install" in command])

    def test_a_newer_copy_elsewhere_does_not_advise_removing_the_managers(self) -> None:
        # The row's advice is to remove the running copy, which here is the one nvm put first.
        newer = {"path": self.touch(self.home, "opt", "bin", "node"), "version": "27.0.0"}
        tools = self.behind()
        tools[0]["other_copies"] = [newer]
        # Plain dicts, as the rows read them out of the published inventory.
        records: List[Dict[str, Any]] = [dict(entry) for entry in tools]
        self.assertEqual(resolutions.newer_copies_not_running(records), [])
        unowned: Dict[str, Any] = dict(records[0], owner="")
        found = resolutions.newer_copies_not_running([unowned])
        self.assertEqual(len(found), 1, "the fixture reaches the row without an owner")

    def test_an_os_copy_does_not_make_the_managers_redundant(self) -> None:
        # Its advice is to remove yours in favor of Apple's; nvm's copy is the one chosen.
        tools = self.behind()
        tools[0]["os_bundled_at"] = "/usr/bin/node"
        tools[0]["os_bundled_version"] = "26.14.0"
        # Plain dicts, as the rows read them out of the published inventory.
        records: List[Dict[str, Any]] = [dict(entry) for entry in tools]
        self.assertEqual(resolutions.redundant_os_duplicates(records), [])
        unowned: Dict[str, Any] = dict(records[0], owner="")
        found = resolutions.redundant_os_duplicates([unowned])
        self.assertEqual(len(found), 1, "the fixture reaches the row without an owner")


class TheInventoryTakesTheManagerFirst(Fixture):
    """Through `cli_tools.inventory`, the host's reads stubbed as test_launcher_ownership does."""

    def test_a_name_matched_install_never_reaches_the_managers_tool(self) -> None:
        harness = test_launcher_ownership.Fixture()
        harness.bin = self.bin
        with unittest.mock.patch.dict(os.environ, {"HOME": self.home}):
            tools = harness.inventory(["node", "npm"], lookup=self.lookup())
        by_name = {entry["name"]: entry for entry in tools}
        self.assertEqual((by_name["node"]["owner"], by_name["npm"]["owner"]), ("nvm", "nvm"))
        self.assertEqual(
            (by_name["node"]["recipe"], by_name["node"]["installable_types"]), ("node", [])
        )
        self.assertEqual(by_name["npm"]["recipe"], "")


class TheLightAgreesWithTheRow(Fixture):
    """Light 3 fails over exactly what the row closes, and asks only the vetted download."""

    def survey(self, version: str) -> List[cli_tools.CliTool]:
        tools = self.behind(version=version)
        for entry in tools:
            entry["currency"] = entry["upstream_version"] = entry["upstream_source"] = ""
        asked: List[str] = []

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            target = argv[argv.index("--check") + 1]
            if target != "node.download":
                raise AssertionError("asked about {}, which no fixture answers".format(target))
            asked.append(target)
            return 0, "{'Output': {'version': '26.14.0'}}", ""

        config: Dict[str, Any] = {
            "status_path": os.path.join(self.home, "support", "status.json"),
            "tool_paths": {"autopkg": "/usr/local/bin/autopkg"},
            "autopkg": {"cli_currency_enabled": True, "cache_dir": os.path.join(self.home, "c")},
        }
        inventory = unittest.mock.patch.object(cli_tools, "inventory", return_value=tools)
        with inventory, contextlib.redirect_stdout(io.StringIO()):
            _, stale, _ = checks_autopkg.survey_cli_tools(
                config, {}, cast(munki_managed.ManagedIndex, {}), dtcommon.stage_mark(), runner
            )
        self.assertEqual(asked, ["node.download"], "npm has no currency recipe to ask")
        return stale

    def test_behind_within_the_line_fails_the_light(self) -> None:
        self.assertEqual([entry["name"] for entry in self.survey("26.13.1")], ["node"])

    def test_another_release_line_does_not(self) -> None:
        self.assertEqual(self.survey("24.18.0"), [])


if __name__ == "__main__":
    unittest.main()
