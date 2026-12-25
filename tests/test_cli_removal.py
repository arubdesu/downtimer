"""The remove command a command-line tool's item hands over, per way the tool was installed.

Every receipt here is a fixture: `pkgutil` is a runner scripted per argv that raises on anything
it was not told about and can be told to fail, and the receipt catalog is a dict. Files live
under a temp directory resolved through its symlinks, so a receipt's paths and the disk agree.
"""

import json
import os
import plistlib
import shlex
import subprocess
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Set, Tuple

import app_removal
import binary_version
import cli_removal
import cli_tools
import dependencies
import dtcommon
import dtconfig
import munki_managed
import resolution_model
import resolutions

TOOL_ID = "com.example.tool"
OTHER_ID = "com.example.other"


class Pkgutil:
    """`pkgutil`, answered from the fixture: who lists a path, and each package's lists."""

    def __init__(self) -> None:
        # Absolute path -> the package ids `--file-info` names for it.
        self.claims: Dict[str, List[str]] = {}
        # Package id -> (files, directories), relative to its location as `pkgutil` prints them.
        self.lists: Dict[str, Tuple[List[str], List[str]]] = {}
        # Package ids whose lists fail to read, and whether `--file-info` fails outright.
        self.unreadable: Set[str] = set()
        # Package id -> the symlinks it lists, relative: only the unfiltered `--files` names
        # them, as on a real Mac, where `--only-files` and `--only-dirs` both leave them out.
        self.links: Dict[str, List[str]] = {}
        # Package ids whose file list alone fails, the directory list still reading.
        self.files_unreadable: Set[str] = set()
        self.file_info_fails = False
        self.calls: List[List[str]] = []

    def __call__(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        self.calls.append(list(argv))
        if argv[0] != cli_removal.PKGUTIL:
            raise AssertionError("unscripted: " + " ".join(argv))
        if argv[1] == "--file-info":
            if self.file_info_fails:
                return 1, "", "pkgutil: error"
            asked = "/" + argv[2]
            lines = ["volume: /", "path: " + argv[2]]
            for package_id in self.claims.get(asked, []):
                lines += ["", "pkgid: " + package_id, "pkg-version: 1.0"]
            return 0, "\n".join(lines) + "\n", ""
        package_id = argv[-1]
        if package_id in self.unreadable:
            return 1, "", "No receipt for '{}' found at '/'.".format(package_id)
        if package_id not in self.lists:
            raise AssertionError("unscripted package: " + " ".join(argv))
        files, directories = self.lists[package_id]
        links = self.links.get(package_id, [])
        if argv[1:3] == ["--only-files", "--files"] and package_id in self.files_unreadable:
            return 1, "", "pkgutil: error reading the bill of materials"
        if argv[1:3] == ["--only-files", "--files"]:
            return 0, "".join(line + "\n" for line in files), ""
        if argv[1:3] == ["--only-dirs", "--files"]:
            return 0, "".join(line + "\n" for line in directories), ""
        if argv[1] == "--files" and package_id in self.files_unreadable:
            return 1, "", "pkgutil: error reading the bill of materials"
        if argv[1] == "--files":
            return 0, "".join(line + "\n" for line in directories + files + links), ""
        raise AssertionError("unscripted: " + " ".join(argv))


class CliRemovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = os.path.realpath(self.scratch.name)
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        self.pkgutil = Pkgutil()
        # Package id -> its install location; only what a test adds is installed.
        self.catalog: Dict[str, Tuple[str, str, float]] = {}
        # A receipts directory nobody can write, so `--forget` takes `sudo` as on a real Mac.
        patcher = unittest.mock.patch.object(
            binary_version, "RECEIPTS_DIRECTORY", os.path.join(self.root, "no-receipts")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # A pkgutil that exists, so the fixture runner is asked; host_guard points it nowhere.
        patcher = unittest.mock.patch.object(cli_removal, "PKGUTIL", self.write("sbin/pkgutil"))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Neither Workbrew, carafe, MacPorts nor pkgsrc unless a test installs it, whatever this
        # Mac has.
        for attribute in ("WORKBREW_BREW", "CARAFE", "MACPORTS_PREFIX", "PKGSRC_PREFIX"):
            patcher = unittest.mock.patch.object(
                cli_removal, attribute, os.path.join(self.root, "absent", attribute)
            )
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, relative: str, text: str = "x") -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(text)
        return path

    def link(self, relative: str, target: str) -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)
        return path

    def install(
        self, package_id: str, files: List[str], directories: List[str], location: str = ""
    ) -> None:
        """A receipt at `location` (the scratch root by default) listing these relative paths."""
        where = location or self.root
        self.catalog[package_id] = (where, "1.0", 0.0)
        self.pkgutil.lists[package_id] = (files, directories)
        for relative in files + directories:
            absolute = os.path.normpath(os.path.join(where, relative))
            self.pkgutil.claims.setdefault(absolute, []).append(package_id)

    def removal(
        self,
        path: str,
        record: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        facts: Optional[cli_removal.ManagerFacts] = None,
    ) -> Tuple[str, str]:
        rows = [
            resolution_model.make_resolution(
                category="cli-tools",
                title="1 tool",
                detail="",
                items=[resolution_model.item("tool 1.0 -> 2.0", path)],
            )
        ]
        tool = {"name": os.path.basename(path), "path": path, "owner": "", "signing": ""}
        tool.update(record or {})
        cli_removal.attach_removals(
            rows,
            [tool],
            [self.bin],
            "",
            runner=self.pkgutil,
            catalog=lambda: self.catalog,
            config=config,
            facts=facts,
        )
        entry = rows[0]["items"][0]
        return entry.get("remove_command", ""), entry.get("remove_note", "")

    # -- a package receipt owns it ---------------------------------------------------------

    def test_a_receipt_listing_only_the_binary_removes_it_then_forgets_the_receipt(self) -> None:
        binary = self.write("bin/tool")
        self.install(TOOL_ID, ["bin/tool"], [".", "bin"])
        command, note = self.removal(binary)
        self.assertEqual(
            command, "rm {} && sudo pkgutil --forget {}".format(binary, TOOL_ID), command
        )
        self.assertIn("lists only this file", note)

    def test_a_receipt_listing_several_files_removes_those_on_disk_and_their_emptied_dir(
        self,
    ) -> None:
        binary = self.write("bin/tool")
        first = self.write("share/tool/a.txt")
        second = self.write("share/tool/b.txt")
        # Beside the package's directory and not in its list, so `share` must stay.
        self.write("share/somebody-else")
        self.install(
            TOOL_ID,
            ["bin/tool", "share/tool/a.txt", "share/tool/b.txt", "share/man/man1/tool.1"],
            [".", "bin", "share", "share/tool", "share/man", "share/man/man1"],
        )
        command, note = self.removal(binary)
        self.assertEqual(
            shlex.split(command),
            ["rm", binary, first, second, "&&"]
            + ["rmdir", os.path.join(self.root, "share/tool"), "&&"]
            + ["sudo", "pkgutil", "--forget", TOOL_ID],
            command,
        )
        self.assertIn("3 files", note)
        self.assertIn("1 directory left empty", note)

    def test_a_directory_or_file_another_receipt_lists_is_never_removed(self) -> None:
        binary = self.write("bin/tool")
        self.write("share/tool/a.txt")
        shared_file = self.write("share/tool/b.txt")
        shared_directory = os.path.join(self.root, "share/tool")
        self.install(
            TOOL_ID,
            ["bin/tool", "share/tool/a.txt", "share/tool/b.txt"],
            [".", "bin", "share", "share/tool"],
        )
        self.install(OTHER_ID, ["share/tool/b.txt"], ["share", "share/tool"])
        command, note = self.removal(binary)
        arguments = shlex.split(command)
        self.assertNotIn(shared_directory, arguments, command)
        self.assertNotIn("rmdir", arguments, command)
        self.assertNotIn(shared_file, arguments, command)
        self.assertIn(os.path.join(self.root, "share/tool/a.txt"), arguments)
        self.assertIn("1 file another receipt also lists stays", note)

    def test_a_directory_another_receipt_lists_stays_even_when_this_command_empties_it(
        self,
    ) -> None:
        binary = self.write("bin/tool")
        self.write("share/tool/a.txt")
        self.install(TOOL_ID, ["bin/tool", "share/tool/a.txt"], [".", "bin", "share", "share/tool"])
        self.install(OTHER_ID, [], ["share/tool"])
        command, _ = self.removal(binary)
        self.assertNotIn("rmdir", shlex.split(command), command)
        self.assertIn(os.path.join(self.root, "share/tool/a.txt"), shlex.split(command))

    def test_an_unreadable_bill_of_materials_offers_the_binary_alone_and_keeps_the_receipt(
        self,
    ) -> None:
        binary = self.write("bin/tool")
        self.write("share/tool/a.txt")
        self.install(TOOL_ID, ["bin/tool", "share/tool/a.txt"], [".", "bin", "share/tool"])
        # The file list alone: read as empty, the directories would still make a "complete"
        # uninstall of nothing but a forget.
        self.pkgutil.files_unreadable.add(TOOL_ID)
        command, note = self.removal(binary)
        self.assertEqual(command, "rm " + binary)
        self.assertNotIn("forget", command, "unknown files must not be orphaned by a forget")
        self.assertIn("could not be read", note)
        self.assertIn("unknown", note)

    def test_unreadable_other_receipts_offer_the_binary_alone_too(self) -> None:
        binary = self.write("bin/tool")
        self.install(TOOL_ID, ["bin/tool"], ["."])
        # Installed somewhere other than `/`, so only its list can say what it shares.
        self.install(OTHER_ID, [], ["bin"], location=self.root)
        self.pkgutil.unreadable.add(OTHER_ID)
        command, note = self.removal(binary)
        self.assertEqual(command, "rm " + binary)
        self.assertIn("unknown", note)

    def test_a_link_into_the_package_is_removed_with_it(self) -> None:
        target = self.write("opt/tool/bin/tool")
        link = self.link("bin/tool", target)
        self.install(TOOL_ID, ["opt/tool/bin/tool"], [".", "opt", "opt/tool", "opt/tool/bin"])
        command, note = self.removal(link)
        # `opt` is the package's own folder, so the short form deletes it whole, unverified.
        self.assertEqual(
            shlex.split(command),
            ["rm", "-rf", os.path.join(self.root, "opt"), "&&", "rm", link]
            + ["&&", "sudo", "pkgutil", "--forget", TOOL_ID],
        )
        self.assertIn("links into the package", note)
        self.assertTrue(note.startswith(cli_removal.UNVERIFIED_SYMBOL), note)

    # -- a package collapsed to its own folder (T16, review 06) ------------------------------

    def aws_like(self) -> Tuple[str, str]:
        """A package with its own folder and two tools on the search path, as aws installs."""
        binary = self.write("bin/aws")
        self.write("bin/aws_completer")
        self.write("aws-cli/aws")
        self.write("aws-cli/dist/lib.so")
        self.install(
            TOOL_ID,
            ["bin/aws", "bin/aws_completer", "aws-cli/aws", "aws-cli/dist/lib.so"],
            [".", "bin", "aws-cli", "aws-cli/dist"],
        )
        support = os.path.join(self.root, "support")
        os.makedirs(support)
        return binary, support

    def removal_in(self, path: str, support: str) -> Dict[str, Any]:
        rows = [
            resolution_model.make_resolution(
                category="cli-tools",
                title="1 tool",
                detail="",
                items=[resolution_model.item("aws 1.0 -> 2.0", path)],
            )
        ]
        tool = {"name": os.path.basename(path), "path": path, "owner": "", "signing": ""}
        cli_removal.attach_removals(
            rows, [tool], [self.bin], support, runner=self.pkgutil, catalog=lambda: self.catalog
        )
        return dict(rows[0]["items"][0])

    def test_a_folder_only_this_receipt_lists_collapses_unverified(self) -> None:
        binary, support = self.aws_like()
        entry = self.removal_in(binary, support)
        folder = os.path.join(self.root, "aws-cli")
        self.assertEqual(
            shlex.split(entry["remove_command"]),
            ["rm", "-rf", folder, "&&", "rm", binary, os.path.join(self.bin, "aws_completer")]
            + ["&&", "sudo", "pkgutil", "--forget", TOOL_ID],
        )
        note = entry["remove_note"]
        self.assertTrue(
            note.startswith(cli_removal.UNVERIFIED_SYMBOL + " " + cli_removal.UNVERIFIED_TEXT),
            note,
        )
        check = entry["remove_check"]
        self.assertEqual(
            (check["state"], check["folders"]), (cli_removal.CHECK_UNVERIFIED, [folder])
        )
        self.assertNotIn(cli_removal.UNVERIFIED_SYMBOL, check["accessible"])

    def test_the_title_lists_every_tool_the_package_removes_by_path(self) -> None:
        binary, support = self.aws_like()
        note = self.removal_in(binary, support)["remove_note"]
        self.assertIn(
            "Removes {} and {}.".format(binary, os.path.join(self.bin, "aws_completer")), note
        )

    def test_a_passed_folder_check_is_marked_with_its_date_until_the_package_changes(self) -> None:
        binary, support = self.aws_like()
        passed, said = cli_removal.check_folders(
            binary, support, [self.bin], self.pkgutil, lambda: self.catalog
        )
        self.assertTrue(passed, said)
        entry = self.removal_in(binary, support)
        check = entry["remove_check"]
        self.assertEqual(check["state"], cli_removal.CHECK_VERIFIED)
        today = dtcommon.utc_stamp()[:10]
        self.assertTrue(
            entry["remove_note"].startswith(
                "{} Verified {}: only aws's files are in".format(cli_removal.VERIFIED_SYMBOL, today)
            ),
            entry["remove_note"],
        )
        self.assertIn("-rf", entry["remove_command"])
        # An update of the package is another receipt as installed: unverified again.
        self.catalog[TOOL_ID] = (self.root, "2.0", 99.0)
        self.assertEqual(
            self.removal_in(binary, support)["remove_check"]["state"], cli_removal.CHECK_UNVERIFIED
        )

    def test_a_failed_folder_check_lists_the_unlisted_files_and_offers_the_long_form(self) -> None:
        binary, support = self.aws_like()
        stranger = self.write("aws-cli/dist/added-later.txt")
        passed, said = cli_removal.check_folders(
            binary, support, [self.bin], self.pkgutil, lambda: self.catalog
        )
        self.assertFalse(passed)
        self.assertIn("1 file on disk is not in", said)
        entry = self.removal_in(binary, support)
        check = entry["remove_check"]
        self.assertEqual(
            (check["state"], check["unlisted"]), (cli_removal.CHECK_FAILED, [stranger])
        )
        words = shlex.split(entry["remove_command"])
        self.assertNotIn("-rf", words)
        self.assertNotIn(stranger, words, "a file the receipt does not list is never removed")
        self.assertIn(os.path.join(self.root, "aws-cli/aws"), words)

    def test_a_check_that_cannot_read_the_lists_records_nothing(self) -> None:
        binary, support = self.aws_like()
        self.pkgutil.unreadable.add(TOOL_ID)
        passed, said = cli_removal.check_folders(
            binary, support, [self.bin], self.pkgutil, lambda: self.catalog
        )
        self.assertFalse(passed)
        self.assertIn("nothing was checked", said)
        self.assertFalse(os.path.exists(os.path.join(support, cli_removal.FOLDER_CHECKS_FILENAME)))

    def test_a_folder_with_an_unlisted_entry_at_its_top_does_not_collapse(self) -> None:
        binary, support = self.aws_like()
        self.write("aws-cli/somebody-elses")
        self.assertNotIn("-rf", self.removal_in(binary, support)["remove_command"])

    def test_a_package_that_is_not_the_tools_own_gets_no_command(self) -> None:
        binary = self.write("bin/tool")
        self.install("com.example.bootstrap", ["bin/tool", "bin/another"], ["."])
        refused = "pkg receipt com.example.bootstrap 7.4.1 is not this tool's package"
        command, note = self.removal(binary, {"receipt_refused": refused})
        self.assertEqual(command, "")
        self.assertIn("not this tool's", note)

    def test_two_receipts_listing_the_binary_get_no_command(self) -> None:
        binary = self.write("bin/tool")
        self.install(TOOL_ID, ["bin/tool"], [])
        self.install(OTHER_ID, ["bin/tool"], [])
        command, note = self.removal(binary)
        self.assertEqual(command, "")
        self.assertIn(OTHER_ID, note)

    def test_pkgutil_failing_to_answer_is_unknown_not_unowned(self) -> None:
        binary = self.write("bin/tool")
        self.pkgutil.file_info_fails = True
        command, note = self.removal(binary)
        self.assertEqual(command, "", "a plain rm would leave a receipt claiming the file")
        self.assertIn("could not say", note)

    # -- nothing owns it ------------------------------------------------------------------

    def test_no_receipt_removes_the_file(self) -> None:
        binary = self.write("bin/tool")
        command, note = self.removal(binary)
        self.assertEqual(command, "rm " + binary)
        self.assertEqual(note, "No package or manager installed it.")

    def test_a_symlink_loses_only_the_link_and_names_its_target(self) -> None:
        target = self.write("elsewhere/tool")
        link = self.link("bin/tool", target)
        command, note = self.removal(link)
        self.assertEqual(command, "rm " + link)
        self.assertIn(target, note)
        self.assertIn("only the link", note)

    def test_a_directory_this_user_cannot_write_takes_sudo(self) -> None:
        binary = self.write("bin/tool")
        with unittest.mock.patch.object(cli_removal, "needs_root", return_value=True):
            command, _ = self.removal(binary)
        self.assertEqual(command, "sudo rm " + binary)

    def test_a_file_inside_an_app_bundle_gets_no_command_and_a_link_into_one_loses_the_link(
        self,
    ) -> None:
        inside = self.write("Applications/Thing.app/Contents/MacOS/thing")
        command, note = self.removal(inside)
        self.assertEqual(command, "")
        self.assertIn("Thing.app", note)
        link = self.link("bin/thing", inside)
        command, _ = self.removal(link)
        self.assertEqual(command, "rm " + link)

    def test_munki_and_a_version_manager_get_no_command(self) -> None:
        binary = self.write("bin/tool")
        command, note = self.removal(binary, {"owner": cli_tools.OWNER_MUNKI})
        self.assertEqual(command, "")
        self.assertIn("munki", note)
        self.assertEqual(self.pkgutil.calls, [], "munki's answer needs no pkgutil")
        command, note = self.removal(binary, {"owner": "nvm"})
        self.assertEqual(command, "")
        self.assertIn("nvm", note)

    def test_unknown_munki_ownership_gets_no_command(self) -> None:
        # The record said munki's catalog was unread and no command was handed over, and the
        # removal still handed over `rm` and `pkgutil --forget`.
        binary = self.write("bin/tool")
        self.install(TOOL_ID, ["bin/tool"], [".", "bin"])
        command, note = self.removal(binary, {"recipe_note": munki_managed.UNREAD_CATALOG_NOTE})
        self.assertEqual(command, "")
        self.assertIn(munki_managed.UNREAD_NOTE_ENDING, note)

    def test_a_receipt_that_also_installed_an_app_removes_nothing(self) -> None:
        # Removing the tool removed every file its package lists, another app's included.
        binary = self.write("bin/tool")
        self.write("Applications/Other.app/Contents/MacOS/other")
        self.install(
            TOOL_ID,
            ["bin/tool", "Applications/Other.app/Contents/MacOS/other"],
            [".", "bin", "Applications/Other.app"],
        )
        command, note = self.removal(binary)
        self.assertEqual(command, "")
        self.assertIn(os.path.join(self.root, "Applications/Other.app"), note)

    def test_a_tool_inside_its_own_packages_app_is_not_called_another(self) -> None:
        tool = self.write("Applications/Tool.app/Contents/bin/tool")
        self.install(
            TOOL_ID,
            ["Applications/Tool.app/Contents/bin/tool"],
            [".", "Applications/Tool.app"],
        )
        link = self.link("bin/tool", tool)
        command, note = self.removal(link)
        self.assertEqual(command, "")
        self.assertNotIn("also installed", note)
        self.assertIn("part of", note)

    def test_a_receipt_listing_a_job_another_app_names_keeps_every_file(self) -> None:
        # The bundle guard saw no bundle, and the tool's command removed the other app's job.
        binary = self.write("bin/tool")
        daemons = os.path.join(self.root, "LaunchDaemons")
        os.makedirs(daemons)
        with open(os.path.join(daemons, "com.example.helper.plist"), "wb") as handle:
            plistlib.dump(
                {
                    "Label": "com.example.helper",
                    "Program": os.path.join(self.root, "PrivilegedHelperTools/helper"),
                    "AssociatedBundleIdentifiers": ["com.example.Other"],
                },
                handle,
            )
        self.write("PrivilegedHelperTools/helper")
        self.install(
            TOOL_ID,
            ["bin/tool", "LaunchDaemons/com.example.helper.plist", "PrivilegedHelperTools/helper"],
            [".", "bin"],
        )
        with unittest.mock.patch.object(
            app_removal, "LAUNCHD_DIRECTORIES", (os.path.join(self.root, "none"), daemons)
        ):
            command, note = self.removal(binary)
        self.assertEqual(command, "")
        self.assertIn("com.example.Other", note)

    # -- a package manager's tree ----------------------------------------------------------

    def test_homebrew_uninstalls_with_the_brew_of_its_own_prefix(self) -> None:
        real = self.write("homebrew/Cellar/jq/1.8.1/bin/jq")
        link = self.link("homebrew/bin/jq", real)
        brew = self.write("homebrew/bin/brew")
        command, _ = self.removal(link)
        self.assertEqual(shlex.split(command), [brew, "uninstall", "jq"])
        os.remove(brew)
        command, note = self.removal(link)
        self.assertEqual(command, "")
        self.assertIn("no bin/brew", note)

    def test_npm_uninstalls_from_the_prefix_it_installed_into_and_never_npm_itself(self) -> None:
        real = self.write("node/lib/node_modules/@scope/cli/bin/cli.js")
        link = self.link("node/bin/cli", real)
        command, _ = self.removal(link)
        self.assertEqual(
            shlex.split(command),
            ["npm", "uninstall", "--global", "--prefix", os.path.join(self.root, "node")]
            + ["@scope/cli"],
        )
        npm = self.link("node/bin/npm", self.write("node/lib/node_modules/npm/bin/npm-cli.js"))
        command, note = self.removal(npm)
        self.assertEqual(command, "", "Node ships npm; neither its uninstall nor rm is right")
        self.assertIn("node_modules", note)

    def test_unmeasured_managers_and_managed_looking_trees_never_get_rm(self) -> None:
        # Real files, not links, so only the tree they are in can say whose they are.
        cases = {"/nix/store/abc-wget/bin/wget": "Nix"}
        for path, manager in cases.items():
            with self.subTest(path=path):
                answer = cli_removal.package_manager_removal(path, path, self.lookup())
                assert answer is not None, path
                command, note = answer
                self.assertEqual(command, "")
                self.assertIn(manager, note)
        for relative in ("venv/lib/site-packages/tool/cli", "app/node_modules/.bin/tool"):
            with self.subTest(relative=relative):
                command, note = self.removal(self.write(relative))
                self.assertEqual(command, "")
                self.assertIn("unknown", note)
        stub = self.write(
            "bin/rubocop", "#!/usr/bin/env ruby\n#\n# This file was generated by RubyGems.\n"
        )
        command, note = self.removal(stub)
        self.assertEqual(command, "")
        self.assertIn("RubyGems", note)

    def lookup(self) -> cli_removal.ReceiptLookup:
        return cli_removal.ReceiptLookup("", self.pkgutil, lambda: self.catalog)

    def test_workbrew_owns_its_homebrew_and_an_unreadable_owner_is_unknown(self) -> None:
        real = self.write("homebrew/Cellar/jq/1.8.1/bin/jq")
        link = self.link("homebrew/bin/jq", real)
        self.write("homebrew/bin/brew")
        workbrew = self.write("workbrew/bin/brew")
        with unittest.mock.patch.object(cli_removal, "WORKBREW_BREW", workbrew):
            with unittest.mock.patch.object(cli_removal, "owner_name", return_value="workbrew"):
                command, note = self.removal(link)
            self.assertEqual(command, "")
            self.assertIn("Managed by Workbrew", note)
            with unittest.mock.patch.object(cli_removal, "owner_name", return_value=None):
                command, note = self.removal(link)
            self.assertEqual(command, "")
            self.assertIn("unknown", note)
            with unittest.mock.patch.object(cli_removal, "owner_name", return_value="someone"):
                command, _ = self.removal(link)
            self.assertIn("uninstall jq", command, "Workbrew installed but not this prefix's")

    def test_carafe_installed_makes_every_formula_possibly_munkis(self) -> None:
        real = self.write("homebrew/Cellar/jq/1.8.1/bin/jq")
        link = self.link("homebrew/bin/jq", real)
        self.write("homebrew/bin/brew")
        carafe = self.write("macadmins/bin/carafe")
        with unittest.mock.patch.object(cli_removal, "CARAFE", carafe):
            command, note = self.removal(link)
        self.assertEqual(command, "")
        self.assertIn("Possibly managed by carafe", note)
        # Its receipt says the same when the binary is somewhere else.
        self.catalog[cli_removal.CARAFE_PACKAGE] = ("/", "1.0", 0.0)
        command, note = self.removal(link)
        self.assertEqual(command, "")
        self.assertIn("carafe", note)

    def macports(self, ports: Dict[str, List[str]]) -> str:
        """A MacPorts prefix whose registry lists each port's files, relative to the prefix."""
        import sqlite3

        prefix = os.path.join(self.root, "macports")
        database = os.path.join(prefix, cli_removal.MACPORTS_REGISTRY)
        os.makedirs(os.path.dirname(database))
        connection = sqlite3.connect(database)
        connection.execute("CREATE TABLE ports (id INTEGER PRIMARY KEY, name TEXT)")
        connection.execute(
            "CREATE TABLE files (id INTEGER, path TEXT, actual_path TEXT, active INT)"
        )
        for number, (port, files) in enumerate(sorted(ports.items()), start=1):
            connection.execute("INSERT INTO ports VALUES (?, ?)", (number, port))
            for relative in files:
                absolute = os.path.join(prefix, relative)
                connection.execute(
                    "INSERT INTO files VALUES (?, ?, ?, 1)", (number, absolute, absolute)
                )
        connection.commit()
        connection.close()
        return prefix

    def test_macports_hands_over_its_uninstall_for_the_port_its_registry_names(self) -> None:
        prefix = self.macports({"wget": ["bin/wget"], "hostile$(touch x)": ["bin/odd"]})
        with unittest.mock.patch.object(cli_removal, "MACPORTS_PREFIX", prefix):
            command, note = self.removal(self.write("macports/bin/wget"))
            self.assertEqual(command, "sudo port uninstall --follow-dependents wget")
            self.assertIn("the port wget", note)
            command, _ = self.removal(self.write("macports/bin/odd"))
            self.assertEqual(
                shlex.split(command),
                ["sudo", "port", "uninstall", "--follow-dependents", "hostile$(touch x)"],
            )
            # A file in the prefix no port lists: the manager named, never `rm`.
            command, note = self.removal(self.write("macports/bin/stray"))
        self.assertEqual(command, "")
        self.assertIn("MacPorts", note)
        self.assertIn("names no port", note)

    def test_macports_without_a_readable_registry_gets_no_command(self) -> None:
        prefix = os.path.join(self.root, "macports")
        self.write("macports/" + cli_removal.MACPORTS_REGISTRY, "not a database")
        with unittest.mock.patch.object(cli_removal, "MACPORTS_PREFIX", prefix):
            command, note = self.removal(self.write("macports/bin/wget"))
        self.assertEqual(command, "")
        self.assertIn("MacPorts", note)

    def test_pkgsrc_hands_over_pkgin_remove_for_the_package_whose_contents_list_it(self) -> None:
        prefix = os.path.join(self.root, "pkg")
        self.write(
            "pkg/pkgdb/wget-1.24.5/+CONTENTS",
            "@comment PKG_FORMAT_REVISION:1.1\n@name wget-1.24.5\n@cwd {}\nbin/wget\n"
            "@comment MD5:0\nman/man1/wget.1\n".format(prefix),
        )
        with unittest.mock.patch.object(cli_removal, "PKGSRC_PREFIX", prefix):
            command, note = self.removal(self.write("pkg/bin/wget"))
            self.assertEqual(command, "sudo pkgin remove wget")
            self.assertIn("the package wget", note)
            command, note = self.removal(self.write("pkg/bin/stray"))
        self.assertEqual(command, "", "no +CONTENTS lists it, so its package is unknown")
        self.assertIn("pkgsrc", note)

    def test_carafe_read_from_munki_decides_per_formula_and_mine_hands_it_over(self) -> None:
        real = self.write("homebrew/Cellar/jq/1.8.1/bin/jq")
        link = self.link("homebrew/bin/jq", real)
        other = self.link("homebrew/bin/yq", self.write("homebrew/Cellar/yq/4.0/bin/yq"))
        self.write("homebrew/bin/brew")
        facts: cli_removal.ManagerFacts = {
            "carafe": {"jq": "carafe, through munki's jq"},
            "brewfile": {"yq": "brew bundle, from /Users/x/.Brewfile"},
            "mine": set(),
        }
        with unittest.mock.patch.object(cli_removal, "CARAFE", self.write("macadmins/carafe")):
            command, note = self.removal(link, facts=facts)
            self.assertEqual(command, "")
            self.assertIn("Managed by carafe, through munki's jq", note)
            # Not carafe's: the uninstall, with the Brewfile named so its line goes too.
            command, note = self.removal(other, facts=facts)
            self.assertIn("uninstall yq", command)
            self.assertIn(".Brewfile", note)
            facts["mine"] = {"carafe:jq"}
            command, note = self.removal(link, facts=facts)
        self.assertIn("uninstall jq", command)
        self.assertIn("marked it Mine", note)

    def test_pipx_uv_and_cargo_use_their_own_uninstall(self) -> None:
        pipx = self.link("bin/black", self.write("pipx/venvs/black/bin/black"))
        self.assertEqual(self.removal(pipx)[0], "pipx uninstall black")
        uv = self.link("bin/ruff", self.write("uv/tools/ruff/bin/ruff"))
        self.assertEqual(self.removal(uv)[0], "uv tool uninstall ruff")
        rg = self.write(".cargo/bin/rg")
        self.write(
            ".cargo/.crates2.json",
            json.dumps({"installs": {"ripgrep 14.1.0 (registry+https://x)": {"bins": ["rg"]}}}),
        )
        self.assertEqual(self.removal(rg)[0], "cargo uninstall ripgrep")
        unknown = self.write(".cargo/bin/mystery")
        command, note = self.removal(unknown)
        self.assertEqual(command, "")
        self.assertIn("names no crate", note)

    # -- a dependency's path setting names a removed file -----------------------------------

    def domain(self, values: Dict[str, Any]) -> Dict[str, Any]:
        """The config `dtconfig.load_config` resolves from a fixture preference domain."""
        preferences = unittest.mock.patch.object(
            dtcommon,
            "effective_preferences",
            return_value=(values, {key: "user" for key in values}),
        )
        with preferences, unittest.mock.patch.object(dtcommon, "log"):
            config, error = dtconfig.load_config(os.path.join(self.root, "no-config.json"))
        self.assertIsNone(error)
        return config

    def apple_git(self) -> Tuple[str, str, str]:
        """An AppleGit-shaped package: a wrapper on the search path, and the git it runs."""
        wrapper = self.write("bin/git", 'exec /opt/apple-git/bin/git "$@"\n')
        git = self.write("opt/apple-git/bin/git")
        self.write("opt/apple-git/libexec/git-core/git-remote-https")
        self.install(
            TOOL_ID,
            ["bin/git", "opt/apple-git/bin/git", "opt/apple-git/libexec/git-core/git-remote-https"],
            [".", "bin", "opt", "opt/apple-git", "opt/apple-git/bin", "opt/apple-git/libexec"],
        )
        return wrapper, git, "defaults delete com.github.arubdesu.downtimer GitPath"

    def test_a_git_path_setting_inside_the_removed_package_is_deleted_after_it(self) -> None:
        wrapper, git, reset = self.apple_git()
        elsewhere = self.link("elsewhere/git", git)
        tools_git = self.write("Library/Developer/CommandLineTools/usr/bin/git")
        # The default the note names is this Mac's: the Command Line Tools' git where it exists.
        for preferred, default in ((tools_git, tools_git), (tools_git + "-absent", "/usr/bin/git")):
            entry = unittest.mock.patch.dict(
                dependencies.DEPENDENCIES_BY_NAME["git"], {"preferred_path": preferred}
            )
            for named in (git, elsewhere):
                with self.subTest(git_path=named, default=default), entry:
                    command, note = self.removal(wrapper, config=self.domain({"GitPath": named}))
                    self.assertTrue(command.endswith(" && " + reset), command)
                    self.assertIn("sudo pkgutil --forget {} && ".format(TOOL_ID), command)
                    self.assertIn("GitPath names {}, which this removes".format(named), note)
                    self.assertIn("light 2 runs this git", note)
                    self.assertIn("the setting goes back to the default, " + default, note)

    def test_a_git_path_setting_unset_or_elsewhere_leaves_the_command_alone(self) -> None:
        wrapper, _, _ = self.apple_git()
        unchanged = self.removal(wrapper)
        other_git = self.write("Library/Developer/CommandLineTools/usr/bin/git")
        for values in ({}, {"GitPath": other_git}, {"OsqueryiPath": other_git}):
            with self.subTest(domain=values):
                self.assertEqual(self.removal(wrapper, config=self.domain(values)), unchanged)
        self.assertNotIn("defaults", unchanged[0])
        self.assertNotIn("GitPath", unchanged[1])

    def test_the_cli_tools_resolver_hands_the_removal_its_config(self) -> None:
        status = os.path.join(self.root, "support", "status.json")
        os.makedirs(os.path.dirname(status))
        with open(
            os.path.join(os.path.dirname(status), resolutions.CLI_TOOLS_FILENAME), "w"
        ) as out:
            json.dump({"tools": [{"name": "tool", "path": self.write("bin/tool")}]}, out)
        config = self.domain({"GitPath": "/opt/apple-git/bin/git"})
        with unittest.mock.patch.object(cli_removal, "attach_removals") as attach:
            resolutions.resolve_cli_tools(status, config=config)
        handed = attach.call_args.kwargs.get("config")
        self.assertTrue(handed is config, "attach_removals was not handed the loaded config")

    # -- what reaches the shell ------------------------------------------------------------

    def test_a_hostile_path_reaches_rm_as_one_inert_argument(self) -> None:
        binary = self.write("my tools/$(touch pwned)/tool")
        command, _ = self.removal(binary)
        self.assertEqual(shlex.split(command), ["rm", binary])
        with tempfile.TemporaryDirectory() as cwd:
            echoed = subprocess.run(
                ["/bin/sh", "-c", "rm() { printf '%s\\0' \"$@\"; }; " + command],
                capture_output=True,
                text=True,
                cwd=cwd,
                check=False,
            )
            self.assertEqual(os.listdir(cwd), [], "a substitution ran: " + command)
        self.assertEqual(echoed.stdout.split("\0")[:-1], [binary])

    # -- which items are answered ----------------------------------------------------------

    def test_only_items_naming_a_tool_or_its_copy_on_disk_are_answered(self) -> None:
        binary = self.write("bin/tool")
        copy = self.write("old/tool")
        orphan = os.path.join(self.bin, "dangling")
        rows = [
            resolution_model.make_resolution(
                category="cli-tools",
                title="3",
                detail="",
                items=[
                    resolution_model.item("tool", binary),
                    resolution_model.item("old tool", copy),
                    resolution_model.item("orphan", orphan, "rm " + orphan),
                    resolution_model.item("gone", os.path.join(self.bin, "gone")),
                ],
            ),
            resolution_model.make_resolution(
                category="unused-apps",
                title="1",
                detail="",
                items=[resolution_model.item("tool", binary)],
            ),
        ]
        tools: List[Dict[str, Any]] = [
            {"name": "tool", "path": binary, "other_copies": [{"path": copy, "version": "1"}]},
            {"name": "gone", "path": os.path.join(self.bin, "gone")},
        ]
        cli_removal.attach_removals(
            rows, tools, [self.bin], "", runner=self.pkgutil, catalog=lambda: self.catalog
        )
        items = rows[0]["items"]
        self.assertEqual(items[0].get("remove_command"), "rm " + binary)
        self.assertEqual(items[1].get("remove_command"), "rm " + copy)
        self.assertNotIn("remove_command", items[2], "an orphan's row already has its rm")
        self.assertNotIn("remove_command", items[3], "a gone path is the re-check's to clear")
        self.assertNotIn("remove_command", rows[1]["items"][0], "not a CLI category")

    def test_the_answers_are_cached_per_receipts_token(self) -> None:
        binary = self.write("bin/tool")
        self.install(TOOL_ID, ["bin/tool"], ["."])
        support = os.path.join(self.root, "support")
        os.makedirs(support)

        def attach() -> str:
            rows = [
                resolution_model.make_resolution(
                    category="cli-tools",
                    title="1",
                    detail="",
                    items=[resolution_model.item("tool", binary)],
                )
            ]
            cli_removal.attach_removals(
                rows,
                [{"name": "tool", "path": binary}],
                [self.bin],
                support,
                runner=self.pkgutil,
                catalog=lambda: self.catalog,
            )
            return rows[0]["items"][0].get("remove_command", "")

        with unittest.mock.patch.object(cli_tools, "receipts_token", return_value="token-1"):
            first = attach()
            asked = len(self.pkgutil.calls)
            self.assertEqual(attach(), first)
            self.assertEqual(len(self.pkgutil.calls), asked, "a warm cache asks pkgutil nothing")
        with unittest.mock.patch.object(cli_tools, "receipts_token", return_value="token-2"):
            attach()
            self.assertGreater(len(self.pkgutil.calls), asked, "a new token asks again")


if __name__ == "__main__":
    unittest.main()
