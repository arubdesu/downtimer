"""An unused bundle with no executable of its own is not unpatched code to remove.

The removal reason and its row say "unpatched executable code nobody has opened". The usage half
is as true of a Safari web app as of anything else, and the code half is false: `no_executable`
means there is nothing in the bundle to be unpatched. Light 3's `apps_unused` reason and the
`unused-apps` row are built in two places from the same map, so both are pinned here, and so is
their agreement - a light failing for a count the window cannot show is the defect rule 2 names.

Every entry is a fixture. Light 3 runs with everything that would read the Mac replaced, and
the row is derived from a map written to a temp directory.
"""

import contextlib
import io
import os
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
import dtcommon
import jetbrains_toolbox
import munki_managed
import osquery_client
import recipe_index
import resolution_model
import resolutions
from test_executable_absence import managed_index, provenance_index, usage_index

WEB_APP = "Bunpro"
ORDINARY = "Tailscale"
THRESHOLD_DAYS = 90


def map_entry(
    app: str,
    path: str,
    state: str,
    usage: str,
    days_idle: Optional[int] = None,
    days_until_unused: Optional[int] = None,
) -> checks_autopkg.MapEntry:
    """One recipe map entry as refresh_map_entries writes it, with only the deciding fields set."""
    return {
        "app": app,
        "path": path,
        "bundle_id": "com.example." + app.lower(),
        "installed_version": "1.0",
        "state": state,
        "recipe": "",
        "recipe_identifier": "",
        "recipe_note": "no CFBundleExecutable" if state == "no_executable" else "",
        "install_target": "",
        "install_target_note": "",
        "repo": "",
        "repo_configured": False,
        "available_types": [],
        "confidence": "none",
        "approved": None,
        "override_path": "",
        "override_identifier": "",
        "trusted": False,
        "download_repo": "",
        "download_recipe": "",
        "usage": usage,
        "days_idle": days_idle,
        "days_until_unused": days_until_unused,
        "architectures": [],
    }


class Fixtures(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        # Real directories, because the row drops an entry whose bundle is gone from disk.
        self.web_app_path = os.path.join(self.root, WEB_APP + ".app")
        self.ordinary_path = os.path.join(self.root, ORDINARY + ".app")
        os.makedirs(self.web_app_path)
        os.makedirs(self.ordinary_path)

    def unused_pair(self) -> List[checks_autopkg.MapEntry]:
        """One unused bundle of each kind, both idle well past the threshold."""
        return [
            map_entry(
                WEB_APP,
                self.web_app_path,
                checks_autopkg.STATE_NO_EXECUTABLE,
                app_usage.VERDICT_UNUSED,
                days_idle=400,
            ),
            map_entry(
                ORDINARY,
                self.ordinary_path,
                checks_autopkg.STATE_NO_RECIPE,
                app_usage.VERDICT_UNUSED,
                days_idle=195,
            ),
        ]

    def run_light(self, entries: List[checks_autopkg.MapEntry]) -> dtcommon.Light:
        """Light 3 over `entries`, with every read of the Mac answered by a fixture."""
        usage = usage_index()
        usage["threshold_days"] = THRESHOLD_DAYS
        config: Dict[str, Any] = {"autopkg": {"scope_check": False}}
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
            unittest.mock.patch.object(app_usage, "load_usage", return_value=usage),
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
            # The real Toolbox state.json is this machine's, not the fixture's.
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
            return checks_autopkg.check_autopkg(config, bootstrap=False)

    def removal_reason(self, light: dtcommon.Light) -> Optional[dtcommon.LightFailure]:
        reasons = [reason for reason in light["failures"] if reason["reason"] == "apps_unused"]
        self.assertLessEqual(len(reasons), 1, light["failures"])
        return reasons[0] if reasons else None

    def removal_row(self, entries: List[checks_autopkg.MapEntry]) -> Optional[Dict[str, Any]]:
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, entries, {})
        findings = resolutions.resolve_autopkg_overrides({"autopkg": {"recipe_map_path": map_path}})
        rows = [dict(row) for row in findings if row["category"] == "unused-apps"]
        self.assertLessEqual(len(rows), 1, rows)
        return rows[0] if rows else None


class TheLightsRemovalReason(Fixtures):
    def test_an_unused_bundle_with_no_executable_is_not_counted_as_code_to_remove(self) -> None:
        light = self.run_light(self.unused_pair())
        reason = self.removal_reason(light)
        assert reason is not None
        self.assertEqual(reason["count"], 1, "only the ordinary app has code to remove")
        removal_lines = [line for line in light["details"] if "state was" in line]
        self.assertEqual(len(removal_lines), 1, removal_lines)
        self.assertIn(ORDINARY, removal_lines[0])

    def test_an_ordinary_unused_app_still_fails_the_light_as_code_to_remove(self) -> None:
        light = self.run_light(self.unused_pair()[1:])
        reason = self.removal_reason(light)
        assert reason is not None
        self.assertEqual((reason["category"], reason["count"]), ("unused-apps", 1))

    def test_an_unused_web_app_alone_raises_no_removal_reason(self) -> None:
        self.assertIsNone(self.removal_reason(self.run_light(self.unused_pair()[:1])))

    def test_no_forecast_names_a_bundle_the_removal_reason_never_will(self) -> None:
        # "fails in 5d" is the approaching block's promise, and it would be false of the web app.
        nearing = [
            map_entry(
                WEB_APP,
                self.web_app_path,
                checks_autopkg.STATE_NO_EXECUTABLE,
                app_usage.VERDICT_IN_USE,
                days_idle=85,
                days_until_unused=5,
            ),
            map_entry(
                ORDINARY,
                self.ordinary_path,
                checks_autopkg.STATE_NO_RECIPE,
                app_usage.VERDICT_IN_USE,
                days_idle=85,
                days_until_unused=5,
            ),
        ]
        forecasts = [line for line in self.run_light(nearing)["details"] if "fails in" in line]
        self.assertEqual(len(forecasts), 1, forecasts)
        self.assertIn(ORDINARY, forecasts[0])


class TheRemovalRow(Fixtures):
    def test_an_unused_bundle_with_no_executable_is_not_offered_for_removal(self) -> None:
        row = self.removal_row(self.unused_pair())
        assert row is not None
        self.assertEqual(row["count"], 1)
        self.assertEqual([entry["name"] for entry in row["items"]], [ORDINARY])
        self.assertNotIn(WEB_APP, row["detail"])

    def test_an_ordinary_unused_app_is_still_offered_for_removal(self) -> None:
        row = self.removal_row(self.unused_pair()[1:])
        assert row is not None
        self.assertEqual([entry["name"] for entry in row["items"]], [ORDINARY])
        self.assertIn("Unpatched executable code nobody has opened", row["detail"])

    def test_the_web_app_stays_confirmed_under_its_own_state(self) -> None:
        # Exempt from removal is not dropped from the report: it is still accounted for.
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, self.unused_pair(), {})
        verified = [
            row
            for row in resolutions.build_verifications(os.path.join(self.root, "support", "x"))
            if "no executable" in row["title"]
        ]
        self.assertEqual([item["name"] for item in verified[0]["items"]], [WEB_APP + " 1.0"])

    def test_the_light_and_the_row_count_the_same_removals(self) -> None:
        # Two builders of one list. If they disagree the light fails for a count the window
        # cannot show, or the window offers a row no reason asked for.
        entries = self.unused_pair()
        reason = self.removal_reason(self.run_light(entries))
        row = self.removal_row(entries)
        assert reason is not None and row is not None
        self.assertEqual(reason["count"], row["count"])


if __name__ == "__main__":
    unittest.main()
