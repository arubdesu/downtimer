"""A recipe is accepted for what it installs, not for its name.

`PyCharm.install` was reached by name from `~/Applications/PyCharm.app` and copies `PyCharm CE.app`
into /Applications. Running it adds a second app and leaves the installed one as it was, yet the
entry said `needs_override` and blocked light 3 as one command away. Every recipe, override and
bundle here is a fixture under a temp directory; nothing reads the machine's own AutoPkg setup.
"""

import contextlib
import io
import json
import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import app_provenance
import app_usage
import checks_autopkg
import cli_tools
import dependencies
import host_guard
import jetbrains_toolbox
import munki_managed
import osquery_client
import recipe_approvals
import recipe_index
import resolution_model
import resolutions
from test_executable_absence import make_bundle, managed_index, provenance_index, usage_index
from test_plist_read_errors import TRUNCATED_XML

REPO = "fixture-recipes"
CHECKOUT = recipe_index.RECIPE_REPO_PREFIX + REPO
DOWNLOAD_ID = "com.example.download.Thing"
INSTALL_ID = "com.example.install.Thing"


def copy_step(destination: str, source: str, renamed: str = "") -> Dict[str, Any]:
    item = {"source_item": source, "destination_path": destination}
    if renamed:
        item["destination_item"] = renamed
    return {
        "Processor": recipe_index.DMG_INSTALL_PROCESSOR,
        "Arguments": {"dmg_path": "%pathname%", "items_to_copy": [item]},
    }


PKG_STEP = {"Processor": recipe_index.PKG_INSTALL_PROCESSOR, "Arguments": {"pkg_path": "%pkg%"}}


class Fixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-install-target-")
        self.addCleanup(shutil.rmtree, self.root)
        self.repos = os.path.join(self.root, "RecipeRepos")
        self.apps = os.path.join(self.root, "Applications")
        self.home = os.path.join(self.root, "home")
        self.user_apps = os.path.join(self.home, "Applications")
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        for directory in (self.repos, self.apps, self.user_apps, self.overrides):
            os.makedirs(directory)
        self.index: Dict[str, Any] = {"identifiers": {}, "shortnames": {}}

    def recipe(
        self,
        filename: str,
        identifier: str,
        process: Optional[List[Dict[str, Any]]] = None,
        parent: str = "",
        inputs: Optional[Dict[str, Any]] = None,
        indexed: bool = True,
    ) -> str:
        """A plist recipe in the fixture repo, listed in the fixture index unless `indexed` is
        False - the real index omits some parents that are on disk."""
        contents: Dict[str, Any] = {
            "Identifier": identifier,
            "Input": inputs or {},
            "Process": process or [],
        }
        if parent:
            contents["ParentRecipe"] = parent
        path = os.path.join(self.repos, CHECKOUT, "Thing", filename)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            plistlib.dump(contents, handle)
        if indexed:
            self.index_entry(identifier, filename)
        return path

    def install(self, process: List[Dict[str, Any]], **fields: Any) -> str:
        """The `.install` under test, which every case names the same."""
        return self.recipe("Thing.install.recipe", INSTALL_ID, process, **fields)

    def index_entry(self, identifier: str, filename: str) -> None:
        self.index["identifiers"][identifier] = {
            "name": "Thing",
            "path": "Thing/" + filename,
            "repo": "autopkg/" + REPO,
        }

    def override(self, inputs: Dict[str, Any], parent: str = INSTALL_ID) -> str:
        path = os.path.join(self.overrides, "Thing.install.recipe")
        with open(path, "wb") as handle:
            plistlib.dump(
                {"Identifier": "local.install.Thing", "Input": inputs, "ParentRecipe": parent},
                handle,
            )
        return path

    def target(self, app_path: str, override_path: str = "") -> List[str]:
        verdict, note = recipe_index.install_target(
            INSTALL_ID, self.index, self.repos, app_path, override_path
        )
        return [verdict, note]

    def run_light(self, entries: List[checks_autopkg.MapEntry], map_path: str) -> Dict[str, Any]:
        """Light 3 over `entries`, every read of the Mac answered by a fixture."""
        config: Dict[str, Any] = {"autopkg": {"scope_check": False, "recipe_map_path": map_path}}
        patches = [
            unittest.mock.patch.object(dependencies, "verify_for_light", return_value=([], [])),
            unittest.mock.patch.object(
                resolution_model, "reachable_override_dirs", return_value=([], [])
            ),
            unittest.mock.patch.object(
                recipe_index, "load_index", return_value=({}, "fixture", None)
            ),
            unittest.mock.patch.object(checks_autopkg, "configured_repos", return_value=[]),
            unittest.mock.patch.object(recipe_index, "build_lookup", return_value={}),
            unittest.mock.patch.object(checks_autopkg, "scan_installed_apps", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg.pkg_receipts,
                "read_receipts",
                return_value=([], "fixture receipts", ""),
            ),
            unittest.mock.patch.object(
                checks_autopkg, "open_shared_session", return_value=(None, "", "fixture session")
            ),
            unittest.mock.patch.object(app_usage, "load_usage", return_value=usage_index()),
            unittest.mock.patch.object(munki_managed, "load_managed", return_value=managed_index()),
            unittest.mock.patch.object(osquery_client, "close_session"),
            unittest.mock.patch.object(
                app_provenance, "load_provenance", return_value=provenance_index([])
            ),
            unittest.mock.patch.object(
                checks_autopkg, "survey_cli_tools", return_value=([], [], 0.0)
            ),
            unittest.mock.patch.object(cli_tools, "publish"),
            unittest.mock.patch.object(resolution_model, "index_override_stems", return_value={}),
            unittest.mock.patch.object(checks_autopkg, "refresh_map_entries", return_value=entries),
            # Light 3 reads Toolbox's state.json from its fixed home path, so without this the
            # light ran over whatever JetBrains IDEs this Mac has in ~/Applications.
            unittest.mock.patch.object(
                jetbrains_toolbox,
                "load_state",
                return_value=jetbrains_toolbox.load_state(os.path.join(self.root, "no-toolbox")),
            ),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return dict(checks_autopkg.check_autopkg(config, bootstrap=False))


class WhatTheStepCopies(Fixtures):
    def test_an_install_from_dmg_landing_on_the_bundle_is_verified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.recipe("Thing.download.recipe", DOWNLOAD_ID)
        self.install([copy_step(self.apps + "/", "Thing.app")], parent=DOWNLOAD_ID)
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_VERIFIED, note)
        self.assertIn("Thing.app into " + self.apps, note)

    def test_a_different_bundle_name_is_a_mismatch_even_with_the_parent_missing(self) -> None:
        # The PyCharm shape exactly: CE copied into the same directory, and a parent that is in
        # neither the index nor the recipe's own directory.
        app = make_bundle(self.apps, "PyCharm", {"CFBundleExecutable": "pycharm"}, "pycharm")
        self.install(
            [copy_step(self.apps + "/", "PyCharm CE.app")],
            parent="com.elsewhere.download.pycharmce",
            inputs={"Name": "PyCharm CE"},
        )
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_MISMATCH, note)
        self.assertIn("PyCharm CE.app into " + self.apps, note)
        self.assertIn("not PyCharm.app", note)
        self.assertTrue(note.endswith(": a different bundle name"), note)

    def test_the_real_pycharm_case_names_both_differences(self) -> None:
        app = make_bundle(self.user_apps, "PyCharm", {"CFBundleExecutable": "pycharm"}, "pycharm")
        self.install(
            [copy_step("/Applications/", "PyCharm CE.app")],
            parent="com.elsewhere.download.pycharmce",
        )
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_MISMATCH, note)
        expected = "copies PyCharm CE.app into /Applications, not PyCharm.app into "
        self.assertIn(expected + self.user_apps, note)
        self.assertTrue(note.endswith("a different bundle name and a different location"), note)

    def test_a_system_destination_against_a_user_bundle_is_a_location_mismatch(self) -> None:
        make_bundle(self.user_apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step("/Applications/", "Thing.app")])
        # The bundle as `~` spells it, with HOME pointed at the fixture, so the comparison is
        # made against the expanded path rather than the literal tilde.
        with unittest.mock.patch.dict(os.environ, {"HOME": self.home}):
            verdict, note = self.target("~/Applications/Thing.app/")
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_MISMATCH, note)
        self.assertTrue(note.endswith(": a different location"), note)

    def test_a_trailing_slash_and_a_link_to_the_directory_still_verify(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        linked = os.path.join(self.root, "linked-apps")
        os.symlink(self.apps, linked)
        self.install([copy_step(linked + "/", "Thing.app")])
        self.assertEqual(self.target(app)[0], recipe_index.INSTALL_TARGET_VERIFIED)

    def test_destination_item_renames_the_copy(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step(self.apps, "Thing Installer.app", renamed="Thing.app")])
        self.assertEqual(self.target(app)[0], recipe_index.INSTALL_TARGET_VERIFIED)


class VariablesAndOverrides(Fixtures):
    def test_a_destination_variable_is_resolved_from_the_parents_input(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.recipe("Thing.download.recipe", DOWNLOAD_ID, inputs={"APP_DESTINATION": self.apps})
        self.install(
            [copy_step("%APP_DESTINATION%", "%NAME%.app")],
            parent=DOWNLOAD_ID,
            inputs={"NAME": "%PRODUCT%", "PRODUCT": "Thing"},
        )
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_VERIFIED, note)

    def test_an_overrides_input_wins_over_the_recipes(self) -> None:
        app = make_bundle(self.user_apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install(
            [copy_step("%APP_DESTINATION%", "Thing.app")],
            inputs={"APP_DESTINATION": "/Applications"},
        )
        self.assertEqual(self.target(app)[0], recipe_index.INSTALL_TARGET_MISMATCH)
        override = self.override({"APP_DESTINATION": self.user_apps})
        verdict, note = self.target(app, override)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_VERIFIED, note)

    def test_a_variable_no_input_sets_is_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step("%INSTALL_DESTINATION%", "Thing.app")])
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("%INSTALL_DESTINATION%", note)

    def test_an_unreadable_override_leaves_a_variable_target_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install(
            [copy_step("%APP_DESTINATION%", "Thing.app")], inputs={"APP_DESTINATION": self.apps}
        )
        override = os.path.join(self.overrides, "Thing.install.recipe.yaml")
        with open(override, "w") as handle:
            handle.write("Input:\n  APP_DESTINATION: /elsewhere\n")
        verdict, note = self.target(app, override)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED, note)
        self.assertIn("Thing.install.recipe.yaml was not read", note)

    def test_an_unreadable_override_cannot_move_a_literal_target(self) -> None:
        app = make_bundle(self.user_apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step("/Applications", "Thing.app")])
        override = os.path.join(self.overrides, "Thing.install.recipe.yaml")
        with open(override, "w") as handle:
            handle.write("Input: {}\n")
        self.assertEqual(self.target(app, override)[0], recipe_index.INSTALL_TARGET_MISMATCH)


class NothingVerifiedIsNotVerified(Fixtures):
    def test_a_pkg_installer_is_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([PKG_STEP])
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("pkg", note)

    def test_a_yaml_recipe_is_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        path = os.path.join(self.repos, CHECKOUT, "Thing", "Thing.install.recipe.yaml")
        os.makedirs(os.path.dirname(path))
        with open(path, "w") as handle:
            handle.write("Identifier: {}\nProcess: []\n".format(INSTALL_ID))
        self.index_entry(INSTALL_ID, "Thing.install.recipe.yaml")
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("YAML", note)

    def test_a_missing_parent_holding_the_install_step_is_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([], parent="com.elsewhere.pkg.Thing")
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("com.elsewhere.pkg.Thing", note)

    def test_a_torn_recipe_file_is_unverified_rather_than_raised(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        path = os.path.join(self.repos, CHECKOUT, "Thing", "Thing.install.recipe")
        os.makedirs(os.path.dirname(path))
        with open(path, "wb") as handle:
            handle.write(TRUNCATED_XML)
        self.index_entry(INSTALL_ID, "Thing.install.recipe")
        self.assertEqual(self.target(app)[0], recipe_index.INSTALL_TARGET_UNVERIFIED)

    def test_a_recipe_not_on_disk_is_unverified(self) -> None:
        app = make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.index_entry(INSTALL_ID, "Thing.install.recipe")
        verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("not on disk", note)

    def test_a_relative_destination_is_unverified_because_autopkginstalld_refuses_it(self) -> None:
        app = make_bundle(self.user_apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step("~/Applications", "Thing.app")])
        with unittest.mock.patch.dict(os.environ, {"HOME": self.home}):
            verdict, note = self.target(app)
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED, note)
        self.assertIn("not absolute", note)


class WhatEachVerdictDoes(Fixtures):
    """Through refresh_map_entries, bootstrap and the resolver, which are the three consumers."""

    def option(self) -> recipe_index.RecipeOption:
        return {
            "identifier": INSTALL_ID,
            "shortname": "Thing",
            "recipe_type": "install",
            "repo": REPO,
            "repo_configured": True,
        }

    def classify(self, override_stems: Optional[Dict[str, Any]] = None) -> checks_autopkg.MapEntry:
        installed = checks_autopkg.scan_installed_apps([self.apps, self.user_apps])
        entries = checks_autopkg.refresh_map_entries(
            installed,
            {"thing": {"install": [self.option()]}},
            {},
            override_stems or {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            self.index,
            self.repos,
        )
        self.assertEqual(len(entries), 1)
        return entries[0]

    def mismatched(self) -> checks_autopkg.MapEntry:
        make_bundle(self.user_apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step("/Applications/", "Thing CE.app")])
        return self.classify()

    def test_verified_behaves_as_before(self) -> None:
        make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step(self.apps, "Thing.app")])
        entry = self.classify()
        self.assertEqual(entry["state"], checks_autopkg.STATE_NEEDS_OVERRIDE)
        self.assertEqual(entry["recipe"], "Thing.install")
        self.assertIs(entry["approved"], True)
        self.assertEqual(entry["install_target"], recipe_index.INSTALL_TARGET_VERIFIED)
        override = self.override({})
        entry = self.classify({"thinginstall": (override, "local.install.Thing")})
        self.assertEqual(entry["state"], checks_autopkg.STATE_READY)
        self.assertEqual(entry["install_target"], recipe_index.INSTALL_TARGET_VERIFIED)

    def test_a_mismatched_option_is_passed_over_for_one_that_installs_the_bundle(self) -> None:
        make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([copy_step(self.apps, "Thing CE.app")])
        self.recipe(
            "Other.install.recipe", "com.example.install.Other", [copy_step(self.apps, "Thing.app")]
        )
        other = self.option()
        other["identifier"] = "com.example.install.Other"
        other["shortname"] = "Other"
        installed = checks_autopkg.scan_installed_apps([self.apps])
        entry = checks_autopkg.refresh_map_entries(
            installed,
            {"thing": {"install": [self.option(), other]}},
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            self.index,
            self.repos,
        )[0]
        self.assertEqual(entry["recipe"], "Other.install")
        self.assertEqual(entry["state"], checks_autopkg.STATE_NEEDS_OVERRIDE)
        passed_over = "passed over: Thing.install copies Thing CE.app"
        self.assertIn(passed_over, entry["install_target_note"])

    def test_unverified_keeps_todays_state_and_says_so(self) -> None:
        make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([PKG_STEP])
        entry = self.classify()
        self.assertEqual(entry["state"], checks_autopkg.STATE_NEEDS_OVERRIDE)
        self.assertEqual(entry["install_target"], recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertTrue(entry["install_target_note"].startswith("Thing.install was not checked"))

    def test_a_mismatch_names_no_recipe_and_says_what_it_would_install(self) -> None:
        entry = self.mismatched()
        self.assertEqual(entry["state"], checks_autopkg.STATE_NO_INSTALL_RECIPE)
        self.assertEqual(entry["install_target"], recipe_index.INSTALL_TARGET_MISMATCH)
        self.assertEqual(entry["recipe"], "")
        self.assertIsNone(entry["approved"])
        self.assertIn("Thing.install copies Thing CE.app into /Applications", entry["recipe_note"])
        self.assertIn("a different bundle name and a different location", entry["recipe_note"])

    def test_a_mismatch_is_never_bootstrapped_whatever_approved_says(self) -> None:
        entry = self.mismatched()
        entry["approved"] = True
        with unittest.mock.patch.object(checks_autopkg.dtcommon, "run") as run:
            with unittest.mock.patch.object(dependencies, "resolve_path", return_value="autopkg"):
                created, _ = checks_autopkg.bootstrap_overrides([entry], [self.overrides], {})
        self.assertEqual(created, 0)
        run.assert_not_called()

    def test_a_mismatch_never_blocks_the_light_as_closable_work(self) -> None:
        entry = self.mismatched()
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        light = self.run_light([entry], map_path)
        reasons = [failure["reason"] for failure in light["failures"]]
        self.assertNotIn("apps_not_ready", reasons)
        rows = self.resolve(map_path)
        self.assertEqual([row["category"] for row in rows], ["autopkg-recipes"])
        self.assertFalse(rows[0]["blocks_light"])
        self.assertIn("Thing CE.app", rows[0]["detail"])
        commands = [entry_item["command"] for entry_item in rows[0]["items"]] + [rows[0]["command"]]
        self.assertFalse([command for command in commands if "make-override" in command])

    def test_the_window_row_says_an_unverified_target_was_not_checked(self) -> None:
        make_bundle(self.apps, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        self.install([PKG_STEP])
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        os.makedirs(os.path.dirname(map_path))
        checks_autopkg.write_recipe_map(map_path, [self.classify()], {})
        rows = self.resolve(map_path)
        override_rows = [row for row in rows if row["category"] == "autopkg-overrides"]
        self.assertEqual(len(override_rows), 1)
        self.assertIn("What the recipe installs is unverified for 1", override_rows[0]["detail"])

    def resolve(self, map_path: str) -> List[resolution_model.Resolution]:
        """The window's rows for the map, with autopkg's preference domain from the fixture."""
        with unittest.mock.patch.object(
            resolution_model.dtcommon,
            "read_user_domain",
            host_guard.preference_reader(
                {
                    resolution_model.AUTOPKG_PREFERENCES_DOMAIN: {
                        "RECIPE_OVERRIDE_DIRS": [self.overrides]
                    }
                }
            ),
        ):
            return resolutions.resolve_autopkg_overrides({"autopkg": {"recipe_map_path": map_path}})


class EveryConsumerAccountsForTheStates(unittest.TestCase):
    def test_resolutions_declares_every_state_checks_autopkg_can_write(self) -> None:
        written = {
            value
            for name, value in vars(checks_autopkg).items()
            if name.startswith("STATE_") and isinstance(value, str)
        }
        declared = (
            set(resolutions.MAP_STATES_REPORTED)
            | set(resolutions.MAP_STATES_CHECKED_ELSEWHERE)
            | set(resolutions.MAP_STATES_UNREPORTED)
            | {row[0] for row in resolutions.VERIFIED_APP_STATES}
        )
        self.assertEqual(sorted(written - declared), [], "a map state no window row accounts for")
        self.assertEqual(sorted(declared - written), [], "a declared state the light never writes")


class OnlyAnInstallRecipeIsMatched(unittest.TestCase):
    """The `no_install_recipe` row says `.pkg` or `.munki` recipes leave an `.install` to author.

    That holds only while classification asks for `install` and nothing else. The control adds
    an `.install` to the same lookup, so the first test is measuring the type and not a lookup
    that matches nothing.
    """

    def classify(self, kinds: List[str]) -> checks_autopkg.MapEntry:
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        make_bundle(root, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        # One option per recipe type, keyed by type, as recipe_index builds the lookup.
        options: Dict[str, List[recipe_index.RecipeOption]] = {
            kind: [
                {
                    "identifier": "com.example.{}.Thing".format(kind),
                    "shortname": "Thing",
                    "recipe_type": kind,
                    "repo": REPO,
                    "repo_configured": True,
                }
            ]
            for kind in kinds
        }
        installed = checks_autopkg.scan_installed_apps([root])
        entries = checks_autopkg.refresh_map_entries(
            installed,
            {"thing": options},
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            {},
            "",
        )
        return entries[0]

    def test_pkg_and_munki_recipes_leave_the_app_without_one(self) -> None:
        entry = self.classify(["download", "pkg", "munki"])
        self.assertEqual(entry["state"], checks_autopkg.STATE_NO_INSTALL_RECIPE)
        self.assertEqual(entry["recipe"], "")

    def test_the_same_lookup_with_an_install_reaches_it(self) -> None:
        entry = self.classify(["download", "pkg", "munki", "install"])
        self.assertEqual(entry["state"], checks_autopkg.STATE_NEEDS_OVERRIDE)
        self.assertEqual(entry["recipe"], "Thing.install")


class AnApprovalSurvivesTheRefresh(unittest.TestCase):
    """`approved` is the operator's verdict on one recipe for one app, read from the approvals
    file. A veto read back and reset to true makes `--bootstrap` create the override they
    refused."""

    def refreshed(self, written: Optional[bool], shortname: str = "Thing") -> Optional[bool]:
        root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        make_bundle(root, "Thing", {"CFBundleExecutable": "thing"}, "thing")
        installed = checks_autopkg.scan_installed_apps([root])
        option: recipe_index.RecipeOption = {
            "identifier": INSTALL_ID,
            "shortname": shortname,
            "recipe_type": "install",
            "repo": REPO,
            "repo_configured": True,
        }

        def refresh(answers: Dict[str, bool]) -> List[checks_autopkg.MapEntry]:
            return checks_autopkg.refresh_map_entries(
                installed,
                {"thing": {"install": [option]}},
                answers,
                {},
                usage_index(),
                managed_index(),
                provenance_index([]),
                set(),
                {},
                "",
            )

        map_path = os.path.join(root, "autopkg-recipe-map.json")
        recipe = refresh({})[0]["recipe"]
        approvals = [{"app": "Thing", "recipe": recipe, "approved": written}]
        with open(recipe_approvals.approvals_path(map_path), "w") as handle:
            json.dump({"schema": recipe_approvals.APPROVALS_SCHEMA, "approvals": approvals}, handle)
        # The match moves between the two runs when the shortname does.
        option["shortname"] = "Thing"
        answers = recipe_approvals.read(map_path, [], move=True)["answers"]
        return refresh(answers)[0]["approved"]

    def test_a_veto_on_an_exact_match_survives(self) -> None:
        self.assertIs(self.refreshed(False), False)

    def test_a_veto_does_not_follow_the_app_to_another_recipe(self) -> None:
        # The veto was of `Other.install`; `Thing.install` has not been judged, and an exact
        # match is approved by default.
        self.assertIs(self.refreshed(False, shortname="Other"), True)

    def test_control_an_unjudged_exact_match_is_approved(self) -> None:
        self.assertIs(self.refreshed(None), True)


if __name__ == "__main__":
    unittest.main()
