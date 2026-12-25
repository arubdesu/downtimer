"""Packages a team manages, and a Brewfile's: what light 3 lists, and what the rows and the
light do with the three choices Settings → Managed Packages stores.

Every source is a fixture: munki's report and catalog are plists in a temp directory, Homebrew
is a prefix with a Cellar there, its API cache a JSON file, and the Brewfile a file in a fake
home. Nothing on the Mac running the suite is read.
"""

import json
import os
import plistlib
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Sequence, Tuple

import artifacts
import binary_version
import cli_removal
import cli_tools
import munki_managed
import team_managed
import typed_fixtures


def record(manager: str, name: str, newer: str = "2.0", **extra: Any) -> Dict[str, Any]:
    """One `team-managed.json` package, behind unless `newer` is empty."""
    found: Dict[str, Any] = {
        "package": "{}:{}".format(manager, name),
        "manager": manager,
        "name": name,
        "display_name": name,
        "team": manager in team_managed.TEAM_MANAGERS,
        "puts_back": manager,
        "installed_version": "1.0",
        "newer_version": newer,
        "newer_source": "fixture",
        "newer_unknown": "",
        "brew": "" if manager == team_managed.MUNKI else "/opt/homebrew/bin/brew",
        "cask": False,
        "path": "",
    }
    found.update(extra)
    return found


def config(
    unchecked: Sequence[str] = (), mine: Sequence[str] = (), snoozed: Sequence[str] = ()
) -> Dict[str, Any]:
    return {
        "autopkg": {
            "managed_packages_unchecked": list(unchecked),
            "managed_packages_mine": list(mine),
            "managed_packages_snoozed": list(snoozed),
        }
    }


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = os.path.realpath(scratch.name)
        self.status_path = os.path.join(self.root, "status.json")

    def publish(self, records: Sequence[Any], readings: Optional[Dict[str, Any]] = None) -> None:
        error = artifacts.publish(
            os.path.join(self.root, team_managed.RECORDS_NAME),
            team_managed.RECORDS_SCHEMA,
            {"packages": list(records), "readings": readings or {}},
        )
        self.assertEqual(error, "")

    def rows(self, settings: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [dict(row) for row in team_managed.resolve(self.status_path, settings)]

    def write(self, relative: str, data: bytes = b"#!/bin/sh\n") -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(data)
        return path


class TheChoicesDecideTheRows(Fixture):
    def test_check_off_means_not_checked(self) -> None:
        self.publish([record("munki", "Chrome"), record("carafe", "jq")])
        rows = self.rows(config(unchecked=["munki:Chrome", "carafe:jq"], mine=["carafe:jq"]))
        self.assertEqual({row["title"] for row in rows}, {"1 package not checked, by your choice"})
        for row in rows:
            self.assertFalse(row["blocks_light"])
            self.assertFalse(row["actionable"])
            # No newer version is said: the row lists the package and nothing it was not asked.
            self.assertEqual([entry["command"] for entry in row["items"]], [""])
        records = [record("carafe", "jq")]
        self.assertEqual(
            team_managed.behind_by_category(
                records, config(unchecked=["carafe:jq"], mine=["carafe:jq"])
            ),
            {},
            "an unchecked package blocks nothing, Mine or not",
        )
        self.assertEqual(
            team_managed.verifications(
                self.status_path, config(unchecked=["munki:Chrome", "carafe:jq"])
            ),
            [],
        )

    def test_mine_off_means_no_commands_and_no_block(self) -> None:
        self.publish([record("carafe", "jq"), record("workbrew", "yq"), record("munki", "Chrome")])
        rows = self.rows(config())
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertFalse(row["blocks_light"], row["category"])
            self.assertTrue(row["actionable"], "the team's updater is the step")
            self.assertEqual(row["command"], "")
            for entry in row["items"]:
                self.assertEqual(entry["command"], "")
                self.assertNotIn("remove_command", entry)
                self.assertIn("puts it back", entry["remove_note"])
        self.assertEqual(
            team_managed.behind_by_category(
                [record("carafe", "jq"), record("munki", "Chrome")], config()
            ),
            {},
        )

    def test_mine_on_means_commands_and_a_block(self) -> None:
        self.publish([record("carafe", "jq"), record("workbrew", "yq", cask=True)])
        rows = {
            row["category"]: row for row in self.rows(config(mine=["carafe:jq", "workbrew:yq"]))
        }
        self.assertTrue(rows["carafe"]["blocks_light"])
        self.assertTrue(rows["workbrew"]["blocks_light"])
        jq = rows["carafe"]["items"][0]
        self.assertEqual(jq["command"], "/opt/homebrew/bin/brew upgrade jq")
        self.assertEqual(jq["remove_command"], "/opt/homebrew/bin/brew uninstall jq")
        yq = rows["workbrew"]["items"][0]
        self.assertEqual(yq["remove_command"], "/opt/homebrew/bin/brew uninstall --cask yq")
        self.assertEqual(
            team_managed.behind_by_category(
                [record("carafe", "jq"), record("workbrew", "yq")], config(mine=["carafe:jq"])
            ),
            {"carafe": ["jq"]},
        )

    def test_a_brewfiles_package_is_the_users_own(self) -> None:
        self.publish([record("brewfile", "jq")])
        [row] = self.rows(config())
        self.assertTrue(row["blocks_light"])
        self.assertIn("unless its line is removed too", row["items"][0]["remove_note"])

    def test_mine_on_a_munki_item_leaves_munki_and_never_blocks_there(self) -> None:
        self.publish([record("munki", "Chrome")])
        [row] = self.rows(config(mine=["munki:Chrome"]))
        self.assertEqual(row["category"], "munki-managed")
        self.assertFalse(row["blocks_light"])
        self.assertIn("munki's exemption no longer covers them", row["detail"])
        self.assertEqual(
            munki_managed.mine_items(config(mine=["munki:Chrome", "carafe:jq"])), {"Chrome"}
        )

    def test_snooze_hides_a_version_until_a_newer_one_then_returns(self) -> None:
        snoozed = config(mine=["carafe:jq"], snoozed=["carafe:jq@2.0"])
        self.publish([record("carafe", "jq", newer="2.0")])
        [row] = self.rows(snoozed)
        self.assertEqual(row["title"], "1 package snoozed until the version after")
        self.assertFalse(row["blocks_light"])
        self.assertEqual(
            team_managed.behind_by_category([record("carafe", "jq", newer="2.0")], snoozed), {}
        )
        # Upstream publishes 2.1: the snooze no longer covers it, and the row blocks again.
        self.publish([record("carafe", "jq", newer="2.1")])
        [row] = self.rows(snoozed)
        self.assertTrue(row["blocks_light"])
        self.assertEqual(
            team_managed.behind_by_category([record("carafe", "jq", newer="2.1")], snoozed),
            {"carafe": ["jq"]},
        )

    def test_a_snooze_of_a_formula_with_an_at_sign_splits_at_the_last_one(self) -> None:
        chosen = team_managed.choices(config(snoozed=["carafe:python@3.13@3.13.2"]))
        self.assertEqual(chosen["snoozed"], {"carafe:python@3.13": "3.13.2"})

    def test_an_unread_newer_version_is_unknown_not_current(self) -> None:
        self.publish([record("carafe", "jq", newer="", newer_unknown="no API cache")])
        [row] = self.rows(config(mine=["carafe:jq"]))
        self.assertEqual(row["title"], "1 package whose newer version could not be read")
        self.assertFalse(row["blocks_light"])
        self.assertEqual(team_managed.verifications(self.status_path, config()), [])

    def test_each_category_has_rows_only_for_its_own_packages(self) -> None:
        self.assertEqual(self.rows(config()), [], "no survey, no rows")
        self.publish([record("workbrew", "yq", newer="")])
        self.assertEqual(self.rows(config()), [])
        confirmed = team_managed.verifications(self.status_path, config())
        self.assertEqual([entry["category"] for entry in confirmed], ["workbrew"])


class TheSurveyReadsEachManager(Fixture):
    def setUp(self) -> None:
        super().setUp()
        for target, attribute, value in (
            (cli_removal, "CARAFE", os.path.join(self.root, "no-carafe")),
            (cli_removal, "WORKBREW_BREW", os.path.join(self.root, "no-workbrew")),
            (binary_version, "RECEIPTS_DIRECTORY", os.path.join(self.root, "receipts")),
            (team_managed, "JAMF_BINARIES", ()),
        ):
            patcher = unittest.mock.patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.prefix = os.path.join(self.root, "homebrew")
        self.home = os.path.join(self.root, "home")
        os.makedirs(self.home)
        report = {
            "ManagedInstalls": [
                {
                    "name": "Chrome",
                    "display_name": "Google Chrome",
                    "installed": True,
                    "installed_version": "159.0",
                },
                {"name": "wget-item", "installed": True, "installed_version": "1.0"},
            ],
            "ItemsToInstall": [{"name": "Chrome", "version_to_install": "160.0"}],
        }
        self.report = self.write("munki/report.plist", plistlib.dumps(report))
        catalog = [
            {
                "name": "wget-item",
                "installcheck_script": "#!/bin/sh\n/opt/macadmins/bin/carafe check wget\n",
            },
            {"name": "unlisted", "postinstall_script": "carafe install curl"},
        ]
        self.write("munki/catalogs/all", plistlib.dumps(catalog))
        self.write("homebrew/Cellar/wget/1.24.5/bin/wget")
        self.write("homebrew/Cellar/jq/1.7.1/bin/jq")
        self.write("homebrew/bin/brew")
        api = [
            {"name": "wget", "versions": {"stable": "1.25.0"}},
            {"name": "jq", "versions": {"stable": "1.7.1"}},
        ]
        self.write(
            "home/Library/Caches/Homebrew/api/formula.jws.json",
            json.dumps({"payload": json.dumps(api)}).encode(),
        )

    def survey(
        self, environment: Optional[Dict[str, str]] = None
    ) -> Tuple[List[team_managed.Package], Dict[str, team_managed.Reading]]:
        managed = typed_fixtures.managed_index(available=True)
        managed["report_path"] = self.report
        settings = {
            "autopkg": {"usage": {"munki_catalog_dir": os.path.join(self.root, "munki/catalogs")}}
        }
        return team_managed.survey(settings, managed, self.home, environment or {}, [self.prefix])

    def test_munki_carafe_and_a_brewfile_each_list_their_own(self) -> None:
        self.write("home/.Brewfile", b'tap "x/y"\nbrew "jq"\nbrew "wget"\ncask "absent"\n')
        packages, readings = self.survey()
        by_id = {package["package"]: package for package in packages}
        self.assertEqual(sorted(by_id), ["brewfile:jq", "carafe:wget", "munki:Chrome"])
        self.assertEqual(by_id["munki:Chrome"]["newer_version"], "160.0")
        self.assertEqual(by_id["carafe:wget"]["puts_back"], "carafe, through munki's wget-item")
        self.assertEqual(by_id["carafe:wget"]["newer_version"], "1.25.0")
        self.assertEqual(by_id["brewfile:jq"]["newer_version"], "", "current by the API cache")
        self.assertFalse(by_id["brewfile:jq"]["team"])
        self.assertTrue(all(reading["read"] for reading in readings.values()), readings)

    def test_no_brewfile_is_said_and_nothing_is_guessed(self) -> None:
        packages, readings = self.survey()
        self.assertNotIn("brewfile", {package["manager"] for package in packages})
        self.assertFalse(readings["brewfile"]["read"])
        self.assertIn("no Brewfile to read", readings["brewfile"]["detail"])
        self.assertIn("HOMEBREW_BUNDLE_FILE", readings["brewfile"]["detail"])

    def test_carafe_installed_with_munkis_catalogs_unread_is_unknown(self) -> None:
        os.rename(os.path.join(self.root, "munki/catalogs"), os.path.join(self.root, "gone"))
        with unittest.mock.patch.object(cli_removal, "CARAFE", self.write("carafe")):
            packages, readings = self.survey()
        self.assertFalse(readings["carafe"]["read"])
        self.assertNotIn("carafe", {package["manager"] for package in packages})
        # And the remove command keeps saying "possibly carafe's" for every formula.
        self.publish(packages, readings)
        self.assertIsNone(team_managed.removal_facts(self.status_path, {})["carafe"])

    def test_carafe_installed_with_munkis_report_unread_is_unknown(self) -> None:
        # The report did not read, so no item was asked about, and that read as "no munki item
        # calls carafe": with carafe installed, its formulae were offered `brew uninstall`.
        with open(self.report, "wb") as handle:
            handle.write(b"not a property list")
        with unittest.mock.patch.object(cli_removal, "CARAFE", self.write("carafe")):
            packages, readings = self.survey()
        self.assertFalse(readings["munki"]["read"])
        self.assertFalse(readings["carafe"]["read"])
        self.assertIn("munki's report", readings["carafe"]["detail"])
        self.publish(packages, readings)
        self.assertIsNone(team_managed.removal_facts(self.status_path, {})["carafe"])

    def test_carafe_installed_with_the_munki_exemption_off_is_unknown(self) -> None:
        # Switched off, munki's report is never read, and an unread report listed no item, which
        # read as "no munki item calls carafe".
        managed = munki_managed.load_managed(
            {"autopkg": {"usage": {"exempt_munki_managed": False}}}
        )
        settings = {
            "autopkg": {"usage": {"munki_catalog_dir": os.path.join(self.root, "munki/catalogs")}}
        }
        with unittest.mock.patch.object(cli_removal, "CARAFE", self.write("carafe")):
            _, readings = team_managed.survey(settings, managed, self.home, {}, [self.prefix])
        self.assertFalse(readings["carafe"]["read"])
        self.assertIn("switched off", readings["carafe"]["detail"])

    def test_one_catalog_that_does_not_parse_leaves_carafes_list_unknown(self) -> None:
        # The other catalog read, so the list read as complete: a formula carafe installs
        # through the unread one was offered `brew uninstall`.
        self.write("munki/catalogs/testing", b"not a property list")
        self.write("munki/catalogs/.DS_Store", b"\x00\x01")
        os.makedirs(os.path.join(self.root, "munki/catalogs/stray-folder"))
        with unittest.mock.patch.object(cli_removal, "CARAFE", self.write("carafe")):
            packages, readings = self.survey()
        self.assertFalse(readings["carafe"]["read"])
        self.assertIn("testing", readings["carafe"]["detail"])
        self.assertNotIn("carafe", {package["manager"] for package in packages})

    def test_no_api_cache_makes_a_formulas_newer_version_unknown(self) -> None:
        os.remove(os.path.join(self.home, "Library/Caches/Homebrew/api/formula.jws.json"))
        packages, _ = self.survey()
        [wget] = [package for package in packages if package["name"] == "wget"]
        self.assertEqual(wget["newer_version"], "")
        self.assertIn("not on disk", wget["newer_unknown"])


class AMunkiItemMarkedMineLeavesTheExemption(Fixture):
    def test_an_item_marked_mine_is_neither_mapped_nor_exempt(self) -> None:
        catalog = [
            {"name": "Chrome", "installs": [{"path": "/Applications/Google Chrome.app"}]},
            {"name": "Zoom", "installs": [{"path": "/Applications/zoom.us.app"}]},
        ]
        catalogs = os.path.dirname(self.write("catalogs/all", plistlib.dumps(catalog)))
        report = self.write("report.plist", plistlib.dumps({}))
        settings = {
            "autopkg": {
                "usage": {"munki_report_path": report, "munki_catalog_dir": catalogs},
                "managed_packages_mine": ["munki:Chrome"],
            }
        }
        with (
            unittest.mock.patch.multiple(
                munki_managed,
                query_managed_items=lambda *arguments: (["Chrome", "Zoom"], ""),
                resolve_inventory_helper=lambda config: "",
            ),
            unittest.mock.patch.object(
                munki_managed.dependencies, "verify_dependency", return_value=(True, "")
            ),
            unittest.mock.patch.object(
                munki_managed.dependencies, "resolve_path", return_value="/fixture/osqueryi"
            ),
        ):
            index = munki_managed.load_managed(settings)
        self.assertTrue(index["available"])
        self.assertEqual(index["mapped_paths"], {"/Applications/zoom.us.app"})
        self.assertFalse(
            munki_managed.is_managed(index, "Google Chrome", "/Applications/Google Chrome.app")
        )
        self.assertTrue(munki_managed.is_managed(index, "zoom.us", "/Applications/zoom.us.app"))
        self.assertEqual(index.get("report_path"), report)


class AVersionManagerOwnsOnlyItsOwnTree(unittest.TestCase):
    """`~/bin/ffmpeg` sat beside a link to tfenv and was filed as tfenv's copy."""

    def test_a_plain_file_beside_a_managers_link_is_nobodys(self) -> None:
        with tempfile.TemporaryDirectory() as scratch:
            home = os.path.realpath(scratch)
            tfenv = os.path.join(home, ".tfenv", "bin")
            os.makedirs(tfenv)
            for name in ("tfenv", "terraform"):
                with open(os.path.join(tfenv, name), "w") as handle:
                    handle.write("#!/usr/bin/env bash\n")
            bin_dir = os.path.join(home, "bin")
            os.makedirs(bin_dir)
            os.symlink(os.path.join(tfenv, "tfenv"), os.path.join(bin_dir, "tfenv"))
            os.symlink(os.path.join(tfenv, "terraform"), os.path.join(bin_dir, "terraform"))
            for name in ("ffmpeg", "ffprobe"):
                with open(os.path.join(bin_dir, name), "wb") as handle:
                    handle.write(bytes.fromhex("cffaedfe") + b"\0" * 12)
            self.assertEqual(
                cli_tools.version_manager_for(os.path.join(bin_dir, "ffmpeg"), home), ("", "")
            )
            self.assertEqual(
                cli_tools.version_manager_for(os.path.join(bin_dir, "ffprobe"), home), ("", "")
            )
            # The link into tfenv's own tree is still tfenv's.
            self.assertEqual(
                cli_tools.version_manager_for(os.path.join(bin_dir, "terraform"), home)[0], "tfenv"
            )
            # A script beside tfenv under a name tfenv never writes is the user's own.
            with open(os.path.join(bin_dir, "deploy"), "w") as handle:
                handle.write("#!/bin/sh\n")
            self.assertEqual(
                cli_tools.version_manager_for(os.path.join(bin_dir, "deploy"), home), ("", "")
            )
            # A Mach-O named like the shim, beside tfenv, is not a shim tfenv wrote.
            with open(os.path.join(bin_dir, "terraform-real"), "wb") as handle:
                handle.write(bytes.fromhex("cffaedfe"))
            os.remove(os.path.join(bin_dir, "terraform"))
            os.rename(os.path.join(bin_dir, "terraform-real"), os.path.join(bin_dir, "terraform"))
            self.assertEqual(
                cli_tools.version_manager_for(os.path.join(bin_dir, "terraform"), home), ("", "")
            )


if __name__ == "__main__":
    unittest.main()
