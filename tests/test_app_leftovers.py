"""What a removed app left behind, surveyed against a fixture home, app folder and launchd folders.

Fixtures only: apps are an Info.plist and the nested bundles a test asks for; the Library is
folders and plists under a temp home; the cask index is the shape `cask-hints.json` stores.
"""

import os
import plistlib
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import app_leftovers
import app_removal
import artifacts
import host_guard
from resolution_model import shell_argument

CASKS = {
    "index": {
        "gone-app": {"apps": ["Gone.app"], "ids": ["com.vendor.gone"], "varies": False},
        "kept-app": {"apps": ["Kept.app"], "ids": ["com.other.kept-domain"], "varies": False},
        "pkg-only": {"apps": [], "ids": ["io.tool.pkgonly"], "varies": False},
        "gone-helper": {"apps": ["Helper Host.app"], "ids": ["com.helper.daemon"], "varies": False},
    }
}


class LeftoverCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-leftovers-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.join(self.root, "home")
        self.applications = os.path.join(self.root, "Applications")
        self.agents = os.path.join(self.home, "Library", "LaunchAgents")
        self.daemons = os.path.join(self.root, "LaunchDaemons")
        self.support = os.path.join(self.root, "support")
        for folder in (self.applications, self.agents, self.daemons, self.support):
            os.makedirs(folder)
        for _, relative in app_leftovers.LOCATIONS:
            os.makedirs(os.path.join(self.home, relative))
        self.status_path = os.path.join(self.support, "status.json")
        for target, name, value in (
            (app_removal, "HOME", self.home),
            (app_removal, "LAUNCHD_DIRECTORIES", (self.agents, self.daemons)),
            (app_leftovers, "EXTRA_BUNDLE_ROOTS", (os.path.join(self.root, "no-extra"),)),
        ):
            patcher = unittest.mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def app(self, name: str, identifier: str, nested: Optional[Dict[str, str]] = None) -> str:
        """`<name>.app` with `identifier`, and each {relative path: id} bundle inside it."""
        path = os.path.join(self.applications, name + ".app")
        for bundle, bundle_identifier in [(path, identifier)] + [
            (os.path.join(path, "Contents", relative), each)
            for relative, each in (nested or {}).items()
        ]:
            os.makedirs(os.path.join(bundle, "Contents"), exist_ok=True)
            with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as handle:
                plistlib.dump({"CFBundleIdentifier": bundle_identifier}, handle)
        return path

    def leave(self, location: str, name: str, content: bytes = b"x" * 10) -> str:
        """A folder holding one file, or a preference plist, left in `location`."""
        relative = dict(app_leftovers.LOCATIONS)[location]
        path = os.path.join(self.home, relative, name)
        if location == app_leftovers.PREFERENCES:
            with open(path, "wb") as handle:
                plistlib.dump({"key": "value"}, handle)
            return path
        os.makedirs(path)
        with open(os.path.join(path, "data"), "wb") as handle:
            handle.write(content)
        return path

    def job(self, folder: str, label: str, program: str, **extra: Any) -> str:
        path = os.path.join(folder, label + ".plist")
        with open(path, "wb") as handle:
            plistlib.dump(dict({"Label": label, "Program": program}, **extra), handle)
        return path

    def survey(self, hints: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        apps = sorted(
            os.path.join(self.applications, name) for name in os.listdir(self.applications)
        )
        document = app_leftovers.survey(apps, CASKS if hints is None else hints)
        app_leftovers.publish(self.support, document)
        return document

    def listed(self, document: Dict[str, Any]) -> List[str]:
        return sorted(os.path.basename(record["path"]) for record in document["leftovers"])

    def rows(self) -> Dict[str, Any]:
        return {row["title_key"]: row for row in app_leftovers.resolve(self.status_path)}


class DataLeftovers(LeftoverCase):
    def test_a_container_for_no_installed_bundle_is_listed_and_an_installed_ones_is_not(self):
        self.app("Mail Helper", "com.vendor.mailer", {"PlugIns/Share.appex": "com.vendor.share"})
        self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        self.leave(app_leftovers.CONTAINERS, "com.vendor.share")  # an installed app's extension
        self.leave(app_leftovers.CONTAINERS, "com.vendor.mailer.widget")  # under an installed id
        self.leave(app_leftovers.CONTAINERS, "com.apple.Notes")  # the system's
        self.leave(app_leftovers.CONTAINERS, "NotReverseDNS")
        document = self.survey()
        self.assertEqual(self.listed(document), ["com.removed.app"])
        record = document["leftovers"][0]
        self.assertIsNone(record["size_bytes"])
        self.assertEqual(record["size_note"], app_leftovers.NOT_READ_CONTAINER)

    def test_a_leftover_container_names_the_owner_of_its_group_container_and_caches(self):
        self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        self.leave(app_leftovers.GROUP_CONTAINERS, "ABCDE12345.com.removed.app")
        self.leave(app_leftovers.GROUP_CONTAINERS, "group.com.removed.shared")  # no exact owner
        self.leave("Caches", "com.removed.app")
        document = self.survey()
        self.assertEqual(
            self.listed(document),
            ["ABCDE12345.com.removed.app", "com.removed.app", "com.removed.app"],
        )
        self.assertEqual(document["not_attributed"][app_leftovers.GROUP_CONTAINERS], 1)
        cache = [record for record in document["leftovers"] if record["location"] == "Caches"][0]
        self.assertEqual((cache["size_bytes"], cache["size_complete"]), (10, True))

    def test_a_cask_names_an_owner_only_when_its_app_is_known_and_not_installed(self):
        self.app("Kept", "com.other.kept")
        self.leave(app_leftovers.PREFERENCES, "com.vendor.gone.plist")
        self.leave(app_leftovers.PREFERENCES, "com.other.kept-domain.plist")  # Kept.app is here
        self.leave(app_leftovers.PREFERENCES, "io.tool.pkgonly.plist")  # a cask with no app
        self.leave(app_leftovers.PREFERENCES, "com.framework.storage.plist")  # no cask at all
        document = self.survey()
        self.assertEqual(self.listed(document), ["com.vendor.gone.plist"])
        self.assertEqual(document["not_attributed"][app_leftovers.PREFERENCES], 2)
        record = document["leftovers"][0]
        self.assertEqual(record["source"], "Homebrew cask gone-app")
        self.assertEqual(app_leftovers.removal_command(record), "defaults delete com.vendor.gone")

    def test_with_no_cask_data_a_preference_file_has_no_exact_owner(self):
        self.leave(app_leftovers.PREFERENCES, "com.vendor.gone.plist")
        document = self.survey(hints={})
        self.assertEqual(self.listed(document), [])
        self.assertEqual(document["not_attributed"][app_leftovers.PREFERENCES], 1)

    def test_a_folder_moves_to_the_trash_under_a_name_of_its_own(self):
        path = self.leave("Application Support", "com.vendor.gone")
        record = self.survey()["leftovers"][0]
        trash = os.path.join(self.home, ".Trash", "com.vendor.gone (Application Support)")
        self.assertEqual(
            app_leftovers.removal_command(record),
            "mv {} {}".format(shell_argument(path), shell_argument(trash)),
        )

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_folder_that_will_not_list_is_sized_unknown_never_zero(self):
        path = self.leave("Caches", "com.vendor.gone")
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, stat.S_IRWXU)
        record = self.survey()["leftovers"][0]
        self.assertIsNone(record["size_bytes"])
        self.assertIn("unknown", app_leftovers.size_words(record))

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_location_that_will_not_list_is_a_row_saying_unknown_not_an_empty_one(self):
        caches = os.path.join(self.home, "Library", "Caches")
        os.chmod(caches, 0)
        self.addCleanup(os.chmod, caches, stat.S_IRWXU)
        self.survey()
        rows = self.rows()
        self.assertEqual(list(rows), ["app-leftovers.not-read"])
        self.assertFalse(rows["app-leftovers.not-read"]["blocks_light"])
        self.assertEqual(rows["app-leftovers.not-read"]["items"][0]["path"], caches)

    def test_data_never_blocks(self):
        self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        self.survey()
        rows = self.rows()
        self.assertEqual(list(rows), ["app-leftovers.data"])
        self.assertFalse(rows["app-leftovers.data"]["blocks_light"])
        self.assertTrue(rows["app-leftovers.data"]["items"][0]["command"].startswith("mv "))


class RunningLeftovers(LeftoverCase):
    def test_a_job_whose_program_is_gone_blocks_with_bootout_and_removal(self):
        plist = self.job(self.agents, "com.removed.agent", os.path.join(self.root, "gone-binary"))
        present = os.path.join(self.root, "present-binary")
        open(present, "w").close()
        self.job(self.agents, "com.live.agent", present)
        self.job(self.agents, "com.removed.volume", "/Volumes/Unmounted Disk/bin/tool")
        with open(os.path.join(self.agents, "empty.plist"), "wb") as handle:
            plistlib.dump({}, handle)
        document = self.survey()
        self.assertEqual([record["path"] for record in app_leftovers.blocking(document)], [plist])
        row = self.rows()["app-leftovers.running"]
        self.assertTrue(row["blocks_light"])
        command = row["items"][0]["command"]
        self.assertIn("launchctl bootout gui/{} {}".format(os.getuid(), plist), command)
        self.assertTrue(command.endswith("rm " + plist))
        self.assertTrue(any("name no program" in note for note in document["notes"]))

    def test_a_live_jobs_label_counts_as_installed(self):
        present = os.path.join(self.root, "present-binary")
        open(present, "w").close()
        self.job(self.agents, "com.live.agent", present)
        self.leave(app_leftovers.CONTAINERS, "com.live.agent")
        self.assertEqual(self.listed(self.survey()), [])

    def test_a_privileged_helper_blocks_only_when_its_app_is_exactly_gone(self):
        helpers = os.path.join(self.root, "PrivilegedHelperTools")
        os.makedirs(helpers)
        for name in ("com.gone.helper", "com.kept.helper", "com.helper.daemon", "com.who.helper"):
            open(os.path.join(helpers, name), "w").close()
        self.app("Kept Host", "com.kept.host")
        gone = self.job(
            self.daemons,
            "com.gone.helper",
            os.path.join(helpers, "com.gone.helper"),
            AssociatedBundleIdentifiers=["com.gone.host"],
        )
        self.job(
            self.daemons,
            "com.kept.helper",
            os.path.join(helpers, "com.kept.helper"),
            AssociatedBundleIdentifiers=["com.kept.host"],
        )
        by_cask = self.job(
            self.daemons, "com.helper.daemon", os.path.join(helpers, "com.helper.daemon")
        )
        self.job(self.daemons, "com.who.helper", os.path.join(helpers, "com.who.helper"))
        with unittest.mock.patch.object(app_removal, "PRIVILEGED_HELPERS", helpers):
            document = self.survey()
            self.assertEqual(
                sorted(record["path"] for record in app_leftovers.blocking(document)),
                sorted([gone, by_cask]),
            )
            row = self.rows()["app-leftovers.running"]
        commands = " ".join(entry["command"] for entry in row["items"])
        self.assertIn(os.path.join(helpers, "com.gone.helper"), commands)


class SpotlightHelpers(LeftoverCase):
    """Helper apps under Application Support come from Spotlight; no folder there is listed."""

    INDEXED = (0, "/:\n\tIndexing enabled. \n", "")

    def setUp(self) -> None:
        super().setUp()
        self.system_root = os.path.join(self.root, "Library", "Application Support")
        self.home_root = os.path.join(self.home, "Library", "Application Support")
        os.makedirs(self.system_root)
        patcher = unittest.mock.patch.object(
            app_leftovers,
            "EXTRA_BUNDLE_ROOTS",
            (self.system_root, "{home}/Library/Application Support"),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        # Another app's data, the shape of the folder that raised the prompt.
        chrome = os.path.join(self.home_root, "Google", "Chrome", "Default")
        os.makedirs(chrome)
        open(os.path.join(chrome, "History"), "w").close()
        self.helper = self.bundle(
            os.path.join(self.home_root, "Vendor", "Updater", "Helper.app"), "com.vendor.helper"
        )
        self.deep = self.bundle(
            os.path.join(self.system_root, "Deep", "a", "b", "Too Deep.app"), "com.deep.app"
        )
        self.asked: List[List[str]] = []

    def bundle(self, path: str, identifier: str) -> str:
        os.makedirs(os.path.join(path, "Contents"))
        with open(os.path.join(path, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleIdentifier": identifier}, handle)
        return path

    def runner(self, indexing: Any = INDEXED, mdfind: Optional[Any] = None) -> Any:
        """mdutil and mdfind, each answered by its argv; anything else is refused."""
        found = {self.home_root: [self.helper], self.system_root: [self.deep]}

        def run(argv: List[str], timeout: int) -> Any:
            del timeout
            self.asked.append(list(argv))
            if argv == [app_leftovers.MDUTIL, "-s", "/"]:
                return indexing
            if argv[:2] == [app_leftovers.MDFIND, "-onlyin"] and argv[3:] == [
                app_leftovers.APP_BUNDLE_QUERY
            ]:
                return mdfind or (0, "".join(each + "\n" for each in found[argv[2]]), "")
            raise AssertionError("not a Spotlight question: {}".format(argv))

        return run

    def survey_with(self, runner: Any) -> Dict[str, Any]:
        document = app_leftovers.survey([], CASKS, runner)
        app_leftovers.publish(self.support, document)
        return document

    def test_helper_apps_come_from_spotlight_and_no_folder_below_a_root_is_listed(self):
        self.leave(app_leftovers.PREFERENCES, "com.vendor.helper.plist")  # the helper's own
        self.leave(app_leftovers.PREFERENCES, "com.deep.app.plist")  # too deep: not installed
        gone = self.leave(app_leftovers.APPLICATION_SUPPORT, "com.vendor.gone")
        with host_guard.app_data_listings_refused([self.system_root, self.home_root]):
            document = self.survey_with(self.runner())
        self.assertEqual(self.listed(document), ["com.vendor.gone"])
        self.assertEqual(document["not_attributed"][app_leftovers.PREFERENCES], 1)
        self.assertTrue(all(location["read"] for location in document["locations"]))
        record = document["leftovers"][0]
        self.assertEqual(record["path"], gone)
        self.assertIsNone(record["size_bytes"])
        self.assertEqual(record["size_note"], app_leftovers.NOT_READ_APPLICATION_SUPPORT)
        # Both roots are on one volume, so mdutil is asked once.
        self.assertEqual([argv[0] for argv in self.asked].count(app_leftovers.MDUTIL), 1)

    def test_the_listing_guard_refuses_a_walk_below_a_root(self):
        # The guard above must be able to fail, or its silence proves nothing.
        with host_guard.app_data_listings_refused([self.home_root]):
            with self.assertRaises(host_guard.HostRefused):
                list(os.walk(self.home_root))
        host_guard.REFUSED.pop()  # the refusal this test asked for, not a finding

    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_without_spotlight_three_locations_are_not_read_and_no_helper_is_judged_gone(self):
        helpers = os.path.join(self.root, "PrivilegedHelperTools")
        os.makedirs(helpers)
        open(os.path.join(helpers, "com.gone.helper"), "w").close()
        self.job(
            self.daemons,
            "com.gone.helper",
            os.path.join(helpers, "com.gone.helper"),
            AssociatedBundleIdentifiers=["com.gone.host"],
        )
        self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        self.leave(app_leftovers.PREFERENCES, "com.vendor.gone.plist")
        self.leave(app_leftovers.CACHES, "com.removed.app")
        dependent = list(app_leftovers.HELPER_DEPENDENT)
        for name, runner, reason in (
            ("mdfind fails", self.runner(mdfind=(1, "", "query failed\n")), "mdfind exited 1"),
            ("mdfind times out", self.runner(mdfind=(124, "", "timed out")), "exited 124"),
            (
                "indexing off",
                self.runner(indexing=(0, "/:\n\tIndexing disabled.\n", "")),
                "Spotlight does not index / (Indexing disabled.)",
            ),
            ("mdutil fails", self.runner(indexing=(1, "", "no such volume")), "mdutil -s /"),
        ):
            with (
                self.subTest(name),
                unittest.mock.patch.object(app_removal, "PRIVILEGED_HELPERS", helpers),
            ):
                document = self.survey_with(runner)
                unread = [loc for loc in document["locations"] if not loc["read"]]
                self.assertEqual([loc["location"] for loc in unread], dependent)
                for location in unread:
                    self.assertIn(reason, location["error"])
                # Containers and Group Containers still list.
                self.assertEqual(self.listed(document), ["com.removed.app"])
                self.assertEqual(app_leftovers.blocking(document), [])
                self.assertTrue(any("com.gone.host" in note for note in document["notes"]))
                row = self.rows()["app-leftovers.not-read"]
                self.assertEqual(len(row["items"]), len(dependent))
                self.assertFalse(row["blocks_light"])


class Rechecked(LeftoverCase):
    def test_what_was_removed_closes_and_what_could_not_be_looked_at_stays(self):
        container = self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        preferences = self.leave(app_leftovers.PREFERENCES, "com.vendor.gone.plist")
        program = os.path.join(self.root, "gone-binary")
        plist = self.job(self.agents, "com.removed.agent", program)
        self.survey()
        shutil.rmtree(container)
        with open(preferences, "wb") as handle:
            plistlib.dump({}, handle)  # what `defaults delete` can leave
        rows, unmeasured, error = app_leftovers.rechecked(self.status_path)
        self.assertEqual((error, unmeasured), ("", {}))
        self.assertEqual([row["title_key"] for row in rows], ["app-leftovers.running"])
        open(program, "w").close()  # reinstalled: the job is no longer a leftover
        rows, _, _ = app_leftovers.rechecked(self.status_path)
        self.assertEqual(rows, [])
        self.assertTrue(os.path.exists(plist))

    def test_a_missing_artifact_verifies_nothing(self):
        rows, _, error = app_leftovers.rechecked(self.status_path)
        self.assertEqual(rows, [])
        self.assertTrue(error)

    def test_every_kind_is_accounted_for(self):
        self.leave(app_leftovers.CONTAINERS, "com.removed.app")
        self.job(self.agents, "com.removed.agent", os.path.join(self.root, "gone-binary"))
        document = self.survey()
        with unittest.mock.patch.object(artifacts, "unhandled") as unhandled:
            app_leftovers.resolve(self.status_path, document)
        self.assertEqual(unhandled.call_args[0][2], app_leftovers.KINDS)


class MeasuredSize(unittest.TestCase):
    @unittest.skipIf(os.geteuid() == 0, "root reads a folder whatever its mode")
    def test_a_folder_that_will_not_list_is_unknown_and_a_subfolder_makes_it_at_least(self):
        root = tempfile.mkdtemp(prefix="dt-size-")
        self.addCleanup(shutil.rmtree, root, True)
        inner = os.path.join(root, "inner")
        os.makedirs(inner)
        with open(os.path.join(root, "file"), "wb") as handle:
            handle.write(b"x" * 7)
        os.chmod(inner, 0)
        self.addCleanup(os.chmod, inner, stat.S_IRWXU)
        self.assertEqual(app_removal.measured_size([root]), (7, False))
        self.assertEqual(app_removal.measured_size([inner]), (None, False))


if __name__ == "__main__":
    unittest.main()
