"""Pure-function tests for provenance, munki mapping, and the light-2 helpers."""

import ast
import contextlib
import datetime
import inspect
import json
import os
import pathlib
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, cast

import app_provenance
import app_removal
import app_usage
import artifacts
import batch_handover
import categories
import checks_apple
import checks_autopkg
import checks_git
import cli_removal
import cli_tools
import coverage_report
import dtcommon
import dtconfig
import host_guard
import munki_managed
import pin_reports
import recheck_scenes
import recipe_index
import resolution_model
import resolutions
import resolvers_git
import team_managed
import typed_fixtures

# The Git light on: a re-check of a Git category answers nothing while it is off.
GIT_ON = {"git": {"enabled": True}}

AUTOPKG_DOMAIN = resolution_model.AUTOPKG_PREFERENCES_DOMAIN


def provenance(
    authorities=None,
    teams=None,
    restricted=None,
    receipts=None,
    in_house=None,
    available=True,
    platform=None,
    adhoc=None,
    unreadable_paths=None,
):
    return {
        "available": available,
        "reason": "",
        "authorities": authorities or {},
        "teams": teams or {},
        "restricted": restricted or set(),
        "platform": platform or set(),
        "adhoc": adhoc or set(),
        "unreadable_paths": unreadable_paths or set(),
        "updaters": {},
        "sparkle_feeds": {},
        "architectures": {},
        "requires_native": set(),
        "web_apps": {},
        "receipts": receipts or set(),
        "in_house_teams": in_house if in_house is not None else {"TEAMID0000"},
        "unreadable": [],
    }


class Provenance(unittest.TestCase):
    """Who patches an app. The Apple-signed-but-not-OS-bundled case is the trap."""

    def test_apple_signed_and_sip_protected_is_os_bundled(self):
        idx = provenance(
            authorities={"/Applications/Safari.app": "macOS Software Signing"},
            restricted={"/Applications/Safari.app"},
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Safari.app", "com.apple.Safari", set()),
            app_provenance.PROVENANCE_APPLE,
        )

    def test_apple_signed_without_sip_is_not_os_bundled(self):
        # Xcode: Apple signs everything it ships, including hand-downloaded developer tools that
        # nothing patches. Crediting the authority alone would have hidden a stale Xcode.
        idx = provenance(authorities={"/Applications/Xcode.app": "Software Signing"})
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Xcode.app", "com.apple.dt.Xcode", set()),
            app_provenance.PROVENANCE_THIRD_PARTY,
        )

    def test_a_receipt_alone_is_store_managed(self):
        # No longer a filesystem probe inside classify: the helper reports it, so the whole
        # function is pure and a test needs no real bundle on disk.
        idx = provenance(
            authorities={"/Applications/Keynote.app": "Apple Mac OS Application Signing"},
            receipts={"/Applications/Keynote.app"},
        )
        self.assertEqual(
            app_provenance.classify(
                idx, "/Applications/Keynote.app", "com.apple.iWork.Keynote", set()
            ),
            app_provenance.PROVENANCE_MAC_APP_STORE,
        )

    def test_receipt_outranks_an_apple_sip_bundle(self):
        # Contrived, but pins the precedence: a store install is a store install.
        idx = provenance(
            authorities={"/Applications/X.app": "macOS Software Signing"},
            restricted={"/Applications/X.app"},
            receipts={"/Applications/X.app"},
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/X.app", "com.x", set()),
            app_provenance.PROVENANCE_MAC_APP_STORE,
        )

    def test_unreadable_bundles_are_recorded_not_silently_third_party(self):
        idx = provenance(authorities={"/Applications/X.app": ""})
        idx["unreadable"] = ["X.app: SecStaticCodeCreateWithPath: -67062"]
        self.assertIn("unreadable", app_provenance.describe(idx))

    def test_ipad_app_authority_is_store_managed(self):
        idx = provenance(
            authorities={"/Applications/Nihongo.app": "Apple iPhone OS Application Signing"}
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Nihongo.app", "com.x", set()),
            app_provenance.PROVENANCE_MAC_APP_STORE,
        )

    def test_configured_bundle_id_forces_store_managed(self):
        idx = provenance(authorities={"/Applications/Xcode.app": "Software Signing"})
        self.assertEqual(
            app_provenance.classify(
                idx, "/Applications/Xcode.app", "com.apple.dt.Xcode", {"com.apple.dt.Xcode"}
            ),
            app_provenance.PROVENANCE_MAC_APP_STORE,
        )

    def test_in_house_team_is_in_house(self):
        idx = provenance(
            authorities={"/Applications/ExampleApp.app": "Developer ID Application: Example Corp"},
            teams={"/Applications/ExampleApp.app": "TEAMID0000"},
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/ExampleApp.app", "com.x", set()),
            app_provenance.PROVENANCE_IN_HOUSE,
        )

    def test_unsigned_is_in_house(self):
        # Read perfectly well, and it has no authority: nothing upstream publishes a recipe for
        # a bundle nobody signed.
        idx = provenance(authorities={"/Applications/InNOut.app": ""})
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/InNOut.app", "com.x", set()),
            app_provenance.PROVENANCE_IN_HOUSE,
        )

    def test_adhoc_is_in_house_on_the_evidence_rather_than_the_absence(self):
        idx = provenance(
            authorities={"/Applications/Local.app": ""}, adhoc={"/Applications/Local.app"}
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Local.app", "com.x", set()),
            app_provenance.PROVENANCE_IN_HOUSE,
        )

    def test_a_bundle_nobody_could_read_is_not_claimed_as_ours(self):
        """An absence of knowledge is not an absence of signature.

        Both arrive with an empty authority, and treating them alike filed an app whose
        signature could not be read as something this operator's own team builds — the most
        reassuring possible way to be wrong about who patches it.
        """
        idx = provenance(
            authorities={"/Applications/Sealed.app": ""},
            unreadable_paths={"/Applications/Sealed.app"},
        )
        self.assertNotEqual(
            app_provenance.classify(idx, "/Applications/Sealed.app", "com.x", set()),
            app_provenance.PROVENANCE_IN_HOUSE,
        )

    def test_a_platform_binary_is_apples_however_the_authority_reads(self):
        # The flag `codesign` prints as `Platform identifier=`, rather than a name that could be
        # reworded between releases.
        idx = provenance(
            authorities={"/Applications/Safari.app": "something else entirely"},
            platform={"/Applications/Safari.app"},
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Safari.app", "com.apple.Safari", set()),
            app_provenance.PROVENANCE_APPLE,
        )

    def test_third_party_developer_id_stays_autopkgs_problem(self):
        idx = provenance(
            authorities={"/Applications/Falcon.app": "Developer ID Application: CrowdStrike Inc."},
            teams={"/Applications/Falcon.app": "X9E956P446"},
        )
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/Falcon.app", "com.x", set()),
            app_provenance.PROVENANCE_THIRD_PARTY,
        )

    def test_unavailable_index_leaves_everything_third_party(self):
        idx = provenance(available=False)
        self.assertEqual(
            app_provenance.classify(idx, "/Applications/X.app", "com.x", set()),
            app_provenance.PROVENANCE_THIRD_PARTY,
        )


class MunkiMapping(unittest.TestCase):
    def test_an_unmatched_app_is_not_unused_while_munkis_reading_is_unknown(self):
        # `FalconSensor`, `CrowdStrike Falcon Sensor` and `Falcon.app` normalize apart, so with
        # the catalog unread nothing matched it, and it was filed unused with a removal.
        from test_executable_absence import make_bundle, managed_index, usage_index

        with tempfile.TemporaryDirectory() as root:
            make_bundle(root, "Falcon", {"CFBundleIdentifier": "com.crowdstrike.falcon.App"}, "f")
            installed = checks_autopkg.scan_installed_apps([root])
            index = app_provenance.load_provenance(
                {"tool_paths": {"provenance_helper": "/nonexistent/helper"}}, []
            )
            for read, expected in ((False, False), (True, True)):
                managed = managed_index()
                managed["available"], managed["receipt_ids_read"] = True, read
                with (
                    self.subTest(read=read),
                    unittest.mock.patch.object(
                        app_usage, "classify", return_value=(app_usage.VERDICT_UNUSED, 200)
                    ),
                    unittest.mock.patch.object(
                        app_usage,
                        "apply_launch_guard",
                        lambda verdict, days, *rest: (verdict, days),
                    ),
                ):
                    (entry,) = checks_autopkg.refresh_map_entries(
                        installed, {}, {}, {}, usage_index(), managed, index, set(), {}, ""
                    )
                self.assertEqual(entry["usage"] == app_usage.VERDICT_UNUSED, expected)
                # What the light then did not check is said, and never fails it.
                gaps = checks_autopkg.munki_usage_gap([entry])
                self.assertEqual(len(gaps), 0 if read else 1)
                if not read:
                    self.assertEqual(gaps[0]["would_add_count"], 1)
                    self.assertFalse(gaps[0]["blocks"])
                    self.assertIn("unused", dtcommon.coverage_summary(gaps))

    def test_normalize_collapses_spacing_and_case(self):
        self.assertEqual(munki_managed.normalize("Cloudflare WARP"), "cloudflarewarp")
        self.assertEqual(
            munki_managed.normalize("CloudflareWARP"), munki_managed.normalize("Cloudflare WARP")
        )

    def test_pkginfo_app_paths_reads_both_delivery_mechanisms(self):
        entry = {
            "installs": [
                {"type": "application", "path": "/Applications/Zoom.app"},
                {"type": "file", "path": "/etc/not-an-app"},
            ],
            "items_to_copy": [
                {"destination_path": "/Applications", "destination_item": "Dialog.app"}
            ],
        }
        self.assertEqual(
            munki_managed.pkginfo_app_paths(entry),
            {"/Applications/Zoom.app", "/Applications/Dialog.app"},
        )

    def test_bundle_root_truncates_to_the_enclosing_app(self):
        # The real CrowdStrike pkginfo: a versioned binary inside the bundle, not the bundle.
        self.assertEqual(
            munki_managed.bundle_root("/Applications/Falcon.app/Contents/Resources/falconctl"),
            "/Applications/Falcon.app",
        )
        self.assertEqual(
            munki_managed.bundle_root("/Applications/Zoom.app"), "/Applications/Zoom.app"
        )
        # A component has to *end* in .app, or a backup directory would exempt the real app.
        self.assertEqual(munki_managed.bundle_root("/Applications/Foo.app.bak/thing"), "")
        self.assertEqual(munki_managed.bundle_root("/usr/local/bin/falconctl"), "")
        self.assertEqual(munki_managed.bundle_root(""), "")

    def test_item_declaring_a_file_inside_a_bundle_is_mapped_not_unmapped(self):
        """Regression: Falcon reached recipe classification as an app nobody patches.

        Every part of the name path normalizes apart - item `FalconSensor`, display name
        `CrowdStrike Falcon Sensor`, app `Falcon` - so the declared path is the only evidence
        that reaches it, and requiring that path to end in `.app` discarded it.
        """
        import plistlib

        catalog = [
            {
                "name": "FalconSensor",
                "display_name": "CrowdStrike Falcon Sensor",
                "installs": [
                    {
                        "type": "file",
                        "path": "/Applications/Falcon.app/Contents/Resources/falconctl",
                    }
                ],
            }
        ]
        with tempfile.TemporaryDirectory() as catalog_dir:
            with open(os.path.join(catalog_dir, "Workstations"), "wb") as handle:
                plistlib.dump(catalog, handle)
            paths, display_names, mapped = munki_managed.read_catalog_paths(
                catalog_dir, {"FalconSensor"}
            )
        self.assertEqual(paths, {"/Applications/Falcon.app"})
        self.assertEqual(display_names, {"CrowdStrike Falcon Sensor"})
        self.assertEqual(mapped, {"FalconSensor"})
        index = typed_fixtures.managed_index(
            item_count=1,
            mapped_paths=paths,
            mapped_names={munki_managed.normalize("FalconSensor")},
        )
        self.assertTrue(munki_managed.is_managed(index, "Falcon", "/Applications/Falcon.app"))

    def test_newest_archived_report_prefers_newest_mtime_and_ignores_strangers(self):
        """mtime, not the filename stamp: munki's Swift port names the archive from `Date()`
        at rotation while the rename preserves the mtime of the run that wrote the contents,
        so the two disagree and only mtime dates the data."""
        with tempfile.TemporaryDirectory() as archive_dir:

            def write(name, age_hours):
                target = os.path.join(archive_dir, name)
                with open(target, "w") as handle:
                    handle.write("x")
                stamp = time.time() - age_hours * 3600.0
                os.utime(target, (stamp, stamp))
                return target

            write("ManagedInstallReport-2026-01-01-000000.plist", 40)
            newest = write("ManagedInstallReport-2026-01-02-000000.plist", 4)
            write("ManagedInstallReport-2026-01-03-000000.plist.bak", 1)
            write("SomethingElse.plist", 1)
            found, age_hours = munki_managed.newest_archived_report(archive_dir, 7)
        self.assertEqual(found, newest)
        self.assertAlmostEqual(age_hours, 4.0, places=1)

    def test_newest_archived_report_refuses_a_stale_archive_and_a_missing_directory(self):
        # Past the bound munki has not completed a run in a week, so the archive is no longer
        # evidence of what is managed today.
        with tempfile.TemporaryDirectory() as archive_dir:
            target = os.path.join(archive_dir, "ManagedInstallReport-2026-01-01-000000.plist")
            with open(target, "w") as handle:
                handle.write("x")
            stamp = time.time() - 9 * 24 * 3600.0
            os.utime(target, (stamp, stamp))
            self.assertEqual(munki_managed.newest_archived_report(archive_dir, 7), ("", 0.0))
            # A zero bound disables the age check rather than rejecting everything.
            unbounded, _ = munki_managed.newest_archived_report(archive_dir, 0)
            self.assertEqual(unbounded, target)
        self.assertEqual(
            munki_managed.newest_archived_report("/nonexistent/Archives", 7), ("", 0.0)
        )

    def test_an_archive_folder_that_does_not_list_leaves_ownership_unknown(self):
        # No live report and an archive folder this user cannot list read as "munki does not
        # manage this Mac", and every receipt was offered `--forget`.
        with tempfile.TemporaryDirectory() as root:
            archive_dir = os.path.join(root, "Archives")
            os.makedirs(archive_dir)
            os.chmod(archive_dir, 0)
            try:
                managed = munki_managed.load_managed(
                    {
                        "autopkg": {
                            "usage": {
                                "munki_report_path": os.path.join(root, "absent.plist"),
                                "munki_archive_dir": archive_dir,
                                "munki_catalog_dir": os.path.join(root, "catalogs"),
                            }
                        }
                    }
                )
            finally:
                os.chmod(archive_dir, 0o755)
            self.assertFalse(managed["receipt_ids_read"])
            self.assertTrue(munki_managed.ownership_unknown(managed))
            self.assertIn("Archives", managed["reason"])

    def test_is_managed_matches_exact_path_then_normalized_name(self):
        idx = typed_fixtures.managed_index(
            item_count=2,
            mapped_paths={"/Applications/zoom.us.app"},
            mapped_names={"managedsoftwarecenter"},
        )
        # Path match is what gets `Zoom` onto `zoom.us.app`; no name match would.
        self.assertTrue(munki_managed.is_managed(idx, "zoom.us", "/Applications/zoom.us.app"))
        # Display-name match is what reaches `munkitools` -> Managed Software Center.
        self.assertTrue(
            munki_managed.is_managed(
                idx, "Managed Software Center", "/Applications/Managed Software Center.app"
            )
        )
        self.assertFalse(munki_managed.is_managed(idx, "Orion", "/Applications/Orion.app"))

    def test_unavailable_index_never_exempts(self):
        idx = typed_fixtures.managed_index(available=False, reason="off")
        self.assertFalse(munki_managed.is_managed(idx, "Zoom", "/Applications/zoom.us.app"))


class AutopkgHelpers(unittest.TestCase):
    def test_normalize_matches_the_recipe_index_convention(self):
        self.assertEqual(checks_autopkg.normalize("1Password 7"), "1password7")

    def test_preferred_repo_prefers_a_configured_one(self):
        options = [
            typed_fixtures.recipe_option("a", "X", "download", "unconfigured-recipes", False),
            typed_fixtures.recipe_option("b", "X", "download", "already-here-recipes", True),
        ]
        self.assertEqual(checks_autopkg.preferred_repo(options), "already-here-recipes")

    def test_preferred_repo_falls_back_to_the_first(self):
        options = [typed_fixtures.recipe_option("a", "X", "download", "only-recipes", False)]
        self.assertEqual(checks_autopkg.preferred_repo(options), "only-recipes")

    def test_preferred_repo_of_nothing_is_empty(self):
        self.assertEqual(checks_autopkg.preferred_repo([]), "")

    def test_still_used_excludes_only_unused(self):
        for verdict in (
            app_usage.VERDICT_IN_USE,
            app_usage.VERDICT_RUNNING,
            app_usage.VERDICT_DEPENDED_ON,
            app_usage.VERDICT_UNKNOWN,
            munki_managed.VERDICT_MANAGED,
        ):
            entry = typed_fixtures.map_entry(usage=verdict)
            self.assertTrue(checks_autopkg.still_used(entry), verdict)
        unused = typed_fixtures.map_entry(usage=app_usage.VERDICT_UNUSED)
        self.assertFalse(checks_autopkg.still_used(unused))

    def test_describe_idle_handles_a_missing_date(self):
        never = typed_fixtures.map_entry(days_idle=None)
        self.assertEqual(checks_autopkg.describe_idle(never), "never launched")
        idle = typed_fixtures.map_entry(days_idle=195)
        self.assertEqual(checks_autopkg.describe_idle(idle), "195d idle")

    def test_idle_first_sorts_longest_idle_to_the_front(self):
        entries = [typed_fixtures.map_entry(days_idle=days) for days in (10, None, 300)]
        ordered = sorted(entries, key=checks_autopkg.idle_first)
        self.assertEqual([entry["days_idle"] for entry in ordered], [300, 10, None])

    def test_managed_and_store_apps_carry_no_inline_marker(self):
        # The munki exemption is deliberately silent; a marker would be noise.
        entry = typed_fixtures.map_entry(usage=munki_managed.VERDICT_MANAGED)
        self.assertEqual(checks_autopkg.describe_usage(entry), "")


class Resolutions(unittest.TestCase):
    def test_describe_unused_names_the_evidence(self):
        self.assertEqual(
            resolutions.describe_unused({"app": "Tailscale", "days_idle": 195}),
            "Tailscale (195d idle)",
        )
        self.assertEqual(
            resolutions.describe_unused({"app": "Falcon", "days_idle": None}),
            "Falcon (never launched)",
        )

    def test_describe_no_install_marks_a_missing_download_owner(self):
        row = resolutions.describe_no_install(
            {"app": "Slack", "download_repo": "", "available_types": ["munki", "jamf"]}
        )
        self.assertIn("no .download owner", row)

    def test_idle_days_first_tolerates_a_null(self):
        self.assertEqual(resolutions.idle_days_first({"days_idle": None}), 0)
        self.assertEqual(resolutions.idle_days_first({"days_idle": 195}), -195)

    def test_the_unused_apps_row_says_opening_keeps_an_app_and_removal_is_by_hand(self):
        row = resolutions.resolve_unused_apps(
            [
                {"app": "Mactracker", "path": "/Applications/Mactracker.app", "days_idle": 100},
                {"app": "Dusty", "path": "/Applications/Dusty.app", "days_idle": 300},
            ]
        )[0]
        self.assertEqual(row["title"], "2 apps unused long enough to be worth removing")
        self.assertIn("Dusty (300d idle), Mactracker (100d idle)", row["detail"])
        for promise in ("To keep one, open it", "Re-check This clears it", "by hand"):
            self.assertIn(promise, row["detail"])
        # One decision per app, so no line that opens every app at once.
        self.assertEqual(row["command"], "")
        self.assertEqual(
            [entry["command"] for entry in row["items"]],
            ["open -a /Applications/Dusty.app", "open -a /Applications/Mactracker.app"],
        )
        # What `open -a` does is said in words, and the removal is each item's own button.
        self.assertIn("launches that application", row["command_note"])
        self.assertIn("Copy Remove Command", row["command_note"])
        self.assertNotIn("open -t", json.dumps(row), "the map edit kept nothing an open did not")


class Common(unittest.TestCase):
    def test_version_tuple_compares_numerically_not_lexically(self):
        self.assertLess(dtcommon.version_tuple("2.9.0"), dtcommon.version_tuple("3.0.0"))
        # The bug a string compare would introduce: "10" < "9" lexically.
        self.assertGreater(dtcommon.version_tuple("3.10.0"), dtcommon.version_tuple("3.9.0"))


if __name__ == "__main__":
    unittest.main()


class CrossLanguageContract(unittest.TestCase):
    """The JSON the daemon writes is the app's input. Pin both sides of it.

    `ResolutionReport.load()` in Swift swallows decode failures with `try?`, so a renamed or
    dropped key does not raise anywhere — the Resolution window just comes up empty. This test
    and its XCTest counterpart are the only places that would notice.
    """

    # Must match Resolution.CodingKeys in app/Sources/Downtimer/ResolutionModel.swift.
    SWIFT_RESOLUTION_KEYS = {
        "category",
        "title",
        "detail",
        "count",
        "command",
        "command_note",
        "spends_credentials",
        "privileged",
        "tier",
        "light",
        "blocks_light",
        "items",
        "walkthrough",
        "actionable",
        # A finding's identity whatever its count or wording, and the app's catalog key for its
        # title; the values a title names besides the count.
        "title_key",
        "title_args",
    }
    # Must match ResolutionReport.CodingKeys.
    SWIFT_REPORT_KEYS = {
        "schema",
        "generated_utc",
        "resolutions",
        "verifications",
        "checked",
        "checks_off",
        "not_compared",
    }

    def test_make_resolution_emits_exactly_what_swift_decodes(self):
        row = resolutions.make_resolution(
            category="unused-apps",
            title="t",
            detail="d",
            count=1,
            command="",
            command_note="n",
        )
        self.assertEqual(set(row), self.SWIFT_RESOLUTION_KEYS)

    def test_report_envelope_matches(self):
        # Every resolver runs, against a scratch machine. `{}` is not an empty machine: with no
        # `tool_paths` the resolvers ask the host - codesign on each dependency, autopkg's whole
        # preference domain - and none of that can change which keys the envelope has.
        with tempfile.TemporaryDirectory() as root:
            scene = recheck_scenes.Scene(root)
            with scene.isolated():
                report = resolutions.build_report(scene.config, scene.status_path)
        self.assertEqual(set(report), self.SWIFT_REPORT_KEYS)

    def test_every_envelope_key_is_one_the_swift_report_decodes(self):
        # Read from ResolutionModel.swift itself, so a key the daemon adds and the app does not
        # decode - `checks_off`, which keeps a category nobody could check apart from one a
        # setting switched off - fails here instead of being silently dropped by `try?`.
        swift = pathlib.Path(__file__).parent.parent / (
            "app/Sources/Downtimer/ResolutionModel.swift"
        )
        text = swift.read_text()
        block = text[text.index("struct ResolutionReport") :]
        block = block[block.index("enum CodingKeys") :]
        block = block[: block.index("}")]
        decoded = set(re.findall(r'case \w+ = "([^"]+)"', block)) | set(
            re.findall(r"case (\w+)$", block, re.M)
        )
        self.assertIn(resolutions.CHECKS_OFF_KEY, decoded)
        self.assertLessEqual(self.SWIFT_REPORT_KEYS, decoded)

    def test_checks_off_names_the_setting_and_leaves_with_its_light(self):
        # The categories `checked_categories` leaves out for a setting, each with its key, and
        # none for a light switched off, whose categories the report lists nowhere.
        config = {
            "apple": {"scan_softwareupdate": False},
            "git": {"enabled": True, "toolchain_repos": []},
        }
        self.assertEqual(
            resolutions.checks_switched_off(config),
            {
                "apple-updates": "ScanSoftwareUpdate",
                "terraform": "GitToolchainRepos",
                "pre-commit": "GitToolchainRepos",
            },
        )
        on = {"apple": {"scan_softwareupdate": True}, "git": {"toolchain_repos": ["/x/repo"]}}
        self.assertEqual(resolutions.checks_switched_off(on), {})
        report = {resolutions.CHECKS_OFF_KEY: resolutions.checks_switched_off(config)}
        resolutions.drop_switched_off(report, {**config, "git": {"enabled": False}})
        self.assertEqual(
            report[resolutions.CHECKS_OFF_KEY], {"apple-updates": "ScanSoftwareUpdate"}
        )

    def test_light_keys_match_the_swift_light_order(self):
        # StatusStore.lightOrder in Status.swift; a mismatch repaints the wrong circle.
        import downtimer

        self.assertEqual(list(downtimer.LIGHT_ORDER), ["apple", "git", "thirdparty"])


class DuplicateRecipeRepos(unittest.TestCase):
    """A second checkout is only safe to drop when the remote can reproduce it."""

    def test_describe_uncommitted_names_both_irreproducible_states(self):
        self.assertEqual(
            resolvers_git.describe_uncommitted({"dirty_count": 14, "ahead": 1}),
            "14 dirty, 1 unpushed",
        )
        self.assertEqual(resolvers_git.describe_uncommitted({"dirty_count": 14}), "14 dirty")
        self.assertEqual(resolvers_git.describe_uncommitted({"ahead": 2}), "2 unpushed")

    def duplicates(
        self,
        record: dict,
        schema: int = checks_git.GIT_RECORDS_SCHEMA,
        walks: Optional[dict] = None,
    ) -> list:
        with tempfile.TemporaryDirectory() as directory:
            checkout = os.path.join(directory, "fixture-recipes")
            os.makedirs(checkout)
            if walks is not None:
                artifacts.publish(
                    os.path.join(directory, resolvers_git.SUBMODULE_WALKS_FILENAME),
                    resolvers_git.SUBMODULE_WALKS_SCHEMA,
                    {"walks": {checkout: walks}},
                )
            with open(os.path.join(directory, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
                json.dump(
                    {
                        "schema": schema,
                        "repos": [
                            dict(
                                {
                                    "name": "fixture-recipes",
                                    "path": checkout,
                                    "is_recipe_repo": False,
                                    "dirty_count": 0,
                                    "ahead": 0,
                                },
                                **record,
                            )
                        ],
                    },
                    handle,
                )
            with unittest.mock.patch.object(
                resolvers_git, "autopkg_repo_names", return_value={"fixture-recipes"}
            ):
                return resolvers_git.resolve_duplicate_recipe_repos(
                    os.path.join(directory, "status.json")
                )

    def test_a_record_of_an_older_schema_hands_over_no_move(self):
        # Its `local_work` "none" was measured before every submodule and git dir was read.
        record = {"local_work": "none", "remote_url": "https://example.invalid/r.git"}
        self.assertTrue(self.duplicates(record))
        self.assertEqual(self.duplicates(record, schema=1), [])

    def test_a_recheck_walk_that_found_work_is_not_reproducible(self):
        # The duplicate row handed over `mv <repo> ~/.Trash/` on the record's `local_work` none
        # while a later Re-check walk had found work in its submodules.
        record = {
            "local_work": "none",
            "remote_url": "https://example.invalid/r.git",
            "submodule_walked_utc": "2026-11-19T23:00:00Z",
        }
        for walked, reproducible in (
            ("2026-11-19T23:30:00Z", False),
            ("2026-11-19T22:00:00Z", True),
        ):
            with self.subTest(walked=walked):
                rows = self.duplicates(
                    record, walks={"walked_utc": walked, "submodule_local_work": ["vendor (x)"]}
                )
                self.assertEqual(
                    any("safely reproducible" in row["title"] for row in rows), reproducible, rows
                )

    def test_a_duplicate_a_recheck_vetoed_says_what_the_walk_found(self):
        # Filed with the work rows, it read "(unknown state)": the record says none, and only the
        # walk knew why it is not reproducible.
        record = {
            "local_work": "none",
            "remote_url": "https://example.invalid/r.git",
            "submodule_walked_utc": "2026-11-19T23:00:00Z",
        }
        for found, phrase in (
            (["vendor (untracked files)"], "a Re-check found vendor (untracked files)"),
            (None, "a Re-check could not read its submodules"),
        ):
            with self.subTest(found=found):
                rows = self.duplicates(
                    record,
                    walks={"walked_utc": "2026-11-19T23:30:00Z", "submodule_local_work": found},
                )
                self.assertEqual(len(rows), 1, rows)
                self.assertIn(phrase, rows[0]["detail"])
                self.assertNotIn("unknown state", rows[0]["detail"])

    def test_a_stash_is_work_the_remote_cannot_reproduce(self):
        # Clean and level by the two fields the split used to read, and still not safe to drop.
        rows = self.duplicates({"local_work": "stash", "stash_present": True})
        self.assertEqual(len(rows), 1, rows)
        self.assertEqual(rows[0]["title"], "1 duplicate recipe repo has work not on any remote")
        self.assertNotIn("could not be checked", rows[0]["title"])
        self.assertIn("a stash", rows[0]["detail"])

    def test_commits_on_another_local_branch_are_work_too(self):
        rows = self.duplicates({"local_work": "unpushed commits", "local_branch_commits": 4})
        self.assertIn("4 on local branches no remote has", rows[0]["detail"])

    def test_a_record_without_the_measurement_is_not_called_reproducible(self):
        rows = self.duplicates({})
        self.assertEqual(len(rows), 1, rows)
        self.assertNotIn("reproducible", rows[0]["title"])
        self.assertIn("could not be checked", rows[0]["title"])

    def test_only_nothing_local_is_reproducible(self):
        rows = self.duplicates({"local_work": "none"})
        self.assertIn("safely reproducible", rows[0]["title"])

    def test_describe_uncommitted_admits_when_it_cannot_tell(self):
        # Never render an empty parenthetical; a blank reads as "nothing wrong".
        self.assertEqual(resolvers_git.describe_uncommitted({}), "unknown state")


class StaleGitRecords(unittest.TestCase):
    """git-repos.json describes the light's last run, not the disk."""

    def test_a_vanished_checkout_is_not_reported(self):
        # The bug: six repos were removed twenty minutes after a run and kept being recommended
        # for removal. An age threshold cannot catch a record that is minutes old and wrong.
        self.assertFalse(resolution_model.still_on_disk({"path": "/nonexistent/repo"}))

    def test_a_present_checkout_is_reported(self):
        with tempfile.TemporaryDirectory() as checkout:
            self.assertTrue(resolution_model.still_on_disk({"path": checkout}))

    def test_a_record_with_no_path_is_not_trusted(self):
        self.assertFalse(resolution_model.still_on_disk({}))
        self.assertFalse(resolution_model.still_on_disk({"path": ""}))

    def test_age_note_is_silent_while_fresh_and_explicit_when_not(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        fresh = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(resolvers_git.git_records_age_note({"generated_utc": fresh}), "")
        old = (now - datetime.timedelta(hours=9)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertIn("9.0h old", resolvers_git.git_records_age_note({"generated_utc": old}))

    def test_a_missing_timestamp_says_so_rather_than_implying_freshness(self):
        self.assertIn("no timestamp", resolvers_git.git_records_age_note({}))


class EffortOrdering(unittest.TestCase):
    """The order rows come back in *is* the menubar's ordering; the window renders as given."""

    def row(self, tier, count, category="x"):
        return resolutions.make_resolution(
            category=category, title="t", detail="d", count=count, tier=tier
        )

    def test_cheaper_tier_sorts_first(self):
        rows = [self.row(4, 99), self.row(1, 1), self.row(3, 50)]
        ordered = sorted(rows, key=resolutions.cheapest_first)
        self.assertEqual([r["tier"] for r in ordered], [1, 3, 4])

    def test_bigger_count_wins_inside_a_tier(self):
        rows = [self.row(3, 2), self.row(3, 40), self.row(3, 9)]
        ordered = sorted(rows, key=resolutions.cheapest_first)
        self.assertEqual([r["count"] for r in ordered], [40, 9, 2])

    def test_category_breaks_remaining_ties_so_runs_are_comparable(self):
        rows = [self.row(3, 5, "zebra"), self.row(3, 5, "alpha")]
        ordered = sorted(rows, key=resolutions.cheapest_first)
        self.assertEqual([r["category"] for r in ordered], ["alpha", "zebra"])

    def test_default_tier_is_per_item_not_free(self):
        # A resolver that forgets to say must not claim to be a one-command job.
        row = resolutions.make_resolution(category="x", title="t", detail="d")
        self.assertEqual(row["tier"], resolutions.TIER_PER_ITEM)


class PerFindingRecheck(unittest.TestCase):
    """Re-checking a finding is a different question from reloading the file."""

    def test_every_category_declares_how_it_re_checks(self):
        # Adding a resolver without deciding this is the mistake the registry exists to catch.
        emitted = {
            "dependencies",
            "autopkg-repos",
            "autopkg-overrides",
            "autopkg-recipes",
            "unused-apps",
            "duplicate-recipe-repos",
            "git-repos",
            "terraform",
            "pre-commit",
            "mac-app-store",
        }
        self.assertEqual(emitted - set(resolutions.RECHECK_KINDS), set())

    def test_an_unknown_category_is_not_treated_as_verifiable(self):
        self.assertEqual(
            resolutions.RECHECK_KINDS.get("invented", resolutions.RECHECK_NEEDS_LIGHT),
            resolutions.RECHECK_NEEDS_LIGHT,
        )

    def test_recheck_of_an_unverifiable_category_is_unknown_not_cleared(self):
        # The important one: "I could not look" must never render as "it is fixed".
        outcome, note = resolutions.recheck_and_merge(
            "autopkg-checks", {}, "/nonexistent/status.json"
        )
        self.assertEqual(outcome, resolutions.RECHECK_UNKNOWN)
        self.assertIn("needs a full light run", note)

    def test_a_missing_backing_artifact_is_unknown_rather_than_cleared(self):
        # The disk half can be re-read; the half the light measured cannot. With the artifact
        # that records it absent, there are no rows - and no rows is how *cleared* is spelled.
        with tempfile.TemporaryDirectory() as directory:
            outcome, note = resolutions.recheck_and_merge(
                "mac-app-store", {}, os.path.join(directory, "status.json")
            )
        self.assertEqual(outcome, resolutions.RECHECK_UNKNOWN)
        self.assertIn("mac-app-store.json is missing", note)

    def test_cheapest_first_tolerates_rows_written_before_tier_existed(self):
        # The merge path passes through rows this code did not write.
        legacy = {"category": "old", "count": 3}
        self.assertEqual(resolutions.cheapest_first(legacy)[0], resolutions.TIER_PER_ITEM)

    def test_cheapest_first_rejects_a_non_integer_tier(self):
        self.assertEqual(
            resolutions.cheapest_first({"category": "x", "count": 1, "tier": "free"})[0],
            resolutions.TIER_PER_ITEM,
        )


class EveryFailingLightSaysWhyInKeys(unittest.TestCase):
    """A failing light without structured reasons cannot be reconciled or explained.

    The menu prints one row per reason, and a re-check clears a light by name - both read
    `failures`. A `make_light(..., False, summary, details)` call with the argument left off
    compiles, passes its own tests and publishes a light whose only explanation is prose, which
    is decision 93's failure mode arriving through an omission rather than a decision. Light 3
    shipped that way at two of its three call sites.
    """

    def failing_calls(self, module):
        import ast

        source = pathlib.Path(module.__file__).read_text()
        found = []
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            target = node.func
            name = getattr(target, "attr", getattr(target, "id", ""))
            if name != "make_light" or len(node.args) < 3:
                continue
            verdict = node.args[2]
            if isinstance(verdict, ast.Constant) and verdict.value is False:
                found.append(node)
        return found

    def test_no_light_fails_without_naming_its_reasons(self):
        for module in (checks_apple, checks_autopkg, checks_git):
            for call in self.failing_calls(module):
                passes_failures = len(call.args) >= 6 or any(
                    keyword.arg == "failures" for keyword in call.keywords
                )
                self.assertTrue(
                    passes_failures,
                    "{}:{} fails a light without passing failures".format(
                        pathlib.Path(module.__file__).name, call.lineno
                    ),
                )

    def test_the_check_finds_the_calls_it_is_meant_to_police(self):
        # An AST walk that silently matches nothing would pass forever.
        total = sum(
            len(self.failing_calls(module)) for module in (checks_apple, checks_autopkg, checks_git)
        )
        self.assertGreaterEqual(total, 4, "the walk stopped finding make_light calls")


class AStoreRowClosesWhenTheBundleOnDiskCatchesUp(unittest.TestCase):
    """Pressing Update in the App Store changes the bundle, and nothing else.

    This category re-checked as *needs a light* on the reasoning that the iTunes lookup is a
    network call. True, and it asks the wrong half: the store figure did not move, the app did.
    Re-reading the bundle answers it with no network at all, and the row somebody just fixed
    clears instead of reporting "could not verify" at them.
    """

    def support(self, directory, apps):
        status_path = os.path.join(directory, "status.json")
        with open(os.path.join(directory, resolutions.MAC_APP_STORE_FILENAME), "w") as handle:
            json.dump({"schema": 1, "apps": apps}, handle)
        return status_path

    def record(self, version="3.5.2", store="3.5.3", path="/nonexistent/Vinegar.app"):
        # A path, as every record the light writes has: the re-check reads only there.
        return {
            "app": "Vinegar",
            "version": version,
            "store_version": store,
            "store_adam_id": "1591303229",
            "bundle_id": "com.andadinosaur.Vinegar",
            "via": "adam-id",
            "path": path,
        }

    def test_an_app_updated_since_the_light_ran_no_longer_has_a_row(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [self.record()])
            rows = resolutions.resolve_mac_app_store(
                status_path, installed={"com.andadinosaur.Vinegar": "3.5.3"}
            )
        self.assertEqual(rows, [])

    def test_an_app_still_behind_keeps_its_row(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [self.record()])
            rows = resolutions.resolve_mac_app_store(
                status_path, installed={"com.andadinosaur.Vinegar": "3.5.2"}
            )
        self.assertEqual([row["category"] for row in rows], ["mac-app-store"])
        self.assertEqual(rows[0]["count"], 1)

    def test_an_uninstalled_app_closes_the_row_too(self):
        # Removing it is a different remedy with the same outcome: nothing left to update.
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [self.record()])
            rows = resolutions.resolve_mac_app_store(status_path, installed={})
        self.assertEqual(rows, [])

    def test_the_lights_own_path_still_reads_the_recorded_version(self):
        # No disk reading offered means the artifact is the whole evidence, as before.
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [self.record()])
            rows = resolutions.resolve_mac_app_store(status_path)
        self.assertEqual(rows[0]["count"], 1)

    def test_a_bundle_identifier_is_not_treated_as_a_path(self):
        # `prune_vanished_items` would `lexists` the item path, and these have a bundle id.
        with tempfile.TemporaryDirectory() as directory:
            record = self.record(path=os.path.join(directory, "Vinegar.app"))
            status_path = self.support(directory, [record])
            rows, note, verified = resolutions.recheck_category(
                "mac-app-store", {"autopkg": {"app_dirs": [directory]}}, status_path
            )
        self.assertTrue(verified)
        self.assertNotIn("mac-app-store", resolutions.PATH_IS_THE_SUBJECT)
        # Nothing is installed at the recorded path, so the row closes on absence
        # rather than on a path check that would have closed it for the wrong reason.
        self.assertEqual(rows, [])
        self.assertIn("re-read from disk", note)


class AnOptionalRowMustNotHoldALightRed(unittest.TestCase):
    """The gate on promotion asked whether *any* row survived a re-check, not a blocking one.

    `mac-app-store` always has one survivor: three superseded Apple apps, reported on purpose
    and deliberately not blocking. So the one category where somebody presses Update, comes
    back and re-checks was also the one category that could never promote its light - the row
    they fixed disappeared and the square stayed orange, which reads as the button not working.
    """

    def support(self, directory, rows, failures):
        status_path = os.path.join(directory, "status.json")
        with open(status_path, "w") as handle:
            json.dump(
                {
                    "schema": resolutions.STATUS_SCHEMA,
                    "all_pass": False,
                    "lights": [
                        {
                            "key": "apple",
                            "label": "Apple",
                            "passed": False,
                            "summary": "x",
                            "details": [],
                            "failures": failures,
                        }
                    ],
                },
                handle,
            )
        with open(os.path.join(directory, resolutions.RESOLUTIONS_FILENAME), "w") as handle:
            json.dump({"schema": resolutions.RESOLUTIONS_SCHEMA, "resolutions": rows}, handle)
        return status_path

    def optional_row(self):
        return {
            "category": "mac-app-store",
            "light": "apple",
            "blocks_light": False,
            "title": "3 Apple apps no longer on the App Store, replaced by editions you have "
            "installed",
            "count": 3,
            "tier": 3,
            "items": [],
            "command": "",
            "command_note": "",
            "detail": "",
            "privileged": False,
            "spends_credentials": False,
        }

    def reason(self):
        return {
            "reason": "store_apps_outdated",
            "text": "1 App Store app outdated",
            "category": "mac-app-store",
            "count": 1,
        }

    def test_a_leftover_optional_row_still_promotes_the_light(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [self.optional_row()], [self.reason()])
            with unittest.mock.patch.object(
                resolutions,
                "recheck_category",
                lambda *a, **k: ([self.optional_row()], "", True),
            ):
                outcome, note = resolutions.recheck_and_merge("mac-app-store", {}, status_path)
            with open(status_path) as handle:
                published = json.load(handle)
        self.assertEqual(outcome, resolutions.RECHECK_CLEARED, note)
        self.assertTrue(published["lights"][0]["passed"], "an optional row failed the light")
        self.assertTrue(published["all_pass"])
        self.assertIn("1 optional row remains, not blocking", note)

    def test_a_blocking_row_left_standing_still_reads_as_open(self):
        blocking = dict(self.optional_row(), blocks_light=True, title="1 app behind the store")
        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(directory, [blocking], [self.reason()])
            with unittest.mock.patch.object(
                resolutions, "recheck_category", lambda *a, **k: ([blocking], "", True)
            ):
                outcome, _ = resolutions.recheck_and_merge("mac-app-store", {}, status_path)
            with open(status_path) as handle:
                published = json.load(handle)
        self.assertEqual(outcome, resolutions.RECHECK_OPEN)
        self.assertFalse(published["lights"][0]["passed"])


class TheLintGateHoldsFromAnyDirectory(unittest.TestCase):
    """`run-tests.sh` is the contract, so its lint gate cannot depend on where it was invoked.

    Ruff takes its configuration from the `ruff.toml` nearest each file, and resolves a
    per-file-ignores pattern against that file's directory, so the gate and its one exemption hold
    from any working directory. These two tests are what keep that true: the gate passes from an
    unrelated directory, and the exemption is doing work rather than hiding nothing.
    """

    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def ruff(self) -> str:
        if not os.path.exists(host_guard.RUFF):
            self.skipTest("no ruff in the venv run-tests.sh uses")
        return host_guard.RUFF

    def run_ruff(self, *arguments: str) -> "subprocess.CompletedProcess[str]":
        with tempfile.TemporaryDirectory() as elsewhere:
            return subprocess.run(
                [self.ruff(), "check", *arguments],
                capture_output=True,
                text=True,
                cwd=elsewhere,
            )

    def test_the_configured_gate_passes_from_an_unrelated_directory(self):
        # A list comprehension naming each directory the gate checks, as absolute paths.
        directories = [
            os.path.join(self.ROOT, name)
            for name in ("daemon", "tests", "tools", "osquery-extensions")
        ]
        result = self.run_ruff(*directories)
        self.assertEqual(result.returncode, 0, result.stdout[:800])

    def test_the_fixture_exemption_is_doing_work(self):
        # Without the repository's configuration the captured fixtures break the column limit,
        # so the per-file exemption is what keeps the gate passing, not an empty rule.
        fixtures = os.path.join(self.ROOT, "tests", "test_cli_currency.py")
        isolated = self.run_ruff("--isolated", "--select", "E501", "--line-length", "100", fixtures)
        self.assertNotEqual(isolated.returncode, 0, "the fixtures fit, so the exemption is idle")
        configured = self.run_ruff("--select", "E501", fixtures)
        self.assertEqual(configured.returncode, 0, configured.stdout[:800])


class TheAuditFailsOnlyForWhatTheRepositoryOwns(unittest.TestCase):
    """`run-tests.sh` went red on a clean tree because a LaunchAgent published fresh evidence.

    `coverage-gaps.md` is one machine's measurement and is not in version control, so its
    generated blocks go stale without anybody touching the repository. Reported, never fatal:
    a red that ambient state can produce teaches its reader that red means nothing.
    """

    def audit(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        return docs_audit

    def run_with(self, **returns):
        docs_audit = self.audit()
        checks = (
            "undocumented_preferences",
            "undocumented_artifacts",
            "drifted_instrumentation_table",
            "dangling_references",
            "unsequenced_decisions",
            "unlisted_source_files",
            "unindexed_documents",
            "mismatched_package_version",
            "mismatched_signing_team",
            "uncompilable_code_requirements",
            "stale_generated_blocks",
        )
        printed = []
        with contextlib.ExitStack() as stack:
            for name in checks:
                stack.enter_context(
                    unittest.mock.patch.object(
                        docs_audit, name, lambda name=name, **_: list(returns.get(name, []))
                    )
                )
            stack.enter_context(
                unittest.mock.patch("builtins.print", lambda *args: printed.append(" ".join(args)))
            )
            code = docs_audit.main([])
        return code, printed

    def test_a_stale_coverage_block_is_advisory(self):
        code, printed = self.run_with(stale_generated_blocks=["generated block stale: next"])
        self.assertEqual(code, 0, printed)
        self.assertIn("ADVISORY: generated block stale: next", printed)
        self.assertIn("docs are current", printed)

    def test_a_repository_problem_still_fails(self):
        code, printed = self.run_with(unsequenced_decisions=["decision 79 follows 43"])
        self.assertEqual(code, 1)
        self.assertIn("PROBLEM: decision 79 follows 43", printed)

    def test_every_other_check_is_fatal(self):
        # Named one at a time, so moving a check to advisory has to be a deliberate edit here.
        for name in (
            "undocumented_preferences",
            "undocumented_artifacts",
            "drifted_instrumentation_table",
            "dangling_references",
            "unsequenced_decisions",
            "unlisted_source_files",
            "unindexed_documents",
            "mismatched_package_version",
            "mismatched_signing_team",
            "uncompilable_code_requirements",
        ):
            with self.subTest(check=name):
                code, _ = self.run_with(**{name: ["something the repository owns"]})
                self.assertEqual(code, 1)


class TwoFilesNameTheSigningTeamAndBothAreHandWritten(unittest.TestCase):
    """A PPPC profile that names the wrong team installs, succeeds, and grants nothing.

    TCC matches the requirement against the signature, not the bundle identifier, so the only
    symptom is prompts continuing to appear on a machine that was meant to be pre-approved. No
    light can see it: the grant is about the app, and the app is not what is being checked.
    """

    def audit_against(self, signing_team: str, granted_team: str):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "packaging"))
            os.makedirs(os.path.join(root, "docs"))
            identity = "Developer ID Installer: Someone ({})".format(signing_team)
            with open(os.path.join(root, "packaging", "build-info.plist"), "wb") as handle:
                plistlib.dump({"signing_info": {"identity": identity}}, handle)
            with open(os.path.join(root, "docs", "deployment.md"), "w") as handle:
                handle.write(
                    "<string>… certificate leaf[subject.OU] = {}</string>\n".format(granted_team)
                )
            with unittest.mock.patch.object(docs_audit, "REPO_ROOT", root):
                return docs_audit.mismatched_signing_team()

    def test_agreement_is_silent(self):
        self.assertEqual(self.audit_against("AAAAAAAAAA", "AAAAAAAAAA"), [])

    def test_a_disagreement_names_both_teams(self):
        found = self.audit_against("AAAAAAAAAA", "ZZZZZZZZZZ")
        self.assertEqual(len(found), 1, found)
        self.assertIn("AAAAAAAAAA", found[0])
        self.assertIn("ZZZZZZZZZZ", found[0])

    def test_an_adhoc_identity_has_no_team_to_disagree_with(self):
        # A build-info with no Developer ID is a legitimate state, not a defect.
        self.assertEqual(self.audit_against("", "AAAAAAAAAA"), [])

    def test_the_real_tree_agrees(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        self.assertEqual(docs_audit.mismatched_signing_team(), [])


class ACodeRequirementThatDoesNotCompileGrantsNothing(unittest.TestCase):
    """All four requirements in the PPPC profile shipped with an unquoted team ID.

    `4H5SXJ6NRT` begins with a digit and the code-requirement grammar reads a leading digit as
    the start of a number, so `csreq` rejects the string outright. `mismatched_signing_team`
    compared the ten characters and passed, because the ten characters were right - what was
    wrong was the syntax around them. The profile would have installed, reported success and
    granted nothing, leaving prompts appearing on a machine that was meant to be pre-approved.
    """

    def audit_against(self, requirement: str):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "docs"))
            with open(os.path.join(root, "docs", "deployment.md"), "w") as handle:
                handle.write(
                    "<key>CodeRequirement</key>\n<string>{}</string>\n".format(requirement)
                )
            with unittest.mock.patch.object(docs_audit, "REPO_ROOT", root):
                return docs_audit.uncompilable_code_requirements()

    def test_the_shipped_defect_is_caught(self):
        found = self.audit_against(
            'identifier "com.github.arubdesu.downtimer" and anchor apple generic '
            "and certificate leaf[subject.OU] = 4H5SXJ6NRT"
        )
        self.assertEqual(len(found), 1, found)
        self.assertIn("does not compile", found[0])

    def test_quoting_the_team_makes_it_compile(self):
        self.assertEqual(
            self.audit_against(
                'identifier "com.github.arubdesu.downtimer" and anchor apple generic '
                'and certificate leaf[subject.OU] = "4H5SXJ6NRT"'
            ),
            [],
        )

    def test_a_team_beginning_with_a_letter_never_needed_quoting(self):
        # Why the defect was not obvious: the same line is valid unquoted for most team IDs.
        self.assertEqual(self.audit_against("certificate leaf[subject.OU] = H5SXJ6NRT4"), [])

    def test_a_document_with_no_requirements_is_not_a_problem(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "docs"))
            with open(os.path.join(root, "docs", "deployment.md"), "w") as handle:
                handle.write("no profile here\n")
            with unittest.mock.patch.object(docs_audit, "REPO_ROOT", root):
                self.assertEqual(docs_audit.uncompilable_code_requirements(), [])

    def test_the_real_tree_compiles(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import docs_audit

        self.assertEqual(docs_audit.uncompilable_code_requirements(), [])


class AGeneratorThatRewritesADocumentStopsAtTheTable(unittest.TestCase):
    """`--write` replaced from the instrumentation table to the last table-looking line anywhere.

    Everything between them went with it: the palette, the whole timing addendum, 170 lines of
    measurements. A generator that edits a document in place has to bound itself by structure -
    the contiguous block it owns - rather than by the furthest thing further down that happens
    to share its syntax.
    """

    def test_the_rewrite_stops_at_the_first_line_that_is_not_a_table_row(self):
        # Against a copy, because a test that rewrites a tracked document as a side effect of
        # running the suite is its own problem.
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
        import instrumentation_map

        landmarks = ("## Palette", "## Addendum: where the time goes", "### On-disk artifacts")
        rows = instrumentation_map.collect(instrumentation_map.REPO_ROOT, "daemon/*.py")
        with tempfile.TemporaryDirectory() as directory:
            copy = os.path.join(directory, "control-flow.md")
            original = pathlib.Path(
                os.path.join(instrumentation_map.REPO_ROOT, "docs", "control-flow.md")
            ).read_text()
            pathlib.Path(copy).write_text(original)
            for landmark in landmarks:
                self.assertIn(landmark, original)
            instrumentation_map.write_into_control_flow(rows, copy)
            once = pathlib.Path(copy).read_text()
            instrumentation_map.write_into_control_flow(rows, copy)
            twice = pathlib.Path(copy).read_text()
        for landmark in landmarks:
            self.assertIn(landmark, once, "the rewrite ate {}".format(landmark))
        self.assertEqual(once, twice, "a second run must be a no-op")


class AStaleMeasurementIsNeverPublishedOverANewerOne(unittest.TestCase):
    """The lock cannot cover the measurement, so the measurement has to be checked for staleness.

    Re-deriving a category walks the disk and, for git, re-inspects repositories. Holding the
    shared lock across that would block every scheduled light for as long as it takes, so the
    measurement happens outside it - which means a scan can publish a finding in between, and
    merging the older view over it deletes that finding *and* promotes the light for having
    deleted it. The documents are fingerprinted either side of the measurement instead.

    The first version of this test mocked `recheck_category` and asserted that no artifact was
    read before the lock. Both true and both beside the point: the stale thing was the
    measurement the mock stood in for.
    """

    def blocking_row(self, title):
        return {
            "category": "git-repos",
            "light": "git",
            "blocks_light": True,
            "title": title,
            "count": 1,
            "tier": 2,
            "items": [],
            "command": "",
            "command_note": "",
            "detail": "",
            "privileged": False,
            "spends_credentials": False,
        }

    def support(self, directory):
        status_path = os.path.join(directory, "status.json")
        artifacts.publish(
            status_path,
            resolutions.STATUS_SCHEMA,
            {
                "all_pass": False,
                "lights": [
                    {
                        "key": "git",
                        "label": "Git",
                        "passed": False,
                        "summary": "1 repo",
                        "details": [],
                        "failures": [
                            {
                                "reason": "repos_need_attention",
                                "text": "1 repo",
                                "category": "git-repos",
                                "count": 1,
                            }
                        ],
                    }
                ],
            },
        )
        target = os.path.join(directory, resolutions.RESOLUTIONS_FILENAME)
        artifacts.publish(
            target,
            resolutions.RESOLUTIONS_SCHEMA,
            {
                "resolutions": [self.blocking_row("1 repo needs attention")],
            },
        )
        return status_path, target

    def test_a_scan_that_lands_mid_measurement_is_measured_again_not_overwritten(self):
        calls = []

        with tempfile.TemporaryDirectory() as directory:
            status_path, target = self.support(directory)
            newer = self.blocking_row("1 repo checked out somewhere else")

            def measuring(
                category,
                config,
                path,
                only_path="",
                refiled=None,
                measured=None,
                walked=None,
                walk_budget=None,
            ):
                calls.append(category)
                if len(calls) == 1:
                    # The scheduled light publishes while this measurement is in flight. Its
                    # row is newer evidence than anything measured before it landed.
                    artifacts.publish(
                        target, resolutions.RESOLUTIONS_SCHEMA, {"resolutions": [newer]}
                    )
                    return [], "measured before the scan", True
                return [dict(newer)], "measured after the scan", True

            with unittest.mock.patch.object(resolutions, "recheck_category", measuring):
                outcome, note = resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
            with open(target) as handle:
                published = json.load(handle)
            with open(status_path) as handle:
                status = json.load(handle)

        self.assertEqual(len(calls), 2, "the collision must force a fresh measurement")
        self.assertEqual(outcome, resolutions.RECHECK_OPEN, note)
        self.assertEqual(
            [row["title"] for row in published["resolutions"]],
            ["1 repo checked out somewhere else"],
            "the scan's finding was deleted by a measurement older than it",
        )
        self.assertFalse(status["lights"][0]["passed"], "and the light was promoted over it")
        self.assertFalse(status["all_pass"])

    def test_a_report_that_keeps_moving_publishes_nothing(self):
        # Something is writing continuously. Merging into that is guesswork, and the honest
        # answer is the one the button already knows how to show.
        with tempfile.TemporaryDirectory() as directory:
            status_path, target = self.support(directory)

            def always_racing(
                category,
                config,
                path,
                only_path="",
                refiled=None,
                measured=None,
                walked=None,
                walk_budget=None,
            ):
                artifacts.publish(
                    target,
                    resolutions.RESOLUTIONS_SCHEMA,
                    {"resolutions": [self.blocking_row("still here")]},
                )
                return [], "", True

            with unittest.mock.patch.object(resolutions, "recheck_category", always_racing):
                outcome, note = resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
            with open(status_path) as handle:
                status = json.load(handle)

        self.assertEqual(outcome, resolutions.RECHECK_UNKNOWN)
        self.assertIn("kept changing", note)
        self.assertFalse(status["lights"][0]["passed"], "nothing was published, so nothing moved")

    def test_an_undisturbed_recheck_publishes_on_its_first_attempt(self):
        calls = []

        with tempfile.TemporaryDirectory() as directory:
            status_path, _ = self.support(directory)

            def measuring(
                category,
                config,
                path,
                only_path="",
                refiled=None,
                measured=None,
                walked=None,
                walk_budget=None,
            ):
                calls.append(category)
                return [], "", True

            with unittest.mock.patch.object(resolutions, "recheck_category", measuring):
                outcome, _ = resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
            with open(status_path) as handle:
                status = json.load(handle)

        self.assertEqual(len(calls), 1, "the quiet case must not pay for the racy one")
        self.assertEqual(outcome, resolutions.RECHECK_CLEARED)
        self.assertTrue(status["lights"][0]["passed"])


class NothingIsPublishedWithoutTheLock(unittest.TestCase):
    """The fingerprint narrows the window; only the lock closes it.

    Proceeding unlocked was written here as the cautious choice - refusing would "cost a
    verdict" - and that was simply wrong. With no mutual exclusion a scheduled light can
    publish in the instant between the comparison and the write, and the re-check then merges
    over it, deletes a blocking row and promotes the light for having deleted it. Refusing
    costs a message on a button that already has a word for it.
    """

    def scene(self, directory):
        status_path = os.path.join(directory, "status.json")
        artifacts.publish(
            status_path,
            resolutions.STATUS_SCHEMA,
            {
                "all_pass": False,
                "lights": [
                    {
                        "key": "git",
                        "label": "Git",
                        "passed": False,
                        "summary": "1 repo",
                        "details": [],
                        "failures": [
                            {
                                "reason": "repos_need_attention",
                                "text": "1 repo",
                                "category": "git-repos",
                                "count": 1,
                            }
                        ],
                    }
                ],
            },
        )
        artifacts.publish(
            os.path.join(directory, resolutions.RESOLUTIONS_FILENAME),
            resolutions.RESOLUTIONS_SCHEMA,
            {
                "resolutions": [
                    {
                        "category": "git-repos",
                        "light": "git",
                        "blocks_light": True,
                        "title": "1 repo needs attention",
                        "count": 1,
                        "tier": 2,
                        "items": [],
                        "command": "",
                        "command_note": "",
                        "detail": "",
                        "privileged": False,
                        "spends_credentials": False,
                    }
                ]
            },
        )
        return status_path

    def test_a_lock_that_cannot_be_taken_publishes_nothing(self):
        @contextlib.contextmanager
        def refusing_lock(status_path):
            yield "{}.lock: Read-only file system".format(status_path)

        with tempfile.TemporaryDirectory() as directory:
            status_path = self.scene(directory)
            before = pathlib.Path(status_path).read_text()
            rows_before = pathlib.Path(
                os.path.join(directory, resolutions.RESOLUTIONS_FILENAME)
            ).read_text()
            with (
                unittest.mock.patch.object(artifacts, "state_lock", refusing_lock),
                unittest.mock.patch.object(
                    resolutions, "recheck_category", lambda *a, **k: ([], "", True)
                ),
            ):
                outcome, note = resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
            after = pathlib.Path(status_path).read_text()
            rows_after = pathlib.Path(
                os.path.join(directory, resolutions.RESOLUTIONS_FILENAME)
            ).read_text()

        self.assertEqual(outcome, resolutions.RECHECK_UNKNOWN)
        self.assertIn("nothing was published", note)
        self.assertEqual(before, after, "the status was rewritten without the lock")
        self.assertEqual(rows_before, rows_after, "the report was rewritten without the lock")

    def test_the_light_cannot_be_promoted_by_an_unlocked_recheck(self):
        @contextlib.contextmanager
        def refusing_lock(status_path):
            yield "no lock"

        with tempfile.TemporaryDirectory() as directory:
            status_path = self.scene(directory)
            with (
                unittest.mock.patch.object(artifacts, "state_lock", refusing_lock),
                unittest.mock.patch.object(
                    resolutions, "recheck_category", lambda *a, **k: ([], "", True)
                ),
            ):
                resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
            with open(status_path) as handle:
                status = json.load(handle)
        self.assertFalse(status["lights"][0]["passed"])
        self.assertFalse(status["all_pass"])


class ACommandHandedOverIsQuotedForTheShellThatReceivesIt(unittest.TestCase):
    """Nothing here runs these commands, which is exactly why the quoting matters.

    The command is *handed over*, and the shell that receives it is the operator's. An app
    called `Some App.app` breaks the line; a configured map path containing `$(...)` does
    something worse, because command substitution is live inside double quotes and a rendered
    path is not always one somebody chose - an app name comes off the disk. Two call sites
    already quoted correctly and the rest interpolated into double quotes, which is the
    inconsistency rather than the discovery.
    """

    HOSTILE = (
        "/Applications/Some App.app",
        "/tmp/$(touch pwned)",
        "/tmp/`touch pwned`",
        "O'Brien.app",
        'quote"inside',
        "semi;colon",
        "new\nline",
        "tab\there",
    )

    def test_every_hostile_value_survives_a_round_trip_through_the_shell(self):
        import subprocess

        for value in self.HOSTILE:
            rendered = resolution_model.shell_command(
                "printf %s", resolution_model.shell_argument(value)
            )
            # In a scratch directory, so a broken quote that runs `touch` fails here rather than
            # leaving a file in whatever directory the suite runs from.
            with tempfile.TemporaryDirectory() as cwd:
                echoed = subprocess.run(
                    ["/bin/sh", "-c", rendered], capture_output=True, text=True, cwd=cwd
                )
                self.assertEqual(os.listdir(cwd), [], "a substitution ran: " + rendered)
            self.assertEqual(
                echoed.stdout,
                value,
                "{!r} did not survive: {!r}".format(value, rendered),
            )

    def test_an_ordinary_path_is_left_unquoted_so_the_line_stays_readable(self):
        self.assertEqual(
            resolution_model.shell_command(
                "open -t", resolution_model.shell_argument("/tmp/map.json")
            ),
            "open -t /tmp/map.json",
        )

    def test_the_reported_substitution_is_inert(self):
        # The reproduction from the review moved with the command: it was a map path containing a
        # command substitution, and the path an unused app's row now hands over comes off the
        # disk, which is the less chosen of the two.
        row = resolutions.resolve_unused_apps(
            [{"app": "Example", "path": "/Applications/$(touch SHOULD_NOT_RUN).app"}]
        )[0]
        self.assertEqual(
            row["items"][0]["command"], "open -a '/Applications/$(touch SHOULD_NOT_RUN).app'"
        )

    def test_an_unused_apps_open_command_reaches_open_as_one_argument(self):
        # Through a real shell, with `open` shadowed by a function that prints its arguments, so
        # nothing is launched and the parse is the shell's rather than this test's idea of it.
        import subprocess
        import tempfile

        paths = (
            "/Applications/Some App.app",
            "/Applications/O'Brien.app",
            "/Applications/$(touch x).app",
            "/Applications/It's $(touch x) `touch y`.app",
        )
        rows = resolutions.resolve_unused_apps(
            [{"app": "App {}".format(index), "path": path} for index, path in enumerate(paths)]
        )
        commands = {entry["path"]: entry["command"] for entry in rows[0]["items"]}
        for path in paths:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as scratch:
                echoed = subprocess.run(
                    ["/bin/sh", "-c", 'open() { printf "%s\\n" "$@"; }; ' + commands[path]],
                    capture_output=True,
                    text=True,
                    cwd=scratch,
                    check=True,
                )
                self.assertEqual(echoed.stdout.splitlines(), ["-a", path], commands[path])
                self.assertEqual(os.listdir(scratch), [], "a substitution ran")

    def test_every_trusted_helper_quotes_what_it_is_handed(self):
        # The AST walk takes each QUOTES_ITS_ARGUMENTS call as safe; this is what earns that.
        # Every helper renders each hostile value, and a real shell with the program shadowed
        # by a function hands back the argv it parsed, NUL-separated so a newline is a value.
        import subprocess
        import tempfile

        def removal(value, scratch):
            binary = os.path.join(scratch, value.replace("/", "_"))
            with open(binary, "w"):
                pass
            return resolutions.removal_command(binary, "tool"), [binary]

        def cask_plist_steps(value, scratch):
            # The home is the scratch folder, so the plist sits in its LaunchAgents.
            agents = os.path.join(scratch, "Library", "LaunchAgents")
            os.makedirs(agents, exist_ok=True)
            plist = os.path.join(agents, value.replace("/", "_") + ".plist")
            # A helper is any other path: removed with `rm`, after the plist's bootout.
            helper = os.path.join(scratch, "helper-" + value.replace("/", "_"))
            with (
                unittest.mock.patch.object(app_removal, "HOME", scratch),
                unittest.mock.patch.object(
                    app_removal, "LAUNCHD_DIRECTORIES", ("{home}/Library/LaunchAgents",)
                ),
            ):
                steps = app_removal.hint_running_steps([plist, helper])
            return " && ".join(steps), [
                "bootout",
                "gui/{}".format(os.getuid()),
                plist,
                plist,
                helper,
            ]

        def nvm_node(value, scratch):
            # nvm's home is a real, empty nvm.sh, so the `.` that sources it runs for real. The
            # mirror is the hostile value too: it is the one argument that may contain a token.
            with open(os.path.join(scratch, "nvm.sh"), "w"):
                pass
            return {
                "owner": "nvm",
                "currency": "behind",
                "version": "1.0.0",
                "upstream_version": "1.1.0",
                "manager": {
                    "home": scratch,
                    "version_dir": "/n/" + value + "/v1.0.0",
                    "links": [{"link": "/b/" + value, "within": "bin/" + value}],
                    "mirror": "redacted",
                    "mirror_source": "preference",
                    "mirror_newer_line": "2.0.0",
                },
            }

        def manager_update(value, scratch):
            node = nvm_node(value, scratch)
            return resolutions.manager_update_command(node, [node], value), [
                "install",
                "1.1.0",
                "--reinstall-packages-from=1.0.0",
                "-sfn",
                "/n/" + value + "/v1.1.0/bin/" + value,
                "/b/" + value,
            ]

        def manager_line(value, scratch):
            node = nvm_node(value, scratch)
            return resolutions.manager_line_command(node, [node], value), [
                "install",
                "2.0.0",
                "--reinstall-packages-from=1.0.0",
                "alias",
                "default",
                "2",
                "-sfn",
                "/n/" + value + "/v2.0.0/bin/" + value,
                "/b/" + value,
            ]

        cases = {
            "shell_argument": lambda value, scratch: (
                resolution_model.shell_command("open", resolution_model.shell_argument(value)),
                [value],
            ),
            "cli_install_command": lambda value, scratch: (
                resolutions.cli_install_command(
                    {"install_recipe": value, "installable_types": ["install"]}, {}
                ),
                ["make-override", value + ".install"],
            ),
            "removal_command": removal,
            "manager_update_command": manager_update,
            "manager_line_command": manager_line,
            "reference_clone_command": lambda value, scratch: (
                resolvers_git.reference_clone_command(
                    {"remote_url": value, "path": "/r/" + value, "remote_rewrite_local": False}
                ),
                [
                    "clone",
                    "--depth",
                    "1",
                    "--single-branch",
                    "--no-recurse-submodules",
                    "--",
                    value,
                    "/r/" + value + ".shallow",
                ],
            ),
            "store_page_url": lambda value, scratch: (
                resolutions.store_page_url(value),
                ["macappstore://apps.apple.com/app/id" + value],
            ),
            # The port or package a registry names, and a formula a Brewfile or a team names,
            # come off the disk like any path. `sudo` and `brew` are shadowed below.
            "macports_command": lambda value, scratch: (
                cli_removal.macports_command(value),
                ["port", "uninstall", "--follow-dependents", value],
            ),
            "pkgsrc_command": lambda value, scratch: (
                cli_removal.pkgsrc_command(value),
                ["pkgin", "remove", value],
            ),
            "brew_command": lambda value, scratch: (
                team_managed.brew_command("brew", "uninstall", value, True),
                ["uninstall", "--cask", value],
            ),
            # An app's removal: the bundle and each kept folder moved to the Trash by name.
            "mover": lambda value, scratch: (
                app_removal.mover(
                    os.path.join(scratch, value.replace("/", "_")),
                    os.path.join(scratch, "Trash", value.replace("/", "_")),
                ),
                [
                    os.path.join(scratch, value.replace("/", "_")),
                    os.path.join(scratch, "Trash", value.replace("/", "_")),
                ],
            ),
            # Each background job booted out, then its plist removed.
            "job_steps": lambda value, scratch: (
                " && ".join(
                    app_removal.job_steps(
                        [(os.path.join(scratch, value.replace("/", "_")), "user", "")]
                    )
                ),
                [
                    "bootout",
                    "gui/{}".format(os.getuid()),
                    os.path.join(scratch, value.replace("/", "_")),
                ]
                + [os.path.join(scratch, value.replace("/", "_"))],
            ),
            # A Homebrew cask's launchd plist found on disk: booted out, then removed.
            "hint_running_steps": cask_plist_steps,
            # A package collapsed to its own folder: `rm -rf` of the folder, then the rest.
            "handed_over": lambda value, scratch: (
                cli_removal.handed_over(
                    [[os.path.join(scratch, "bin-" + value.replace("/", "_"))]],
                    "",
                    [],
                    folders=[os.path.join(scratch, value.replace("/", "_"))],
                )[0],
                ["-rf", os.path.join(scratch, value.replace("/", "_"))]
                + [os.path.join(scratch, "bin-" + value.replace("/", "_"))],
            ),
            # The batch tool's line on a git finding: each selected checkout's path, one
            # `--path` per item, after the tool's own location.
            "batch_command": lambda value, scratch: (
                batch_handover.batch_command(["/r/" + value, value], entry_point="/s/" + value),
                ["/s/" + value, "--path", "/r/" + value, "--path", value],
            ),
        }
        self.assertEqual(sorted(cases), sorted(self.QUOTES_ITS_ARGUMENTS), "a helper has no case")
        # The override's identifier is the run's one argument.
        run_command = resolutions.cli_install_command(
            {"install_recipe": "Thing", "installable_types": ["install"]},
            {"thing.install": "local.install.$(touch x)"},
        )
        shadow = "; ".join(
            "{}() {{ printf '%s\\0' \"$@\"; }}".format(program)
            for program in (
                "open",
                "autopkg",
                "rm",
                "git",
                "nvm",
                "ln",
                "sudo",
                "brew",
                "mv",
                "launchctl",
                "managed_python3",
            )
        )
        for name, render in sorted(cases.items()):
            for value in self.HOSTILE:
                with self.subTest(helper=name, value=value), tempfile.TemporaryDirectory() as root:
                    scratch = os.path.join(root, "files")
                    cwd = os.path.join(root, "cwd")
                    os.makedirs(scratch)
                    os.makedirs(cwd)
                    command, expected = render(value, scratch)
                    echoed = subprocess.run(
                        ["/bin/sh", "-c", shadow + "; " + command],
                        capture_output=True,
                        text=True,
                        cwd=cwd,
                        check=False,
                    )
                    self.assertEqual(echoed.stdout.split("\0")[:-1], expected, command)
                    self.assertEqual(os.listdir(cwd), [], "a substitution ran: " + command)
        # In a scratch directory like the cases above, so a substitution that runs lands there
        # and fails the test instead of writing into whatever directory the suite runs from.
        with tempfile.TemporaryDirectory() as cwd:
            echoed = subprocess.run(
                ["/bin/sh", "-c", shadow + "; " + run_command],
                capture_output=True,
                text=True,
                cwd=cwd,
                check=False,
            )
            self.assertEqual(os.listdir(cwd), [], "a substitution ran: " + run_command)
        self.assertEqual(echoed.stdout.split("\0")[:-1], ["run", "local.install.$(touch x)"])

    # Calls that quote whatever they are handed, so one is as safe as the helper itself. Listed
    # rather than inferred: a new helper that renders a command has to be named here to be
    # trusted, and naming it is the review.
    QUOTES_ITS_ARGUMENTS = (
        "shell_argument",
        "cli_install_command",
        "removal_command",
        "manager_update_command",
        "manager_line_command",
        "reference_clone_command",
        "store_page_url",
        "macports_command",
        "pkgsrc_command",
        "brew_command",
        "handed_over",
        "mover",
        "job_steps",
        "hint_running_steps",
        "batch_command",
    )
    # Calls that assemble a command out of pieces - including the one being called on, so
    # `template.replace(...)` is as safe as its template. Safe only if every piece is, so each
    # is walked into rather than taken at the call's name.
    ASSEMBLES_FROM_PARTS = ("shell_command", "format", "join", "replace")
    # Values that are whole command lines from a literal table rather than arguments: quoting
    # one would turn a command into a word. `spec['command']` is the git remediation table,
    # whose entries are templates with `<repo>` and `<default>` substituted per row.
    # `LOCAL_WORK_LOOKS` is checks_git's table of literal git arguments per `local_work` value.
    LITERAL_SOURCES = (
        "PRUNE_SEARCH_DIRS_COMMAND",
        "STORE_UPDATES_URL",
        "SOFTWARE_UPDATE_URL",
        "self_update",
        "refresh_command",
        "spec['command']",
        "LOCAL_WORK_LOOKS",
        # pin_reports' per-file work items, composed there - and pin_reports is walked below.
        "work['pin_command']",
    )
    # Every module that renders a command somebody pastes into a shell. checks_git is here for
    # the per-repo commands it writes into git-repos.json for the app's Repositories table.
    RENDERING_MODULES = (
        "resolutions.py",
        "resolvers_git.py",
        "checks_git.py",
        "jetbrains_toolbox.py",
        "pin_reports.py",
        "recipe_feeds.py",
        "cli_removal.py",
        "team_managed.py",
        "build_caches.py",
        "repo_caches.py",
    )

    def unsafe_parts(self, value):
        """The pieces of one command expression that reach a shell unquoted.

        Structural, and that is the whole point. Asking whether the *rendered* command mentions
        a quoting helper anywhere accepts `shell_command("t", shell_argument(a), b)`: the first
        argument is quoted, the second is not, and the string containing `shell_argument` was
        enough to exempt the pair. One safe sibling must not vouch for the others.
        """
        import ast

        if isinstance(value, ast.Constant):
            return []
        if isinstance(value, ast.JoinedStr):  # an f-string: only its interpolations can be unsafe
            return [part for piece in value.values for part in self.unsafe_parts(piece)]
        if isinstance(value, ast.FormattedValue):
            return self.unsafe_parts(value.value)
        if isinstance(value, ast.BinOp):  # concatenation, so both sides are in the command
            return self.unsafe_parts(value.left) + self.unsafe_parts(value.right)
        if isinstance(value, ast.IfExp):  # either branch can be the one that renders
            return self.unsafe_parts(value.body) + self.unsafe_parts(value.orelse)
        if isinstance(value, (ast.List, ast.Tuple, ast.Set)):
            return [part for element in value.elts for part in self.unsafe_parts(element)]
        if isinstance(value, ast.Starred):
            return self.unsafe_parts(value.value)
        if isinstance(value, (ast.ListComp, ast.GeneratorExp)):
            return self.unsafe_parts(value.elt)  # a collection is as safe as its element
        if isinstance(value, ast.Call):
            name = getattr(value.func, "id", "") or getattr(value.func, "attr", "")
            if name in self.QUOTES_ITS_ARGUMENTS:
                return []
            if name in self.ASSEMBLES_FROM_PARTS:
                pieces = list(value.args)
                if isinstance(value.func, ast.Attribute):
                    pieces.append(value.func.value)  # the string being formatted or replaced in
                return [part for piece in pieces for part in self.unsafe_parts(piece)]
        rendered = ast.unparse(value)
        if any(source in rendered for source in self.LITERAL_SOURCES):
            return []
        if rendered == "command":  # a local built by the branches above it
            return []
        return [rendered]

    def unquoted_commands(self, source="", label="daemon"):
        """Every rendered remediation that reaches a command string without being quoted.

        `source` empty reads the modules that render commands; passing source is how the
        analyzer itself is tested, since an invariant test that cannot fail is not one.

        Three shapes include a command: a `command=` keyword, the third argument of `item(...)`,
        and a dict entry whose key ends in `_command`, which is how git-repos.json records hand
        the app `status_command` and `removal_command` from checks_git.
        """
        import ast
        import pathlib as _pathlib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        modules = (
            [(label, source)]
            if source
            else [
                (name, _pathlib.Path(os.path.join(root, "daemon", name)).read_text())
                for name in self.RENDERING_MODULES
            ]
        )
        found = []
        for name, text in modules:
            for node in ast.walk(ast.parse(text)):
                values = []
                if isinstance(node, ast.keyword) and node.arg == "command":
                    values = [node.value]
                elif (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") == "item"
                    and len(node.args) >= 3
                ):
                    values = [node.args[2]]
                elif isinstance(node, ast.Dict):
                    # A list comprehension over the dict's entries: the values keyed `*_command`.
                    values = [
                        value
                        for key, value in zip(node.keys, node.values)
                        if isinstance(key, ast.Constant)
                        and isinstance(key.value, str)
                        and key.value.endswith("_command")
                    ]
                for value in values:
                    for part in self.unsafe_parts(value):
                        found.append("{}:{} {}".format(name, value.lineno, part[:70]))
        return found

    def test_every_rendered_remediation_goes_through_the_helper(self):
        # An AST walk rather than a grep: the shape that was wrong - a value interpolated into
        # double quotes - is one of several, and the question is whether anything reaches a
        # command string without being quoted, not whether one spelling of it survives.
        self.assertEqual(self.unquoted_commands(), [])

    def test_a_quoted_argument_does_not_vouch_for_its_unquoted_sibling(self):
        # The reported hole in this test, as its own test. Mixed quoting is the realistic
        # mistake: somebody quotes the value they were thinking about and not the one beside it.
        found = self.unquoted_commands(
            source=(
                "def render(safe, unsafe):\n"
                "    return make_resolution(\n"
                "        command=shell_command('tool', shell_argument(safe), unsafe),\n"
                "    )\n"
            ),
            label="mixed.py",
        )
        self.assertEqual(len(found), 1, found)
        self.assertIn("unsafe", found[0])
        self.assertNotIn("safe)", found[0], "the quoted one is not the finding")

    def test_the_analyzer_accepts_a_wholly_quoted_command(self):
        # The other half of the mutation: the same shape with both values quoted is silent, so
        # the test above is measuring the quoting and not the shape.
        self.assertEqual(
            self.unquoted_commands(
                source=(
                    "def render(first, second):\n"
                    "    return make_resolution(\n"
                    "        command=shell_command(\n"
                    "            'tool', shell_argument(first), shell_argument(second)\n"
                    "        ),\n"
                    "    )\n"
                ),
                label="quoted.py",
            ),
            [],
        )

    def test_the_walk_is_looking_at_something(self):
        # A walk that matched nothing would pass for ever. There are dozens of these.
        import ast
        import pathlib as _pathlib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        tree = ast.parse(_pathlib.Path(os.path.join(root, "daemon", "resolutions.py")).read_text())
        commands = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.keyword) and node.arg == "command"
        ]
        self.assertGreaterEqual(len(commands), 10)

    def test_the_walk_reaches_the_open_command_an_unused_app_carries(self):
        # An item command behind a conditional, which is the shape the walk has to see into.
        import pathlib as _pathlib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        source = _pathlib.Path(os.path.join(root, "daemon", "resolutions.py")).read_text()
        quoted = 'shell_command("open -a", shell_argument(path)) if path else ""'
        broken = source.replace(quoted, 'shell_command("open -a", path) if path else ""', 1)
        self.assertNotEqual(broken, source, "the open command moved; update the mutation")
        found = self.unquoted_commands(source=broken, label="resolutions.py")
        self.assertEqual(len(found), 1, found)
        self.assertTrue(found[0].endswith(" path"), found)

    def test_the_walk_reaches_the_commands_a_repo_record_carries(self):
        # The two the Repositories table hands over. Unquoting either must be a finding.
        import pathlib as _pathlib

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        source = _pathlib.Path(os.path.join(root, "daemon", "checks_git.py")).read_text()
        self.assertEqual(self.unquoted_commands(source=source, label="checks_git.py"), [])
        broken = source.replace('"rm -rf", shell_argument(repo_path)', '"rm -rf", repo_path', 1)
        self.assertNotEqual(broken, source, "the removal command moved; update the mutation")
        found = self.unquoted_commands(source=broken, label="checks_git.py")
        self.assertEqual(len(found), 1, found)
        self.assertIn("repo_path", found[0])
        # The status command too: naming its argument table as literal must not exempt the path.
        # A regular expression, because the call spans lines however it is formatted.
        broken = re.sub(
            r'("git -C",\s*)shell_argument\(repo_path\)(,\s*LOCAL_WORK_LOOKS)',
            r"\1repo_path\2",
            source,
            count=1,
        )
        self.assertNotEqual(broken, source, "the status command moved; update the mutation")
        found = self.unquoted_commands(source=broken, label="checks_git.py")
        self.assertEqual(len(found), 1, found)
        self.assertIn("repo_path", found[0])


class OneWriterAtATimeOnPublishedState(unittest.TestCase):
    """A re-check and a scheduled light can be writing the same two files at the same moment.

    Atomic rename stops a torn read; it does nothing about two writers that each read the
    document, change their own part of it and publish - the second rename simply discards the
    first writer's work. The lights already serialize on `status.json.lock`; the re-check runs
    in a different process, triggered by a button, and has to take the same one.
    """

    def support(self, directory, resolutions_rows, lights):
        status_path = os.path.join(directory, "status.json")
        with open(status_path, "w") as handle:
            json.dump(
                {"schema": resolutions.STATUS_SCHEMA, "all_pass": False, "lights": lights}, handle
            )
        with open(os.path.join(directory, resolutions.RESOLUTIONS_FILENAME), "w") as handle:
            json.dump(
                {"schema": resolutions.RESOLUTIONS_SCHEMA, "resolutions": resolutions_rows},
                handle,
            )
        return status_path

    def test_the_read_and_both_publishes_happen_inside_one_critical_section(self):
        order = []
        real_lock = artifacts.state_lock
        real_publish = artifacts.publish

        @contextlib.contextmanager
        def watched_lock(status_path):
            order.append("lock")
            with real_lock(status_path) as error:
                yield error
            order.append("unlock")

        def watched_publish(path, schema, payload):
            order.append("publish:" + os.path.basename(path))
            return real_publish(path, schema, payload)

        real_load = artifacts.load

        def watched_load(path, schema):
            order.append("read:" + os.path.basename(path))
            return real_load(path, schema)

        with tempfile.TemporaryDirectory() as directory:
            status_path = self.support(
                directory,
                # A row the re-check clears, so there is a report to write: one whose merge
                # changes nothing is deliberately not rewritten at all.
                [
                    {
                        "category": "git-repos",
                        "light": "git",
                        "blocks_light": True,
                        "title": "3 repos",
                        "count": 3,
                        "items": [],
                    }
                ],
                [
                    {
                        "key": "git",
                        "label": "Git",
                        "passed": False,
                        "summary": "x",
                        "details": [],
                        "failures": [
                            {
                                "reason": "repos_need_attention",
                                "text": "3 repos",
                                "category": "git-repos",
                                "count": 3,
                            }
                        ],
                    }
                ],
            )
            with (
                unittest.mock.patch.object(artifacts, "state_lock", watched_lock),
                unittest.mock.patch.object(artifacts, "publish", watched_publish),
                unittest.mock.patch.object(artifacts, "load", watched_load),
                unittest.mock.patch.object(
                    resolutions, "recheck_category", lambda *a, **k: ([], "", True)
                ),
            ):
                resolutions.recheck_and_merge("git-repos", GIT_ON, status_path)
        self.assertEqual(order[0], "lock", "nothing may be read before the lock is held")
        self.assertEqual(order[-1], "unlock")
        inside = order[1:-1]
        # The read *and* both writes, or the merge can be built from a document a scheduled
        # light replaced while this was deciding what to publish.
        for step in (
            "read:resolutions.json",
            "publish:resolutions.json",
            "read:status.json",
            "publish:status.json",
        ):
            self.assertIn(step, inside, "{} happened outside the critical section".format(step))


class TheAggregateAgreesWithTheLights(unittest.TestCase):
    """`all_pass` is computed when a run publishes, and a re-check can promote a light after.

    Nothing on screen reads the aggregate - the menubar paints from the lights - which is
    exactly why it went unnoticed: the published document said `all_pass: false` beside three
    lights that all said passed. A consumer that trusts the summary field reads that as a
    verdict.
    """

    def status(self, lights):
        return {"schema": resolutions.STATUS_SCHEMA, "all_pass": False, "lights": lights}

    def test_promoting_the_last_failing_light_sets_the_aggregate(self):
        document = self.status(
            [
                {"key": "apple", "passed": True},
                {"key": "git", "passed": True},
                {"key": "thirdparty", "passed": True},
            ]
        )
        resolutions.refresh_all_pass(document)
        self.assertTrue(document["all_pass"])

    def test_one_light_still_failing_leaves_it_false(self):
        document = self.status([{"key": "apple", "passed": True}, {"key": "git", "passed": False}])
        resolutions.refresh_all_pass(document)
        self.assertFalse(document["all_pass"])

    def test_no_lights_is_not_a_pass(self):
        document = self.status([])
        document["all_pass"] = True
        resolutions.refresh_all_pass(document)
        self.assertFalse(document["all_pass"], "nothing measured is not everything passing")

    def test_a_reconciled_promotion_publishes_a_document_that_agrees_with_itself(self):
        with tempfile.TemporaryDirectory() as directory:
            status_path = os.path.join(directory, "status.json")
            with open(status_path, "w") as handle:
                json.dump(
                    self.status(
                        [
                            {
                                "key": "git",
                                "label": "Git",
                                "passed": False,
                                "summary": "x",
                                "details": [],
                                "failures": [
                                    {
                                        "reason": "repos_need_attention",
                                        "text": "3 repos",
                                        "category": "git-repos",
                                        "count": 3,
                                    }
                                ],
                            },
                        ]
                    ),
                    handle,
                )
            resolutions.reconcile_light_verdict("git-repos", status_path, [])
            with open(status_path) as handle:
                published = json.load(handle)
        self.assertTrue(published["lights"][0]["passed"])
        self.assertTrue(
            published["all_pass"], "a promoted light left the aggregate contradicting it"
        )


class HelperLocation(unittest.TestCase):
    """The provenance helper path only ever breaks in the packaged layout, so build one."""

    def test_bundle_subpath_reaches_contents_helpers(self):
        with tempfile.TemporaryDirectory() as root:
            # Contents/Resources/daemon/app_provenance.py alongside Contents/Helpers/<binary>.
            daemon = os.path.join(root, "Contents", "Resources", "daemon")
            helpers = os.path.join(root, "Contents", "Helpers")
            os.makedirs(daemon)
            os.makedirs(helpers)
            binary = os.path.join(helpers, "downtimer-provenance")
            open(binary, "w").close()
            resolved = os.path.normpath(os.path.join(daemon, app_provenance.HELPER_BUNDLE_SUBPATH))
            self.assertEqual(resolved, binary)

    def test_build_subpath_reaches_the_repo_build_directory(self):
        here = os.path.dirname(os.path.abspath(app_provenance.__file__))
        resolved = os.path.normpath(os.path.join(here, app_provenance.HELPER_BUILD_SUBPATH))
        self.assertTrue(resolved.endswith("app/.build/release/downtimer-provenance"), resolved)


class DeprecatedInstallRecipes(unittest.TestCase):
    """A deprecated `.install` is not a reachable install path.

    `autopkg make-override` refuses it outright, so counting it as reachable puts the app in
    `needs_override` — a tier-2 "one command, then read what it says" — whose command cannot
    succeed. That is a false promise, and the only way to discover it was to run the command.
    """

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-deprecated-")
        self.repo = os.path.join(self.directory, "com.github.autopkg.someone-recipes")
        os.makedirs(self.repo)

    def write_recipe(
        self, name: str, identifier: str, parent: str = "", deprecated: str = ""
    ) -> str:
        import plistlib

        process = []
        if deprecated:
            process.append(
                {
                    "Processor": "DeprecationWarning",
                    "Arguments": {"warning_message": deprecated},
                }
            )
        recipe = {"Identifier": identifier, "Process": process}
        if parent:
            recipe["ParentRecipe"] = parent
        path = os.path.join(self.repo, name)
        with open(path, "wb") as handle:
            plistlib.dump(recipe, handle)
        return path

    def index_for(self, identifier: str, filename: str, parent: str = "") -> dict:
        entry = {"name": "Thing", "path": filename, "repo": "autopkg/someone-recipes"}
        if parent:
            entry["parent"] = parent
        return {"identifiers": {identifier: entry}}

    def test_a_deprecation_on_the_recipe_itself_is_found(self):
        self.write_recipe(
            "Thing.install.recipe", "x.install.Thing", deprecated="use something else"
        )
        reason = recipe_index.deprecated_reason(
            "x.install.Thing",
            self.index_for("x.install.Thing", "Thing.install.recipe"),
            self.directory,
        )
        self.assertEqual(reason, "use something else")

    def test_a_deprecation_on_the_parent_is_found_through_the_chain(self):
        self.write_recipe("Thing.download.recipe", "x.download.Thing", deprecated="parent is dead")
        self.write_recipe("Thing.install.recipe", "x.install.Thing", parent="x.download.Thing")
        # The parent is deliberately absent from the index: the real org index omits exactly
        # this recipe for Secretive, so an index-only walk dead-ends on the live case.
        reason = recipe_index.deprecated_reason(
            "x.install.Thing",
            self.index_for("x.install.Thing", "Thing.install.recipe"),
            self.directory,
        )
        self.assertEqual(reason, "parent is dead", "resolved by scanning the child's own repo")

    def test_a_clean_chain_reports_nothing(self):
        self.write_recipe("Thing.download.recipe", "x.download.Thing")
        self.write_recipe("Thing.install.recipe", "x.install.Thing", parent="x.download.Thing")
        self.assertEqual(
            recipe_index.deprecated_reason(
                "x.install.Thing",
                self.index_for("x.install.Thing", "Thing.install.recipe"),
                self.directory,
            ),
            "",
        )

    def test_an_unreadable_recipe_is_not_treated_as_deprecated(self):
        # Absence of proof is not proof: a parse gap must not demote a working recipe.
        with open(os.path.join(self.repo, "Thing.install.recipe"), "w") as handle:
            handle.write("not a plist")
        self.assertEqual(
            recipe_index.deprecated_reason(
                "x.install.Thing",
                self.index_for("x.install.Thing", "Thing.install.recipe"),
                self.directory,
            ),
            "",
        )

    def test_a_cycle_terminates(self):
        self.write_recipe("A.recipe", "x.A", parent="x.B")
        self.write_recipe("B.recipe", "x.B", parent="x.A")
        index = {
            "identifiers": {
                "x.A": {"name": "A", "path": "A.recipe", "repo": "autopkg/someone-recipes"},
                "x.B": {"name": "B", "path": "B.recipe", "repo": "autopkg/someone-recipes"},
            }
        }
        # Depth-bounded rather than cycle-detecting: simpler, and a chain deeper than the bound
        # is pathological either way.
        self.assertEqual(recipe_index.deprecated_reason("x.A", index, self.directory), "")

    def test_partition_keeps_usable_options_and_reports_the_rest(self):
        self.write_recipe("Good.install.recipe", "x.install.Good")
        self.write_recipe("Bad.install.recipe", "x.install.Bad", deprecated="dead")
        index = {
            "identifiers": {
                "x.install.Good": {
                    "name": "Good",
                    "path": "Good.install.recipe",
                    "repo": "autopkg/someone-recipes",
                },
                "x.install.Bad": {
                    "name": "Bad",
                    "path": "Bad.install.recipe",
                    "repo": "autopkg/someone-recipes",
                },
            }
        }
        options = [{"identifier": "x.install.Bad"}, {"identifier": "x.install.Good"}]
        usable, reasons = checks_autopkg.partition_deprecated(options, index, self.directory)
        self.assertEqual([o["identifier"] for o in usable], ["x.install.Good"])
        self.assertEqual(reasons, ["dead"])


class ThreeThingsNameOneProduct(unittest.TestCase):
    """A shortname, an indexed name, and a chain - and a matcher that reads one of them lies.

    Each case here was a coverage gap reported against this machine that was not a gap: an
    `.install` existed and nothing could reach it. Named after their shape rather than the
    titles, because the next machine's gaps will be different titles with the same shapes.
    """

    def index(self, recipes, shortnames=None):
        """recipes: identifier -> (name, repo, parent). shortnames: "Base.type" -> ids."""
        return {
            "identifiers": {
                identifier: {
                    "name": name,
                    "repo": "autopkg/{}".format(repo),
                    **({"parent": parent} if parent else {}),
                }
                for identifier, (name, repo, parent) in recipes.items()
            },
            "shortnames": shortnames or {},
        }

    def test_a_recipe_is_reachable_by_the_name_the_index_gives_it(self):
        # The file is called Thing-Release; the product is Thing. Asking for the product found
        # nothing, and the install was reported missing while sitting in the org's own repo.
        index = self.index(
            {
                "com.example.download.Thing-Release": ("Thing", "core-recipes", ""),
                "com.example.install.Thing-Release": (
                    "Thing",
                    "core-recipes",
                    "com.example.download.Thing-Release",
                ),
            },
            {
                "Thing-Release.download": ["com.example.download.Thing-Release"],
                "Thing-Release.install": ["com.example.install.Thing-Release"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        self.assertIn("install", lookup.get("thing", {}), "the index calls this product Thing")
        self.assertIn("install", lookup.get("thingrelease", {}), "and the file is still a key")

    def test_a_renamed_product_is_reached_through_its_parent(self):
        # The app is installed under one name and the recipe family is published under the
        # other. No comparison of the two strings can bridge that; the parent link states it.
        index = self.index(
            {
                "com.example.download.Old": ("Old", "first-recipes", ""),
                "com.example.install.Old": ("Old", "first-recipes", "com.example.download.Old"),
                "com.other.intune.New": ("New", "second-recipes", "com.example.download.Old"),
            },
            {
                "Old.download": ["com.example.download.Old"],
                "Old.install": ["com.example.install.Old"],
                "New.intune": ["com.other.intune.New"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        offered = lookup.get("new", {}).get("install", [])
        self.assertEqual(
            [option["shortname"] for option in offered],
            ["Old"],
            "the chain is the only evidence these are one product",
        )

    def test_a_parameterized_downloader_does_not_lend_its_children_to_each_other(self):
        # One download recipe serving many products through an input. Merging its children
        # would offer one product's install for another, which is worse than the gap.
        recipes = {"com.example.download.Suite": ("Suite", "vendor-recipes", "")}
        shortnames = {"Suite.download": ["com.example.download.Suite"]}
        for product in ("Alpha", "Beta", "Gamma", "Delta"):
            identifier = "com.example.install.{}".format(product)
            recipes[identifier] = (product, "vendor-recipes", "com.example.download.Suite")
            shortnames["{}.install".format(product)] = [identifier]
        lookup = recipe_index.build_lookup(self.index(recipes, shortnames), [])
        offered = [option["shortname"] for option in lookup.get("alpha", {}).get("install", [])]
        self.assertEqual(
            offered, ["Alpha"], "four names on one root is a downloader, not a product"
        )

    def test_the_recipe_actually_named_what_was_asked_for_is_offered_first(self):
        index = self.index(
            {
                "com.example.download.Thing": ("Thing", "first-recipes", ""),
                "com.example.install.Thing": (
                    "Thing",
                    "first-recipes",
                    "com.example.download.Thing",
                ),
                "com.other.install.Thing-Extra": (
                    "Thing",
                    "second-recipes",
                    "com.example.download.Thing",
                ),
            },
            {
                "Thing.download": ["com.example.download.Thing"],
                "Thing.install": ["com.example.install.Thing"],
                "Thing-Extra.install": ["com.other.install.Thing-Extra"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        offered = [option["shortname"] for option in lookup["thing"]["install"]]
        self.assertEqual(offered[0], "Thing", "a chain sibling never outranks the exact name")

    def test_a_build_for_the_other_architecture_sorts_last(self):
        index = self.index(
            {
                "com.example.install.Thing-arm64": ("Thing", "someone-recipes", ""),
                "com.example.install.Thing-amd64": ("Thing", "someone-recipes", ""),
            },
            {
                "Thing-arm64.install": ["com.example.install.Thing-arm64"],
                "Thing-amd64.install": ["com.example.install.Thing-amd64"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        offered = [option["shortname"] for option in lookup["thing"]["install"]]
        native = "Thing-arm64" if platform.machine() == "arm64" else "Thing-amd64"
        self.assertEqual(offered[0], native, "installing the foreign build needs Rosetta")

    def test_an_architecture_word_inside_a_name_is_not_an_architecture(self):
        # Suffix matching, not substring: two products here are named after the word.
        self.assertFalse(recipe_index.wrong_architecture("IntelliJIDEA", "arm64"))
        self.assertFalse(recipe_index.wrong_architecture("Silicon", "x86_64"))
        self.assertFalse(recipe_index.wrong_architecture("tmate-Linux64", "arm64"))
        self.assertTrue(recipe_index.wrong_architecture("JQAppleIntel", "arm64"))
        self.assertTrue(recipe_index.wrong_architecture("FFmpeg-arm64", "x86_64"))

    def test_an_architecture_qualified_shortname_is_reached_unqualified(self):
        # Eleven bases in the org index publish only per-architecture names, so the product
        # name exists nowhere in the document and stripping the qualifier is the only route.
        index = self.index(
            {
                "com.example.pkg.ThingIntel": ("ThingIntel", "someone-recipes", ""),
                "com.example.install.ThingAppleSilicon": (
                    "ThingAppleSilicon",
                    "someone-recipes",
                    "",
                ),
            },
            {
                "ThingIntel.pkg": ["com.example.pkg.ThingIntel"],
                "ThingAppleSilicon.install": ["com.example.install.ThingAppleSilicon"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        self.assertEqual(sorted(lookup.get("thing", {})), ["install", "pkg"])

    def test_a_different_product_sharing_a_prefix_is_not_claimed(self):
        # The reason the qualifier list is closed rather than a prefix match: `AutoPkgr` and
        # `AutoPkgWizard` are somebody else's software, and offering their installs for
        # `autopkg` would promise a one-command fix that installs the wrong thing.
        for other in ("AutoPkgr", "AutoPkgWizard", "GitHubCopilotCLI", "GitHubDesktop"):
            index = self.index(
                {"com.example.install." + other: (other, "someone-recipes", "")},
                {other + ".install": ["com.example.install." + other]},
            )
            lookup = recipe_index.build_lookup(index, [])
            for asked in ("autopkg", "github"):
                self.assertNotIn(asked, lookup, "{} is not a variant of {}".format(other, asked))

    def test_both_architectures_contribute_their_types(self):
        # Reporting whichever sorted first would make the available types depend on alphabet.
        index = self.index(
            {
                "com.example.install.Thing-arm64": ("Thing", "someone-recipes", ""),
                "com.example.munki.Thing-amd64": ("Thing", "someone-recipes", ""),
            },
            {
                "Thing-arm64.install": ["com.example.install.Thing-arm64"],
                "Thing-amd64.munki": ["com.example.munki.Thing-amd64"],
            },
        )
        lookup = recipe_index.build_lookup(index, [])
        self.assertEqual(sorted(lookup.get("thing", {})), ["install", "munki"])

    def test_a_chain_that_loops_terminates(self):
        # A malformed index should cost a bounded walk, not a hang.
        index = self.index(
            {
                "com.example.a": ("A", "someone-recipes", "com.example.b"),
                "com.example.b": ("B", "someone-recipes", "com.example.a"),
            }
        )
        roots = recipe_index.chain_roots(index["identifiers"])
        self.assertEqual(len(set(roots.values())), 1, "both ends land in one group")

    def test_a_parent_the_index_never_lists_still_groups_its_children(self):
        # The org index lists installs whose download is absent from it entirely.
        index = self.index(
            {
                "com.example.install.Thing": (
                    "Thing",
                    "someone-recipes",
                    "com.example.download.Thing",
                ),
                "com.example.munki.Thing": (
                    "Thing",
                    "someone-recipes",
                    "com.example.download.Thing",
                ),
            },
            {
                "Thing.install": ["com.example.install.Thing"],
                "Thing.munki": ["com.example.munki.Thing"],
            },
        )
        roots = recipe_index.chain_roots(index["identifiers"])
        self.assertEqual(
            roots["com.example.install.Thing"],
            "com.example.download.Thing",
            "grouping under a parent nobody indexed still groups correctly",
        )


class OverrideDirScope(unittest.TestCase):
    """Which `--override-dir` values reach autopkg decides whether it uses its recipe map.

    `_dirs_equal_prefs` in the autopkg binary only consults the O(1) map when the caller's
    override dirs match the preference baseline; otherwise every lookup, including each parent
    in the chain, becomes an on-disk scan of every override dir and every configured repo. On
    this machine that was 7.5s against 19.9s per check, so naming a directory that contains none of
    the targets is not a cosmetic waste.
    """

    def entry(
        self, override_identifier: str = "local.install.Thing", override_path: str = ""
    ) -> checks_autopkg.MapEntry:
        return typed_fixtures.map_entry(
            override_identifier=override_identifier,
            override_path=override_path,
            recipe="Thing.install",
        )

    def test_only_the_directory_holding_the_override_is_named(self):
        entry = self.entry(override_path="/Users/x/Library/AutoPkg/RecipeOverrides/Thing.recipe")
        self.assertEqual(
            checks_autopkg.override_dirs_for(entry, ["/one", "/two", "/three"]),
            ["/Users/x/Library/AutoPkg/RecipeOverrides"],
        )

    def test_a_plain_repo_recipe_names_no_override_dir_at_all(self):
        # No override identifier: autopkg should fall through to its own preferences, which is
        # both correct and the map-safe path.
        entry = self.entry(override_identifier="", override_path="")
        self.assertEqual(checks_autopkg.override_dirs_for(entry, ["/one", "/two"]), [])

    def test_an_override_with_no_recorded_path_falls_back_to_every_configured_dir(self):
        # Slow beats not finding the recipe: guessing one directory here could miss it entirely.
        entry = self.entry(override_path="")
        self.assertEqual(
            checks_autopkg.override_dirs_for(entry, ["/one", "/two"]), ["/one", "/two"]
        )


class AppleSignedOutsideSIP(unittest.TestCase):
    """Apple ships software outside SIP protection, and it is still Apple's to patch.

    A beta seed app installs to /Applications/Utilities with no restricted flag. Requiring both
    the Apple signing authority and that flag sent `Feedback Assistant` to light 3 as third-party
    software with no recipe — a finding whose only remedy would be authoring a recipe for an app
    Apple updates itself.
    """

    def index(self, authority: str, restricted: bool) -> app_provenance.ProvenanceIndex:
        path = "/Applications/Utilities/Feedback Assistant.app"
        return typed_fixtures.provenance_index(
            authorities={path: authority},
            teams={path: ""},
            restricted={path} if restricted else set(),
        )

    def test_the_system_identity_is_enough_without_the_restricted_flag(self):
        path = "/Applications/Utilities/Feedback Assistant.app"
        verdict = app_provenance.classify(
            self.index(app_provenance.APPLE_SYSTEM_AUTHORITY, restricted=False),
            path,
            "com.apple.appleseed.FeedbackAssistant",
            set(),
        )
        self.assertEqual(verdict, app_provenance.PROVENANCE_APPLE)

    def test_the_general_apple_identity_still_needs_corroboration(self):
        # Xcode includes this one. Apple signs it, but nothing patches a hand-downloaded copy, so
        # crediting the authority alone would hide a stale Xcode.
        path = "/Applications/Utilities/Feedback Assistant.app"
        verdict = app_provenance.classify(
            self.index(app_provenance.APPLE_GENERAL_AUTHORITY, restricted=False),
            path,
            "com.apple.dt.Xcode",
            set(),
        )
        self.assertEqual(verdict, app_provenance.PROVENANCE_THIRD_PARTY)

    def test_the_restricted_flag_still_reaches_the_same_verdict(self):
        path = "/Applications/Utilities/Feedback Assistant.app"
        verdict = app_provenance.classify(
            self.index("macOS Software Signing", restricted=True), path, "com.apple.x", set()
        )
        self.assertEqual(verdict, app_provenance.PROVENANCE_APPLE)

    def test_a_third_party_authority_is_not_promoted_by_living_beside_apple_apps(self):
        path = "/Applications/Utilities/Feedback Assistant.app"
        verdict = app_provenance.classify(
            self.index("Developer ID Application: Someone Else (ABCDE12345)", restricted=False),
            path,
            "com.example.thing",
            set(),
        )
        self.assertEqual(verdict, app_provenance.PROVENANCE_THIRD_PARTY)


class CatalogViaHelper(unittest.TestCase):
    """The Swift helper and plistlib must reach the same exemption, or the fallback is a trap."""

    def rows(self):
        return [
            {
                "name": "FalconSensor",
                "displayName": "CrowdStrike Falcon Sensor",
                "declaredPaths": ["/Applications/Falcon.app/Contents/Resources/falconctl"],
            },
            {"name": "FalconFix", "displayName": "Crowdstrike Falcon Fix", "declaredPaths": []},
            {
                "name": "NotManaged",
                "displayName": "Other",
                "declaredPaths": ["/Applications/X.app"],
            },
        ]

    def test_the_helper_rows_reach_the_same_paths_plistlib_would(self):
        paths, names, mapped = munki_managed.paths_from_helper_rows(
            self.rows(), {"FalconSensor", "FalconFix"}
        )
        self.assertEqual(paths, {"/Applications/Falcon.app"})
        self.assertEqual(mapped, {"FalconSensor"}, "an item declaring nothing stays unmapped")
        self.assertIn("CrowdStrike Falcon Sensor", names)

    def test_an_item_not_in_the_managed_set_is_ignored(self):
        paths, _, mapped = munki_managed.paths_from_helper_rows(self.rows(), {"FalconSensor"})
        self.assertNotIn("/Applications/X.app", paths)
        self.assertNotIn("NotManaged", mapped)

    def test_the_enclosing_bundle_rule_is_applied_on_this_side(self):
        # Deliberately not in Swift: it is a rule about what counts as evidence, and it belongs
        # beside bundle_root where the reasoning is written.
        paths, _, _ = munki_managed.paths_from_helper_rows(
            [{"name": "A", "displayName": "", "declaredPaths": ["/Applications/Foo.app.bak/x"]}],
            {"A"},
        )
        self.assertEqual(paths, set(), "a directory merely containing .app is not a bundle")

    def test_a_helper_that_fails_is_reported_rather_than_trusted(self):
        def failing(argv, timeout=0, **kwargs):
            del argv, timeout, kwargs
            return 1, "", "boom"

        with unittest.mock.patch.object(munki_managed.dtcommon, "run", failing):
            rows, error = munki_managed.catalog_via_helper("/helper", "/catalogs")
        self.assertEqual(rows, [])
        self.assertIn("inventory helper failed", error)

    def test_unparseable_output_is_an_error_not_an_empty_catalog(self):
        def garbage(argv, timeout=0, **kwargs):
            del argv, timeout, kwargs
            return 0, "not json", ""

        with unittest.mock.patch.object(munki_managed.dtcommon, "run", garbage):
            rows, error = munki_managed.catalog_via_helper("/helper", "/catalogs")
        self.assertEqual(rows, [])
        self.assertIn("unparseable", error)

    def test_an_unreadable_catalog_leaves_munki_packages_unknown(self) -> None:
        # The helper exits 0 on an unreadable catalog; an empty catalog with errors is not "munki
        # enforces no package", or pkg_receipts would compare every package munki delivers.
        payload = json.dumps({"catalog": [], "errors": ["catalog directory unreadable: /catalogs"]})

        def unreadable(argv, timeout=0, **kwargs):
            del argv, timeout, kwargs
            return 0, payload, ""

        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            pathlib.Path(report).write_bytes(b"")
            config = {
                "autopkg": {
                    "usage": {
                        "munki_report_path": report,
                        "munki_catalog_dir": os.path.join(root, "missing-catalogs"),
                    }
                }
            }
            with (
                unittest.mock.patch.object(munki_managed.dtcommon, "run", unreadable),
                unittest.mock.patch.object(
                    munki_managed.dependencies, "verify_dependency", return_value=(True, "")
                ),
                unittest.mock.patch.object(
                    munki_managed.dependencies, "resolve_path", return_value="/osqueryi"
                ),
                unittest.mock.patch.object(
                    munki_managed, "query_managed_items", return_value=(["Firefox"], "")
                ),
                unittest.mock.patch.object(
                    munki_managed, "resolve_inventory_helper", return_value="/helper"
                ),
            ):
                index = munki_managed.load_managed(config)
        self.assertTrue(index["available"])
        self.assertFalse(index["receipt_ids_read"], "an unread catalog is unknown, not empty")

    def test_a_report_that_cannot_be_reached_is_not_a_missing_one(self) -> None:
        # `os.path.exists` says no for a report behind a folder this user cannot enter, which
        # read as a Mac munki does not manage and offered `pkgutil --forget` for its packages.
        with tempfile.TemporaryDirectory() as root:
            managed = os.path.join(root, "Managed Installs")
            os.makedirs(managed)
            report = os.path.join(managed, "ManagedInstallReport.plist")
            pathlib.Path(report).write_bytes(b"")
            os.chmod(managed, 0)
            config = {
                "autopkg": {
                    "usage": {
                        "munki_report_path": report,
                        "munki_archive_dir": os.path.join(root, "no-archives"),
                        "munki_catalog_dir": os.path.join(root, "no-catalogs"),
                    }
                }
            }
            try:
                index = munki_managed.load_managed(config)
            finally:
                os.chmod(managed, 0o755)
        self.assertFalse(index["receipt_ids_read"], "an unreachable report read as no munki")
        self.assertFalse(index.get("report_read", False))
        self.assertIn("could not be read", index["reason"])

    def test_a_catalog_linked_into_a_folder_that_does_not_open_is_unread(self) -> None:
        # `os.path.isfile` says no for a link it cannot follow, which skipped the catalog as a
        # stray non-file and read the rest as the whole set.
        with tempfile.TemporaryDirectory() as root:
            catalogs = os.path.join(root, "catalogs")
            locked = os.path.join(root, "locked")
            os.makedirs(catalogs)
            os.makedirs(locked)
            pathlib.Path(locked, "production").write_bytes(plistlib.dumps([{"name": "x"}]))
            pathlib.Path(catalogs, "testing").write_bytes(plistlib.dumps([{"name": "y"}]))
            os.symlink(os.path.join(locked, "production"), os.path.join(catalogs, "production"))
            os.chmod(locked, 0)
            try:
                catalogs_read, unread = munki_managed.load_catalogs(catalogs)
            finally:
                os.chmod(locked, 0o755)
        self.assertEqual(len(catalogs_read), 1, "the readable one is kept")
        self.assertEqual(unread, ["production"])

    def test_a_catalog_entry_that_is_not_a_dictionary_leaves_the_catalog_unread(self) -> None:
        # Dropped in silence, the rest read as the whole catalog, where the Swift helper
        # refuses it; the dropped entry may be the pkginfo that names an app.
        with tempfile.TemporaryDirectory() as catalogs:
            pathlib.Path(catalogs, "production").write_bytes(
                plistlib.dumps([{"name": "x"}, "not a pkginfo"])
            )
            pathlib.Path(catalogs, "testing").write_bytes(plistlib.dumps([{"name": "y"}]))
            catalogs_read, unread = munki_managed.load_catalogs(catalogs)
        self.assertEqual(len(catalogs_read), 1)
        self.assertEqual(unread, ["production"])


class MunkiCatalogsAreReadInFullOrUnknown(unittest.TestCase):
    """`load_managed` over plistlib catalogs: what a partial read keeps, and what it cannot say."""

    def load(self, catalogs: Dict[str, Any], items: List[str]) -> Any:
        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            pathlib.Path(report).write_bytes(b"")
            catalog_dir = os.path.join(root, "catalogs")
            os.makedirs(catalog_dir)
            for name, content in catalogs.items():
                if content is None:
                    os.makedirs(os.path.join(catalog_dir, name))
                    continue
                with open(os.path.join(catalog_dir, name), "wb") as handle:
                    if isinstance(content, bytes):
                        handle.write(content)
                    else:
                        plistlib.dump(content, handle)
            config = {
                "autopkg": {
                    "usage": {"munki_report_path": report, "munki_catalog_dir": catalog_dir}
                }
            }
            with (
                unittest.mock.patch.object(
                    munki_managed.dependencies, "verify_dependency", return_value=(True, "")
                ),
                unittest.mock.patch.object(
                    munki_managed.dependencies, "resolve_path", return_value="/osqueryi"
                ),
                unittest.mock.patch.object(
                    munki_managed, "query_managed_items", return_value=(items, "")
                ),
                unittest.mock.patch.object(
                    munki_managed, "read_report_status", return_value=(None, set())
                ),
                unittest.mock.patch.object(
                    munki_managed, "resolve_inventory_helper", return_value=""
                ),
            ):
                return munki_managed.load_managed(config)

    def test_an_archive_that_does_not_stat_leaves_unmatched_ownership_unknown(self) -> None:
        # No live report: an older archive read, a newer one whose stat failed was passed over,
        # and ownership read as complete. The refusal is simulated, not made on disk.
        with tempfile.TemporaryDirectory() as root:
            archives = os.path.join(root, "Archives")
            os.makedirs(archives)
            readable = os.path.join(archives, "ManagedInstallReport-2026-11-01.plist")
            refused = os.path.join(archives, "ManagedInstallReport-2026-11-02.plist")
            for path in (readable, refused):
                pathlib.Path(path).write_bytes(plistlib.dumps({}))
            catalog_dir = os.path.join(root, "catalogs")
            os.makedirs(catalog_dir)
            pathlib.Path(catalog_dir, "production").write_bytes(plistlib.dumps(self.PRODUCTION))
            config = {
                "autopkg": {
                    "usage": {
                        "munki_report_path": os.path.join(root, "absent.plist"),
                        "munki_archive_dir": archives,
                        "munki_catalog_dir": catalog_dir,
                    }
                }
            }
            stat_mtime = os.path.getmtime

            def mtime(path: Any) -> float:
                if os.fspath(path) == refused:
                    raise PermissionError(13, "Permission denied", path)
                return stat_mtime(path)

            with (
                unittest.mock.patch.object(munki_managed.os.path, "getmtime", mtime),
                unittest.mock.patch.object(
                    munki_managed.dependencies, "verify_dependency", return_value=(True, "")
                ),
                unittest.mock.patch.object(
                    munki_managed.dependencies, "resolve_path", return_value="/osqueryi"
                ),
                unittest.mock.patch.object(
                    munki_managed, "query_managed_items", return_value=(["turbo"], "")
                ),
                unittest.mock.patch.object(
                    munki_managed, "read_report_status", return_value=(None, set())
                ),
                unittest.mock.patch.object(
                    munki_managed, "resolve_inventory_helper", return_value=""
                ),
            ):
                index = munki_managed.load_managed(config)
        self.assertEqual(index["fallback_report"], readable)
        self.assertEqual(index["receipt_ids"], {"com.example.turbo"}, "a positive match kept")
        self.assertFalse(index["receipt_ids_read"])
        self.assertTrue(munki_managed.ownership_unknown(index))
        self.assertIn("Archives", index["reason"])

    PRODUCTION = [
        {"name": "turbo", "receipts": [{"packageid": "com.example.turbo"}]},
        {"name": "outset", "receipts": [{"packageid": "io.macadmins.Outset"}]},
    ]

    def test_a_readable_catalogs_owners_survive_an_unreadable_one(self) -> None:
        index = self.load({"production": self.PRODUCTION, "testing": b"not a plist"}, ["turbo"])
        self.assertEqual(index["receipt_ids"], {"com.example.turbo"}, "an owner erased")
        self.assertEqual(index["receipt_ids_by_item"], {"turbo": {"com.example.turbo"}})
        self.assertIn("io.macadmins.Outset", index["catalog_receipt_ids"])
        self.assertFalse(index["receipt_ids_read"], "what is not matched is unknown")

    def test_dot_files_and_folders_are_not_catalogs(self) -> None:
        index = self.load(
            {"production": self.PRODUCTION, ".DS_Store": b"\0Bud1", "stray": None}, ["turbo"]
        )
        self.assertTrue(index["receipt_ids_read"], "a stray entry withheld every package")

    def test_nothing_enforced_still_reads_what_the_catalogs_list(self) -> None:
        index = self.load({"production": self.PRODUCTION}, [])
        self.assertFalse(index["available"])
        self.assertTrue(index["receipt_ids_read"])
        self.assertIn("io.macadmins.Outset", index["catalog_receipt_ids"], "IT packages it")
        index = self.load({"production": self.PRODUCTION, "testing": b"not a plist"}, [])
        self.assertFalse(index["receipt_ids_read"], "an unread catalog read as complete")

    def test_a_malformed_receipt_keeps_the_valid_ids_and_is_not_complete(self) -> None:
        stray = [
            {"name": "turbo", "receipts": [{"packageid": "com.example.turbo"}, "stray"]},
            {"name": "outset", "receipts": [{"packageid": ""}]},
        ]
        for catalog, item in ((stray, "turbo"), (stray, "outset")):
            with self.subTest(item=item):
                index = self.load({"production": catalog}, [item])
                self.assertFalse(index["receipt_ids_read"], "a malformed receipt read as complete")
        index = self.load({"production": stray}, ["turbo"])
        self.assertEqual(index["receipt_ids"], {"com.example.turbo"}, "a valid id dropped")
        not_a_list = [{"name": "turbo", "receipts": "com.example.turbo"}]
        self.assertFalse(self.load({"production": not_a_list}, ["turbo"])["receipt_ids_read"])
        self.assertTrue(self.load({"production": self.PRODUCTION}, ["turbo"])["receipt_ids_read"])

    def test_a_report_that_read_is_not_named_unread_for_a_catalog_that_did_not(self) -> None:
        # Nothing enforced and a catalog that did not read: the report did read, so Managed
        # Packages lists no items without an error, while package commands stay withheld.
        index = self.load({"production": self.PRODUCTION, "testing": b"not a plist"}, [])
        self.assertFalse(index["receipt_ids_read"])
        self.assertEqual(team_managed.munki_report(index), ({}, ""))

    def test_a_helper_that_reads_no_catalog_is_not_complete(self) -> None:
        # An empty catalog directory: the helper answers no rows and no error, which said
        # complete where plistlib, reading the same directory, said unknown.
        with tempfile.TemporaryDirectory() as catalog_dir:
            with (
                unittest.mock.patch.object(
                    munki_managed, "resolve_inventory_helper", return_value="/helper"
                ),
                unittest.mock.patch.object(
                    munki_managed, "catalog_via_helper", return_value=([], "")
                ),
            ):
                reading = munki_managed.read_catalog_sources({}, catalog_dir, {"turbo"})
        self.assertFalse(reading["complete"])

    def test_a_complete_helper_read_with_nothing_enforced_parses_no_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as catalog_dir:
            with (
                unittest.mock.patch.object(
                    munki_managed, "resolve_inventory_helper", return_value="/helper"
                ),
                unittest.mock.patch.object(
                    munki_managed, "catalog_via_helper", return_value=([{"name": "x"}], "")
                ),
                unittest.mock.patch.object(
                    munki_managed, "paths_from_helper_rows", return_value=(set(), set(), set())
                ),
                unittest.mock.patch.object(
                    munki_managed, "receipts_by_item_from_helper_rows", return_value={}
                ),
                unittest.mock.patch.object(
                    munki_managed, "receipts_from_helper_rows", return_value=set()
                ),
                unittest.mock.patch.object(
                    munki_managed, "load_catalogs", side_effect=AssertionError("parsed")
                ),
            ):
                reading = munki_managed.read_catalog_sources({}, catalog_dir, set())
        self.assertTrue(reading["complete"])

    def test_each_catalog_is_parsed_once(self) -> None:
        with unittest.mock.patch.object(
            munki_managed.plistlib, "load", wraps=plistlib.load
        ) as parsed:
            self.load({"production": self.PRODUCTION, "testing": self.PRODUCTION}, ["turbo"])
        self.assertEqual(parsed.call_count, 2)


class TheScopeCheckIsTheOnlyProbeThatLeavesTheConfiguredRoots(unittest.TestCase):
    """Three of the four consent prompts come from one query, and it can be switched off.

    `unscanned_locations` runs an unconstrained `apps JOIN file`, so osquery enumerates every
    application LaunchServices knows about on every mounted volume. That is what reaches
    Desktop, Downloads and network shares. It is reported and never failed over, so turning it
    off costs the guard against `app_dirs` being too narrow and costs no light its verdict.
    """

    def test_unset_it_waits_for_setup_and_set_it_decides(self) -> None:
        # None is neither on nor off: the sweep waits until the setup bar would be full.
        self.assertIsNone(dtconfig.FALLBACK_DEFAULTS["autopkg"]["scope_check"])
        self.assertIn("AutopkgScopeCheck", dtconfig.ESSENTIALS_OPEN)

    def test_the_preference_is_reachable_from_the_preference_domain(self) -> None:
        # Settable by profile or `defaults write`, rather than only by editing a JSON file.
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["AutopkgScopeCheck"], ("autopkg", "scope_check")
        )

    def test_the_query_is_unconstrained_which_is_why_it_reaches_everywhere(self) -> None:
        source = inspect.getsource(checks_autopkg.unscanned_locations)
        self.assertIn("FROM apps JOIN file", source)
        # No predicate narrowing the left-hand side: that breadth is the point of the check
        # and the reason it prompts. If somebody adds one, this documentation is wrong.
        self.assertNotIn("apps.path LIKE '/Applications", source)


class APrunedRowSaysHowManyAreLeft(unittest.TestCase):
    """A per-item re-check that clears one of three has to renumber the sentence.

    The count field moved and the title did not, so the window showed "3 repos checked out
    somewhere else" above two rows - which reads as a re-check that did nothing, on exactly the
    click where somebody has just done the work. Both other pruning paths restamp; this one is
    the odd one out.
    """

    def row(self, count: int = 3) -> resolution_model.Resolution:
        row = resolution_model.make_resolution(
            "git-repos",
            key="git-repos.unpushed-commits",
            count=count,
            tier=2,
            items=[
                resolution_model.item("one", "/a"),
                resolution_model.item("two", "/b"),
                resolution_model.item("three", "/c"),
            ][:count],
            blocks_light=True,
        )
        self.assertEqual(row["light"], "git")
        return row

    def test_clearing_one_item_renumbers_the_title(self):
        merged = resolutions.prune_rechecked_item([self.row()], "git-repos", "/b", [])
        self.assertEqual(merged[0]["count"], 2)
        self.assertEqual(merged[0]["title"], "2 repos have commits that exist nowhere else")

    def test_clearing_down_to_one_item_makes_the_title_singular(self):
        two = self.row(count=2)
        merged = resolutions.prune_rechecked_item([two], "git-repos", "/b", [])
        self.assertEqual(merged[0]["title"], "1 repo has commits that exist nowhere else")
        # The key is the finding's identity, so a moved count leaves it as it was.
        self.assertEqual(merged[0]["title_key"], two["title_key"])

    def test_a_row_an_earlier_build_wrote_still_renumbers_its_leading_count(self):
        written = dict(self.row())
        # A row as a build before keys wrote it: its leading number moves, its words stay.
        written["title"] = "3 repos have commits that exist nowhere else"
        del written["title_key"]
        merged = resolutions.prune_rechecked_item([written], "git-repos", "/b", [])
        self.assertEqual(merged[0]["title"], "2 repos have commits that exist nowhere else")

    def test_the_last_item_takes_the_row_with_it(self):
        one = self.row(count=1)
        self.assertEqual(resolutions.prune_rechecked_item([one], "git-repos", "/a", []), [])

    def test_an_item_still_open_leaves_the_row_alone(self):
        row = self.row()
        still_open = self.row()
        still_open["items"] = [resolution_model.item("two", "/b")]
        merged = resolutions.prune_rechecked_item([row], "git-repos", "/b", [still_open])
        self.assertEqual(merged[0]["title"], "3 repos have commits that exist nowhere else")
        self.assertEqual(merged[0]["count"], 3)

    def test_a_row_with_no_title_is_not_given_one(self):
        untitled = dict(self.row())
        del untitled["title"]
        merged = resolutions.prune_rechecked_item([untitled], "git-repos", "/b", [])
        self.assertNotIn("title", merged[0])


class TheMapIsTheLightsMemoryAndTheDiskIsTheAnswer(unittest.TestCase):
    """`make-override` is the one thing somebody does between light runs, so the map is stale.

    The row says *run this command*; running it writes a file to the override directory and
    changes nothing in `autopkg-recipe-map.json` until light 3 runs again. The category is
    declared `live`, and re-deriving it from the map is not live - so the button handed back
    the row somebody had just satisfied, on both the category and the single item.
    """

    def scene(self, directory, make_the_override):
        overrides = os.path.join(directory, "RecipeOverrides")
        os.makedirs(overrides)
        if make_the_override:
            with open(os.path.join(overrides, "Paw.install.recipe"), "wb") as handle:
                import plistlib

                plistlib.dump({"Identifier": "local.install.Paw"}, handle)
        map_path = os.path.join(directory, "autopkg-recipe-map.json")
        with open(map_path, "w") as handle:
            json.dump(
                {
                    "schema": 2,
                    "entries": [
                        {
                            "app": "RapidAPI",
                            "state": "needs_override",
                            "recipe": "Paw.install",
                            "usage": "in-use",
                            "approved": True,
                            "repo": "jaharmi-recipes",
                        }
                    ],
                },
                handle,
            )
        return {
            "autopkg": {"recipe_map_path": map_path, "override_dirs": [overrides]},
        }, overrides

    def resolve(self, config, overrides):
        with unittest.mock.patch.object(
            resolution_model.dtcommon,
            "read_user_domain",
            host_guard.preference_reader({AUTOPKG_DOMAIN: {"RECIPE_OVERRIDE_DIRS": [overrides]}}),
        ):
            return resolutions.resolve_autopkg_overrides(config)

    def test_an_override_is_named_by_its_identifier_whatever_its_files_case(self):
        with tempfile.TemporaryDirectory() as overrides:
            with open(os.path.join(overrides, "JetbrainsToolbox.install.recipe"), "wb") as handle:
                plistlib.dump({"Identifier": "local.install.JetbrainsToolbox"}, handle)
            with open(os.path.join(overrides, "Unreadable.install.recipe"), "w") as handle:
                handle.write("not a plist")
            with unittest.mock.patch.object(
                resolutions.dtcommon,
                "read_user_domain",
                host_guard.preference_reader(
                    {AUTOPKG_DOMAIN: {"RECIPE_OVERRIDE_DIRS": [overrides]}}
                ),
            ):
                stems = resolutions.resolvable_override_stems()
        self.assertEqual(stems["jetbrainstoolbox.install"], "local.install.JetbrainsToolbox")
        # No identifier to read, so the exact file stem: autopkg resolves that name as written.
        self.assertEqual(stems["unreadable.install"], "Unreadable.install")

    def test_a_yaml_override_is_read_and_a_backup_is_not_an_override(self):
        # autopkg reads .recipe, .recipe.plist and .recipe.yaml; `.recipe.bak` is none of them.
        with tempfile.TemporaryDirectory() as overrides:
            yaml_path = os.path.join(overrides, "Foo.install.recipe.yaml")
            with open(yaml_path, "w") as handle:
                handle.write(
                    "# made by autopkg make-override --format yaml\n"
                    "Description: x\n"
                    "Identifier: 'local.install.Foo'  # trailing comment\n"
                    "Input:\n"
                    "  Identifier: nested.is.not.top.level\n"
                )
            with open(os.path.join(overrides, "Bar.install.recipe.bak"), "wb") as handle:
                plistlib.dump({"Identifier": "local.install.Bar"}, handle)
            indexed = resolution_model.index_override_stems([overrides])
            with unittest.mock.patch.object(
                resolutions.dtcommon,
                "read_user_domain",
                host_guard.preference_reader(
                    {AUTOPKG_DOMAIN: {"RECIPE_OVERRIDE_DIRS": [overrides]}}
                ),
            ):
                stems = resolutions.resolvable_override_stems()
        self.assertEqual(indexed, {"fooinstall": (yaml_path, "local.install.Foo")})
        self.assertEqual(stems, {"foo.install": "local.install.Foo"})

    def test_an_override_made_since_the_light_ran_closes_the_row(self):
        with tempfile.TemporaryDirectory() as directory:
            config, overrides = self.scene(directory, make_the_override=True)
            rows = self.resolve(config, overrides)
        self.assertEqual(
            [row["title"] for row in rows if row["category"] == "autopkg-overrides"], []
        )

    def test_an_app_still_waiting_keeps_its_row(self):
        with tempfile.TemporaryDirectory() as directory:
            config, overrides = self.scene(directory, make_the_override=False)
            rows = self.resolve(config, overrides)
        titles = [row["title"] for row in rows if row["category"] == "autopkg-overrides"]
        self.assertEqual(titles, ["1 app has an .install recipe but no override"])

    def test_an_override_autopkg_cannot_find_does_not_count(self):
        # Same file, but in a directory autopkg does not search: not an override, so the row
        # stands. The disk read has to answer the same question `checks_autopkg` asks.
        with tempfile.TemporaryDirectory() as directory:
            config, overrides = self.scene(directory, make_the_override=True)
            with unittest.mock.patch.object(
                resolution_model.dtcommon,
                "read_user_domain",
                host_guard.preference_reader(
                    {AUTOPKG_DOMAIN: {"RECIPE_OVERRIDE_DIRS": ["/somewhere/else"]}}
                ),
            ):
                rows = resolutions.resolve_autopkg_overrides(config)
        self.assertEqual(
            [row["count"] for row in rows if row["category"] == "autopkg-overrides"], [1]
        )


class ADependencyWithAnInstallRecipeSaysSo(unittest.TestCase):
    """The floor and the recipe that clears it were one artifact apart and never met.

    `dependencies` knows `autopkg` must be at least some version; `cli_tools` knows the org
    publishes `AutoPkg-Release.install` in its own `recipes` repo. Neither said the other's
    half, so a tool below its floor offered `codesign -dv` - a way to see the problem - while
    the command that fixes it sat in the inventory next door.
    """

    def rows_with_inventory(self, tools, autopkg_path=""):
        dependency = {
            "name": "autopkg",
            "default_path": "/usr/local/bin/autopkg",
            "preference_key": "AutopkgPath",
            "minimum_version": "3.0.0",
            "version_argv": [],
            "codesign_requirement": "",
            "provider": "autopkg",
            "required_by": "thirdparty",
            "notes": "",
        }
        with tempfile.TemporaryDirectory() as directory:
            # The resolver offers a recipe only while the binary is on disk, so the binary is a
            # fixture: the default path made every case here depend on autopkg being installed.
            if not autopkg_path:
                autopkg_path = os.path.join(directory, "autopkg")
                with open(autopkg_path, "w") as handle:
                    handle.write("#!/bin/sh\n")
            with open(os.path.join(directory, cli_tools.INVENTORY_FILENAME), "w") as handle:
                json.dump({"schema": cli_tools.INVENTORY_SCHEMA, "tools": tools}, handle)
            with (
                unittest.mock.patch.object(resolutions.dependencies, "DEPENDENCIES", [dependency]),
                unittest.mock.patch.object(
                    resolutions.dependencies,
                    "verify_dependency",
                    lambda name, config: (
                        False,
                        "autopkg: version 2.9.0 is below the required 3.0.0",
                    ),
                ),
                unittest.mock.patch.object(
                    resolutions.dependencies, "resolve_path", lambda name, config: autopkg_path
                ),
            ):
                return resolutions.resolve_dependencies({}, os.path.join(directory, "status.json"))

    def inventory_entry(self, install_recipe="AutoPkg-Release"):
        return {
            "name": "autopkg",
            "recipe": "AutoPkg-Release",
            "install_recipe": install_recipe,
            "installable_types": ["install"] if install_recipe else [],
            "recipe_types": ["download", "install"],
        }

    def test_the_row_offers_the_recipe_rather_than_the_diagnostic(self):
        rows = self.rows_with_inventory([self.inventory_entry()])
        self.assertEqual(rows[0]["command"], "autopkg run AutoPkg-Release.install")
        self.assertIn("codesign", rows[0]["command_note"], "the diagnostic is still offered")

    def test_a_tool_with_no_install_recipe_keeps_the_diagnostic(self):
        rows = self.rows_with_inventory([self.inventory_entry(install_recipe="")])
        self.assertIn("codesign -dv", rows[0]["command"])

    def test_no_inventory_means_no_promise(self):
        rows = self.rows_with_inventory([])
        self.assertIn("codesign -dv", rows[0]["command"])

    def test_the_recipe_is_offered_for_a_tool_merely_below_its_floor(self):
        # The whole case: autopkg 2.9.0 against a 3.0.0 floor runs perfectly well, and running
        # it is how you replace it. Gating on "passes its own checks" would have withheld the
        # answer from the one situation it exists for.
        rows = self.rows_with_inventory([self.inventory_entry()])
        self.assertIn("below the required", rows[0]["detail"])
        self.assertEqual(rows[0]["command"], "autopkg run AutoPkg-Release.install")

    def test_the_recipe_is_not_offered_when_the_binary_is_missing(self):
        # A recipe is not a remedy you can run through a tool that is not there.
        rows = self.rows_with_inventory(
            [self.inventory_entry()], autopkg_path="/nonexistent/autopkg"
        )
        self.assertIn("codesign -dv", rows[0]["command"])


class ADependencyNoLightConsultsCannotBlockOne(unittest.TestCase):
    """A `required_by` that is not a light key means no square fails for it, and the row agrees.

    `verify_for_light` already skips these - it matches `required_by` against the light key -
    but the resolution row is built from every dependency and the category blocks by default.
    So a tool no light needs, with a signature that no longer passes its pin, would block with
    `codesign -dv` as its only command: a way to see the problem, offered as though it were the
    way to fix it. The interpreter is the manifest's one such entry.
    """

    def rows_for(self, required_by):
        dependency = {
            "name": "some_tool",
            "default_path": "/opt/some_tool",
            "preference_key": "SomePath",
            "minimum_version": "",
            "version_argv": [],
            "codesign_requirement": "anchor apple",
            "provider": "Somebody",
            "required_by": required_by,
            "notes": "",
        }
        with (
            unittest.mock.patch.object(resolutions.dependencies, "DEPENDENCIES", [dependency]),
            unittest.mock.patch.object(
                resolutions.dependencies,
                "verify_dependency",
                lambda name, config: (False, "some_tool: signature check failed"),
            ),
            unittest.mock.patch.object(
                resolutions.dependencies, "resolve_path", lambda name, config: "/opt/some_tool"
            ),
        ):
            # The Git light on, so a tool it reads is measured and can block.
            return resolutions.resolve_dependencies({"git": {"enabled": True}})

    def test_a_tool_only_the_daemon_needs_is_reported_and_does_not_block(self):
        rows = self.rows_for("the daemon itself")
        self.assertEqual(len(rows), 1, "still reported: it is below its floor or its pin")
        self.assertFalse(rows[0]["blocks_light"])
        self.assertEqual(rows[0]["tier"], resolutions.TIER_NEEDS_WORK)
        self.assertIn("No light consults this tool", rows[0]["detail"])

    def test_a_tool_a_light_needs_still_blocks(self):
        for light in ("apple", "git", "thirdparty"):
            rows = self.rows_for(light)
            self.assertTrue(rows[0]["blocks_light"], "{} needs it".format(light))
            self.assertEqual(rows[0]["tier"], resolutions.TIER_READ_OUTPUT)

    def test_the_command_is_described_as_a_diagnostic_rather_than_a_fix(self):
        note = self.rows_for("the daemon itself")[0]["command_note"]
        self.assertIn("diagnostic rather than a fix", note)


class AnOverrideAutopkgCannotFindIsNotAnOverride(unittest.TestCase):
    """`RECIPE_OVERRIDE_DIRS` decides what autopkg resolves, and we do not set it.

    Measured: 23 override files sat in a second configured directory while the preference was
    unset, so autopkg searched only its own default and resolved none of them —
    `autopkg info local.download.arc` returns "Didn't find a recipe". Reading that directory
    would classify an app `ready` and hand over a `make-override` and a run that fail, which is
    the failure `configured_repos` already refuses to make for repos.
    """

    def dirs(self, configured, preference):
        config = {"autopkg": {"override_dirs": configured}}
        # The comparison is between real paths, so `~` is a scratch home: under the developer's
        # own, a symlink in ~/Library would decide whether two directories are one.
        with (
            tempfile.TemporaryDirectory() as home,
            unittest.mock.patch.dict(os.environ, {"HOME": home}),
            unittest.mock.patch.object(
                checks_autopkg.dtcommon,
                "read_user_domain",
                host_guard.preference_reader({AUTOPKG_DOMAIN: preference}),
            ),
        ):
            return resolution_model.reachable_override_dirs(config)

    def test_an_unset_preference_means_autopkgs_default_not_nothing(self) -> None:
        # Absent is not empty. Treating it as empty would call every override unreachable.
        reachable, unreachable = self.dirs([resolution_model.AUTOPKG_DEFAULT_OVERRIDE_DIR], {})
        self.assertEqual(len(reachable), 1)
        self.assertEqual(unreachable, [])

    def test_a_directory_absent_from_the_preference_is_unreachable(self) -> None:
        reachable, unreachable = self.dirs(
            ["~/Library/AutoPkg/RecipeOverrides", "~/elsewhere/overrides"],
            {"RECIPE_OVERRIDE_DIRS": ["~/Library/AutoPkg/RecipeOverrides"]},
        )
        self.assertEqual(len(reachable), 1)
        self.assertTrue(unreachable[0].endswith("elsewhere/overrides"))

    def test_a_string_preference_is_accepted_like_autopkg_accepts_one(self) -> None:
        # get_override_dirs() converts a bare string to a list; so must this.
        reachable, unreachable = self.dirs(["~/one"], {"RECIPE_OVERRIDE_DIRS": "~/one"})
        self.assertEqual(len(reachable), 1)
        self.assertEqual(unreachable, [])

    def test_both_lists_are_expanded_so_a_tilde_never_reaches_a_comparison(self) -> None:
        reachable, _ = self.dirs(["~/one"], {"RECIPE_OVERRIDE_DIRS": ["~/one"]})
        self.assertFalse(reachable[0].startswith("~"))


class AnUpdateWaitingHasARow(unittest.TestCase):
    """A light that fails for `N updates available` has to hand over the N commands.

    The gap this closes was the worst kind: light 3 blocked, the window had nothing to click
    and every button was inert. `recipe-checks.json` was read only for `verdict == "current"` to
    build the reassurance rows, so the one finding in the light that is genuinely one command
    from closed produced no row at all.
    """

    def setUp(self) -> None:
        # The operator's own AutoPkg cache, empty: every behind app keeps its `autopkg run`.
        self.operator_cache = tempfile.mkdtemp(prefix="downtimer-operator-cache-")
        self.addCleanup(shutil.rmtree, self.operator_cache)
        patcher = unittest.mock.patch.object(
            resolutions, "operator_autopkg_cache", lambda: self.operator_cache
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, checks: list) -> str:
        directory = tempfile.mkdtemp(prefix="downtimer-updates-")
        with open(os.path.join(directory, "recipe-checks.json"), "w") as handle:
            schema = resolutions.RECIPE_CHECKS_SCHEMA
            json.dump({"schema": schema, "generated_utc": "x", "checks": checks}, handle)
        return os.path.join(directory, "status.json")

    def check(self, **overrides) -> dict:
        entry = {
            "app": "Apparency",
            "recipe": "Apparency.install",
            "target": "local.install.Apparency",
            "verdict": "update-available",
            "note": "installed 3.2; the recipe offers 3.3 (recipe)",
            "offered_path": "/cache/downloads/Apparency.dmg",
        }
        entry.update(overrides)
        return entry

    def test_an_update_available_check_becomes_a_blocking_row(self):
        rows = resolutions.resolve_autopkg_updates(self.write([self.check()]))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["blocks_light"], "the light already fails for this")
        self.assertTrue(rows[0]["title"].startswith("1 app "), rows[0]["title"])

    def test_each_row_carries_the_run_for_its_own_override(self):
        rows = resolutions.resolve_autopkg_updates(
            self.write(
                [
                    self.check(),
                    self.check(
                        app="Suspicious Package",
                        recipe="SuspiciousPackage.install",
                        target="local.install.SuspiciousPackage",
                    ),
                ]
            )
        )
        commands = [entry["command"] for entry in rows[0]["items"]]
        self.assertEqual(
            commands,
            ["autopkg run local.install.Apparency", "autopkg run local.install.SuspiciousPackage"],
        )

    def test_the_published_check_records_what_it_ran(self):
        directory = tempfile.mkdtemp(prefix="downtimer-checks-")
        entry = cast(
            checks_autopkg.MapEntry,
            {
                "app": "JetBrains Toolbox",
                "recipe": "JetBrainsToolbox.install",
                "override_identifier": "local.install.JetbrainsToolbox",
                "installed_version": "3.8",
            },
        )
        records = checks_autopkg.settle_recipe_checks(
            [entry],
            [("local.install.JetbrainsToolbox", "update-available", "/cache/x.dmg")],
            [],
            "",
        )
        checks_autopkg.publish_recipe_checks(
            {"status_path": os.path.join(directory, "status.json")}, records, "/cache"
        )
        with open(os.path.join(directory, "recipe-checks.json")) as handle:
            published = json.load(handle)["checks"][0]
        self.assertEqual(published["target"], "local.install.JetbrainsToolbox")
        self.assertEqual(published["recipe"], "JetBrainsToolbox.install")

    def test_the_run_is_what_the_check_ran_not_the_public_shortname(self):
        # Measured 2026-10-21: the override was filed as `JetbrainsToolbox.install`, the public
        # recipe as `JetBrainsToolbox.install`. autopkg matches case-sensitively, so a command
        # naming the shortname ran the public recipe - ARCH `mac` - over an Apple silicon install.
        rows = resolutions.resolve_autopkg_updates(
            self.write(
                [
                    self.check(
                        app="JetBrains Toolbox",
                        recipe="JetBrainsToolbox.install",
                        target="local.install.JetbrainsToolbox",
                    )
                ]
            )
        )
        self.assertEqual(
            rows[0]["items"][0]["command"], "autopkg run local.install.JetbrainsToolbox"
        )

    def test_a_check_that_did_not_record_its_target_gets_no_command(self):
        # An artifact from before the field: the shortname is the one name known to be unsafe.
        rows = resolutions.resolve_autopkg_updates(self.write([self.check(target=None)]))
        self.assertEqual(rows[0]["items"][0]["command"], "")

    def test_the_cached_download_is_the_rows_path(self):
        rows = resolutions.resolve_autopkg_updates(self.write([self.check()]))
        self.assertEqual(rows[0]["items"][0]["path"], "/cache/downloads/Apparency.dmg")

    def test_a_current_check_produces_nothing_here(self):
        # Those are the reassurance rows, built elsewhere from the same artifact.
        rows = resolutions.resolve_autopkg_updates(
            self.write([self.check(verdict="current", note="")])
        )
        self.assertEqual(rows, [])

    def test_a_missing_artifact_is_no_row_rather_than_an_error(self):
        self.assertEqual(resolutions.resolve_autopkg_updates("/nonexistent/status.json"), [])

    def test_a_check_with_no_recipe_still_gets_a_row_without_a_command(self):
        # Honest rather than clever: the app is named, and no command is invented for it.
        rows = resolutions.resolve_autopkg_updates(
            self.write([self.check(recipe=None, target=None)])
        )
        self.assertEqual(rows[0]["items"][0]["command"], "")

    def test_the_category_blocks_and_re_checks_from_the_bundle(self):
        self.assertIn("autopkg-updates", resolutions.BLOCKING_CATEGORIES)
        self.assertEqual(
            resolutions.RECHECK_KINDS["autopkg-updates"],
            resolutions.RECHECK_ARTIFACT_AND_DISK,
            "the install rewrites the bundle; the offered version is the one the light recorded",
        )


class SchemasAgreeAcrossTheModules(unittest.TestCase):
    """`resolutions` restates two schema numbers it cannot import, so something has to pin them.

    `checks_autopkg` imports `resolutions`, so the dependency runs one way and the consumer
    cannot ask the producer for its version. Restating a constant is fine; restating it with no
    check is how a reader accepts a shape its writer stopped producing.
    """

    def test_the_recipe_map_schema_matches_its_writer(self):
        self.assertEqual(resolutions.RECIPE_MAP_SCHEMA, checks_autopkg.RECIPE_MAP_SCHEMA)

    def test_the_recipe_checks_schema_matches_its_writer(self):
        self.assertEqual(resolutions.RECIPE_CHECKS_SCHEMA, checks_autopkg.RECIPE_CHECKS_SCHEMA)

    def test_every_artifact_read_here_declares_a_schema(self):
        # A reader with no declared schema falls back to reading whatever is on disk, which is
        # the behavior this table exists to remove.
        for name in (
            "git-repos.json",
            "cli-tools.json",
            "recipe-checks.json",
            "autopkg-recipe-map.json",
        ):
            self.assertIn(name, resolutions.ARTIFACT_SCHEMAS, name)

    def test_every_recipe_verdict_the_light_can_emit_is_accounted_for(self):
        # The gap that made a blocking light with an empty window: the producer emitted four
        # verdicts and the consumer enumerated one.
        source = pathlib.Path(
            os.path.join(os.path.dirname(__file__), "..", "daemon", "checks_autopkg.py")
        ).read_text()
        # A verdict leads its return, on the line or as the first item of a wrapped tuple.
        emitted = set(re.findall(r'return \(?\s*"([a-z-]+)",', source))
        self.assertIn("rate-limited", emitted, "the pattern no longer finds the verdicts")
        # `rate-limited` is settled into a kept verdict or `unknown` before anything publishes.
        published = emitted - {"rate-limited"}
        self.assertEqual(published - set(checks_autopkg.PUBLISHED_VERDICTS), set())
        handled = set(resolutions.RECIPE_VERDICTS_REPORTED + resolutions.RECIPE_VERDICTS_QUIET)
        self.assertEqual(
            set(checks_autopkg.PUBLISHED_VERDICTS),
            handled,
            "the file's verdicts and the ones the window accounts for differ",
        )
        self.assertNotIn("rate-limited", handled)

    def test_every_currency_value_is_accounted_for(self):
        values = {
            cli_tools.CURRENCY_CURRENT,
            cli_tools.CURRENCY_BEHIND,
            cli_tools.CURRENCY_UNKNOWN,
            cli_tools.CURRENCY_OS_OWNED,
            "",
        }
        handled = set(resolutions.CURRENCY_REPORTED + resolutions.CURRENCY_QUIET)
        self.assertEqual(values - handled, set())

    def test_every_remediation_class_reaches_a_row(self):
        # A class the git light invents and no row groups disappears between the two modules.
        # The quiet ones are declared rather than exempted here, so drawing no row is a decision
        # somebody wrote down in the resolver and not a gap this test happens to forgive.
        classes = {
            value
            for name, value in vars(checks_git).items()
            if name.startswith("CLASS_") and isinstance(value, str)
        }
        grouped = {state for state, _ in resolutions.GIT_CLASS_ORDER}
        unreachable = classes - grouped - set(resolvers_git.GIT_CLASSES_QUIET)
        self.assertEqual(unreachable, set(), "these classes would vanish from the window")

    def test_a_quiet_class_is_never_also_a_row(self):
        grouped = {state for state, _ in resolutions.GIT_CLASS_ORDER}
        self.assertEqual(grouped & set(resolvers_git.GIT_CLASSES_QUIET), set())

    def test_the_coverage_report_names_every_class(self):
        # A class missing here prints as an unrecognized class in coverage-gaps.md, which is how
        # every repo filed as `unmeasured_topic_branch` was reported.
        classes = {
            value
            for name, value in vars(checks_git).items()
            if name.startswith("CLASS_") and isinstance(value, str)
        }
        self.assertEqual(classes - set(coverage_report.GIT_CLASS_ORDER), set())


class TheTwoSidesAgreeOnCategories(unittest.TestCase):
    """The daemon declares the categories; the app draws a row for each. Nothing compared them.

    A category added on one side and forgotten on the other is silent in both: the daemon emits
    rows the sidebar has no pill for, or the sidebar shows a pill for something no resolver
    fills. `reference-clones` nearly shipped that way, and no test would have said so.

    The Swift enum is parsed rather than generated. Generating it would remove the hand-kept
    list, and take with it the exhaustive switches that make the app fail to compile when a case
    is unhandled — which is the stronger guarantee of the two.
    """

    SIDEBAR = os.path.join(
        os.path.dirname(__file__), "..", "app", "Sources", "Downtimer", "ResolutionSidebar.swift"
    )

    def swift_cases(self) -> set:
        source = pathlib.Path(self.SIDEBAR).read_text()
        enum = source.split("enum SidebarCategory", 1)[1].split("\n}", 1)[0]
        found = set()
        for line in enum.splitlines():
            stripped = line.strip()
            if not stripped.startswith("case "):
                continue
            name = stripped[len("case ") :].strip()
            # `case .gitRepos:` inside a switch is not a declaration. Declarations name the
            # case bare; a match on one would report the enum as disagreeing with itself.
            if name.startswith(".") or name.endswith(":"):
                continue
            if " = " in name:
                found.add(name.split(" = ")[1].strip().strip('"'))
            else:
                # A case with no raw value takes its own name, which is the key verbatim.
                found.add(name)
        return found

    def test_every_daemon_category_has_a_sidebar_row(self):
        missing = set(categories.keys()) - self.swift_cases()
        self.assertEqual(
            missing,
            set(),
            "declared in categories.py with no row in the sidebar: {}".format(missing),
        )

    def test_every_sidebar_row_is_a_category_the_daemon_declares(self):
        extra = self.swift_cases() - set(categories.keys())
        self.assertEqual(
            extra, set(), "drawn by the sidebar and declared nowhere: {}".format(extra)
        )

    def test_the_lights_are_the_same_three_on_both_sides(self):
        source = pathlib.Path(self.SIDEBAR).read_text()
        for light in (categories.LIGHT_APPLE, categories.LIGHT_GIT, categories.LIGHT_THIRDPARTY):
            self.assertIn('"{}"'.format(light), source, light)

    def test_the_registry_is_the_only_source_of_the_three_lookups(self):
        # Derived rather than hand-kept, so adding a category is one edit rather than four.
        self.assertEqual(set(resolutions.LIGHT_BY_CATEGORY), set(categories.keys()))
        self.assertEqual(set(resolutions.RECHECK_KINDS), set(categories.keys()))
        self.assertTrue(set(resolutions.BLOCKING_CATEGORIES) <= set(categories.keys()))

    def test_every_recheck_kind_is_one_the_resolver_handles(self):
        handled = {
            categories.RECHECK_LIVE,
            categories.RECHECK_NARROWED,
            categories.RECHECK_ARTIFACT,
            categories.RECHECK_ARTIFACT_AND_DISK,
            categories.RECHECK_NEEDS_LIGHT,
        }
        declared = {entry["recheck"] for entry in categories.CATEGORIES}
        self.assertEqual(declared - handled, set())

    def test_no_category_is_declared_twice(self):
        self.assertEqual(len(categories.keys()), len(set(categories.keys())))

    def swift_quiet_cases(self) -> set:
        # The `false` arm of `canBlockALight`: the categories each light's sidebar fold holds.
        source = pathlib.Path(self.SIDEBAR).read_text()
        body = source.split("var canBlockALight: Bool {", 1)[1].split("\n    }\n", 1)[0]
        arms = re.findall(r"case ([^:]+):\s*return (true|false)", body)
        raw = {name: value for name, value in re.findall(r'case (\w+)(?: = "([^"]+)")?\n', source)}
        quiet = set()
        for names, answer in arms:
            if answer == "false":
                for name in names.replace("\n", " ").split(","):
                    case = name.strip().lstrip(".")
                    quiet.add(raw.get(case) or case)
        return quiet

    def test_the_sidebar_folds_exactly_the_categories_no_row_can_block(self):
        self.assertEqual(self.swift_quiet_cases(), set(categories.QUIET_CATEGORIES))

    def test_no_quiet_category_has_a_row_that_can_block(self):
        # `QUIET_CATEGORIES` is `blocks` False minus the categories declared to block per row, so
        # the declaration is only as true as every resolver. Walk them: a `blocks_light=` that is
        # neither `False` nor `None` lets its row block, and must name a category that may block.
        daemon = pathlib.Path(__file__).parent.parent / "daemon"
        may_block = {key for key in categories.keys() if key not in categories.QUIET_CATEGORIES}
        # A category computed at the call: the values it can take, read from where it comes from.
        computed = {
            ("resolvers_git.py", "kind"): set(pin_reports.AUDIT_RECIPES),
            # The categories of the managers whose packages the user can own; munki's Mine
            # leaves munki-managed, which `state_of` decides before any row is built.
            ("team_managed.py", "owned_category"): {"carafe", "workbrew", "brewfile"},
            # A category whose artifact did not read: blocks only where a row may.
            ("resolutions.py", "unread_category"): set(resolutions.UNREADABLE_ROW_CATEGORIES)
            - set(categories.QUIET_CATEGORIES),
        }
        offenders = []
        sometimes_seen = set()
        for path in sorted(daemon.glob("*.py")):
            tree = ast.parse(path.read_text())
            # Module-level `CATEGORY = "..."`, which several resolvers pass instead of a literal.
            constants = {
                target.id: node.value.value
                for node in tree.body
                if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
                for target in node.targets
                if isinstance(target, ast.Name)
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "blocks_light"
                    for target in node.targets
                ):
                    # Only narrowing may rewrite it, and narrowing only ever lowers it.
                    call = node.value
                    if not (
                        isinstance(call, ast.Call)
                        and getattr(call.func, "id", "") == "blocks_after_narrowing"
                    ):
                        offenders.append("{}:{} assigns".format(path.name, node.lineno))
                if not isinstance(node, ast.Call):
                    continue
                keywords = {keyword.arg: keyword.value for keyword in node.keywords}
                blocks = keywords.get("blocks_light")
                if blocks is None or (
                    isinstance(blocks, ast.Constant) and blocks.value in (False, None)
                ):
                    continue
                category = keywords.get("category")
                if isinstance(category, ast.Constant):
                    keys = {category.value}
                elif isinstance(category, ast.Name) and category.id in constants:
                    keys = {constants[category.id]}
                elif isinstance(category, ast.Name):
                    keys = computed.get((path.name, category.id), {None})
                else:
                    keys = {None}
                offenders += [
                    "{}:{} {}".format(path.name, node.lineno, key)
                    for key in sorted(keys - may_block, key=str)
                ]
                sometimes_seen |= keys & set(categories.SOMETIMES_BLOCKING_CATEGORIES)
        self.assertEqual(offenders, [], "a row that can block in a quiet or unknown category")
        # And the declaration is not stale: each listed category really has a row that can block.
        self.assertEqual(sometimes_seen, set(categories.SOMETIMES_BLOCKING_CATEGORIES))

    def test_the_guided_flow_map_names_every_category(self):
        # docs/ux-guided-flow.md draws the categories by light and kind of work. Read from its
        # table, so a category added here and not there, or moved to another light, fails.
        doc = pathlib.Path(__file__).parent.parent.joinpath("docs", "ux-guided-flow.md")
        lights = {
            "Apple": categories.LIGHT_APPLE,
            "Git": categories.LIGHT_GIT,
            "Third-party": categories.LIGHT_THIRDPARTY,
        }
        documented = {}
        for line in doc.read_text().splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) == 5 and cells[0] in lights and cells[1].startswith("`"):
                walkthrough = cells[4].strip("`")
                documented[cells[1].strip("`")] = (
                    lights[cells[0]],
                    cells[3] == "yes",
                    "" if walkthrough == "none" else walkthrough,
                )
        # The registry's answer for each category, in the shape the table rows were read into.
        declared = {
            entry["key"]: (
                entry["light"],
                entry["blocks"],
                categories.CATEGORY_WALKTHROUGHS.get(entry["key"], ""),
            )
            for entry in categories.CATEGORIES
        }
        self.assertEqual(documented, declared)


class AppStoreCommandsAreRunnable(unittest.TestCase):
    """Both App Store rows hand over a line a shell will run, and a URL the button can open.

    The bare `macappstore://…` these had is not a command: pasted at a prompt it does
    nothing at all. `open` in front fixes that without costing the one-click affordance,
    because `ResolutionWindow.openableURL` sees through exactly that form.
    """

    def test_the_item_link_is_prefixed(self):
        command = resolutions.store_page_url("430255202")
        self.assertEqual(command, "open macappstore://apps.apple.com/app/id430255202")

    def test_the_updates_link_is_prefixed(self):
        self.assertTrue(resolutions.STORE_UPDATES_URL.startswith("open macappstore://"))

    def test_the_updates_host_is_the_one_verified_to_work(self):
        # Verified by hand on macOS 27: it lands on the Updates list. Searching will not tell
        # you that — the string is in no on-disk binary, because AppStoreKit is in the shared
        # cache — so this pins it against a well-meaning removal.
        self.assertEqual(resolutions.STORE_UPDATES_URL, "open macappstore://showUpdatesPage")

    def test_an_app_with_no_adam_id_gets_no_command_rather_than_a_broken_link(self):
        self.assertEqual(resolutions.store_page_url(""), "")


class SoftwareUpdateCommandMatchesTheButton(unittest.TestCase):
    """The daemon writes the Software Update URL; the window titles its button by recognizing it.

    The scheme and the pane identifier therefore live in two languages, and a change to one side
    would leave the row with a button titled for somewhere else, or with no button at all.
    """

    WINDOW = os.path.join(
        os.path.dirname(__file__), "..", "app", "Sources", "Downtimer", "ResolutionWindow.swift"
    )

    def test_the_window_recognizes_the_scheme_and_pane_the_row_opens(self):
        source = pathlib.Path(self.WINDOW).read_text()
        scheme = re.search(r'static let settingsScheme = "([^"]+)"', source)
        pane = re.search(r'static let softwareUpdatePane = "([^"]+)"', source)
        assert scheme is not None and pane is not None
        self.assertEqual(
            resolutions.SOFTWARE_UPDATE_URL, "open {}:{}".format(scheme.group(1), pane.group(1))
        )

    def test_the_url_is_one_argument_nothing_needs_to_quote(self):
        # The window reads the word after `open` as a URL, so quoting it would cost the button.
        program, url = resolutions.SOFTWARE_UPDATE_URL.split(" ")
        self.assertEqual((program, resolution_model.shell_argument(url)), ("open", url))


class QuitIsHonoredByTheAgentThatKeepsTheIconUp(unittest.TestCase):
    """`KeepAlive: true` respawned the menubar app about a second after *Quit* was chosen.

    launchd cannot tell a person's decision from a crash unless the plist says which exits to
    restart, so the boolean form made the menu item look broken while behaving exactly as
    configured. `SuccessfulExit: false` restarts a non-zero exit or a signal death and leaves a
    clean one alone, and `NSApplication.terminate(_:)` exits 0. Nothing in the suite read these
    plists before, which is why the boolean shipped — they are tracked files, so asserting on
    them is a claim about the repository rather than about whoever is running the tests.
    """

    # app/LaunchAgents, not packaging/payload: these are bundle content now, copied by build.sh
    # into Contents/Library/LaunchAgents where SMAppService is the only thing that reads them.
    AGENTS = pathlib.Path(__file__).resolve().parent.parent / "app" / "LaunchAgents"
    BUNDLE_PROGRAM = "Contents/MacOS/Downtimer"
    # The check agents run the nested checks app, so a check process is never the running
    # Downtimer to Launch Services; see AppIdentity in AppConfig.swift.
    CHECKS_BUNDLE_PROGRAM = "Contents/Helpers/Downtimer Checks.app/Contents/MacOS/DowntimerChecks"

    def agent(self, suffix: str) -> dict:
        path = self.AGENTS / "com.github.arubdesu.downtimer.{}.plist".format(suffix)
        with open(path, "rb") as handle:
            return plistlib.load(handle)

    def test_the_icon_agent_restarts_only_on_an_unsuccessful_exit(self):
        keep_alive = self.agent("app")["KeepAlive"]
        # The assertion is the *shape*: `True` is what regressed, and it is not a dict.
        self.assertIsInstance(keep_alive, dict, "KeepAlive: true respawns a deliberate quit")
        self.assertEqual(keep_alive, {"SuccessfulExit": False})

    def test_a_crash_loop_is_held_to_a_throttle(self):
        # Reachable now in a way it was not before: a bundle that fails during startup exits
        # non-zero, which is the condition that restarts it.
        self.assertGreaterEqual(self.agent("app")["ThrottleInterval"], 10)

    def test_the_icon_comes_back_at_login(self):
        # Quit is scoped to the session, and RunAtLoad is the whole of what scopes it.
        self.assertTrue(self.agent("app")["RunAtLoad"])

    def test_the_icon_agent_runs_the_binary_with_no_flags(self):
        agent = self.agent("app")
        self.assertEqual(agent["BundleProgram"], self.BUNDLE_PROGRAM)
        # argv only. launchd takes the executable from BundleProgram when both are present, so
        # element 0 here is argv[0] and not a path - `main()` drops it either way.
        self.assertEqual(agent["ProgramArguments"], ["Downtimer"])

    def test_every_agent_is_well_formed_xml(self):
        """`plutil -lint` passes all four either way, which is what hid this for so long.

        A double hyphen is illegal inside an XML comment. CoreFoundation accepts one, so
        launchd loads the file and plutil calls it clean; expat does not, so the three check
        plists - whose comments spelled out the splay and run-checks flags - raised ExpatError
        in plistlib. `self.agent()` reading them at all is the assertion, and this names it so
        the failure says "malformed" rather than arriving as an error inside another test.
        """
        for suffix in ("app", "apple", "git", "thirdparty"):
            with self.subTest(agent=suffix):
                self.assertIn("Label", self.agent(suffix))

    def test_every_agent_names_the_app_it_belongs_to(self):
        """launchd.plist(5) says a legacy plist installed by an app should have this key.

        It records the owning bundle and nothing more: `sfltool dumpbtm` shows each agent as
        `Name: Downtimer` with the identifier under `Assoc. Bundle IDs`. It does *not* decide
        the System Settings row, which renders `Parent Identifier` - a developer level
        container for any `legacy agent`, reassigned by no plist key. That was measured after
        this key failed to move the row; SMAppService registration is the fix that did.
        Pinned per agent anyway, because the association is correct, prescribed, and what
        SMAppService would build on.
        """
        for suffix in ("app", "apple", "git", "thirdparty"):
            with self.subTest(agent=suffix):
                self.assertEqual(
                    self.agent(suffix)["AssociatedBundleIdentifiers"],
                    "com.github.arubdesu.downtimer",
                )

    def test_no_agent_names_an_absolute_install_path(self):
        """`BundleProgram` is bundle relative, and decision 69's absolute paths retire with it.

        A registered agent is resolved against the calling bundle wherever it happens to be, so
        an absolute `/Applications/...` here would both be redundant and quietly wrong for a
        bundle anywhere else. Asserted over the whole file rather than one key, because the trap
        is a second path reintroduced somewhere other than ProgramArguments.
        """
        for suffix in ("app", "apple", "git", "thirdparty"):
            with self.subTest(agent=suffix):
                path = self.AGENTS / "com.github.arubdesu.downtimer.{}.plist".format(suffix)
                self.assertNotIn("/Applications/", path.read_text())

    def test_no_scheduled_check_keeps_itself_alive(self):
        # A check is a run to completion; KeepAlive on one would restart it at the throttle
        # interval instead of its cadence, and the splay would not save the upstream.
        for suffix in ("apple", "git", "thirdparty"):
            with self.subTest(agent=suffix):
                agent = self.agent(suffix)
                self.assertNotIn("KeepAlive", agent)
                # Its countdown stops while the Mac sleeps, so a square stayed unknown for hours.
                self.assertNotIn("StartInterval", agent)
                self.assertEqual(agent["BundleProgram"], self.CHECKS_BUNDLE_PROGRAM)
                self.assertEqual(agent["ProgramArguments"][:2], ["Downtimer", "--run-checks"])

    def test_the_schedules_are_evenly_spaced_and_never_start_two_lights_together(self):
        """Every 30, 90 and 180 minutes by the clock, with no minute of the day in two agents."""
        taken: dict = {}
        for suffix, every in (("apple", 30), ("git", 90), ("thirdparty", 180)):
            with self.subTest(agent=suffix):
                minutes = set()
                for entry in self.agent(suffix)["StartCalendarInterval"]:
                    hours = [entry["Hour"]] if "Hour" in entry else range(24)
                    minutes |= {hour * 60 + entry["Minute"] for hour in hours}
                self.assertEqual(minutes, set(range(min(minutes), 24 * 60, every)))
                self.assertLess(min(minutes), every)
                for minute in minutes:
                    self.assertNotIn(minute, taken)
                    taken[minute] = suffix

    def test_the_checks_app_path_is_one_value_in_the_plists_the_app_and_the_build(self):
        """Three places name the checks executable; one drifting leaves an agent with no program.

        The plists say where launchd starts a check, `AppIdentity.checksBundleProgram` is how the
        app recognizes and locates itself as the helper, and `build.sh` is what puts a binary
        there. Read as text from each, so a rename in one is caught before a build is installed.
        """
        repo = self.AGENTS.parent.parent
        swift = (repo / "app" / "Sources" / "Downtimer" / "AppConfig.swift").read_text()
        self.assertIn('"{}"'.format(self.CHECKS_BUNDLE_PROGRAM), swift)
        build = (repo / "build.sh").read_text()
        app_name_match = re.search(r'^CHECKS_APP_NAME="([^"]+)"', build, re.M)
        executable_match = re.search(r'^CHECKS_EXECUTABLE="([^"]+)"', build, re.M)
        assert app_name_match is not None and executable_match is not None, "build.sh moved"
        app_name = app_name_match.group(1)
        executable = executable_match.group(1)
        self.assertEqual(
            "Contents/Helpers/{}/Contents/MacOS/{}".format(app_name, executable),
            self.CHECKS_BUNDLE_PROGRAM,
        )
