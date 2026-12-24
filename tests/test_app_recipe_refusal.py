"""A standalone command-line tool is never matched to a recipe whose product is an app bundle.

`/usr/local/bin/xcodes`, the XcodesOrg command-line tool signed `com.xcodesorg.xcodes`, matched
`XcodesApp` by name, because that recipe's NAME is `Xcodes`: it was listed behind Xcodes.app's
version and offered the app's install. The recipes, the index and the tool are fixtures.
"""

import json
import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import cli_tools
import recipe_index
import resolutions
import typed_fixtures

REPO = "fixture-recipes"
APP_REQUIREMENT = (
    'anchor apple generic and identifier "com.xcodesorg.xcodesapp" and '
    "certificate leaf[subject.OU] = ZU6GR6B2FY"
)
TOOL_REQUIREMENT = (
    'anchor apple generic and identifier "com.xcodesorg.xcodes" and '
    "certificate leaf[subject.OU] = ZU6GR6B2FY"
)


def verifier(input_path: str, requirement: str) -> Dict[str, Any]:
    return {
        "Processor": recipe_index.SIGNATURE_PROCESSOR,
        "Arguments": {"input_path": input_path, "requirement": requirement},
    }


class AStandaloneToolRefusesAnAppsRecipe(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-app-recipe-")
        self.addCleanup(shutil.rmtree, self.root)
        self.index: Dict[str, Any] = {"identifiers": {}, "shortnames": {}}
        self.recipe(
            "XcodesApp",
            "download",
            "Xcodes",
            [verifier("%RECIPE_CACHE_DIR%/%NAME%/Xcodes.app", APP_REQUIREMENT)],
        )
        self.recipe("XcodesApp", "install", "Xcodes", [], parent="download")
        self.binary = os.path.join(self.root, "bin", "xcodes")
        os.makedirs(os.path.dirname(self.binary))
        with open(self.binary, "wb") as handle:
            handle.write(b"\xcf\xfa\xed\xfe")

    def recipe(
        self,
        base: str,
        recipe_type: str,
        name: str,
        process: List[Dict[str, Any]],
        parent: str = "",
    ) -> str:
        identifier = "com.github.fixture.{}.{}".format(recipe_type, base)
        relative = os.path.join(base, "{}.{}.recipe".format(base, recipe_type))
        path = os.path.join(self.root, recipe_index.RECIPE_REPO_PREFIX + REPO, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        recipe: Dict[str, Any] = {
            "Identifier": identifier,
            "Input": {"NAME": name},
            "Process": process,
        }
        if parent:
            recipe["ParentRecipe"] = "com.github.fixture.{}.{}".format(parent, base)
        with open(path, "wb") as handle:
            plistlib.dump(recipe, handle)
        self.index["identifiers"][identifier] = {
            "name": name,
            "path": relative,
            "repo": "autopkg/" + REPO,
            "parent": recipe.get("ParentRecipe", ""),
        }
        self.index["shortnames"].setdefault("{}.{}".format(base, recipe_type), []).append(
            identifier
        )
        return identifier

    def add_tool_recipes(self) -> None:
        # The pending upstream recipe: NAME `xcodes`, verifying the bare binary.
        self.recipe(
            "xcodes",
            "download",
            "xcodes",
            [verifier("%RECIPE_CACHE_DIR%/%NAME%/xcodes", TOOL_REQUIREMENT)],
        )
        self.recipe("xcodes", "install", "xcodes", [], parent="download")

    def matched(self, **overrides: Any) -> cli_tools.CliTool:
        """The tool as inventory leaves it after annotate_recipe, before the refusal pass."""
        fields: Dict[str, Any] = dict(
            name="xcodes",
            path=self.binary,
            version="2.2.1",
            version_source="pkg-receipt",
            receipt_package="com.xcodesorg.xcodes",
            signing="ZU6GR6B2FY",
        )
        fields.update(overrides)
        tool = typed_fixtures.cli_tool(**fields)
        cli_tools.annotate_recipe(tool, self.lookup())
        return tool

    def lookup(self) -> Dict[str, Dict[str, List[Any]]]:
        return recipe_index.build_lookup(self.index, [REPO])  # type: ignore[return-value]

    def refuse(self, tool: cli_tools.CliTool, identifiers: Dict[str, str]) -> None:
        cli_tools.refuse_app_recipes([tool], self.lookup(), self.index, self.root, identifiers)

    def test_the_chain_states_the_app_and_its_identifier(self) -> None:
        product = recipe_index.verified_product(
            "com.github.fixture.install.XcodesApp", self.index, self.root
        )
        self.assertEqual(product["items"], ["Xcodes.app"])
        self.assertEqual(product["identifiers"], ["com.xcodesorg.xcodesapp"])
        self.assertTrue(product["app_bundle"])
        self.assertEqual(product["gap"], "")

    def test_the_tool_is_not_matched_to_the_apps_recipe(self) -> None:
        tool = self.matched()
        self.assertEqual((tool["recipe"], tool["recipe_match"]), ("XcodesApp", "name"))
        self.refuse(tool, {self.binary: "com.xcodesorg.xcodes"})
        self.assertEqual((tool["recipe"], tool["install_recipe"]), ("", ""))
        self.assertEqual((tool["installable_types"], tool["recipe_available"]), ([], False))
        self.assertIn("`XcodesApp` recipe installs Xcodes.app", tool["recipe_note"])
        self.assertIn("com.xcodesorg.xcodesapp", tool["recipe_note"])
        self.assertEqual(cli_tools.download_check_argv(tool, "/usr/local/bin/autopkg", ""), [])

    def test_a_refused_tool_gets_no_row_and_no_command(self) -> None:
        tool = self.matched(currency=cli_tools.CURRENCY_UNKNOWN)
        self.refuse(tool, {self.binary: "com.xcodesorg.xcodes"})
        status = os.path.join(self.root, "status.json")
        with open(os.path.join(self.root, cli_tools.INVENTORY_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": cli_tools.INVENTORY_SCHEMA,
                    # The install directory ahead of the tool's, so an install would take effect.
                    "search_path": ["/usr/local/bin", os.path.dirname(self.binary)],
                    "tools": [tool],
                },
                handle,
            )
        with (
            unittest.mock.patch.object(resolutions, "resolvable_override_stems", return_value={}),
            unittest.mock.patch.object(resolutions, "read_autopkg_preferences", return_value={}),
        ):
            rows = resolutions.resolve_cli_tools(status)
        # A generator over every item's command on every row the inventory produced.
        commands = [str(item.get("command", "")) for row in rows for item in row["items"]]
        self.assertFalse(any("Xcodes" in command for command in commands), commands)

    def test_with_both_recipes_the_tool_gets_its_own(self) -> None:
        self.add_tool_recipes()
        lookup = self.lookup()
        # Put the app's recipe first in every type, so the choice cannot ride on the sort order.
        for options in lookup["xcodes"].values():
            options.sort(key=lambda option: option["shortname"] != "XcodesApp")
        tool = typed_fixtures.cli_tool(
            name="xcodes",
            path=self.binary,
            version="2.2.1",
            receipt_package="com.xcodesorg.xcodes",
        )
        cli_tools.annotate_recipe(tool, lookup)
        self.assertEqual(tool["recipe"], "XcodesApp", "the fixture starts on the wrong recipe")
        cli_tools.refuse_app_recipes([tool], lookup, self.index, self.root, {})
        self.assertEqual((tool["recipe"], tool["install_recipe"]), ("xcodes", "xcodes"))
        self.assertEqual(tool["installable_types"], ["install"])
        self.assertEqual(tool["recipe_note"], "")

    def test_the_tools_own_recipe_outranks_an_unread_one_listed_first(self) -> None:
        self.add_tool_recipes()
        # A third recipe called xcodes whose chain is not on disk: kept, since nothing was read.
        unread = self.recipe("XcodesTool", "download", "xcodes", [])
        os.remove(
            os.path.join(
                self.root,
                recipe_index.RECIPE_REPO_PREFIX + REPO,
                "XcodesTool",
                "XcodesTool.download.recipe",
            )
        )
        lookup = self.lookup()
        lookup["xcodes"]["download"].sort(key=lambda option: option["identifier"] != unread)
        tool = typed_fixtures.cli_tool(
            name="xcodes", path=self.binary, receipt_package="com.xcodesorg.xcodes"
        )
        cli_tools.annotate_recipe(tool, lookup)
        self.assertEqual(tool["recipe"], "XcodesTool", "the fixture starts on the unread recipe")
        cli_tools.refuse_app_recipes([tool], lookup, self.index, self.root, {})
        self.assertEqual(tool["recipe"], "xcodes")

    def test_a_signing_identifier_alone_picks_the_tools_recipe(self) -> None:
        self.add_tool_recipes()
        lookup = self.lookup()
        for options in lookup["xcodes"].values():
            options.sort(key=lambda option: option["shortname"] != "XcodesApp")
        tool = typed_fixtures.cli_tool(name="xcodes", path=self.binary)
        cli_tools.annotate_recipe(tool, lookup)
        cli_tools.refuse_app_recipes(
            [tool], lookup, self.index, self.root, {self.binary: "com.xcodesorg.xcodes"}
        )
        self.assertEqual(tool["recipe"], "xcodes")

    def test_an_identity_the_app_recipe_names_keeps_it(self) -> None:
        tool = self.matched(receipt_package="")
        self.refuse(tool, {self.binary: "com.xcodesorg.xcodesapp"})
        self.assertEqual(tool["recipe"], "XcodesApp")

    def test_a_chain_that_cannot_be_read_refuses_nothing(self) -> None:
        tool = self.matched()
        shutil.rmtree(os.path.join(self.root, recipe_index.RECIPE_REPO_PREFIX + REPO))
        self.refuse(tool, {self.binary: "com.xcodesorg.xcodes"})
        self.assertEqual(tool["recipe"], "XcodesApp")

    def test_a_tool_inside_an_app_bundle_is_the_other_refusals(self) -> None:
        # `ksdiff` in Kaleidoscope.app keeps Kaleidoscope's recipe, which verifies that app.
        self.recipe(
            "Kaleidoscope",
            "download",
            "Kaleidoscope",
            [verifier("%pathname%/Kaleidoscope.app", 'identifier "app.kaleidoscope.v4"')],
        )
        inside = os.path.join(self.root, "Kaleidoscope.app", "Contents", "Resources", "ksdiff")
        os.makedirs(os.path.dirname(inside))
        with open(inside, "wb") as handle:
            handle.write(b"\xcf\xfa\xed\xfe")
        tool = typed_fixtures.cli_tool(name="ksdiff", path=inside)
        cli_tools.annotate_recipe(tool, self.lookup())
        self.refuse(tool, {inside: "com.blackpixel.kaleidoscope.ksdiff"})
        self.assertEqual((tool["recipe"], tool["recipe_match"]), ("Kaleidoscope", "alias"))

    def test_without_an_index_nothing_is_asked(self) -> None:
        tool = self.matched()
        cli_tools.refuse_app_recipes([tool], self.lookup(), {}, "", {})
        self.assertEqual(tool["recipe"], "XcodesApp")


if __name__ == "__main__":
    unittest.main()
