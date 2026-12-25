"""Phase A of a removal: what runs and what a receipt installed, in an order that cannot strand it.

Five gaps, each against fixtures only: a receipt whose app is gone and whose LaunchDaemon and
helper are not; a receipt's symlinks, which only the unfiltered `pkgutil --files` lists; a
superseded copy that a wrapper on the search path runs; a system extension, read from a fixture
modeled on `/Library/SystemExtensions/db.plist`; and a root-owned bundle moved to the Trash.
`pkgutil` is `test_cli_removal`'s runner scripted per argv, and `csrutil` is answered per test.
"""

import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Sequence, Tuple

import app_leftovers
import app_removal
import binary_version
import cli_removal
import cli_tools
import pkg_receipts
import resolution_model
import resolutions
import system_extensions
from test_cli_removal import Pkgutil

PACKAGE_ID = "com.example.blaster"
BUNDLE_ID = "com.example.Cam"
EXTENSION_ID = "com.example.Cam.CameraExtension"
TEAM_ID = "ABCDE12345"


def csrutil(state: str) -> Any:
    """A runner answering `csrutil status` with `state`, and refusing anything else."""

    def run(argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        if argv == [system_extensions.CSRUTIL, "status"]:
            return 0, "System Integrity Protection status: {}.\n".format(state), ""
        raise AssertionError("unscripted: {}".format(argv))

    return run


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.mkdtemp(prefix="dt-phase-a-")
        self.addCleanup(self.cleanup, scratch)
        self.root = os.path.realpath(scratch)
        self.home = os.path.join(self.root, "home")
        self.daemons = os.path.join(self.root, "Library", "LaunchDaemons")
        self.helpers = os.path.join(self.root, "Library", "PrivilegedHelperTools")
        for folder in (self.home, self.daemons, self.helpers):
            os.makedirs(folder)
        self.pkgutil = Pkgutil()
        self.catalog: Dict[str, Tuple[str, str, float]] = {}
        self.database = os.path.join(self.root, "SystemExtensions", "db.plist")
        pkgutil = self.write("sbin/pkgutil")
        for target, attribute, value in (
            (app_removal, "HOME", self.home),
            (
                app_removal,
                "LAUNCHD_DIRECTORIES",
                ("{home}/Library/LaunchAgents", os.path.join(self.root, "none"), self.daemons),
            ),
            (app_removal, "PRIVILEGED_HELPERS", self.helpers),
            (cli_removal, "PKGUTIL", pkgutil),
            (pkg_receipts, "PKGUTIL", pkgutil),
            (binary_version, "RECEIPTS_DIRECTORY", os.path.join(self.root, "no-receipts")),
            (binary_version, "receipt_catalog", lambda directory="": self.catalog),
            (system_extensions, "DB_PATH", self.database),
        ):
            patcher = unittest.mock.patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def cleanup(scratch: str) -> None:
        # A test makes a directory unwritable; give it back so the temp tree can go.
        for directory, _, _ in os.walk(scratch):
            os.chmod(directory, 0o755)
        shutil.rmtree(scratch, ignore_errors=True)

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

    def install(
        self, package_id: str, files: List[str], directories: List[str], links: Sequence[str] = ()
    ) -> None:
        """A receipt at the scratch root; `links` only the unfiltered `--files` names."""
        self.catalog[package_id] = (self.root, "1.0", 0.0)
        self.pkgutil.lists[package_id] = (list(files), list(directories))
        self.pkgutil.links[package_id] = list(links)
        for relative in list(files) + list(directories) + list(links):
            absolute = os.path.normpath(os.path.join(self.root, relative))
            self.pkgutil.claims.setdefault(absolute, []).append(package_id)

    def extensions(self, *entries: Dict[str, Any]) -> None:
        """db.plist as macOS 27.4 writes it: version, extensions, policies, developerMode."""
        self.plist(
            self.database,
            {
                "version": 1,
                "extensions": list(entries),
                "extensionPolicies": [],
                "developerMode": False,
                "bootUUID": "00000000-0000-0000-0000-000000000000",
            },
        )

    def extension(self, app: str, state: str = "activated_enabled", gone: bool = False) -> Dict:
        """One entry shaped like db.plist's: a `$null` container once its app is gone."""
        unique = "E589080F-2669-47FA-94D3-987A9B99B5A1"
        return {
            "uniqueID": unique,
            "teamID": TEAM_ID,
            "identifier": EXTENSION_ID,
            "bundleVersion": {"CFBundleShortVersionString": "1.0", "CFBundleVersion": "1"},
            "categories": ["com.apple.system_extension.cmio"],
            "originPath": app
            + "/Contents/Library/SystemExtensions/"
            + EXTENSION_ID
            + ".systemextension",
            "container": "$null" if gone else {"bundlePath": app},
            "stagedBundleURL": {
                "relative": "file://{}/{}/{}.systemextension/".format(
                    os.path.dirname(self.database), unique, EXTENSION_ID
                )
            },
            "state": state,
            "references": [],
        }


class OrphanedReceipt(Fixture):
    """Gap 1: DFU Blaster's receipt, its app gone, its LaunchDaemon and helper installed."""

    def test_an_orphan_with_files_left_boots_out_removes_and_forgets_last(self) -> None:
        helper = self.write("Library/PrivilegedHelperTools/com.example.blasterhelper")
        plist = self.plist(
            os.path.join(self.daemons, "com.example.blasterhelper.plist"),
            {"Label": "com.example.blasterhelper", "Program": helper},
        )
        data = self.write("Library/Blaster/data.txt")
        link = os.path.join(self.root, "usr/local/bin/blaster")
        os.makedirs(os.path.dirname(link))
        os.symlink(helper, link)
        self.install(
            PACKAGE_ID,
            [
                "Applications/Blaster.app/Contents/MacOS/Blaster",
                "Library/LaunchDaemons/com.example.blasterhelper.plist",
                "Library/PrivilegedHelperTools/com.example.blasterhelper",
                "Library/Blaster/data.txt",
            ],
            [".", "Applications", "Applications/Blaster.app", "Library", "Library/Blaster"],
            ["usr/local/bin/blaster"],
        )
        listed = pkg_receipts.payload_files(PACKAGE_ID, self.root, self.pkgutil)
        self.assertIsNotNone(listed)
        # The orphan verdict itself is unchanged and reads a temp folder as staging, so it is
        # not asked here; what the orphan's command is made from is.
        self.assertIn(link, listed or [])
        receipt: pkg_receipts.Receipt = {
            "package_id": PACKAGE_ID,
            "version": "1.0",
            "location": self.root,
            "install_epoch": 0.0,
            "receipt_path": "",
            "installer": "",
        }
        command, words = pkg_receipts.orphan_command(receipt, listed or [], self.pkgutil)
        steps = command.split(cli_removal.STEP_SEPARATOR)
        self.assertEqual(
            steps[0],
            "{{ sudo launchctl bootout system {} || true; }}".format(plist),
            command,
        )
        self.assertEqual(steps[1], "rm {} {}".format(plist, helper), command)
        self.assertEqual(steps[2], "rm {} {}".format(data, link), command)
        self.assertEqual(steps[3], "rmdir " + os.path.dirname(data), command)
        self.assertEqual(steps[-1], "sudo pkgutil --forget " + PACKAGE_ID, command)
        self.assertEqual(len(steps), 5, command)
        self.assertIn("1 launchd job, 1 privileged helper", words)

    def test_an_orphan_with_nothing_left_is_only_forgotten(self) -> None:
        self.install(PACKAGE_ID, ["Applications/Blaster.app/Contents/MacOS/Blaster"], ["."])
        listed = pkg_receipts.payload_files(PACKAGE_ID, self.root, self.pkgutil) or []
        receipt: pkg_receipts.Receipt = {
            "package_id": PACKAGE_ID,
            "version": "1.0",
            "location": self.root,
            "install_epoch": 0.0,
            "receipt_path": "",
            "installer": "",
        }
        self.assertEqual(
            pkg_receipts.orphan_command(receipt, listed, self.pkgutil),
            ("sudo pkgutil --forget " + PACKAGE_ID, ""),
        )

    def test_an_orphan_whose_framework_directory_stands_is_not_forgotten(self) -> None:
        # The app is gone and the framework's listed file too, but the framework's directory,
        # which `payload_files` drops because it exists, is still on disk: `--forget` would
        # leave it with no record of what installed it.
        framework = os.path.join(self.root, "Library/Frameworks/Blaster.framework")
        os.makedirs(os.path.join(framework, "Versions"))
        self.install(
            PACKAGE_ID,
            [
                "Applications/Blaster.app/Contents/MacOS/Blaster",
                "Library/Frameworks/Blaster.framework/Versions/A/Blaster",
            ],
            [
                ".",
                "Library",
                "Library/Frameworks",
                "Library/Frameworks/Blaster.framework",
                "Library/Frameworks/Blaster.framework/Versions",
            ],
        )
        listed = pkg_receipts.payload_files(PACKAGE_ID, self.root, self.pkgutil) or []
        self.assertFalse(any(os.path.lexists(path) for path in listed), "no listed file stands")
        receipt: pkg_receipts.Receipt = {
            "package_id": PACKAGE_ID,
            "version": "1.0",
            "location": self.root,
            "install_epoch": 0.0,
            "receipt_path": "",
            "installer": "",
        }
        command, words = pkg_receipts.orphan_command(receipt, listed, self.pkgutil)
        self.assertEqual(command, "")
        self.assertIn(framework, words)


class ReceiptSymlinks(Fixture):
    """Gap 3: symlinks are only in the unfiltered list, and are removed with `rm`."""

    def test_the_payload_keeps_files_symlinks_and_gone_paths_and_drops_real_directories(self):
        target = self.write("opt/tool/bin/tool")
        os.symlink(os.path.dirname(target), os.path.join(self.root, "opt/tool/current"))
        os.makedirs(os.path.join(self.root, "usr/local/bin"))
        os.symlink(target, os.path.join(self.root, "usr/local/bin/tool"))
        self.install(
            PACKAGE_ID,
            ["opt/tool/bin/tool", "opt/tool/gone"],
            ["opt", "opt/tool", "opt/tool/bin"],
            ["opt/tool/current", "usr/local/bin/tool"],
        )
        listed = pkg_receipts.payload_files(PACKAGE_ID, self.root, self.pkgutil) or []
        relative = sorted(os.path.relpath(path, self.root) for path in listed)
        self.assertEqual(
            relative,
            ["opt/tool/bin/tool", "opt/tool/current", "opt/tool/gone", "usr/local/bin/tool"],
        )

    def test_a_receipt_removal_removes_its_symlinks_without_following_them(self) -> None:
        tool = self.write("opt/tool/bin/tool")
        link = os.path.join(self.root, "bin/tool")
        os.makedirs(os.path.dirname(link))
        os.symlink(tool, link)
        self.install(
            PACKAGE_ID, ["opt/tool/bin/tool"], [".", "bin", "opt", "opt/tool"], ["bin/tool"]
        )
        lookup = cli_removal.ReceiptLookup("", self.pkgutil, lambda: self.catalog)
        files, _ = lookup.listing(PACKAGE_ID, self.root) or ([], [])
        self.assertIn(link, files)
        command, _ = cli_removal.receipt_removal(
            link, tool, PACKAGE_ID, {}, [os.path.join(self.root, "bin")], lookup, []
        )
        self.assertIn(" " + link, command)
        self.assertNotIn("rm -r " + link, command)
        self.assertTrue(command.endswith("sudo pkgutil --forget " + PACKAGE_ID), command)


class SupersededCopies(Fixture):
    """Gap 2: the copy a wrapper runs is live, and a per-item command keeps the folder."""

    def apple_git(self) -> Tuple[str, str, str]:
        git = self.write("opt/apple-git/bin/git")
        receive = os.path.join(self.root, "opt/apple-git/bin/git-receive-pack")
        os.symlink("git", receive)
        wrapper = self.write("usr/local/bin/git", '#!/bin/sh\nexec {} "$@"\n'.format(git))
        os.chmod(wrapper, 0o755)
        return wrapper, git, receive

    def test_a_copy_the_winning_wrapper_execs_is_not_superseded(self) -> None:
        wrapper, git, _ = self.apple_git()
        tool = {
            "name": "git",
            "path": wrapper,
            "version": "2.0",
            "other_copies": [{"path": git, "version": "2.0"}],
        }
        self.assertIn(git, cli_tools.runs_through(wrapper))
        self.assertEqual(resolutions.stale_duplicates([tool]), [])
        older = self.write("home/bin/git")
        tool["other_copies"] = [{"path": older, "version": "1.0"}]
        self.assertEqual(len(resolutions.stale_duplicates([tool])), 1)

    def test_no_per_item_command_deletes_a_folder_another_item_of_its_row_is_in(self) -> None:
        _, git, receive = self.apple_git()
        shell = self.write("opt/apple-git/bin/git-shell")
        self.install(
            PACKAGE_ID,
            ["opt/apple-git/bin/git", "opt/apple-git/bin/git-shell"],
            [".", "opt", "opt/apple-git", "opt/apple-git/bin"],
            ["opt/apple-git/bin/git-receive-pack"],
        )
        rows = [
            resolution_model.make_resolution(
                category="cli-tools",
                title="copies",
                detail="",
                items=[
                    resolution_model.item(os.path.basename(path), path)
                    for path in (git, receive, shell)
                ],
            )
        ]
        tools = [
            {"name": os.path.basename(path), "path": path, "owner": "", "signing": ""}
            for path in (git, receive, shell)
        ]
        cli_removal.attach_removals(
            rows, tools, [], "", runner=self.pkgutil, catalog=lambda: self.catalog
        )
        folder = os.path.join(self.root, "opt/apple-git")
        for entry in rows[0]["items"]:
            command = entry.get("remove_command", "")
            with self.subTest(item=entry["path"]):
                self.assertNotIn("rm -rf", command)
                self.assertIn(receive, command)
                self.assertIn("rmdir", command)
                self.assertTrue(command.endswith("pkgutil --forget " + PACKAGE_ID), command)
                self.assertIn(folder, command.split("rmdir")[-1])

    def test_a_path_inside_a_folder_deleted_whole_is_not_removed_again(self) -> None:
        inside = os.path.join(self.root, "opt/apple-git/bin/git-receive-pack")
        command, _ = cli_removal.handed_over(
            [[inside], [os.path.join(self.root, "bin/git")]],
            "",
            [],
            [os.path.join(self.root, "opt/apple-git/bin")],
            PACKAGE_ID,
            [os.path.join(self.root, "opt/apple-git")],
        )
        self.assertNotIn(inside, command)
        self.assertNotIn("rmdir", command)


class SystemExtensions(Fixture):
    """Gap 4: extensions read from db.plist, named in phase A, and listed once their app is gone."""

    def cam(self) -> str:
        app = os.path.join(self.root, "Applications", "Cam.app")
        self.plist(os.path.join(app, "Contents", "Info.plist"), {"CFBundleIdentifier": BUNDLE_ID})
        return app

    def test_only_activated_extensions_are_read_with_their_app(self) -> None:
        app = self.cam()
        self.extensions(
            self.extension(app),
            dict(
                self.extension(app),
                identifier="x.y.z",
                state="terminated_waiting_for_uninstall_on_reboot",
            ),
        )
        found, unread = system_extensions.read()
        self.assertEqual(unread, "")
        self.assertEqual([each["identifier"] for each in found], [EXTENSION_ID])
        self.assertEqual(system_extensions.for_app(found, app)[0]["team"], TEAM_ID)
        gone = self.extension(app, gone=True)
        self.assertEqual(system_extensions.container_app("$null", gone["originPath"]), app)

    def test_an_apps_removal_names_its_extension_and_never_says_no_background_job(self) -> None:
        app = self.cam()
        self.extensions(self.extension(app))
        found, _ = system_extensions.read()
        held = system_extensions.for_app(found, app)
        lookup = cli_removal.ReceiptLookup("", self.pkgutil, lambda: self.catalog)
        for sip, first in (("enabled", "mv "), ("disabled", "systemextensionsctl uninstall")):
            with self.subTest(sip=sip):
                command, note, _, _ = app_removal.compose(app, lookup, None, {}, (held, "", sip))
                self.assertTrue(command.startswith(first), command)
                self.assertIn(EXTENSION_ID, note)
                self.assertNotIn("no background job", note)
        command, _, _, _ = app_removal.compose(app, lookup, None, {}, (held, "", "disabled"))
        self.assertEqual(
            command.split(cli_removal.STEP_SEPARATOR)[0],
            "systemextensionsctl uninstall {} {}".format(TEAM_ID, EXTENSION_ID),
        )

    def test_an_extension_whose_app_is_gone_is_a_leftover_with_a_command_only_without_sip(self):
        app = os.path.join(self.root, "Applications", "Gone.app")
        self.extensions(self.extension(app, gone=True))
        os.makedirs(os.path.join(self.home, "Library", "LaunchAgents"))
        with unittest.mock.patch.object(
            app_leftovers, "EXTRA_BUNDLE_ROOTS", (os.path.join(self.root, "no-extra"),)
        ):
            for sip, expected in (
                ("enabled", ""),
                ("disabled", "systemextensionsctl uninstall {} {}".format(TEAM_ID, EXTENSION_ID)),
            ):
                with self.subTest(sip=sip):
                    document = app_leftovers.survey([], {}, csrutil(sip))
                    records = [
                        record
                        for record in document["leftovers"]
                        if record["kind"] == app_leftovers.KIND_EXTENSION
                    ]
                    self.assertEqual([record["owner"] for record in records], [EXTENSION_ID])
                    self.assertEqual(app_leftovers.removal_command(records[0]), expected)
                    self.assertIn("is gone", app_leftovers.describe_record(records[0]))
        self.extensions()
        fresh, unmeasured = app_leftovers.refreshed(document)
        self.assertEqual(fresh["leftovers"], [])
        self.assertEqual(unmeasured, {})


class RootOwnedBundles(Fixture):
    """Gap 5: a bundle the user cannot write moves with `sudo`, though its folder is writable."""

    def test_a_bundle_not_writable_by_its_mode_moves_with_sudo(self) -> None:
        bundle = os.path.join(self.root, "Applications", "Zenmap.app")
        os.makedirs(os.path.join(bundle, "Contents"))
        trash = os.path.join(self.home, ".Trash", "Zenmap.app")
        self.assertEqual(app_removal.mover(bundle, trash), "mv {} {}".format(bundle, trash))
        os.chmod(bundle, 0o555)
        self.assertTrue(cli_removal.needs_root(bundle))
        self.assertEqual(app_removal.mover(bundle, trash), "sudo mv {} {}".format(bundle, trash))
        plain = self.write("Applications/readme.txt")
        os.chmod(plain, 0o444)
        self.assertFalse(cli_removal.needs_root(plain), "a file needs only its folder")


if __name__ == "__main__":
    unittest.main()
