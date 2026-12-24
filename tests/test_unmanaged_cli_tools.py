"""Tools an `.install` recipe AutoPkg can reach would keep current, and no override does.

`session-manager-plugin` here has an install recipe, no override, and a download recipe that
resolves no version, so its currency is unknown and no row said anything about it. This row says
it without failing a light, since nothing is measured as wrong. Also here: the two inventory rules
that keep a tool off it, a version manager's shim and a tool shipped inside another app.
Every inventory, override directory and preference is a fixture.
"""

import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import cli_tools
import resolutions
import typed_fixtures
from recheck_scenes import Scene

SEARCH_PATH = ["/usr/local/bin", "/Users/x/bin"]
UNMANAGED_TITLE = "AutoPkg could keep current"


def tool(**overrides: Any) -> cli_tools.CliTool:
    fields: Dict[str, Any] = dict(
        name="session-manager-plugin",
        path="/Users/x/bin/session-manager-plugin",
        version="1.2.764.0",
        currency=cli_tools.CURRENCY_UNKNOWN,
        recipe="AWSSessionManagerPlugin",
        install_recipe="AWSSessionManagerPlugin",
        recipe_types=["download", "install"],
        installable_types=["install"],
        signing="adhoc",
    )
    fields.update(overrides)
    return typed_fixtures.cli_tool(**fields)


class TheUnmanagedRow(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-unmanaged-")
        self.addCleanup(shutil.rmtree, self.directory)
        self.status = os.path.join(self.directory, "status.json")
        patcher = unittest.mock.patch.object(
            resolutions, "resolvable_override_stems", return_value={}
        )
        self.override_stems = patcher.start()
        self.addCleanup(patcher.stop)
        preferences = unittest.mock.patch.object(
            resolutions, "read_autopkg_preferences", return_value={}
        )
        preferences.start()
        self.addCleanup(preferences.stop)

    def rows(self, tools: List[cli_tools.CliTool]) -> List[resolutions.Resolution]:
        with open(os.path.join(self.directory, cli_tools.INVENTORY_FILENAME), "w") as handle:
            json.dump(
                {"schema": cli_tools.INVENTORY_SCHEMA, "search_path": SEARCH_PATH, "tools": tools},
                handle,
            )
        return [
            row
            for row in resolutions.resolve_cli_tools(self.status)
            if UNMANAGED_TITLE in row["title"]
        ]

    def test_a_tool_with_an_install_recipe_and_no_override_is_listed_without_blocking(self) -> None:
        (row,) = self.rows([tool()])
        self.assertFalse(row["blocks_light"], "nothing is measured wrong, so no light fails")
        self.assertTrue(row["actionable"])
        self.assertEqual(row["walkthrough"], "stale-cli-on-path")
        (entry,) = row["items"]
        self.assertEqual(entry["command"], "autopkg make-override AWSSessionManagerPlugin.install")
        self.assertEqual(entry["path"], "/Users/x/bin/session-manager-plugin")
        self.assertIn("1.2.764.0", entry["name"])

    def test_the_command_names_the_install_recipe_not_the_tools_key(self) -> None:
        (row,) = self.rows([tool(name="ffmpeg", recipe="ffmpeg", install_recipe="FFmpeg-arm64")])
        self.assertEqual(row["items"][0]["command"], "autopkg make-override FFmpeg-arm64.install")

    def test_a_recipe_name_is_quoted_for_the_shell(self) -> None:
        (row,) = self.rows([tool(install_recipe="Odd $(touch x)")])
        self.assertEqual(
            row["items"][0]["command"], "autopkg make-override 'Odd $(touch x).install'"
        )

    def test_tools_one_override_covers_are_one_item(self) -> None:
        aws = dict(recipe="AWSCLI", install_recipe="AWSCLI", version="2.33.20")
        (row,) = self.rows(
            [
                tool(name="aws", path="/usr/local/bin/aws", **aws),
                tool(name="aws_completer", path="/usr/local/bin/aws_completer", **aws),
                tool(),
            ]
        )
        self.assertEqual(row["count"], 2, "two overrides to make")
        self.assertIn("3 command-line tools", row["title"])
        names = [entry["name"] for entry in row["items"]]
        self.assertEqual(names[0], "AWSCLI.install for aws 2.33.20, aws_completer 2.33.20", names)

    def test_an_existing_override_takes_the_tool_off_the_row(self) -> None:
        self.override_stems.return_value = {
            "awssessionmanagerplugin.install": "local.install.AWSSessionManagerPlugin"
        }
        self.assertEqual(self.rows([tool()]), [])

    def test_what_another_row_or_another_manager_owns_is_left_out(self) -> None:
        for label, excluded in (
            ("behind, which the blocking row lists", tool(currency=cli_tools.CURRENCY_BEHIND)),
            ("Apple's", tool(currency=cli_tools.CURRENCY_OS_OWNED)),
            ("Apple-signed", tool(signing=cli_tools.SIGNING_APPLE_OS)),
            ("on the system volume", tool(path="/usr/bin/session-manager-plugin")),
            ("self-updating", tool(self_update="session-manager-plugin update")),
            ("no reachable install", tool(installable_types=[])),
            ("an install that would not change what runs", tool(path="/opt/early/bin/smp")),
        ):
            with self.subTest(label):
                self.assertEqual(self.rows([excluded]), [], label)


class TheRecheckSeesTheOverride(unittest.TestCase):
    """Making the override is checkable offline: the re-check reads the override directory."""

    def test_making_the_override_clears_the_item(self) -> None:
        root = tempfile.mkdtemp(prefix="dt-unmanaged-recheck-")
        self.addCleanup(shutil.rmtree, root, True)
        scene = Scene(root)
        with scene.isolated():
            path = os.path.join(scene.binaries, "session-manager-plugin")
            with open(path, "w") as handle:
                handle.write("#!/bin/sh\n")
            scene.write_artifact(
                cli_tools.INVENTORY_FILENAME,
                cli_tools.INVENTORY_SCHEMA,
                {
                    "tools": [dict(tool(path=path))],
                    "search_path": [resolutions.CLI_INSTALL_DIR_DEFAULT, scene.binaries],
                },
            )
            scene.publish_light_view()
            rows = [row for row in scene.rows("cli-tools") if UNMANAGED_TITLE in row["title"]]
            self.assertEqual(len(rows), 1)
            self.assertNotIn("cli-tools", scene.blocking_categories())
            scene.make_override("AWSSessionManagerPlugin.install")
            code, outcome, output = scene.recheck("cli-tools", path)
            self.assertEqual(code, 0, output)
            self.assertEqual(scene.rows("cli-tools"), [], output)
            del outcome


class TheInventoryKeepsOtherManagersTools(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-other-managers-")
        self.addCleanup(shutil.rmtree, self.root)

    def file(self, *parts: str) -> str:
        path = os.path.join(self.root, *parts)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n")
        return path

    def test_a_shim_beside_a_version_manager_is_the_managers(self) -> None:
        # tfenv installed outside the home folder: known by its own executable beside the shim.
        shim = self.file("opt", "tfenv", "bin", "terraform")
        self.file("opt", "tfenv", "bin", "tfenv")
        entry = tool(name="terraform", path=shim, recipe="", install_recipe="")
        home = os.path.join(self.root, "home")
        self.assertTrue(cli_tools.take_manager_owner(entry, self.lookup("terraform", "T"), home))
        self.assertEqual((entry["owner"], entry["recipe"]), ("tfenv", ""), "no currency recipe")
        self.assertEqual(entry["installable_types"], [])

    def test_a_tool_in_an_ordinary_directory_keeps_its_install(self) -> None:
        self.file(".tfenv", "bin", "tfenv")
        entry = tool(name="terraform", path=self.file("bin", "terraform"))
        self.assertFalse(cli_tools.take_manager_owner(entry, {}, self.root))
        self.assertEqual((entry["owner"], entry["installable_types"]), ("", ["install"]))

    def lookup(self, key: str, shortname: str) -> Dict[str, Dict[str, List[Any]]]:
        option = {"shortname": shortname, "repo_configured": True, "repo": "fixture-recipes"}
        return {key: {"download": [option], "install": [option]}}

    def test_a_tool_inside_another_apps_bundle_is_not_matched_to_its_name(self) -> None:
        # OrbStack ships `kubectl`; the version beside it is OrbStack's bundle version.
        entry = tool(
            name="kubectl",
            path=self.file("OrbStack.app", "Contents", "MacOS", "xbin", "kubectl"),
            recipe="",
            install_recipe="",
            installable_types=[],
        )
        cli_tools.annotate_recipe(entry, self.lookup("kubectl", "kubectl"))
        self.assertEqual((entry["recipe"], entry["installable_types"]), ("", []))
        self.assertIn("OrbStack.app", entry["recipe_note"])

    def test_a_tool_inside_its_own_products_bundle_keeps_the_match(self) -> None:
        entry = tool(
            name="ksdiff",
            path=self.file("Kaleidoscope.app", "Contents", "Resources", "bin", "ksdiff"),
            recipe="",
            install_recipe="",
            installable_types=[],
        )
        cli_tools.annotate_recipe(entry, self.lookup("kaleidoscope", "Kaleidoscope"))
        self.assertEqual(
            (entry["recipe"], entry["installable_types"]), ("Kaleidoscope", ["install"])
        )


class ToolsOneCommandClosesAreOneItem(unittest.TestCase):
    def test_aws_and_its_completer_are_one_item_with_one_command(self) -> None:
        behind = dict(
            currency=cli_tools.CURRENCY_BEHIND,
            recipe="AWSCLI",
            install_recipe="AWSCLI",
            upstream_version="2.43.2",
            version="2.33.20",
        )
        closable = [
            dict(tool(name="aws_completer", path="/usr/local/bin/aws_completer", **behind)),
            dict(tool(name="aws", path="/usr/local/bin/aws", **behind)),
            dict(
                tool(
                    currency=cli_tools.CURRENCY_BEHIND,
                    upstream_version="1.2.896.0",
                )
            ),
        ]
        items = resolutions.closable_items(closable, {"awscli.install": "local.install.AWSCLI"})
        self.assertEqual(
            [(entry["path"], entry["command"]) for entry in items],
            [
                ("/usr/local/bin/aws", "autopkg run local.install.AWSCLI"),
                (
                    "/Users/x/bin/session-manager-plugin",
                    "autopkg make-override AWSSessionManagerPlugin.install",
                ),
            ],
        )
        self.assertEqual(items[0]["name"], "aws and aws_completer 2.33.20 -> 2.43.2")
        self.assertEqual(
            items[0].get("detail"), "aws 2.33.20 -> 2.43.2, aws_completer 2.33.20 -> 2.43.2"
        )
        self.assertNotIn("detail", items[1], "one tool keeps its name and needs no detail")
        self.assertEqual(items[1]["name"], "session-manager-plugin 1.2.764.0 -> 1.2.896.0")


class AGroupedItemCountsItsTools(unittest.TestCase):
    """The name says how many tools within its first words, since the column cuts the rest, and
    the item's detail lists each with its figures and the download note once."""

    def group(self, *specs: Any) -> List[Dict[str, Any]]:
        # A list comprehension of one tool per (name, installed, upstream) spec.
        return [
            dict(
                tool(
                    name=name,
                    path="/usr/local/bin/" + name,
                    version=installed,
                    upstream_version=upstream,
                    upstream_source=cli_tools.DOWNLOAD_SOURCE_PREFIX + "AWSCLI",
                    currency=cli_tools.CURRENCY_BEHIND,
                )
            )
            for name, installed, upstream in specs
        ]

    def test_two_tools_on_the_same_figures_are_named_together(self) -> None:
        made = resolutions.grouped_cli_item(
            self.group(("aws", "2.44.3", "2.44.5"), ("aws_completer", "2.44.3", "2.44.5")),
            "/usr/local/bin/aws",
            "autopkg run local.install.AWSCLI",
        )
        self.assertEqual(made["name"], "aws and aws_completer 2.44.3 -> 2.44.5")
        self.assertEqual(
            made.get("detail"),
            "aws 2.44.3 -> 2.44.5, aws_completer 2.44.3 -> 2.44.5. "
            + resolutions.DOWNLOAD_STATED_ALL,
        )
        self.assertEqual(made.get("detail", "").count("stated by the package"), 1)
        self.assertNotIn("stated by", made["name"])
        self.assertEqual(
            (made["path"], made["command"]),
            ("/usr/local/bin/aws", "autopkg run local.install.AWSCLI"),
        )

    def test_three_tools_say_how_many_more(self) -> None:
        made = resolutions.grouped_cli_item(
            self.group(("a", "1.0", "1.1"), ("b", "1.0", "1.1"), ("c", "1.0", "1.1")), "/p", "x"
        )
        self.assertEqual(made["name"], "a and 2 more 1.0 -> 1.1")
        self.assertTrue(made.get("detail", "").startswith("a 1.0 -> 1.1, b 1.0 -> 1.1, c 1.0"))

    def test_differing_figures_name_the_first_and_count_the_rest(self) -> None:
        made = resolutions.grouped_cli_item(
            self.group(("aws", "2.44.3", "2.44.5"), ("aws_completer", "2.44.1", "2.44.5")),
            "/p",
            "x",
        )
        self.assertEqual(made["name"], "aws 2.44.3 -> 2.44.5 and 1 more")
        self.assertIn("aws_completer 2.44.1 -> 2.44.5", made.get("detail", ""))

    def test_a_mixed_source_states_the_note_per_tool(self) -> None:
        tools = self.group(("a", "1.0", "1.1"), ("b", "1.0", "1.1"))
        tools[1]["upstream_source"] = "check-output"
        made = resolutions.grouped_cli_item(tools, "/p", "x")
        self.assertEqual(
            made.get("detail"),
            "a 1.0 -> 1.1 (stated by the package its recipe downloads), b 1.0 -> 1.1",
        )


if __name__ == "__main__":
    unittest.main()
