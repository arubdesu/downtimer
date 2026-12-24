"""A Chromium browser's web-app shim is the browser's, never in-house, and never a finding.

Chrome writes a stub `.app` into `~/Applications/Chrome Apps.localized` for each installed web
app. Its executable is Chrome's `app_mode_loader`, its `CrBundleIdentifier` is
`com.google.Chrome`, and it is ad hoc signed with no team, which the in-house rule reads. The web
app behind it updates with Chrome or from the web, so there is no resolution to hand over: the
shim is counted on light 3's details line and appears in no row, confirmed or blocking.

Every bundle is built in a temp directory from the fields a real shim has; no test reads the host.
"""

import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import app_provenance
import app_usage
import checks_autopkg
import coverage_report
import dtcommon
import resolutions
from test_executable_absence import make_bundle, managed_index, usage_index

SHIM = "Phish Alert"
# The fields that decide, as measured on a Chrome 149 shim; the extension id is made up.
SHIM_INFO: Dict[str, Any] = {
    "CFBundleExecutable": "app_mode_loader",
    "CFBundleIdentifier": "com.google.Chrome.app.abcdefghijklmnopabcdefghijklmnop",
    "CFBundleShortVersionString": "",
    "CFBundleVersion": "7827.156",
    "CrAppModeIsAdhocSigned": True,
    "CrBundleIdentifier": "com.google.Chrome",
}
TOOL = "Local Tool"
TOOL_INFO: Dict[str, Any] = {"CFBundleExecutable": "tool", "CFBundleIdentifier": "com.example.t"}
# No helper is reachable, so only the Info.plist read can answer.
NO_HELPER: Dict[str, Any] = {"tool_paths": {"provenance_helper": "/nonexistent/helper"}}


class TempApps(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.apps = os.path.join(self.root, "Chrome Apps.localized")
        os.makedirs(self.apps)


class RecognizedByItsOwnFields(TempApps):
    def test_a_chrome_shim_names_its_browser(self) -> None:
        shim = make_bundle(self.apps, SHIM, SHIM_INFO, "app_mode_loader")
        self.assertEqual(app_provenance.web_app_browser(shim), "com.google.Chrome")

    def test_either_field_alone_is_not_a_shim(self) -> None:
        loader_only = make_bundle(
            self.apps, "Loader", dict(SHIM_INFO, CrBundleIdentifier="com.example.browser")
        )
        browser_only = make_bundle(self.apps, "Browser", dict(SHIM_INFO, CFBundleExecutable="x"))
        self.assertEqual(app_provenance.web_app_browser(loader_only), "")
        self.assertEqual(app_provenance.web_app_browser(browser_only), "")

    def test_an_unreadable_plist_is_not_a_shim(self) -> None:
        torn = make_bundle(self.apps, "Torn", None)
        with open(os.path.join(torn, "Contents", "Info.plist"), "w") as handle:
            handle.write("<?xml version='1.0'?><plist><dict><key>")
        self.assertEqual(app_provenance.web_app_browser(torn), "")

    def test_it_is_recognized_with_the_provenance_helper_unavailable(self) -> None:
        shim = make_bundle(self.apps, SHIM, SHIM_INFO, "app_mode_loader")
        tool = make_bundle(self.apps, TOOL, TOOL_INFO, "tool")
        index = app_provenance.load_provenance(NO_HELPER, [shim, tool])
        self.assertFalse(index["available"])
        self.assertEqual(index["web_apps"], {shim: "com.google.Chrome"})
        self.assertEqual(
            app_provenance.classify(index, shim, SHIM_INFO["CFBundleIdentifier"], set()),
            app_provenance.PROVENANCE_BROWSER_WEB_APP,
        )


class ClassifiedAsTheBrowsers(TempApps):
    def classify(self) -> Dict[str, checks_autopkg.MapEntry]:
        """Both bundles ad hoc signed with no team, as the helper reports a real shim."""
        make_bundle(self.apps, SHIM, SHIM_INFO, "app_mode_loader")
        make_bundle(self.apps, TOOL, TOOL_INFO, "tool")
        self.installed = checks_autopkg.scan_installed_apps([self.apps])
        paths = [bundle["path"] for bundle in self.installed.values()]
        index = app_provenance.load_provenance(NO_HELPER, paths)
        index["available"] = True
        # A dict comprehension: every scanned bundle read with no signing authority.
        index["authorities"] = {path: "" for path in paths}
        index["adhoc"] = set(paths)
        entries = checks_autopkg.refresh_map_entries(
            self.installed, {}, {}, {}, usage_index(), managed_index(), index, set(), {}, ""
        )
        return {entry["app"]: entry for entry in entries}

    def test_the_shim_is_not_in_house_and_the_ad_hoc_tool_still_is(self) -> None:
        by_app = self.classify()
        self.assertEqual(by_app[SHIM]["state"], checks_autopkg.STATE_BROWSER_WEB_APP)
        self.assertEqual(by_app[TOOL]["state"], checks_autopkg.STATE_IN_HOUSE)

    def test_no_window_row_names_the_shim(self) -> None:
        by_app = self.classify()
        support = os.path.join(self.root, "support")
        map_path = os.path.join(support, "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, list(by_app.values()), self.installed)
        with unittest.mock.patch.object(dtcommon, "log") as logged:
            findings = resolutions.resolve_autopkg_overrides(
                {"autopkg": {"recipe_map_path": map_path}}
            )
        verified = resolutions.build_verifications(os.path.join(support, "status.json"))
        # Every row's title, detail and item names, flattened to one string per row.
        rendered = [
            " ".join(
                [str(row["title"]), str(row["detail"])]
                + [str(item["name"]) for item in row["items"]]
            )
            for row in list(findings) + list(verified)
        ]
        self.assertFalse([text for text in rendered if SHIM in text], "a row names the shim")
        self.assertTrue([text for text in rendered if TOOL in text], "the control has no row")
        # Accounted for by the consumer, so no "nothing handles" line for the new state.
        self.assertFalse([call for call in logged.call_args_list if "nothing handles" in str(call)])

    def test_the_details_line_counts_it(self) -> None:
        by_app = self.classify()
        by_state = checks_autopkg.group_by_state(list(by_app.values()))
        lines = checks_autopkg.describe_map(self.installed, by_state, "", "fixture")
        self.assertIn("  browser web-app shims, which their browser keeps: 1", lines)
        self.assertFalse([line for line in lines if SHIM in line], "details name the shim")


class NeverOfferedForRemoval(TempApps):
    def unused_shim(self) -> List[Dict[str, Any]]:
        path = make_bundle(self.apps, SHIM, SHIM_INFO, "app_mode_loader")
        return [
            {
                "app": SHIM,
                "path": path,
                "state": checks_autopkg.STATE_BROWSER_WEB_APP,
                "usage": app_usage.VERDICT_UNUSED,
            }
        ]

    def test_the_row_builder_skips_an_unused_shim(self) -> None:
        self.assertEqual(resolutions.removal_candidates(self.unused_shim()), [])

    def test_the_light_skips_an_unused_shim(self) -> None:
        entry: Any = self.unused_shim()[0]
        self.assertFalse(checks_autopkg.holds_own_code(entry))


class CoverageReportCountsItOutOfScope(unittest.TestCase):
    def test_the_state_is_known_and_kept_out_of_the_denominator(self) -> None:
        recipe_map = {
            "entries": [
                {"app": SHIM, "state": "browser_web_app"},
                {"app": "Falcon", "state": "no_recipe"},
            ]
        }
        block = coverage_report.render_apps(recipe_map)
        self.assertIn("| `browser_web_app` | 1 |", block)
        self.assertNotIn("unrecognized state", block)


if __name__ == "__main__":
    unittest.main()
