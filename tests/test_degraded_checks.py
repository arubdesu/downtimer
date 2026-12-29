"""Degrade, never stop: a missing osqueryi, macadmins extension or autopkg in each mode.

Degraded mode runs what still works without the tool and states, in the light's `coverage`, what
it did not check and what the tool would add. Full mode fails the light for the missing tool, as
every light did before the mode existed. Neither mode reads less as current: a degraded pass says
"as far as checked" in its summary, and a tool that is present and refused by its pin fails the
light in both modes.

Every run happens inside `recheck_scenes.Scene.isolated()`, whose runner raises on any process the
scene did not script, and each check that would execute a missing tool is replaced by a fake that
raises. A test passing therefore also says the missing tool was never executed.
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
from typing import Any, Dict, List, Optional, Tuple

import app_provenance
import app_usage
import artifacts
import checks_apple
import checks_autopkg
import cli_tools
import dependencies
import downtimer
import dtcommon
import dtconfig
import jetbrains_toolbox
import munki_managed
import osquery_client
import override_trust
import pkg_receipts
import recipe_index
import resolution_model
import resolutions
import rosetta
import self_updaters
import staged_updates
import typed_fixtures
from recheck_scenes import Scene, map_entry
from test_executable_absence import managed_index, provenance_index, usage_index
from test_no_executable_removal import map_entry as light_entry

OSQUERY_TOOLS = ("osqueryi", "macadmins_extension")
SOFA_UNSEEN = ["sofa_release", "sofa_unpatched_cves", "sofa_beta_track"]
REAL_ROSETTA_SURVEY = rosetta.survey


def raises(what: str) -> Any:
    """A stand-in for something that executes a tool, which must never be reached."""

    def refuse(*arguments: Any, **keywords: Any) -> Any:
        raise AssertionError("executed: " + what)

    return refuse


class SceneCase(unittest.TestCase):
    """A scratch scene per test, with each tool present as a file or missing, by name."""

    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.scene = Scene(self.root)
        self.present = os.path.join(self.scene.binaries, "present-tool")
        with open(self.present, "w") as handle:
            handle.write("fixture")

    def tools(self, missing: Tuple[str, ...] = (), refused: Tuple[str, ...] = ()) -> None:
        """Each tool at a file, or at a path with nothing there; the scene's verdicts agree."""
        self.scene.dependency_verdicts.clear()
        for name in ("osqueryi", "macadmins_extension", "autopkg"):
            path = os.path.join(self.root, "no-" + name) if name in missing else self.present
            self.scene.config["tool_paths"][name] = path
            if name in missing:
                self.scene.dependency_verdicts[name] = (
                    False,
                    "{}: missing at {}".format(name, path),
                )
            elif name in refused:
                self.scene.dependency_verdicts[name] = (
                    False,
                    "{}: signature check failed".format(name),
                )

    def mode(self, degraded: Optional[bool]) -> None:
        """The DegradedChecks preference as the config carries it; None leaves it unset."""
        self.scene.config["degraded_checks"] = degraded


class TheModeIsRecordedOnce(unittest.TestCase):
    """Fresh install degraded, existing configuration full, and never flipped by a later run."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.status_path = os.path.join(self.root, "status.json")
        self.config: Dict[str, Any] = {"status_path": self.status_path}

    def recorded(self) -> Dict[str, Any]:
        document, error = artifacts.load(
            os.path.join(self.root, dtconfig.CHECK_MODE_FILENAME), dtconfig.CHECK_MODE_SCHEMA
        )
        self.assertEqual(error, "")
        return document

    def test_a_fresh_support_directory_records_degraded(self) -> None:
        line = dtconfig.record_check_mode(self.config)
        self.assertIn("degraded", line)
        self.assertIs(self.recorded()["degraded"], True)
        self.assertEqual(dtconfig.degraded_checks(self.config)[0], True)

    def test_an_existing_status_json_records_full(self) -> None:
        with open(self.status_path, "w") as handle:
            handle.write("{}")
        dtconfig.record_check_mode(self.config)
        self.assertIs(self.recorded()["degraded"], False)
        self.assertIn("status.json", self.recorded()["basis"])

    def test_an_existing_config_json_records_full(self) -> None:
        with open(os.path.join(self.root, dtconfig.CONFIG_FILENAME), "w") as handle:
            handle.write("{}")
        dtconfig.record_check_mode(self.config)
        self.assertIs(self.recorded()["degraded"], False)

    def test_the_first_runs_own_status_json_does_not_flip_the_second_run(self) -> None:
        dtconfig.record_check_mode(self.config)
        with open(self.status_path, "w") as handle:
            handle.write("{}")
        dtconfig.record_check_mode(self.config)
        self.assertEqual(dtconfig.degraded_checks(self.config), (True, self.recorded()["basis"]))

    def test_the_preference_outranks_the_record_and_writes_nothing(self) -> None:
        for chosen in (True, False):
            config = dict(self.config, degraded_checks=chosen)
            dtconfig.record_check_mode(config)
            self.assertEqual(
                dtconfig.degraded_checks(config), (chosen, "DegradedChecks preference")
            )
        self.assertFalse(os.path.exists(os.path.join(self.root, dtconfig.CHECK_MODE_FILENAME)))

    def test_no_record_reads_as_full_mode(self) -> None:
        degraded, why = dtconfig.degraded_checks(self.config)
        self.assertFalse(degraded)
        self.assertIn("full mode", why)

    def test_an_unreadable_record_reads_as_full_and_is_left_alone(self) -> None:
        record = os.path.join(self.root, dtconfig.CHECK_MODE_FILENAME)
        with open(record, "w") as handle:
            handle.write("not json")
        dtconfig.record_check_mode(self.config)
        self.assertFalse(dtconfig.degraded_checks(self.config)[0])
        with open(record) as handle:
            self.assertEqual(handle.read(), "not json")

    def test_no_status_path_records_nothing_and_is_full(self) -> None:
        self.assertIn("full", dtconfig.record_check_mode({"status_path": ""}))
        self.assertEqual(os.listdir(self.root), [])

    def test_a_light_records_the_mode_before_it_runs(self) -> None:
        def check(light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
            # The record exists while the light runs, before anything it publishes could exist.
            self.assertTrue(dtconfig.degraded_checks(config)[0])
            return dtcommon.make_light(light_key, light_key, True, "fine", [])

        with unittest.mock.patch.object(downtimer, "run_one_check", check):
            with contextlib.redirect_stdout(io.StringIO()):
                lights = list(downtimer.iter_checks(self.config, ["apple"], False))
        self.assertEqual(len(lights), 1)
        self.assertIs(self.recorded()["degraded"], True)


class LightOne(SceneCase):
    """Light 1 without osqueryi or the extension still runs XProtect, Software Update and the
    App Store, and never asks SOFA."""

    def run_light(
        self, store_failures: Optional[List[dtcommon.LightFailure]] = None
    ) -> Tuple[dtcommon.Light, List[str]]:
        ran: List[str] = []

        def signal(label: str, result: Any) -> Any:
            def answer(*arguments: Any) -> Any:
                ran.append(label)
                return result

            return answer

        patches = [
            unittest.mock.patch.object(
                dtcommon, "sw_vers", lambda: {"ProductVersion": "26.6", "BuildVersion": "25G1"}
            ),
            unittest.mock.patch.object(
                checks_apple, "evaluate_sofa_light", signal("sofa", (["SOFA: current"], []))
            ),
            # Underneath the evaluator: reaching osqueryi at all is the failure.
            unittest.mock.patch.object(checks_apple, "run_sofa_queries", raises("osqueryi")),
            unittest.mock.patch.object(
                checks_apple,
                "check_xprotect",
                signal("xprotect", (["XProtect: current"], [], "hit")),
            ),
            unittest.mock.patch.object(
                checks_apple,
                "check_softwareupdate",
                signal("softwareupdate", (["softwareupdate: no updates offered"], [])),
            ),
            unittest.mock.patch.object(
                checks_apple,
                "check_mac_app_store",
                signal("store", (["Mac App Store: fine"], list(store_failures or []), "1/1")),
            ),
        ]
        with self.scene.isolated(), contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            light = checks_apple.check_apple(self.scene.config)
        return light, ran

    def test_degraded_passes_on_what_it_checked_and_says_what_it_did_not(self) -> None:
        for missing in OSQUERY_TOOLS:
            with self.subTest(missing=missing):
                self.tools(missing=(missing,))
                self.mode(True)
                light, ran = self.run_light()
                self.assertNotIn("sofa", ran)
                self.assertEqual(sorted(ran), ["softwareupdate", "store", "xprotect"])
                self.assertTrue(light["passed"])
                self.assertEqual(light["failures"], [])
                # The menu's sentence opens with the tool; it never reads plainly current.
                self.assertEqual(
                    light["summary"],
                    "Partly checked: {} missing. Apple software current; not checked: SOFA's "
                    "release, CVE and beta data for this macOS".format(
                        dtcommon.TOOL_NAMES[missing]
                    ),
                )
                gap = light["coverage"][0]
                self.assertEqual(gap["tool"], missing)
                self.assertEqual(gap["tool_state"], "missing")
                self.assertEqual(gap["unseen"], SOFA_UNSEEN)
                self.assertFalse(gap["blocks"])
                self.assertIsNone(gap["would_add_count"])
                self.assertTrue(
                    any(line.startswith("SOFA: not checked") for line in light["details"])
                )
                self.assertTrue(light["details"][-1].startswith("check mode: degraded"))

    def test_both_tools_missing_is_one_clause_naming_both(self) -> None:
        self.tools(missing=OSQUERY_TOOLS)
        self.mode(True)
        light, _ = self.run_light()
        self.assertEqual([gap["tool"] for gap in light["coverage"]], list(OSQUERY_TOOLS))
        self.assertEqual(light["summary"].count("SOFA"), 1, light["summary"])
        self.assertTrue(
            light["summary"].startswith(
                "Partly checked: osquery and the macadmins osquery extension missing. "
            ),
            light["summary"],
        )

    def test_degraded_still_fails_for_what_it_did_check(self) -> None:
        self.tools(missing=("osqueryi",))
        self.mode(True)
        outdated = dtcommon.failure(
            "store_apps_outdated", "1 App Store app(s) outdated", category="mac-app-store", count=1
        )
        light, _ = self.run_light([outdated])
        self.assertFalse(light["passed"])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["store_apps_outdated"])
        self.assertIn(
            "Partly checked: osquery missing. 1 App Store app(s) outdated; not checked: SOFA",
            light["summary"],
        )

    def test_full_mode_fails_for_the_missing_tool_as_before(self) -> None:
        for missing in OSQUERY_TOOLS:
            with self.subTest(missing=missing):
                self.tools(missing=(missing,))
                self.mode(False)
                light, ran = self.run_light()
                self.assertNotIn("sofa", ran)
                self.assertFalse(light["passed"])
                self.assertEqual(
                    [entry["reason"] for entry in light["failures"]], ["dependency_missing"]
                )
                self.assertIn("SOFA: skipped, dependencies unsatisfied", light["details"])
                self.assertTrue(light["coverage"][0]["blocks"])
                # A blocking gap is already the reason: it is not stated twice in the summary.
                self.assertNotIn("not checked", light["summary"])

    def test_a_refused_tool_fails_in_degraded_mode_too(self) -> None:
        self.tools(refused=("osqueryi",))
        self.mode(True)
        light, ran = self.run_light()
        self.assertNotIn("sofa", ran)
        self.assertFalse(light["passed"])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["dependency_unusable"])
        self.assertEqual(light["coverage"], [])

    def test_autopkg_missing_changes_nothing_here(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        light, ran = self.run_light()
        self.assertIn("sofa", ran)
        self.assertTrue(light["passed"])
        self.assertEqual(light["summary"], "Apple software current")
        self.assertEqual(light["coverage"], [])


class LightThree(SceneCase):
    """Light 3 without autopkg classifies, asks each app's own feed, reads staged updates and
    Toolbox and the Rosetta setting, and runs no recipe; without osqueryi it spawns nothing."""

    def setUp(self) -> None:
        super().setUp()
        apps = self.scene.applications
        self.ready = light_entry("Ready", os.path.join(apps, "Ready.app"), "ready", "in-use")
        self.ready["override_path"] = os.path.join(self.scene.overrides, "Ready.install.recipe")
        self.needs = light_entry(
            "Needs", os.path.join(apps, "Needs.app"), "needs_override", "in-use"
        )
        self.needs["recipe"] = "Needs.install"
        self.unused = light_entry(
            "Unused", os.path.join(apps, "Unused.app"), "no_recipe", "unused", days_idle=200
        )
        self.updater_calls: List[Dict[str, Any]] = []
        self.rosetta_calls: List[bool] = []
        self.receipt_calls: List[bool] = []
        self.usage = usage_index()
        self.managed = managed_index()
        # What `read_receipts` answers: (receipts, source, error).
        self.receipt_reading: Tuple[List[Dict[str, Any]], str, str] = (
            [{"package_id": "com.example.pkg"}],
            "fixture",
            "",
        )

    def updaters(self, *arguments: Any, **keywords: Any) -> List[self_updaters.UpdaterRecord]:
        self.updater_calls.append(keywords)
        return []

    def receipts(self, *arguments: Any, **keywords: Any) -> List[pkg_receipts.ReceiptRecord]:
        self.receipt_calls.append(bool(keywords.get("ask_upstream", True)))
        record = pkg_receipts.new_record(
            {
                "package_id": "com.example.pkg",
                "version": "1.0",
                "location": "/",
                "install_epoch": 0.0,
                "receipt_path": "",
                "installer": "",
            }
        )
        record["disposition"] = pkg_receipts.DISPOSITION_COMPARED
        return [record]

    def architectures(self, *arguments: Any, **keywords: Any) -> Any:
        self.rosetta_calls.append(bool(keywords.get("autopkg_usable", True)))
        keywords.pop("autopkg_usable", None)
        keywords["preferences_path"] = os.path.join(self.root, "no-ls.plist")
        positional = list(arguments)
        positional[3] = []  # no tool records: the fixture tools are not real files
        return REAL_ROSETTA_SURVEY(*positional, **keywords)

    def run_light(
        self, entries: List[checks_autopkg.MapEntry], bootstrap: bool = False, scope: bool = False
    ) -> dtcommon.Light:
        self.scene.config["autopkg"]["scope_check"] = scope
        self.scene.config["autopkg"]["cache_dir"] = os.path.join(self.root, "cache")
        self.usage["threshold_days"] = 90
        installed = {
            entry["path"]: {
                "path": entry["path"],
                "name": entry["app"],
                "bundle_id": entry["bundle_id"],
                "version": "1",
            }
            for entry in entries
        }
        download_tool = {
            "name": "jq",
            "path": os.path.join(self.root, "jq"),
            "recipe": "jq",
            "recipe_types": ["download", "install"],
            "signing": "developer-id",
            "currency": "",
            "owner": "",
        }
        patches: List[Any] = [
            unittest.mock.patch.object(
                resolution_model, "reachable_override_dirs", return_value=([], [])
            ),
            unittest.mock.patch.object(
                recipe_index, "load_index", return_value=({}, "fixture", None)
            ),
            unittest.mock.patch.object(checks_autopkg, "configured_repos", return_value=[]),
            unittest.mock.patch.object(recipe_index, "build_lookup", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg, "scan_installed_apps", return_value=installed
            ),
            unittest.mock.patch.object(
                checks_autopkg, "open_shared_session", return_value=(None, "", "fixture session")
            ),
            unittest.mock.patch.object(app_usage, "load_usage", return_value=self.usage),
            unittest.mock.patch.object(munki_managed, "load_managed", return_value=self.managed),
            unittest.mock.patch.object(osquery_client, "close_session"),
            unittest.mock.patch.object(
                checks_autopkg.pkg_receipts,
                "read_receipts",
                return_value=self.receipt_reading,
            ),
            unittest.mock.patch.object(pkg_receipts, "recipes_naming", return_value={}),
            unittest.mock.patch.object(pkg_receipts, "receipt_families", return_value={}),
            unittest.mock.patch.object(pkg_receipts, "covered_products", return_value={}),
            unittest.mock.patch.object(pkg_receipts, "survey", self.receipts),
            unittest.mock.patch.object(pkg_receipts, "describe", return_value=[]),
            unittest.mock.patch.object(
                app_provenance, "load_provenance", return_value=provenance_index([])
            ),
            unittest.mock.patch.object(cli_tools, "inventory", return_value=[download_tool]),
            unittest.mock.patch.object(cli_tools, "apply_mirror_index", return_value=0),
            unittest.mock.patch.object(cli_tools, "describe", return_value=[]),
            unittest.mock.patch.object(cli_tools, "publish"),
            unittest.mock.patch.object(rosetta, "read_tools", return_value={}),
            unittest.mock.patch.object(rosetta, "survey", self.architectures),
            unittest.mock.patch.object(resolution_model, "index_override_stems", return_value={}),
            unittest.mock.patch.object(checks_autopkg, "refresh_map_entries", return_value=entries),
            unittest.mock.patch.object(self_updaters, "survey", self.updaters),
            unittest.mock.patch.object(
                staged_updates, "USER_CACHES", os.path.join(self.root, "no-caches")
            ),
            unittest.mock.patch.object(
                jetbrains_toolbox,
                "load_state",
                return_value=jetbrains_toolbox.load_state(os.path.join(self.root, "no-toolbox")),
            ),
            # Every way light 3 runs autopkg: reaching one is the failure.
            unittest.mock.patch.object(checks_autopkg, "run_checks", raises("autopkg --check")),
            unittest.mock.patch.object(
                checks_autopkg, "bootstrap_overrides", raises("autopkg make-override")
            ),
        ]
        if dependencies.tool_missing("autopkg", self.scene.config):
            patches.append(
                unittest.mock.patch.object(cli_tools, "check_upstream", raises("autopkg .download"))
            )
        else:
            patches.append(unittest.mock.patch.object(cli_tools, "check_upstream"))
        if not dependencies.tool_missing("osqueryi", self.scene.config):
            # Present: the Spotlight read is the fixture's. Missing: the real readers run, and the
            # scene's runner raises if either spawns the path.
            patches.append(
                unittest.mock.patch.object(
                    app_usage, "query_spotlight_architectures", return_value=({}, "")
                )
            )
        with self.scene.isolated(), contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return checks_autopkg.check_autopkg(self.scene.config, bootstrap=bootstrap)

    def gap(self, light: dtcommon.Light, tool: str) -> dtcommon.CoverageGap:
        found = [gap for gap in light["coverage"] if gap["tool"] == tool]
        self.assertEqual(len(found), 1, light["coverage"])
        return found[0]

    def test_degraded_without_autopkg_runs_no_recipe_and_counts_what_it_would_add(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        light = self.run_light([self.ready, self.needs], bootstrap=True)
        self.assertTrue(light["passed"], light["summary"])
        reasons = [entry["reason"] for entry in light["failures"]]
        for absent in ("dependency_missing", "apps_not_ready", "nothing_verified"):
            self.assertNotIn(absent, reasons)
        self.assertTrue(
            light["summary"].startswith("Partly checked: AutoPkg missing. "), light["summary"]
        )
        self.assertTrue(
            light["summary"].endswith(
                "not checked: apps, CLI tools and packages against their AutoPkg recipes"
            ),
            light["summary"],
        )
        gap = self.gap(light, "autopkg")
        self.assertFalse(gap["blocks"])
        self.assertEqual(
            gap["would_add_detail"], {"apps": 2, "cli_tools": 1, "packages": 1, "rosetta_fixes": 0}
        )
        self.assertEqual(gap["would_add_count"], 4)
        self.assertIn("recipe_checks", gap["unseen"])
        self.assertIn("  bootstrap: not run, autopkg is missing", light["details"])

    def test_degraded_without_autopkg_and_unreadable_receipts_counts_no_packages(self) -> None:
        """Receipts that would not read are an unknown package count, never zero, and the total
        is unknown with them; the apps and CLI tools this run did count stay counted."""
        self.tools(missing=("autopkg",))
        self.mode(True)
        self.receipt_reading = ([], "", "pkgutil: no answer")
        light = self.run_light([self.ready, self.needs])
        gap = self.gap(light, "autopkg")
        self.assertEqual(gap["would_add_detail"], {"apps": 2, "cli_tools": 1, "rosetta_fixes": 0})
        self.assertIsNone(gap["would_add_count"])
        self.assertTrue(
            any("packages not counted (pkgutil: no answer)" in line for line in light["details"]),
            light["details"],
        )

    def test_a_kind_whose_check_is_off_is_not_promised(self) -> None:
        """With AutopkgCliCurrency or AutopkgReceiptCurrency off, installing autopkg would not
        check that kind, so the hint leaves it out of the kinds, the total and the detail line."""
        self.tools(missing=("autopkg",))
        self.mode(True)
        for setting, kind, words in (
            ("cli_currency_enabled", "cli_tools", "CLI tool"),
            ("receipt_currency_enabled", "packages", "package"),
        ):
            with self.subTest(setting=setting):
                self.scene.config["autopkg"][setting] = False
                self.addCleanup(self.scene.config["autopkg"].__setitem__, setting, True)
                light = self.run_light([self.ready, self.needs])
                self.scene.config["autopkg"][setting] = True
                gap = self.gap(light, "autopkg")
                self.assertNotIn(kind, gap["would_add_detail"])
                expected = {"apps": 2, "cli_tools": 1, "packages": 1}
                del expected[kind]
                self.assertEqual(gap["would_add_count"], sum(expected.values()))
                line = next(
                    entry for entry in light["details"] if "not checked without autopkg" in entry
                )
                self.assertNotIn(words, line)

    def test_full_mode_without_autopkg_counts_nothing_it_did_not_look_at(self) -> None:
        """Full mode stops at the preflight, so nothing was classified: the gap has no count and
        no kinds, which the app reads as unknown rather than as nothing to add."""
        self.tools(missing=("autopkg",))
        self.mode(False)
        gap = self.gap(self.run_light([self.ready, self.needs]), "autopkg")
        self.assertIsNone(gap["would_add_count"])
        self.assertEqual(gap["would_add_detail"], {})

    def test_degraded_without_autopkg_asks_each_apps_own_feed_and_no_recipe(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        self.run_light([self.ready, self.needs])
        keywords = self.updater_calls[0]
        self.assertIsNone(keywords["recipe_offer"])
        for state in self_updaters.AUTOPKG_CHANNEL_STATES + self_updaters.ELIGIBLE_STATES:
            self.assertIn(state, keywords["eligible_states"])
        self.assertEqual(self.rosetta_calls, [False])
        self.assertEqual(self.receipt_calls, [False])

    def test_degraded_without_autopkg_publishes_not_measured_rather_than_nothing(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        self.run_light([self.ready])
        document, error = artifacts.load(
            os.path.join(self.scene.support, checks_autopkg.RECIPE_CHECKS_FILENAME),
            checks_autopkg.RECIPE_CHECKS_SCHEMA,
        )
        self.assertEqual(error, "")
        self.assertEqual(document["checks"], [])
        self.assertIn("autopkg missing", document["unmeasured"])

    def test_degraded_without_autopkg_still_fails_for_an_unused_app(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        light = self.run_light([self.ready, self.unused])
        self.assertFalse(light["passed"])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["apps_unused"])
        self.assertIn("not checked: apps, CLI tools and packages", light["summary"])

    def refused_override(self) -> override_trust.Verdict:
        return {
            "path": os.path.join(self.scene.overrides, "Tool.install.recipe"),
            "identifier": "local.install.Tool",
            "stem": "Tool.install",
            "state": override_trust.STATE_DIFFERS,
            "differs": ["parent recipe com.example.install.Tool"],
            "unknown": "",
        }

    def test_an_override_autopkg_refuses_fails_the_light(self) -> None:
        self.tools()
        self.mode(False)
        with unittest.mock.patch.object(
            override_trust, "survey", return_value=[self.refused_override()]
        ):
            light = self.run_light([self.unused])
        trust = [
            entry for entry in light["failures"] if entry["reason"] == "override_trust_differs"
        ]
        self.assertEqual(len(trust), 1, light["failures"])
        self.assertEqual(trust[0]["category"], "autopkg-overrides")
        self.assertIn("Tool.install", trust[0]["text"])
        self.assertIn(
            "  Tool.install refused: parent recipe com.example.install.Tool changed",
            light["details"],
        )

    def test_an_override_of_a_munki_item_fails_nothing_and_is_named_once(self) -> None:
        # Decision *An override of a product munki manages on this Mac asks for nothing*.
        self.tools()
        self.mode(False)
        refused = self.refused_override()
        refused["path"] = os.path.join(self.scene.overrides, "santa.munki.recipe")
        refused["stem"] = "santa.munki"
        with open(refused["path"], "wb") as handle:
            plistlib.dump({"Identifier": "local.munki.santa", "Input": {"NAME": "santa"}}, handle)
        surveyed: Tuple[List[Any], Dict[str, Any]] = (
            [{"manager": "munki", "name": "santa"}],
            {"munki": {"read": True, "detail": "1 item in munki's report"}},
        )
        with (
            unittest.mock.patch.object(override_trust, "survey", return_value=[refused]),
            unittest.mock.patch.object(
                checks_autopkg.team_managed, "survey", return_value=surveyed
            ),
        ):
            light = self.run_light([self.unused])
        reasons = [entry["reason"] for entry in light["failures"]]
        self.assertNotIn("override_trust_differs", reasons)
        self.assertIn(
            "  override trust: 1 override skipped: santa (santa.munki) is managed by munki on "
            "this Mac",
            light["details"],
        )

    def test_degraded_without_autopkg_an_override_autopkg_refuses_fails_nothing(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        with unittest.mock.patch.object(
            override_trust, "survey", return_value=[self.refused_override()]
        ):
            light = self.run_light([self.unused])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["apps_unused"])

    def test_full_mode_without_autopkg_stops_as_before(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(False)
        light = self.run_light([self.ready, self.needs])
        self.assertFalse(light["passed"])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["dependency_missing"])
        self.assertTrue(self.gap(light, "autopkg")["blocks"])
        self.assertEqual(self.updater_calls, [], "full mode stops before anything else runs")

    def test_a_refused_autopkg_stops_in_degraded_mode_too(self) -> None:
        self.tools(refused=("autopkg",))
        self.mode(True)
        light = self.run_light([self.ready])
        self.assertEqual([entry["reason"] for entry in light["failures"]], ["dependency_unusable"])
        self.assertEqual(self.updater_calls, [])

    def osqueryi_lost(self) -> None:
        """What usage and munki's report say when osqueryi stops them; both verify it first."""
        self.usage["reason"] = dependencies.OSQUERYI_UNUSABLE + "osqueryi: missing"
        self.managed["reason"] = dependencies.OSQUERYI_UNUSABLE + "osqueryi: missing"

    def test_without_osqueryi_nothing_spawns_it_and_the_gap_names_what_was_lost(self) -> None:
        for degraded in (True, False):
            with self.subTest(degraded=degraded):
                self.tools(missing=("osqueryi",))
                self.mode(degraded)
                self.osqueryi_lost()
                # The real readers: the scene's runner raises if either spawns the missing path.
                light = self.run_light([self.needs], scope=True)
                gap = self.gap(light, "osqueryi")
                self.assertEqual(gap["unseen"], ["app_usage", "munki_managed", "out_of_scope_apps"])
                self.assertEqual(gap["would_add_count"], 1)
                self.assertFalse(gap["blocks"], "osqueryi has never failed light 3")
                self.assertNotIn("osqueryi", " ".join(e["text"] for e in light["failures"]))
                self.assertTrue(
                    any("out-of-scope app scan: not run" in line for line in light["details"])
                )

    def test_without_osqueryi_on_a_mac_it_adds_nothing_to_there_is_no_gap(self) -> None:
        self.tools(missing=("osqueryi",))
        self.mode(True)
        light = self.run_light([self.needs], scope=False)
        self.assertEqual([gap["tool"] for gap in light["coverage"]], [])

    def test_without_the_extension_light_three_loses_nothing(self) -> None:
        self.tools(missing=("macadmins_extension",))
        self.mode(True)
        light = self.run_light([self.needs])
        self.assertEqual(light["coverage"], [])


class RosettaWithholdsARecipeFix(unittest.TestCase):
    def test_a_recipe_fix_is_withheld_and_blocks_nothing(self) -> None:
        record = rosetta.new_record(rosetta.KIND_APP, "Old", "/Applications/Old.app", "", "x.old")
        record["state"], record["fix"] = rosetta.STATE_FIXABLE, rosetta.FIX_SIBLING
        rosetta.withhold_recipe_fix(record)
        self.assertEqual(record["state"], rosetta.STATE_NO_FIX)
        self.assertEqual(record["withheld_fix"], rosetta.FIX_SIBLING)
        self.assertEqual(rosetta.blocking([record]), [])

    def test_the_survey_withholds_a_sibling_fix_only_without_autopkg(self) -> None:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root)
        app = os.path.join(root, "Foo.app")
        os.makedirs(app)
        entry = typed_fixtures.map_entry(
            app="Foo", path=app, state="needs_override", recipe="Foo-amd64.install"
        )
        lookup = {
            "foo": {
                "install": [
                    typed_fixtures.recipe_option(
                        "x.install.Foo-amd64", "Foo-amd64", "install", "x", True
                    ),
                    typed_fixtures.recipe_option(
                        "x.install.Foo-arm64", "Foo-arm64", "install", "x", True
                    ),
                ]
            }
        }
        for usable, state in ((True, rosetta.STATE_FIXABLE), (False, rosetta.STATE_NO_FIX)):
            records, _, _ = rosetta.survey(
                [entry],
                {},
                typed_fixtures.provenance_index(architectures={app: ["x86_64"]}),
                [],
                {},
                {},
                lookup,
                {},
                root,
                os.path.join(root, "no-ls.plist"),
                autopkg_usable=usable,
            )
            self.assertEqual(records[0]["state"], state, usable)
            self.assertEqual(records[0]["withheld_fix"], "" if usable else rosetta.FIX_SIBLING)

    def test_the_get_info_setting_is_never_withheld(self) -> None:
        record = rosetta.new_record(rosetta.KIND_APP, "Set", "/Applications/Set.app", "", "x.set")
        record["state"], record["fix"] = rosetta.STATE_FORCED, rosetta.FIX_SETTING
        rosetta.withhold_recipe_fix(record)
        self.assertEqual(rosetta.blocking([record]), [record])


class SelfUpdatersWidenWithoutAutopkg(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        self.app = os.path.join(self.root, "Ready.app")
        os.makedirs(os.path.join(self.app, "Contents"))
        with open(os.path.join(self.app, "Contents", "Info.plist"), "wb") as handle:
            import plistlib

            plistlib.dump({"CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"}, handle)

    def survey(self, states: Any) -> List[self_updaters.UpdaterRecord]:
        def fetch(url: str) -> Tuple[int, bytes, str]:
            return 0, b"", "offline (fixture)"

        return self_updaters.survey(
            [{"app": "Ready", "path": self.app, "state": "ready", "usage": "in-use"}],
            {self.app: "sparkle"},
            {self.app: "https://example.com/appcast.xml"},
            "26.6",
            self.root,
            {"attempts_per_set": 1, "sets": 1},
            fetcher=fetch,
            eligible_states=states,
        )

    def test_an_app_with_an_install_recipe_is_asked_only_when_widened(self) -> None:
        self.assertEqual(self.survey(self_updaters.ELIGIBLE_STATES), [])
        widened = self.survey(self_updaters.ELIGIBLE_STATES + self_updaters.AUTOPKG_CHANNEL_STATES)
        self.assertEqual([record["app"] for record in widened], ["Ready"])


class TheRowsAgreeWithTheLight(SceneCase):
    """The window's rows block only where the light fails, in both modes."""

    def rows(self) -> List[Dict[str, Any]]:
        self.scene.recipe_map(
            [map_entry(self.scene, "Needs", state="needs_override", recipe="Needs.install")]
        )
        with self.scene.isolated(), contextlib.redirect_stdout(io.StringIO()):
            found = resolutions.resolve_dependencies(self.scene.config, self.scene.status_path)
            found += resolutions.resolve_autopkg_overrides(self.scene.config)
        return [dict(row) for row in found]

    def blocking(self, rows: List[Dict[str, Any]]) -> Dict[str, bool]:
        return {str(row["category"]): bool(row["blocks_light"]) for row in rows}

    def test_degraded_without_autopkg_neither_row_blocks(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        rows = self.rows()
        self.assertEqual(self.blocking(rows), {"dependencies": False, "autopkg-overrides": False})
        dependency = next(row for row in rows if row["category"] == "dependencies")
        self.assertIn("Degraded checks are on", dependency["detail"])

    def test_full_mode_without_autopkg_both_block(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(False)
        self.assertEqual(
            self.blocking(self.rows()), {"dependencies": True, "autopkg-overrides": True}
        )

    def test_a_refused_tool_blocks_in_degraded_mode(self) -> None:
        self.tools(refused=("osqueryi",))
        self.mode(True)
        with self.scene.isolated(), contextlib.redirect_stdout(io.StringIO()):
            rows = resolutions.resolve_dependencies(self.scene.config, self.scene.status_path)
        osquery_row = next(row for row in rows if row["title"].startswith("osqueryi"))
        self.assertTrue(osquery_row["blocks_light"])

    def test_build_report_runs_in_degraded_mode(self) -> None:
        self.tools(missing=("autopkg",))
        self.mode(True)
        with self.scene.isolated(), contextlib.redirect_stdout(io.StringIO()):
            report = resolutions.build_report(self.scene.config, self.scene.status_path)
        dependency_rows = [
            row for row in report["resolutions"] if row["category"] == "dependencies"
        ]
        self.assertTrue(dependency_rows)
        self.assertFalse(any(row["blocks_light"] for row in dependency_rows))


class CoverageKeysAreStable(unittest.TestCase):
    """The app's call to action matches on these, so each key is pinned here."""

    def test_every_declared_tool_is_a_dependency_and_every_gap_has_text(self) -> None:
        for (light_key, tool), declared in dependencies.COVERAGE.items():
            self.assertIn(light_key, ("apple", "thirdparty"))
            self.assertIn(tool, dependencies.DEPENDENCIES_BY_NAME)
            self.assertTrue(declared["unseen"])
            self.assertTrue(declared["unseen_text"])

    def test_the_keys_the_app_reads(self) -> None:
        self.assertEqual(
            sorted(dependencies.COVERAGE),
            [
                ("apple", "macadmins_extension"),
                ("apple", "osqueryi"),
                ("thirdparty", "autopkg"),
                ("thirdparty", "osqueryi"),
            ],
        )
        gap = dependencies.coverage_gap("thirdparty", "osqueryi", False, unseen=["app_usage"])
        self.assertEqual(
            sorted(gap),
            sorted(
                [
                    "tool",
                    "tool_state",
                    "unseen",
                    "unseen_text",
                    "text",
                    "would_add_count",
                    "would_add_detail",
                    "blocks",
                ]
            ),
        )
        self.assertEqual(gap["unseen"], ["app_usage"])

    def test_a_light_always_has_a_coverage_list(self) -> None:
        self.assertEqual(dtcommon.make_light("apple", "Apple", True, "fine", [])["coverage"], [])

    def test_the_summary_groups_one_check_lost_to_two_tools(self) -> None:
        gaps = [dependencies.coverage_gap("apple", name, False) for name in OSQUERY_TOOLS]
        self.assertEqual(
            dtcommon.coverage_summary(gaps),
            "not checked: SOFA's release, CVE and beta data for this macOS",
        )
        self.assertEqual(dtcommon.coverage_summary([]), "")

    def test_a_tool_the_light_fails_for_keeps_its_reason_in_the_clause(self) -> None:
        gap = dependencies.coverage_gap("thirdparty", "autopkg", True)
        self.assertEqual(dtcommon.partly_checked([gap]), "")
        self.assertTrue(dtcommon.coverage_summary([gap]).endswith("(autopkg missing)"))

    def test_every_tool_a_gap_can_name_has_a_name_for_people(self) -> None:
        self.assertEqual({tool for _, tool in dependencies.COVERAGE}, set(dtcommon.TOOL_NAMES))

    def test_a_condition_of_the_run_is_not_a_missing_tool(self) -> None:
        gap = dependencies.coverage_gap("thirdparty", "autopkg", False)
        gap["tool"], gap["tool_state"] = "power", "low_power"
        self.assertEqual(dtcommon.partly_checked([gap]), "")
        self.assertEqual(
            dtcommon.passing_summary("Fine", dtcommon.coverage_summary([gap]), [gap]),
            "Fine as far as checked; not checked: apps, CLI tools and packages against their "
            "AutoPkg recipes (Low Power Mode)",
        )

    def test_a_gap_serializes(self) -> None:
        self.assertTrue(json.dumps(dependencies.coverage_gap("thirdparty", "autopkg", True, 3)))


if __name__ == "__main__":
    unittest.main()
