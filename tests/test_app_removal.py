"""An app's two removals: what runs, the bundle and its receipt by default, the rest in full.

Every path is a fixture under a temp directory: the account's home, its launchd folders, the
bundle, the receipts `pkgutil` answers for (the scripted runner `test_cli_removal` uses) and
munki's catalog and report. Nothing reads this Mac's Library.
"""

import copy
import os
import plistlib
import shlex
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple, cast

import app_removal
import binary_version
import checks_autopkg
import cli_removal
import dtcommon
import munki_managed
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

    def test_a_receipt_that_also_installed_another_app_is_kept(self) -> None:
        # One package installed Dusty and Sidekick. Its files outside Dusty include Sidekick's,
        # and `--forget` would leave Sidekick with no record of what installed it.
        sidekick = self.write("Applications/Sidekick.app/Contents/MacOS/sidekick")
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            [
                "Applications/Dusty.app/Contents/Info.plist",
                "Applications/Sidekick.app/Contents/MacOS/sidekick",
                "Library/Dusty/engine.dylib",
            ],
            [".", "Applications/Dusty.app", "Applications/Sidekick.app"],
        )
        for path in (self.app, sidekick, support):
            self.pkgutil.claims[path] = [PACKAGE_ID]
        entry = self.item()
        words = shlex.split(entry["remove_command"])
        self.assertNotIn(sidekick, words, "another app's file handed to rm")
        self.assertNotIn(support, words, "the receipt's files stay with its receipt")
        self.assertNotIn("--forget", words)
        self.assertIn("mv", words, "the app itself still moves to the Trash")
        self.assertIn(
            "{} also installed {}".format(
                PACKAGE_ID, os.path.join(self.root, "Applications", "Sidekick.app")
            ),
            entry["remove_note"],
        )

    def receipt_listing(self, files: List[str], directories: List[str]) -> Dict[str, Any]:
        """Dusty's receipt listing `files` and `directories` beside the bundle, removed."""
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Dusty.app/Contents/Info.plist", "Library/Dusty/engine.dylib"] + files,
            [".", "Applications/Dusty.app"] + directories,
        )
        self.pkgutil.claims[self.app] = [PACKAGE_ID]
        self.pkgutil.claims[support] = [PACKAGE_ID]
        return self.item()

    def test_a_listed_path_starting_with_a_space_is_read_as_listed(self) -> None:
        # Stripped, ` Sidekick.app` was checked as `Sidekick.app`, which is not on disk, and its
        # receipt's support files and `--forget` were offered with the companion still there.
        # A package installed at a folder lists its paths relative to it, so the line itself
        # starts with the space.
        self.write(" Sidekick.app/Contents/Info.plist")
        entry = self.receipt_listing([" Sidekick.app/Contents/Info.plist"], [" Sidekick.app"])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("also installed", entry["remove_note"])
        files, directories = cli_removal.ReceiptLookup("", self.pkgutil, None).listing(
            PACKAGE_ID, self.root
        ) or ([], [])
        self.assertIn(os.path.join(self.root, " Sidekick.app", "Contents", "Info.plist"), files)
        self.assertIn(os.path.join(self.root, " Sidekick.app"), directories)

    def test_a_listed_path_holding_a_line_separator_is_read_as_one_path(self) -> None:
        # `splitlines` also splits at U+2028, so `Side<U+2028>kick.app` was read as two absent
        # paths, and its receipt's support files and `--forget` were offered.
        companion = "Side\u2028kick.app"
        self.write(companion + "/Contents/Info.plist")
        entry = self.receipt_listing([companion + "/Contents/Info.plist"], [companion])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("also installed", entry["remove_note"])
        files, directories = cli_removal.ReceiptLookup("", self.pkgutil, None).listing(
            PACKAGE_ID, self.root
        ) or ([], [])
        self.assertIn(os.path.join(self.root, companion, "Contents", "Info.plist"), files)
        self.assertIn(os.path.join(self.root, companion), directories)

    def test_a_listed_path_through_a_link_into_another_bundle_keeps_the_receipt(self) -> None:
        # `shared-support` is a link into Sidekick.app, so `rm` of the listed file deleted a
        # file inside the other app, and the text named no bundle.
        resources = os.path.dirname(self.write("Applications/Sidekick.app/Contents/Resources/x"))
        os.makedirs(os.path.join(self.root, "Library"), exist_ok=True)
        os.symlink(resources, os.path.join(self.root, "Library", "shared-support"))
        self.write("Library/shared-support/settings")
        entry = self.receipt_listing(["Library/shared-support/settings"], [])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("Sidekick.app", entry["remove_note"])

    def test_a_listed_file_that_links_into_another_bundle_is_its_own_path(self) -> None:
        # `rm` of a listed link deletes the link, not what it names: resolving the link itself
        # read it as inside Sidekick.app and withheld the receipt's cleanup for nothing.
        target = self.write("Applications/Sidekick.app/Contents/Resources/x")
        os.makedirs(os.path.join(self.root, "Library", "Dusty"), exist_ok=True)
        os.symlink(target, os.path.join(self.root, "Library", "Dusty", "shortcut"))
        entry = self.receipt_listing(["Library/Dusty/shortcut"], [])
        self.assertIn("--forget", entry["remove_command"])
        self.assertNotIn("Sidekick.app", entry.get("remove_note", ""))

    def test_each_listed_folder_is_resolved_once(self) -> None:
        # Resolved once per path, 30,000 listed paths in 100 folders took 0.69 s.
        files = ["Library/F{}/f{}".format(number % 100, number) for number in range(3000)]
        with unittest.mock.patch.object(
            app_removal.os.path, "realpath", wraps=os.path.realpath
        ) as resolve:
            app_removal.listed_bundles(files, [])
        self.assertEqual(resolve.call_count, 100)

    def test_any_bundle_kind_and_any_case_keeps_the_receipt(self) -> None:
        for listed in (
            "Library/Frameworks/Shared.framework/Versions/A/Shared",
            "Library/PreferencePanes/Dusty.prefPane/Contents/Info.plist",
            "Applications/Viewer.APP/Contents/MacOS/viewer",
            # Bundle kinds that name no primary app: an Audio Unit, a driver, a system
            # extension, an Automator workflow.
            "Library/Audio/Plug-Ins/Components/Plug.component/Contents/Info.plist",
            "Library/Printers/Dusty.driver/Contents/Info.plist",
            "Library/SystemExtensions/com.example.dusty.systemextension/Contents/Info.plist",
            "Library/Workflows/Dusty.workflow/Contents/document.wflow",
        ):
            with self.subTest(listed=listed):
                self.write(listed)
                entry = self.receipt_listing([listed], [])
                self.assertNotIn("--forget", entry["remove_command"])
                self.assertIn("also installed", entry["remove_note"])

    def test_this_bundle_is_decided_by_the_filesystem_not_the_text(self) -> None:
        # The same folder by another spelling is this bundle: a link to it, or another case on
        # a case-insensitive volume. Two folders the text lowercases alike are two bundles on a
        # case-sensitive one, where the second is not this app's to forget.
        os.symlink(self.app, os.path.join(self.root, "Applications", "Alias.app"))
        entry = self.receipt_listing(["Applications/Alias.app/Contents/Info.plist"], [])
        self.assertIn("--forget", entry["remove_command"], entry["remove_note"])
        twin = os.path.join(self.root, "Applications", "Twin.app")
        os.makedirs(twin)
        stat_of = os.stat

        def case_sensitive(path: Any, *arguments: Any, **keywords: Any) -> Any:
            # `dusty.app` is Twin.app's folder: a second app on a case-sensitive volume.
            if str(path).endswith("dusty.app"):
                path = twin
            return stat_of(path, *arguments, **keywords)

        listed = os.path.join(self.root, "Applications", "dusty.app")
        with unittest.mock.patch.object(app_removal.os, "stat", case_sensitive):
            self.assertFalse(app_removal.same_or_within(listed, self.app))
            self.assertTrue(app_removal.same_or_within(listed + "/Contents", twin))

    def test_a_bundle_behind_a_folder_that_does_not_read_keeps_the_receipt(self) -> None:
        # `os.path.isdir` answers False for a path it cannot stat, which read a Viewer.app this
        # user cannot reach as gone and handed over `--forget`.
        listed = "Applications/Locked/Viewer.app/Contents/Info.plist"
        self.write(listed)
        locked = os.path.join(self.root, "Applications", "Locked")
        os.chmod(locked, 0)
        self.addCleanup(os.chmod, locked, 0o755)
        self.assertFalse(os.path.isdir(os.path.join(locked, "Viewer.app")), "the state")
        entry = self.receipt_listing([listed], [])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("also installed", entry["remove_note"])

    def test_a_companion_app_installed_as_a_symlink_keeps_the_receipt(self) -> None:
        # A receipt lists a symlink as a file, so its own name, `Viewer.app`, was never read
        # as a bundle, and the folder it points to has no bundle suffix.
        payload = os.path.join(self.root, "Library", "Viewer Payload")
        os.makedirs(os.path.join(payload, "Contents"))
        os.symlink(payload, os.path.join(self.root, "Applications", "Viewer.app"))
        entry = self.receipt_listing(["Applications/Viewer.app"], [])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("also installed", entry["remove_note"])

    def test_the_companion_check_comes_before_any_other_receipt_is_scanned(self) -> None:
        # Every other receipt was read for shared files first, so a failed scan named the
        # wrong reason and a companion cost that whole scan.
        self.write("Applications/Viewer.app/Contents/Info.plist")
        with unittest.mock.patch.object(
            cli_removal.ReceiptLookup, "shared", side_effect=AssertionError("scanned")
        ):
            entry = self.receipt_listing(["Applications/Viewer.app/Contents/Info.plist"], [])
        self.assertIn("also installed", entry["remove_note"])

    def test_a_selected_link_to_a_receipt_owned_app_moves_only_the_link(self) -> None:
        # The real bundle is the link's own target, so `same_or_within` exempted it, and the
        # receipt's files and `--forget` were handed over for an app that stays.
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Dusty.app/Contents/Info.plist", "Library/Dusty/engine.dylib"],
            [".", "Applications/Dusty.app"],
        )
        link = os.path.join(self.root, "Applications", "Link.app")
        os.symlink(self.app, link)
        for claimed in (self.app, link, support):
            self.pkgutil.claims[claimed] = [PACKAGE_ID]
        self.app = link
        entry = self.item()
        argv = shlex.split(entry["remove_command"])
        self.assertEqual(argv[:2], ["mv", link], entry["remove_command"])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertNotIn("rm ", entry["remove_command"])
        self.assertEqual(entry["remove_full_command"], "")
        self.assertIn("link", entry["remove_note"])

    def test_an_appledouble_file_or_a_bundle_gone_from_disk_is_no_other_bundle(self) -> None:
        self.write("Applications/._Editor.app")
        entry = self.receipt_listing(["Applications/._Editor.app", "Applications/Gone.app/x"], [])
        self.assertIn("--forget", entry["remove_command"], entry["remove_note"])

    def test_an_orphans_job_naming_any_app_keeps_the_receipt(self) -> None:
        # The app is gone, so which of the named apps it was is unknown: one still installed
        # would lose its job, its plist and its record to the orphan's command.
        plist = os.path.join(self.daemons, "com.dusty.helper.plist")
        lookup = cli_removal.ReceiptLookup("", self.pkgutil, None)
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Gone.app/Contents/Info.plist", "LaunchDaemons/com.dusty.helper.plist"],
            ["."],
        )
        self.pkgutil.claims[plist] = [PACKAGE_ID]
        for job, kept in (
            (
                {"Label": "j", "AssociatedBundleIdentifiers": ["com.dusty.app", "com.other.app"]},
                True,
            ),
            (b"not a plist", True),
            ({"Label": "j"}, False),
        ):
            with self.subTest(job=job):
                if isinstance(job, bytes):
                    with open(plist, "wb") as handle:
                        handle.write(job)
                else:
                    self.plist(plist, job)
                command, words = app_removal.orphan_removal(PACKAGE_ID, self.root, lookup)
                self.assertEqual(command == "", kept, (command, words))
                if kept:
                    self.assertIn("com.dusty.helper.plist", words)

    def test_an_orphan_whose_other_bundle_is_on_disk_hands_over_nothing(self) -> None:
        plugin = self.write("Library/Spotlight/Dusty.mdimporter/Contents/Info.plist")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            [
                "Applications/Gone.app/Contents/Info.plist",
                "Library/Spotlight/Dusty.mdimporter/Contents/Info.plist",
            ],
            ["."],
        )
        self.pkgutil.claims[plugin] = [PACKAGE_ID]
        lookup = cli_removal.ReceiptLookup("", self.pkgutil, None)
        command, words = app_removal.orphan_removal(PACKAGE_ID, self.root, lookup)
        self.assertEqual(command, "", "its plug-in's files removed and its receipt forgotten")
        self.assertIn("Dusty.mdimporter, still on disk", words)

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

    def test_a_helper_a_job_shares_with_another_app_stays(self) -> None:
        # The receipt guard kept the files a two-app package installed, and the job steps still
        # booted out and deleted the daemon and helper the other app uses too.
        helper = os.path.join(app_removal.PRIVILEGED_HELPERS, "com.example.shared.helper")
        daemon = self.plist(
            os.path.join(self.daemons, "com.example.shared.helper.plist"),
            {"Program": helper, "AssociatedBundleIdentifiers": [BUNDLE_ID, "com.example.Other"]},
        )
        entry = self.item()
        self.assertNotIn("bootout", entry["remove_command"])
        self.assertNotIn(daemon, entry["remove_command"])
        self.assertNotIn(helper, entry["remove_command"])

    def test_a_job_inside_the_bundle_another_app_names_withholds_the_removal(self) -> None:
        # Its program is inside this bundle, so the job was taken as this app's alone and
        # booted out and deleted, though its plist names another app too.
        program = os.path.join(self.app, "Contents", "Library", "LoginItems", "agent")
        daemon = self.plist(
            os.path.join(self.daemons, "com.example.dusty.agent.plist"),
            {"Program": program, "AssociatedBundleIdentifiers": [BUNDLE_ID, "com.example.Other"]},
        )
        entry = self.item()
        self.assertEqual(entry["remove_command"], "")
        self.assertEqual(entry["remove_full_command"], "")
        self.assertIn(daemon, entry["remove_note"])
        self.assertIn("com.example.Other", entry["remove_note"])

    def test_a_job_naming_ids_that_are_not_text_stays(self) -> None:
        helper = os.path.join(app_removal.PRIVILEGED_HELPERS, "com.example.dusty.helper")
        self.plist(
            os.path.join(self.daemons, "com.example.dusty.helper.plist"),
            {"Program": helper, "AssociatedBundleIdentifiers": [BUNDLE_ID, ["nested"]]},
        )
        self.assertNotIn("bootout", self.item()["remove_command"])

    def test_a_receipt_listing_a_job_another_app_shares_is_kept(self) -> None:
        # The job steps left the shared daemon alone, and the receipt's own file list still
        # removed its plist.
        shared = self.plist(
            os.path.join(self.daemons, "com.example.shared.plist"),
            {"Label": "shared", "AssociatedBundleIdentifiers": [BUNDLE_ID, "com.example.Other"]},
        )
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            [
                "Applications/Dusty.app/Contents/Info.plist",
                "LaunchDaemons/com.example.shared.plist",
            ],
            [".", "Applications/Dusty.app"],
        )
        for claimed in (self.app, shared):
            self.pkgutil.claims[claimed] = [PACKAGE_ID]
        entry = self.item()
        self.assertNotIn(shared, entry["remove_command"])
        self.assertNotIn("--forget", entry["remove_command"])
        self.assertIn("com.example.Other", entry["remove_note"])

    def test_an_unread_munki_catalog_keeps_every_receipt(self) -> None:
        # munki manages this Mac and its catalog did not read, so the app may be one it enforces
        # under a name nothing matched: its receipt's files and `--forget` stay.
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Dusty.app/Contents/Info.plist", "Library/Dusty/engine.dylib"],
            [".", "Applications/Dusty.app"],
        )
        self.pkgutil.claims[self.app] = [PACKAGE_ID]
        self.pkgutil.claims[support] = [PACKAGE_ID]
        map_path = os.path.join(self.root, "autopkg-recipe-map.json")
        rows = [
            resolution_model.make_resolution(
                category="unused-apps",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        config = {"autopkg": {"recipe_map_path": map_path}}
        status = os.path.join(self.root, "status.json")
        unread = munki_managed.ownership_note(
            cast(
                munki_managed.ManagedIndex,
                {"available": True, "receipt_ids_read": False, "reason": ""},
            )
        )
        for note, kept in ((unread, True), ("", False), (None, True)):
            with self.subTest(note=note):
                if note is None:
                    os.remove(map_path)  # a map that does not read says nothing was read
                else:
                    checks_autopkg.write_recipe_map(map_path, [], {}, None, note)
                attached = copy.deepcopy(rows)
                resolutions.attach_app_removals(attached, config, status)
                entry = attached[0]["items"][0]
                self.assertEqual("--forget" not in entry["remove_command"], kept)
                self.assertEqual(support not in entry["remove_command"], kept)
                self.assertEqual("munki" in entry["remove_note"], kept, entry["remove_note"])
                self.assertIn(".Trash", entry["remove_command"])

    def test_a_bundle_without_an_id_gets_no_command(self) -> None:
        os.remove(os.path.join(self.app, "Contents", "Info.plist"))
        entry = self.item()
        self.assertEqual(entry["remove_command"], "")
        self.assertIn("names no bundle id", entry["remove_note"])

    def test_rosetta_and_no_recipe_rows_get_them_too(self) -> None:
        for category in ("rosetta", "autopkg-recipes"):
            with self.subTest(category=category):
                self.assertIn("mv", self.item(category)["remove_command"])

    def test_a_catalog_unread_since_the_map_was_written_keeps_every_receipt(self) -> None:
        # The map said munki read; a catalog that stopped reading since made the live read give
        # {}, the same as no uninstall method, and the row offered `rm` and `pkgutil --forget`.
        support = self.write("Library/Dusty/engine.dylib")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            ["Applications/Dusty.app/Contents/Info.plist", "Library/Dusty/engine.dylib"],
            [".", "Applications/Dusty.app"],
        )
        self.pkgutil.claims[self.app] = [PACKAGE_ID]
        self.pkgutil.claims[support] = [PACKAGE_ID]
        map_path = os.path.join(self.root, "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, [], {}, None, "")
        catalogs = os.path.join(self.root, "catalogs")
        os.makedirs(catalogs)
        with open(os.path.join(catalogs, "testing"), "wb") as handle:
            handle.write(b"not a property list")
        rows = [
            resolution_model.make_resolution(
                category="unused-apps",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        status = os.path.join(self.root, "status.json")
        for folder, kept in ((catalogs, True), (os.path.join(self.root, "no-munki"), False)):
            with self.subTest(folder=folder):
                config = {
                    "autopkg": {
                        "recipe_map_path": map_path,
                        "usage": {
                            "munki_catalog_dir": folder,
                            "munki_report_path": os.path.join(self.root, "no-report.plist"),
                        },
                    }
                }
                attached = copy.deepcopy(rows)
                resolutions.attach_app_removals(attached, config, status)
                entry = attached[0]["items"][0]
                self.assertEqual("--forget" not in entry["remove_command"], kept)
                self.assertEqual("munki" in entry["remove_note"], kept, entry["remove_note"])

    def test_a_catalog_folder_holding_no_catalog_reads_as_unread(self) -> None:
        # Empty, `.DS_Store` only or folders only read as complete here while the ownership
        # readers read zero catalogs as unknown, and the receipt's `rm` and `--forget` came back.
        for leave in ((), (".DS_Store",), ("subfolder/",)):
            with self.subTest(leave=leave), tempfile.TemporaryDirectory() as catalogs:
                for name in leave:
                    if name.endswith("/"):
                        os.makedirs(os.path.join(catalogs, name))
                    else:
                        open(os.path.join(catalogs, name), "w").close()
                self.assertEqual(
                    app_removal.munki_removals_read(catalogs, ""),
                    ({}, munki_managed.UNREAD_CATALOG_NOTE),
                )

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

    def test_munki_removepackages_over_a_receipt_with_a_companion_is_withheld(self) -> None:
        # removepackages removes every file only that receipt lists, the companion app's
        # included, and it replaced the composed steps without the companion guard.
        self.write("Applications/Sidekick.app/Contents/Info.plist")
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            [
                "Applications/Dusty.app/Contents/Info.plist",
                "Applications/Sidekick.app/Contents/Info.plist",
            ],
            [".", "Applications/Dusty.app", "Applications/Sidekick.app"],
        )
        self.pkgutil.claims[self.app] = [PACKAGE_ID]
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
        self.assertNotIn("removepackages", entry.get("remove_command", ""))
        self.assertNotIn("--forget", entry.get("remove_command", ""))
        self.assertIn(".Trash", entry.get("remove_command", ""))
        self.assertIn("Sidekick.app", entry.get("remove_note", ""))
        self.assertIn("removepackages", entry.get("remove_note", ""))

    def munki_entry(self, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Dusty's row with munki's removals read from a catalog holding `entries`."""
        catalogs = os.path.join(self.root, "catalogs")
        self.plist(os.path.join(catalogs, "all"), entries)
        report = self.plist(
            os.path.join(self.root, "ManagedInstallReport.plist"), {"managed_installs_list": []}
        )
        rows = [
            resolution_model.make_resolution(
                category="rosetta",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        app_removal.attach(rows, app_removal.munki_removals(catalogs, report))
        return dict(rows[0]["items"][0])

    def test_munki_removepackages_over_a_receipt_another_installed_item_names_is_withheld(
        self,
    ) -> None:
        # Dusty and Other both list shared.fonts; removepackages over Dusty's receipts deleted
        # Other's font. munki drops a receipt another installed item references
        # (updatecheck/analyze.py, catalogs.analyze_installed_pkgs).
        shared = "com.example.shared.fonts"
        other = "com.example.other.pkg"
        for receipt in (PACKAGE_ID, shared):
            self.catalog[receipt] = (self.root, "1.0", 0.0)
            self.pkgutil.lists[receipt] = (["Applications/Dusty.app/Contents/Info.plist"], ["."])
        dusty = {
            "name": "Dusty",
            "installs": [{"path": self.app}],
            "uninstall_method": "removepackages",
            "receipts": [{"packageid": PACKAGE_ID}, {"packageid": shared}],
        }
        other_item = {"name": "Other", "receipts": [{"packageid": other}, {"packageid": shared}]}
        for installed, withheld in ((False, False), (True, True)):
            with self.subTest(other_installed=installed):
                if installed:
                    self.catalog[other] = (self.root, "1.0", 0.0)
                    self.pkgutil.lists[other] = (["Library/Other/other.ttf"], ["."])
                entry = self.munki_entry([dusty, other_item])
                self.assertEqual(
                    "removepackages" not in entry.get("remove_command", ""), withheld, entry
                )
                self.assertEqual("Other" in entry.get("remove_note", ""), withheld, entry)
        # An item whose only receipt is the shared one is installed with it there, by munki's
        # rule, though it has nothing of its own.
        fonts_only = {"name": "Fonts", "receipts": [{"packageid": shared}]}
        entry = self.munki_entry([dusty, fonts_only])
        self.assertNotIn("removepackages", entry.get("remove_command", ""))
        self.assertIn("Fonts", entry.get("remove_note", ""))

    def test_munki_removepackages_over_a_receipt_listing_a_shared_job_is_withheld(self) -> None:
        # `receipt_part` keeps a receipt whose LaunchDaemon another app names; the munki command
        # replaced those steps without that check.
        self.plist(
            os.path.join(self.daemons, "com.example.shared.plist"),
            {"Label": "shared", "AssociatedBundleIdentifiers": [BUNDLE_ID, "com.example.Other"]},
        )
        self.catalog[PACKAGE_ID] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[PACKAGE_ID] = (
            [
                "Applications/Dusty.app/Contents/Info.plist",
                "LaunchDaemons/com.example.shared.plist",
            ],
            [".", "Applications/Dusty.app"],
        )
        entry = self.munki_entry(
            [
                {
                    "name": "Dusty",
                    "installs": [{"path": self.app}],
                    "uninstall_method": "removepackages",
                    "receipts": [{"packageid": PACKAGE_ID}],
                }
            ]
        )
        self.assertNotIn("removepackages", entry.get("remove_command", ""))
        self.assertIn("com.example.Other", entry.get("remove_note", ""))

    def test_munki_removepackages_over_a_receipt_the_catalog_did_not_read_is_withheld(
        self,
    ) -> None:
        # The receipt catalog leaves out a receipt plist that does not read, which read as a
        # receipt this Mac does not have; only one with neither file there is skipped.
        receipts = os.path.join(self.root, "no-receipts")
        os.makedirs(receipts, exist_ok=True)
        dusty = {
            "name": "Dusty",
            "installs": [{"path": self.app}],
            "uninstall_method": "removepackages",
            "receipts": [{"packageid": PACKAGE_ID}],
        }
        self.assertIn("removepackages", self.munki_entry([dusty]).get("remove_command", ""))
        for suffix in (".plist", ".bom"):
            with self.subTest(suffix=suffix):
                listed = os.path.join(receipts, PACKAGE_ID + suffix)
                open(listed, "w").close()
                entry = self.munki_entry([dusty])
                os.remove(listed)
                self.assertNotIn("removepackages", entry.get("remove_command", ""))
                self.assertIn(PACKAGE_ID, entry.get("remove_note", ""))

    def test_an_optional_munki_item_says_managed_software_center_can_remove_it(self) -> None:
        script = "#!/bin/zsh\nrm -rf '/Applications/Dusty.app'\n"
        catalogs, report = self.munki_catalog(
            {"uninstall_method": "uninstall_script", "uninstall_script": script}, []
        )
        found = app_removal.munki_removals(catalogs, report)[self.app]
        self.assertEqual(shlex.split(found["command"]), ["sudo", "/bin/zsh", "-c", script])
        self.assertIn("Managed Software Center", found["note"])

    def test_a_catalog_that_does_not_read_hands_over_no_munki_removal(self) -> None:
        # The readable catalog's uninstall_script was handed over, and its method replaced the
        # receipt path withheld for the unread one, so the note never said munki was unread.
        script = "#!/bin/zsh\nrm -rf '/Applications/Dusty.app' '/Applications/Other.app'\n"
        catalogs, report = self.munki_catalog(
            {"uninstall_method": "uninstall_script", "uninstall_script": script}, []
        )
        self.assertTrue(app_removal.munki_removals(catalogs, report))
        with open(os.path.join(catalogs, "testing"), "wb") as handle:
            handle.write(b"not a property list")
        self.assertEqual(app_removal.munki_removals(catalogs, report), {})
        os.remove(os.path.join(catalogs, "testing"))
        # And a recipe map saying munki's ownership was not read keeps munki's removal out.
        map_path = os.path.join(self.root, "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, [], {}, None, munki_managed.UNREAD_CATALOG_NOTE)
        rows = [
            resolution_model.make_resolution(
                category="rosetta",
                title="1 app",
                detail="",
                items=[resolution_model.item("Dusty", self.app)],
            )
        ]
        config = {
            "autopkg": {
                "recipe_map_path": map_path,
                "usage": {"munki_catalog_dir": catalogs, "munki_report_path": report},
            }
        }
        resolutions.attach_app_removals(rows, config, os.path.join(self.root, "status.json"))
        entry = rows[0]["items"][0]
        self.assertNotIn("zsh", entry["remove_command"])
        self.assertIn("munki", entry["remove_note"])

    def test_an_unused_apps_row_gets_both_through_the_report(self) -> None:
        rows = resolutions.resolve_unused_apps([{"app": "Dusty", "path": self.app}])
        resolutions.attach_app_removals(rows, {}, os.path.join(self.root, "status.json"))
        entry = rows[0]["items"][0]
        self.assertEqual(entry.get("command_label"), resolutions.OPEN_APP_LABEL)
        self.assertIn("mv", entry.get("remove_command", ""))


if __name__ == "__main__":
    unittest.main()
