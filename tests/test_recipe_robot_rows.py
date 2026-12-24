"""An app with no usable `.install`, or no recipe, is handed to Recipe Robot rather than searched.

Authoring a recipe is remediation, so the window hands over the tool built for it and writes
nothing. Every recipe map, app bundle and Recipe Robot install here is a fixture in a temp dir.
"""

import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import artifacts
import resolution_model
import resolutions
import self_updaters

# Count-free: "1 app has recipes ..." and "2 apps have recipes ..." are the same row.
NO_INSTALL_TITLE = "recipes but no usable .install"
NO_RECIPE_TITLE = "matched no recipe in the org"


class RecipeRobotCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-robot-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.map_path = os.path.join(self.support, "autopkg-recipe-map.json")
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.support, "status.json"),
            "autopkg": {"recipe_map_path": self.map_path},
        }

    def app(self, name: str) -> str:
        path = os.path.join(self.root, "Applications", name + ".app")
        os.makedirs(os.path.join(path, "Contents"), exist_ok=True)
        return path

    def write_map(self, entries: List[Dict[str, Any]]) -> None:
        with open(self.map_path, "w") as handle:
            json.dump({"entries": entries}, handle)

    def rows(self, cli: str) -> Dict[str, resolution_model.Resolution]:
        with unittest.mock.patch.object(resolutions, "recipe_robot_cli", return_value=cli):
            found = resolutions.resolve_autopkg_overrides(self.config)
        # A dict comprehension keying each row by which of the two it is.
        return {
            title: row
            for row in found
            for title in (NO_INSTALL_TITLE, NO_RECIPE_TITLE)
            if title in row["title"]
        }

    def no_install(self, path: str) -> Dict[str, Any]:
        return {
            "app": os.path.basename(path)[:-4],
            "path": path,
            "state": "no_install_recipe",
            "download_repo": "example-recipes",
            "available_types": ["download", "pkg"],
        }

    def no_recipe(self, path: str) -> Dict[str, Any]:
        return {
            "app": os.path.basename(path)[:-4],
            "path": path,
            "state": "no_recipe",
            "bundle_id": "com.example.widget",
        }


class Commands(RecipeRobotCase):
    def test_a_missing_install_hands_over_recipe_robot_ignoring_the_existing_recipes(self) -> None:
        path = self.app("Some App")
        self.write_map([self.no_install(path)])
        row = self.rows("/usr/local/bin/recipe-robot")[NO_INSTALL_TITLE]
        self.assertEqual(
            row["items"][0]["command"],
            "/usr/local/bin/recipe-robot --ignore-existing '{}'".format(path),
        )
        self.assertFalse(row["blocks_light"])
        self.assertEqual(row["items"][0]["path"], path, "the Where column is the app")
        self.assertIn("example-recipes", row["items"][0]["name"])
        self.assertIn("contribute it upstream", row["command_note"])
        self.assertIn("make-override", row["command_note"])

    def test_no_recipe_lets_recipe_robot_search_first(self) -> None:
        path = self.app("Widget")
        self.write_map([self.no_recipe(path)])
        row = self.rows("/usr/local/bin/recipe-robot")[NO_RECIPE_TITLE]
        self.assertEqual(row["items"][0]["command"], "/usr/local/bin/recipe-robot " + path)
        self.assertFalse(row["blocks_light"])

    def test_a_bundled_cli_path_with_spaces_is_quoted(self) -> None:
        path = self.app("Widget")
        self.write_map([self.no_install(path)])
        cli = "/Applications/Recipe Robot.app/Contents/Resources/scripts/recipe-robot"
        row = self.rows(cli)[NO_INSTALL_TITLE]
        self.assertEqual(row["items"][0]["command"], "'{}' --ignore-existing {}".format(cli, path))

    def test_absent_recipe_robot_opens_its_releases_and_says_so(self) -> None:
        path = self.app("Widget")
        self.write_map([self.no_install(path), self.no_recipe(self.app("Gadget"))])
        rows = self.rows("")
        for title in (NO_INSTALL_TITLE, NO_RECIPE_TITLE):
            self.assertEqual(
                rows[title]["items"][0]["command"],
                "open " + resolutions.RECIPE_ROBOT_RELEASES,
            )
            self.assertIn("not installed here", rows[title]["command_note"])

    def test_no_item_still_hands_over_autopkg_search(self) -> None:
        self.write_map([self.no_install(self.app("Widget")), self.no_recipe(self.app("Gadget"))])
        for cli in ("", "/usr/local/bin/recipe-robot"):
            for row in self.rows(cli).values():
                for entry in row["items"]:
                    self.assertNotIn("autopkg search", entry["command"])

    def test_an_app_that_updates_itself_points_at_self_updating_instead(self) -> None:
        path = self.app("Cursor")
        self.write_map([self.no_install(path)])
        artifacts.publish(
            self_updaters.records_path(self.config["status_path"]),
            self_updaters.RECORDS_SCHEMA,
            {"apps": [{"path": path, "app": "Cursor"}]},
        )
        entry = self.rows("/usr/local/bin/recipe-robot")[NO_INSTALL_TITLE]["items"][0]
        self.assertIn("see Self-updating", entry["name"])
        self.assertEqual(entry["command"], "")


class ItemsAreWhereTheAppIs(RecipeRobotCase):
    """`item.path` is a location: the window reveals it. A recipe, a repo or a bundle id is not."""

    def test_every_autopkg_map_row_names_the_app_bundle(self) -> None:
        paths = {state: self.app(state.title()) for state in ("needs_override", "no_install")}
        widget = self.app("Widget")
        owned = self.no_install(paths["no_install"])
        orphan = dict(self.no_install(self.app("Orphan")), download_repo="")
        override = {
            "app": "Needs_Override",
            "path": paths["needs_override"],
            "state": "needs_override",
            "recipe": "NeedsOverride",
        }
        self.write_map([override, owned, orphan, self.no_recipe(widget)])
        with (
            unittest.mock.patch.object(resolutions, "override_made_for", return_value=False),
            unittest.mock.patch.object(resolutions, "recipe_robot_cli", return_value=""),
        ):
            found = resolutions.resolve_autopkg_overrides(self.config)
        items = {entry["path"]: entry["name"] for row in found for entry in row["items"]}
        self.assertEqual(
            sorted(items),
            sorted([paths["needs_override"], paths["no_install"], orphan["path"], widget]),
        )
        commands = {entry["path"]: entry["command"] for row in found for entry in row["items"]}
        self.assertIn("NeedsOverride", commands[paths["needs_override"]])
        self.assertIn("example-recipes", items[paths["no_install"]])
        self.assertIn("no .download owner", items[orphan["path"]])
        self.assertIn("com.example.widget", items[widget])


class Detection(unittest.TestCase):
    """Found on disk, never run: the bundled script's path is what gets handed over."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-robot-app-")
        self.addCleanup(shutil.rmtree, self.root)

    def bundle(self, executable: bool) -> str:
        app = os.path.join(self.root, "Recipe Robot.app")
        script = os.path.join(app, resolutions.RECIPE_ROBOT_BUNDLED_CLI)
        os.makedirs(os.path.dirname(script))
        with open(script, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(script, 0o755 if executable else 0o644)
        return app

    def detect(self, apps: List[str]) -> str:
        with (
            unittest.mock.patch.object(resolutions, "RECIPE_ROBOT_APP_PATHS", tuple(apps)),
            unittest.mock.patch.object(resolutions, "RECIPE_ROBOT_EXTRA_PATH", ()),
            unittest.mock.patch.dict(os.environ, {"PATH": self.root}),
        ):
            return resolutions.recipe_robot_cli()

    def test_the_app_bundles_cli_is_found(self) -> None:
        app = self.bundle(executable=True)
        self.assertEqual(
            self.detect([app]), os.path.join(app, resolutions.RECIPE_ROBOT_BUNDLED_CLI)
        )

    def test_a_cli_on_path_wins(self) -> None:
        on_path = os.path.join(self.root, resolutions.RECIPE_ROBOT_CLI)
        with open(on_path, "w") as handle:
            handle.write("#!/bin/sh\n")
        os.chmod(on_path, 0o755)
        self.assertEqual(self.detect([self.bundle(executable=True)]), on_path)

    def test_nothing_installed_is_empty(self) -> None:
        self.assertEqual(self.detect([os.path.join(self.root, "absent.app")]), "")

    def test_a_script_that_cannot_execute_is_not_installed(self) -> None:
        self.assertEqual(self.detect([self.bundle(executable=False)]), "")


if __name__ == "__main__":
    unittest.main()
