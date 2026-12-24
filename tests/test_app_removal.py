"""An app's two removals: what runs, the bundle and its receipt by default, the rest in full.

Every path is a fixture under a temp directory: the account's home, its launchd folders, the
bundle, the receipts `pkgutil` answers for (the scripted runner `test_cli_removal` uses) and
munki's catalog and report. Nothing reads this Mac's Library.
"""

import os
import plistlib
import shlex
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import app_removal
import binary_version
import cli_removal
import dtcommon
import resolution_model
import resolutions
import test_cli_removal

BUNDLE_ID = "com.example.Dusty"
PACKAGE_ID = "com.example.dusty.pkg"


class AppRemovalTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = os.path.realpath(scratch.name)
        self.home = os.path.join(self.root, "home")
        self.agents = os.path.join(self.home, "Library", "LaunchAgents")
        self.daemons = os.path.join(self.root, "LaunchDaemons")
        os.makedirs(self.agents)
        os.makedirs(self.daemons)
        self.app = os.path.join(self.root, "Applications", "Dusty.app")
        self.plist(
            os.path.join(self.app, "Contents", "Info.plist"), {"CFBundleIdentifier": BUNDLE_ID}
        )
        self.pkgutil = test_cli_removal.Pkgutil()
        self.catalog: Dict[str, Tuple[str, str, float]] = {}
        for target, attribute, value in (
            (app_removal, "HOME", self.home),
            (
                app_removal,
                "LAUNCHD_DIRECTORIES",
                ("{home}/Library/LaunchAgents", os.path.join(self.root, "none"), self.daemons),
            ),
            (cli_removal, "PKGUTIL", self.write("sbin/pkgutil")),
            (binary_version, "RECEIPTS_DIRECTORY", os.path.join(self.root, "no-receipts")),
            (binary_version, "receipt_catalog", lambda directory="": self.catalog),
            (dtcommon, "run", self.pkgutil),
        ):
            patcher = unittest.mock.patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, relative: str, text: str = "x") -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def plist(self, path: str, payload: Any) -> str:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            plistlib.dump(payload, handle)
        return path

    def in_home(self, relative: str, text: str = "x" * 1000) -> str:
        return self.write(os.path.join("home", relative), text)

    def item(self, category: str = "unused-apps") -> Dict[str, Any]:
        rows = [
            resolution_model.make_resolution(
                category=category,
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        app_removal.attach(rows)
        return dict(rows[0]["items"][0])

    def test_the_default_takes_what_runs_the_bundle_and_the_receipts_own_files(self) -> None:
        agent = self.plist(
            os.path.join(self.agents, "com.example.dusty.helper.plist"),
            {"Label": "x", "ProgramArguments": [self.app + "/Contents/MacOS/helper"]},
        )
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Dusty.app/Contents/Info.plist", "Library/Dusty/engine.dylib"],
            [".", "Applications/Dusty.app"],
        )
        self.pkgutil.claims[self.app] = [PACKAGE_ID]
        self.pkgutil.claims[support] = [PACKAGE_ID]
        entry = self.item()
        words = shlex.split(entry["remove_command"])
        trash = os.path.join(self.home, ".Trash")
        self.assertEqual(
            words[:5], ["{", "launchctl", "bootout", "gui/{}".format(os.getuid()), agent]
        )
        self.assertIn(agent, words[words.index("rm") :])
        self.assertEqual(
            words[words.index("mv") : words.index("mv") + 3],
            ["mv", self.app, os.path.join(trash, "Dusty.app")],
        )
        self.assertIn(support, words, "the receipt's file outside the bundle")
        self.assertEqual(words[-3:], ["pkgutil", "--forget", PACKAGE_ID])
        self.assertIn("1 background job", entry["remove_note"])

    def test_the_note_lists_what_is_kept_by_kind_count_and_size(self) -> None:
        self.in_home("Library/Preferences/{}.plist".format(BUNDLE_ID))
        self.in_home("Library/Caches/{}/a".format(BUNDLE_ID))
        self.in_home("Library/Application Support/{}/one".format(BUNDLE_ID))
        os.makedirs(os.path.join(self.home, "Library", "Containers", BUNDLE_ID))
        groups = os.path.join(self.home, "Library", "Group Containers")
        os.makedirs(os.path.join(groups, "ABCDE12345." + BUNDLE_ID))
        # A group whose name only begins with this id is another app's.
        os.makedirs(os.path.join(groups, "ABCDE12345." + BUNDLE_ID + "Helper"))
        # Named for another app that only contains this one's id: never attributed.
        self.in_home("Library/Caches/{}.other/a".format(BUNDLE_ID))
        note = self.item()["remove_note"]
        for words in (
            "preferences (1 file, 1000 bytes)",
            "caches (1 folder, 1000 bytes)",
            "user data (1 folder, size not read",
            "2 containers (size not read",
            "privacy permissions and keychain items: unknown",
        ):
            self.assertIn(words, note)

    def test_the_full_removal_adds_preferences_caches_and_data(self) -> None:
        self.in_home("Library/Preferences/{}.plist".format(BUNDLE_ID))
        cache = os.path.dirname(self.in_home("Library/Caches/{}/a".format(BUNDLE_ID)))
        entry = self.item()
        full = shlex.split(entry["remove_full_command"])
        self.assertTrue(entry["remove_full_command"].startswith(entry["remove_command"]))
        self.assertIn("defaults", full)
        self.assertEqual(full[full.index("defaults") + 2], BUNDLE_ID)
        self.assertIn(cache, full)
        self.assertIn(os.path.join(self.home, ".Trash", BUNDLE_ID + " (Caches)"), full)
        self.assertNotIn("defaults", shlex.split(entry["remove_command"]), "the default keeps them")

    def test_a_job_outside_the_bundle_naming_no_bundle_id_is_not_the_apps(self) -> None:
        self.plist(
            os.path.join(self.daemons, "com.example.dusty.updater.plist"),
            {"Label": "com.example.dusty.updater", "Program": "/usr/local/bin/dusty-updater"},
        )
        self.assertNotIn("bootout", self.item()["remove_command"])

    def test_a_privileged_helper_a_job_names_for_this_bundle_id_goes_with_it(self) -> None:
        helper = os.path.join(app_removal.PRIVILEGED_HELPERS, "com.example.dusty.helper")
        daemon = self.plist(
            os.path.join(self.daemons, "com.example.dusty.helper.plist"),
            {"Program": helper, "AssociatedBundleIdentifiers": [BUNDLE_ID]},
        )
        words = shlex.split(self.item()["remove_command"])
        self.assertEqual(words[:5], ["{", "sudo", "launchctl", "bootout", "system"])
        self.assertIn(daemon, words)
        self.assertIn(helper, words)

    def test_a_bundle_without_an_id_gets_no_command(self) -> None:
        os.remove(os.path.join(self.app, "Contents", "Info.plist"))
        entry = self.item()
        self.assertEqual(entry["remove_command"], "")
        self.assertIn("names no bundle id", entry["remove_note"])

    def test_rosetta_and_no_recipe_rows_get_them_too(self) -> None:
        for category in ("rosetta", "autopkg-recipes"):
            with self.subTest(category=category):
                self.assertIn("mv", self.item(category)["remove_command"])

    def munki_catalog(self, method: Dict[str, Any], managed: List[str]) -> Tuple[str, str]:
        catalogs = os.path.join(self.root, "catalogs")
        self.plist(
            os.path.join(catalogs, "all"),
            [dict({"name": "Dusty", "installs": [{"path": self.app}]}, **method)],
        )
        report = self.plist(
            os.path.join(self.root, "ManagedInstallReport.plist"),
            {"managed_installs_list": managed},
        )
        return catalogs, report

    def test_munki_removepackages_comes_first_and_names_its_source(self) -> None:
        catalogs, report = self.munki_catalog(
            {"uninstall_method": "removepackages", "receipts": [{"packageid": PACKAGE_ID}]},
            ["Dusty"],
        )
        found = app_removal.munki_removals(catalogs, report)
        rows = [
            resolution_model.make_resolution(
                category="rosetta",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        app_removal.attach(rows, found)
        entry = rows[0]["items"][0]
        self.assertEqual(
            entry.get("remove_command"), "sudo /usr/local/munki/removepackages " + PACKAGE_ID
        )
        self.assertIn("munki's pkginfo for Dusty", entry.get("remove_note", ""))
        self.assertIn("munki installs it again", entry.get("remove_note", ""))

    def test_an_optional_munki_item_says_managed_software_center_can_remove_it(self) -> None:
        script = "#!/bin/zsh\nrm -rf '/Applications/Dusty.app'\n"
        catalogs, report = self.munki_catalog(
            {"uninstall_method": "uninstall_script", "uninstall_script": script}, []
        )
        found = app_removal.munki_removals(catalogs, report)[self.app]
        self.assertEqual(shlex.split(found["command"]), ["sudo", "/bin/zsh", "-c", script])
        self.assertIn("Managed Software Center", found["note"])

    def test_an_unused_apps_row_gets_both_through_the_report(self) -> None:
        rows = resolutions.resolve_unused_apps([{"app": "Dusty", "path": self.app}])
        resolutions.attach_app_removals(rows, {}, os.path.join(self.root, "status.json"))
        entry = rows[0]["items"][0]
        self.assertEqual(entry.get("command_label"), resolutions.OPEN_APP_LABEL)
        self.assertIn("mv", entry.get("remove_command", ""))


if __name__ == "__main__":
    unittest.main()
