"""A bundle with no executable of its own is out of scope, not a missing recipe.

The worked example is `~/Applications/Claude Code URL Handler.app`, which the `claude` CLI
writes to register the `claude-cli` URL scheme. On the machine this was written on it contains
`Contents/Info.plist` and one entry in `Contents/MacOS`: `claude`, a symlink to
`~/.local/bin/claude`, which the CLI inventory already tracks. Its CFBundleVersion is a flat
1.0 that never moves, and it was filed under "matched no recipe in the org". Safari web apps are
the other shape found there: an Info.plist and an icon, no CFBundleExecutable at all.

Every bundle here is built in a temp directory. Where pyobjc is importable, the rule is also
compared against NSBundle's own answer, so the fallback it encodes is the framework's rather than
a reading of the documentation.
"""

import os
import plistlib
import shutil
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import app_provenance
import app_usage
import checks_autopkg
import coverage_report
import munki_managed
import resolutions

try:
    import Foundation  # type: ignore[import-not-found]  # pyobjc, absent under /usr/bin/python3

    NSBUNDLE_AVAILABLE = True
except ImportError:
    NSBUNDLE_AVAILABLE = False

URL_HANDLER = "Claude Code URL Handler"
URL_HANDLER_INFO = {
    "CFBundleExecutable": "claude",
    "CFBundleIdentifier": "com.anthropic.claude-code-url-handler",
    "CFBundleName": URL_HANDLER,
    "CFBundlePackageType": "APPL",
    "CFBundleURLTypes": [{"CFBundleURLSchemes": ["claude-cli"]}],
    "CFBundleVersion": "1.0",
}
# A Safari web app, as `Add to Dock` writes one: no CFBundleExecutable, nothing in MacOS.
WEB_APP_INFO = {"CFBundleIdentifier": "com.apple.Safari.WebApp.X", "LSTemplateApplication": True}


def make_bundle(
    root: str,
    name: str,
    info: Optional[Dict[str, Any]],
    executable: str = "",
    link_to: str = "",
) -> str:
    """A `.app` under root: Info.plist from `info` (none if None), and optionally one file or
    symlink in Contents/MacOS."""
    bundle = os.path.join(root, name + ".app")
    os.makedirs(os.path.join(bundle, "Contents", "MacOS"))
    if info is not None:
        with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump(info, handle)
    if executable:
        target = os.path.join(bundle, "Contents", "MacOS", executable)
        if link_to:
            os.symlink(link_to, target)
        else:
            with open(target, "w") as handle:
                handle.write("#!/bin/sh\n")
            os.chmod(target, 0o755)
    return bundle


def usage_index() -> app_usage.UsageIndex:
    # Unavailable, so every app classifies `unknown` without a database or Spotlight read.
    return {
        "available": False,
        "reason": "fixture",
        "db_path": "",
        "threshold_days": 90,
        "coverage_days": 0,
        "unmonitored_unused": False,
        "approaching_days": 14,
        "now_epoch": 0,
        "record_count": 0,
        "spotlight_count": 0,
        "last_used": {},
        "live_roots": set(),
        "developer_bundle": "",
    }


def managed_index() -> munki_managed.ManagedIndex:
    return {
        "available": False,
        "reason": "fixture",
        "item_count": 0,
        "mapped_paths": set(),
        "mapped_names": set(),
        "unmapped_items": [],
        "catalog_source": "",
        "fallback_report": "",
        "fallback_age_hours": 0.0,
        "receipt_ids": set(),
        "receipt_ids_by_item": {},
        "receipt_ids_read": False,
        "catalog_receipt_ids": set(),
        "last_run": None,
    }


def provenance_index(adhoc: List[str]) -> app_provenance.ProvenanceIndex:
    """Readable signatures, every path in `adhoc` signed ad hoc and so read as in-house."""
    return {
        "available": True,
        "reason": "",
        "authorities": {path: "" for path in adhoc},
        "teams": {},
        "restricted": set(),
        "platform": set(),
        "adhoc": set(adhoc),
        "unreadable_paths": set(),
        "updaters": {},
        "sparkle_feeds": {},
        "architectures": {},
        "requires_native": set(),
        "web_apps": {},
        "receipts": set(),
        "in_house_teams": set(),
        "unreadable": [],
    }


class TempRoot(unittest.TestCase):
    def setUp(self) -> None:
        # realpath: /var/folders is itself a symlink to /private/var, and the bundle-reached-
        # through-a-link case below needs the two spellings to be distinguishable on purpose.
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.apps = os.path.join(self.root, "Applications")
        os.makedirs(self.apps)


class WhatCountsAsNoExecutable(TempRoot):
    def test_an_info_plist_only_bundle_has_nothing_to_run(self) -> None:
        bundle = make_bundle(self.apps, "Bunpro", WEB_APP_INFO)
        reason = checks_autopkg.executable_absence(bundle)
        self.assertIn("no CFBundleExecutable", reason)
        self.assertIn("Contents/MacOS/Bunpro", reason)

    def test_a_bundle_with_its_executable_is_left_alone(self) -> None:
        bundle = make_bundle(self.apps, "Normal", {"CFBundleExecutable": "normal"}, "normal")
        self.assertEqual(checks_autopkg.executable_absence(bundle), "")

    def test_a_key_naming_a_missing_file_has_nothing_to_run(self) -> None:
        # Decided rather than defaulted: the key is a promise, and a launch cannot use a promise.
        bundle = make_bundle(self.apps, "Promised", {"CFBundleExecutable": "gone"})
        reason = checks_autopkg.executable_absence(bundle)
        self.assertIn("CFBundleExecutable names gone", reason)
        self.assertIn("not in Contents/MacOS", reason)

    def test_a_missing_key_with_a_file_at_the_bundle_name_does_have_one(self) -> None:
        # NSBundle falls back to the bundle's own name, so a missing key alone proves nothing.
        info = {"CFBundleIdentifier": "x.fallback"}
        bundle = make_bundle(self.apps, "Fallback", info, "Fallback")
        self.assertEqual(checks_autopkg.executable_absence(bundle), "")

    def test_the_fallback_is_the_bundle_name_and_not_cfbundlename(self) -> None:
        info = {"CFBundleIdentifier": "x.wrapper", "CFBundleName": "Inner"}
        bundle = make_bundle(self.apps, "Wrapper", info, "Inner")
        self.assertIn("no Contents/MacOS/Wrapper", checks_autopkg.executable_absence(bundle))

    def test_a_symlink_to_nothing_has_nothing_to_run(self) -> None:
        info = {"CFBundleExecutable": "tool"}
        missing = os.path.join(self.root, "nowhere", "tool")
        bundle = make_bundle(self.apps, "Dangling", info, "tool", link_to=missing)
        self.assertIn("not in Contents/MacOS", checks_autopkg.executable_absence(bundle))

    def test_a_symlink_out_of_the_bundle_is_named_by_its_first_hop(self) -> None:
        # The URL handler's shape: MacOS/claude -> ~/.local/bin/claude -> versions/<n>. The note
        # names the middle link, which a person recognizes, and not the versioned file, which
        # changes every time `claude update` runs.
        versions = os.path.join(self.root, "share", "claude", "versions")
        local_bin = os.path.join(self.root, "local", "bin")
        os.makedirs(versions)
        os.makedirs(local_bin)
        versioned = os.path.join(versions, "2.1.290")
        with open(versioned, "w") as handle:
            handle.write("binary\n")
        shim = os.path.join(local_bin, "claude")
        os.symlink(versioned, shim)
        bundle = make_bundle(self.apps, URL_HANDLER, URL_HANDLER_INFO, "claude", link_to=shim)
        reason = checks_autopkg.executable_absence(bundle)
        self.assertIn("links to {}, outside the bundle".format(shim), reason)
        self.assertNotIn("2.1.290", reason)

    def test_a_symlink_that_stays_inside_the_bundle_is_its_own_code(self) -> None:
        bundle = make_bundle(
            self.apps, "Inside", {"CFBundleExecutable": "tool"}, "tool", "../Resources/tool"
        )
        os.makedirs(os.path.join(bundle, "Contents", "Resources"))
        with open(os.path.join(bundle, "Contents", "Resources", "tool"), "w") as handle:
            handle.write("#!/bin/sh\n")
        self.assertEqual(checks_autopkg.executable_absence(bundle), "")

    def test_a_bundle_reached_through_a_symlink_still_owns_its_executable(self) -> None:
        # /Applications/Safari.app is a link into a cryptex; its executable resolves inside the
        # bundle the link points at, and comparing against the listed path would call it foreign.
        real = make_bundle(self.root, "Real", {"CFBundleExecutable": "real"}, "real")
        listed = os.path.join(self.apps, "Listed.app")
        os.symlink(real, listed)
        self.assertEqual(checks_autopkg.executable_absence(listed), "")

    def test_an_unreadable_info_plist_is_unknown_and_stays_in_the_pipeline(self) -> None:
        # An iPad app's plist sits in a wrapper. Calling it executable-less because the read
        # failed would excuse real code on the strength of an error.
        no_plist = make_bundle(self.apps, "Wrapped", None)
        self.assertEqual(checks_autopkg.executable_absence(no_plist), "")
        corrupt = make_bundle(self.apps, "Corrupt", None)
        with open(os.path.join(corrupt, "Contents", "Info.plist"), "w") as handle:
            handle.write("<plist><dict><key>unterminated")
        self.assertEqual(checks_autopkg.executable_absence(corrupt), "")


class ATornInfoPlistDoesNotFailTheScan(TempRoot):
    def test_a_truncated_xml_plist_is_scanned_as_unread_rather_than_raised(self) -> None:
        # expat's error is not a ValueError. Escaping scan_installed_apps, it failed light 3 as a
        # whole with "ExpatError: no element found", naming no bundle and checking nothing else.
        torn = make_bundle(self.apps, "Torn", None)
        with open(os.path.join(torn, "Contents", "Info.plist"), "w") as handle:
            handle.write("<plist><dict><key>unterminated")
        make_bundle(self.apps, "Normal", {"CFBundleShortVersionString": "2.0"}, "Normal")
        installed = checks_autopkg.scan_installed_apps([self.apps])
        self.assertEqual((installed["Torn"]["version"], installed["Torn"]["bundle_id"]), ("", ""))
        self.assertEqual(installed["Normal"]["version"], "2.0")


@unittest.skipUnless(NSBUNDLE_AVAILABLE, "pyobjc is not importable under this interpreter")
class AgreesWithNSBundle(TempRoot):
    """The rule's first two shapes restate CFBundle's own lookup, so the framework is the judge.

    The symlink-out shape is deliberately not CFBundle's: NSBundle happily returns a path to a
    link that leaves the bundle, and the rule says that path is somebody else's code.
    """

    def framework_executable(self, bundle: str) -> Optional[str]:
        # pyobjc builds its members at import, so static analysis cannot see NSBundle.
        # pylint: disable-next=no-member
        bundle_class = Foundation.NSBundle  # ty: ignore[missing-attribute]
        loaded = bundle_class.bundleWithPath_(bundle)
        return None if loaded is None else loaded.executablePath()

    def assert_agrees(self, bundle: str) -> None:
        framework_has_one = self.framework_executable(bundle) is not None
        rule_has_one = checks_autopkg.executable_absence(bundle) == ""
        self.assertEqual(rule_has_one, framework_has_one, bundle)

    def test_every_in_bundle_shape_matches_the_framework(self) -> None:
        dangling = os.path.join(self.root, "nowhere")
        shapes = [
            make_bundle(self.apps, "NoKeyNoFile", {"CFBundleIdentifier": "x.a"}),
            make_bundle(self.apps, "NoKeyFallback", {"CFBundleIdentifier": "x.b"}, "NoKeyFallback"),
            make_bundle(self.apps, "KeyMissing", {"CFBundleExecutable": "tool"}),
            make_bundle(self.apps, "KeyPresent", {"CFBundleExecutable": "tool"}, "tool"),
            make_bundle(self.apps, "KeyDangling", {"CFBundleExecutable": "tool"}, "tool", dangling),
            make_bundle(self.apps, "Wrapper", {"CFBundleName": "Inner"}, "Inner"),
        ]
        for bundle in shapes:
            self.assert_agrees(bundle)

    def test_the_symlink_out_shape_is_where_the_rule_departs_on_purpose(self) -> None:
        bundle = make_bundle(self.apps, "LinkOut", {"CFBundleExecutable": "sh"}, "sh", "/bin/sh")
        self.assertIsNotNone(self.framework_executable(bundle))
        self.assertNotEqual(checks_autopkg.executable_absence(bundle), "")


class WhereTheBundleLands(TempRoot):
    """Classified, recorded and confirmed - never `no_recipe`, and never missing from the report."""

    def classify(
        self, lookup: Dict[str, Any], adhoc: Optional[List[str]] = None
    ) -> Dict[str, checks_autopkg.MapEntry]:
        installed = checks_autopkg.scan_installed_apps([self.apps])
        entries = checks_autopkg.refresh_map_entries(
            installed,
            lookup,
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index(adhoc or []),
            set(),
            {},
            "",
        )
        self.installed = installed
        return {entry["app"]: entry for entry in entries}

    def build_fixture_apps(self) -> None:
        make_bundle(self.apps, "Bunpro", WEB_APP_INFO)
        make_bundle(self.apps, URL_HANDLER, URL_HANDLER_INFO, "claude", "/bin/sh")
        make_bundle(self.apps, "Promised", {"CFBundleExecutable": "gone"})
        make_bundle(self.apps, "Normal", {"CFBundleExecutable": "normal"}, "normal")

    def test_each_executable_less_shape_lands_out_of_scope_with_its_reason(self) -> None:
        self.build_fixture_apps()
        by_app = self.classify({})
        for app in ("Bunpro", URL_HANDLER, "Promised"):
            self.assertEqual(by_app[app]["state"], checks_autopkg.STATE_NO_EXECUTABLE, app)
            self.assertTrue(by_app[app]["recipe_note"], "{} has no reason".format(app))
        self.assertIn("links to /bin/sh", by_app[URL_HANDLER]["recipe_note"])
        self.assertIn("names gone", by_app["Promised"]["recipe_note"])

    def test_a_bundle_with_an_executable_takes_the_unchanged_path(self) -> None:
        self.build_fixture_apps()
        by_app = self.classify({})
        self.assertEqual(by_app["Normal"]["state"], checks_autopkg.STATE_NO_RECIPE)
        self.assertEqual(by_app["Normal"]["recipe_note"], "")
        option = {
            "identifier": "com.example.install.Normal",
            "shortname": "Normal",
            "recipe_type": "install",
            "repo": "example-recipes",
            "repo_configured": True,
        }
        by_app = self.classify({"normal": {"install": [option]}})
        self.assertEqual(by_app["Normal"]["state"], checks_autopkg.STATE_NEEDS_OVERRIDE)

    def test_no_executable_is_decided_before_who_patches_it(self) -> None:
        # A Safari web app is signed ad hoc, which provenance reads as in-house. "In-house" says
        # somebody here publishes code with no upstream; this bundle publishes no code at all.
        self.build_fixture_apps()
        web_app = os.path.join(self.apps, "Bunpro.app")
        normal = os.path.join(self.apps, "Normal.app")
        by_app = self.classify({}, adhoc=[web_app, normal])
        self.assertEqual(by_app["Bunpro"]["state"], checks_autopkg.STATE_NO_EXECUTABLE)
        self.assertEqual(by_app["Normal"]["state"], checks_autopkg.STATE_IN_HOUSE)

    def test_a_recipe_match_does_not_pull_it_back_into_the_pipeline(self) -> None:
        self.build_fixture_apps()
        option = {
            "identifier": "com.example.install.Bunpro",
            "shortname": "Bunpro",
            "recipe_type": "install",
            "repo": "example-recipes",
            "repo_configured": True,
        }
        by_app = self.classify({"bunpro": {"install": [option]}})
        self.assertEqual(by_app["Bunpro"]["state"], checks_autopkg.STATE_NO_EXECUTABLE)
        # Recorded, as the covered-elsewhere states record it, so the map still shows the match.
        self.assertEqual(by_app["Bunpro"]["available_types"], ["install"])

    def test_it_is_confirmed_in_the_window_and_absent_from_the_missing_recipe_row(self) -> None:
        self.build_fixture_apps()
        by_app = self.classify({})
        map_path = os.path.join(self.root, "support", "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, list(by_app.values()), self.installed)
        status_path = os.path.join(self.root, "support", "status.json")

        verified = [
            row
            for row in resolutions.build_verifications(status_path)
            if "no executable" in row["title"]
        ]
        self.assertEqual(len(verified), 1, "the bundles disappeared from the report")
        self.assertEqual(verified[0]["category"], "autopkg-recipes")
        self.assertEqual(verified[0]["count"], 3)
        names = " ".join(entry["name"] for entry in verified[0]["items"])
        for app in ("Bunpro", URL_HANDLER, "Promised"):
            self.assertIn(app, names)
        self.assertNotIn("Normal", names)

        findings = resolutions.resolve_autopkg_overrides({"autopkg": {"recipe_map_path": map_path}})
        no_recipe = [row for row in findings if "matched no recipe" in row["title"]]
        self.assertEqual(len(no_recipe), 1)
        self.assertEqual(no_recipe[0]["count"], 1, "only Normal lacks a recipe")
        self.assertNotIn(URL_HANDLER, no_recipe[0]["detail"])

    def test_the_light_details_name_each_bundle_and_why(self) -> None:
        self.build_fixture_apps()
        by_app = self.classify({})
        by_state: Dict[str, List[checks_autopkg.MapEntry]] = {}
        for entry in by_app.values():
            by_state.setdefault(entry["state"], []).append(entry)
        lines = checks_autopkg.describe_map(self.installed, by_state, "", "fixture")
        self.assertIn("  no executable of its own, so nothing to patch: 3", lines)
        self.assertTrue(
            any(line.startswith("    no executable: " + URL_HANDLER + " (") for line in lines)
        )


class DowntimerUpdatesItself(TempRoot):
    """Downtimer's own bundle is its updater's, wherever it is installed: never `no_recipe`."""

    DOWNTIMER_INFO = {
        "CFBundleExecutable": "Downtimer",
        "CFBundleIdentifier": "com.github.arubdesu.downtimer",
        "CFBundleName": "Downtimer",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": "0.1.0",
    }

    def entries(self, roots: List[str], adhoc: List[str]) -> List[checks_autopkg.MapEntry]:
        return checks_autopkg.refresh_map_entries(
            checks_autopkg.scan_installed_apps(roots),
            {},
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index(adhoc),
            set(),
            {},
            "",
        )

    def preferences(self, values: Dict[str, Any]) -> Any:
        # The user's real domain is never read: the updater's switch comes from `values`.
        return mock.patch.object(
            checks_autopkg.dtcommon, "effective_preferences", return_value=(values, {})
        )

    def test_its_own_bundle_is_covered_elsewhere_in_either_applications_folder(self) -> None:
        home_apps = os.path.join(self.root, "home", "Applications")
        os.makedirs(home_apps)
        cases: Tuple[Tuple[Dict[str, Any], str], ...] = (
            ({}, checks_autopkg.STATE_UPDATES_ITSELF),
            ({"UpdatesDisabled": False}, checks_autopkg.STATE_UPDATES_ITSELF),
            ({"UpdatesDisabled": True}, checks_autopkg.STATE_UPDATES_OFF),
        )
        for root in (self.apps, home_apps):
            for values, state in cases:
                with self.subTest(root=root, values=values), self.preferences(values):
                    bundle = make_bundle(root, "Downtimer", self.DOWNTIMER_INFO, "Downtimer")
                    # Ad hoc signed, as a development build is, which would otherwise read
                    # in-house.
                    (entry,) = self.entries([root], [bundle])
                    self.assertEqual(entry["state"], state)
                    self.assertIn(entry["state"], checks_autopkg.COVERED_ELSEWHERE_STATES)
                    self.assertIn(entry["state"], resolutions.MAP_STATES_UNREPORTED)
                    shutil.rmtree(bundle)

    def test_neither_state_is_listed_as_work(self) -> None:
        for state in (checks_autopkg.STATE_UPDATES_ITSELF, checks_autopkg.STATE_UPDATES_OFF):
            with self.subTest(state=state):
                recipe_map = {"entries": [{"app": "Downtimer", "state": state}]}
                block = coverage_report.render_apps(recipe_map)
                self.assertNotIn("unrecognized state", block)
                self.assertIn("so 0 are in scope", block)

    def test_another_app_with_no_recipe_is_still_no_recipe(self) -> None:
        # The control: the same bundle under another identifier reaches `no_recipe`.
        info = dict(self.DOWNTIMER_INFO, CFBundleIdentifier="com.example.notdowntimer")
        make_bundle(self.apps, "Downtimer", info, "Downtimer")
        with self.preferences({"UpdatesDisabled": True}):
            (entry,) = self.entries([self.apps], [])
        self.assertEqual(entry["state"], checks_autopkg.STATE_NO_RECIPE)


class CoverageReportCountsItOutOfScope(unittest.TestCase):
    def test_the_state_is_known_and_kept_out_of_the_denominator(self) -> None:
        recipe_map = {
            "entries": [
                {"app": URL_HANDLER, "state": "no_executable"},
                {"app": "Falcon", "state": "no_recipe"},
            ]
        }
        block = coverage_report.render_apps(recipe_map)
        self.assertIn("| `no_executable` | 1 |", block)
        self.assertNotIn("unrecognized state", block)
        self.assertIn("so 1 are in scope", block)


if __name__ == "__main__":
    unittest.main()
