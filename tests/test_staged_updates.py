"""Squirrel.Mac updates staged in a ShipIt folder, against the installed copy they replace on quit.

Fixtures only: a caches folder per test containing `<bundle id>.ShipIt/` folders, each with a
`ShipItState.plist` written as Squirrel writes it - JSON, with escaped slashes and percent-encoded
file URLs - and bundles that are an Info.plist and nothing else.
"""

import json
import os
import plistlib
import shutil
import tempfile
import unittest
import urllib.parse
from typing import Any, Dict, List, Optional

import resolutions
import staged_updates

BUNDLE_ID = "com.github.GitHubClient"


class StagedCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-staged-")
        self.addCleanup(shutil.rmtree, self.root)
        self.caches = os.path.join(self.root, "Caches")
        self.applications = os.path.join(self.root, "Applications")
        self.support = os.path.join(self.root, "support")
        for folder in (self.caches, self.applications, self.support):
            os.makedirs(folder)
        self.status_path = os.path.join(self.support, "status.json")

    def bundle(self, path: str, version: Optional[str], build: Optional[str] = "") -> str:
        """A bundle whose Info.plist has `version`, and `build` ("" for the same, None for no
        CFBundleVersion); no Info.plist at all when both are None."""
        contents = os.path.join(path, "Contents")
        os.makedirs(contents, exist_ok=True)
        info: Dict[str, str] = {}
        if version is not None:
            info["CFBundleShortVersionString"] = version
        if build is not None:
            info["CFBundleVersion"] = build or str(version or "")
        if info:
            with open(os.path.join(contents, "Info.plist"), "wb") as handle:
                plistlib.dump(info, handle)
        return path

    def stage(
        self,
        installed: Optional[str],
        staged: Optional[str],
        bundle_id: str = BUNDLE_ID,
        name: str = "GitHub Desktop",
        staged_at: str = "",
    ) -> Dict[str, str]:
        """A ShipIt folder whose request stages `staged` over an installed `installed`."""
        shipit = os.path.join(self.caches, bundle_id + ".ShipIt")
        os.makedirs(shipit, exist_ok=True)
        target = os.path.join(self.applications, name + ".app")
        if installed is not None:
            self.bundle(target, installed)
        update = staged_at or os.path.join(shipit, "update.1YQDouI", name + ".app")
        if staged is not None:
            self.bundle(update, staged)
        request = {
            "launchAfterInstallation": False,
            "updateBundleURL": "file://" + urllib.parse.quote(update) + "/",
            "useUpdateBundleName": True,
            "bundleIdentifier": bundle_id,
            "targetBundleURL": "file://" + urllib.parse.quote(target) + "/",
        }
        with open(os.path.join(shipit, staged_updates.STATE_FILENAME), "w") as handle:
            # Squirrel's NSJSONSerialization escapes every slash; json.dumps does not.
            handle.write(json.dumps(request).replace("/", "\\/"))
        return {"shipit": shipit, "target": target, "staged": update}

    def survey(self) -> List[Dict[str, Any]]:
        records, self.skipped = staged_updates.survey(self.caches)
        staged_updates.publish(self.support, records)
        return [dict(record) for record in records]

    def rows(self) -> List[Dict[str, Any]]:
        return [dict(row) for row in staged_updates.resolve(self.status_path)]


class States(StagedCase):
    def test_the_measured_case_an_older_staged_copy_blocks(self) -> None:
        # GitHub Desktop: 3.7.0 staged by its updater, then 3.7.1 installed by autopkg.
        paths = self.stage("3.7.1", "3.7.0")
        records = self.survey()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["state"], staged_updates.STATE_OLDER)
        self.assertEqual(records[0]["target_path"], paths["target"], "percent-encoding decoded")
        self.assertEqual(len(staged_updates.blocking(records)), 1)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["blocks_light"])
        self.assertEqual(rows[0]["category"], staged_updates.CATEGORY)
        self.assertIn("installed 3.7.1, staged 3.7.0", rows[0]["items"][0]["name"])

    def test_newer_and_the_same_apply_on_quit_and_fail_nothing(self) -> None:
        self.stage("3.7.0", "3.7.1")
        self.stage("4.53.292", "4.53.292", bundle_id="com.tinyspeck.slackmacgap", name="Slack")
        records = self.survey()
        self.assertEqual(
            sorted(record["state"] for record in records),
            [staged_updates.STATE_NEWER, staged_updates.STATE_SAME],
        )
        self.assertEqual(staged_updates.blocking(records), [])
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [False])
        self.assertFalse(rows[0]["actionable"])
        self.assertEqual(rows[0]["count"], 2)

    def test_an_unreadable_staged_version_is_unknown_and_fails_nothing(self) -> None:
        paths = self.stage("3.7.1", None)
        self.bundle(paths["staged"], None, None)
        records = self.survey()
        self.assertEqual(records[0]["state"], staged_updates.STATE_UNKNOWN)
        self.assertIn("staged bundle's version did not read", records[0]["note"])
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [False])
        self.assertEqual(rows[0]["items"][0]["command"], "")

    def test_figures_that_do_not_compare_are_unknown(self) -> None:
        # The installed copy states only a marketing version and the staged one only a build:
        # no field is on both sides.
        paths = self.stage(None, None)
        self.bundle(paths["target"], "3.7.1", None)
        self.bundle(paths["staged"], None, "1234")
        records = self.survey()
        self.assertEqual(records[0]["state"], staged_updates.STATE_UNKNOWN)
        self.assertIn("do not compare", records[0]["note"])

    def test_the_order_is_by_build_as_light_3_orders_an_app(self) -> None:
        # Slack's CFBundleVersion: the marketing figures agree, the builds do not.
        shipit = self.stage("4.53.292", None, bundle_id="com.tinyspeck.slackmacgap", name="Slack")
        self.bundle(shipit["target"], "4.53.292", "453000292")
        self.bundle(shipit["staged"], "4.53.292", "453000280")
        self.assertEqual(self.survey()[0]["state"], staged_updates.STATE_OLDER)


class NotRecorded(StagedCase):
    def test_a_consumed_request_with_nothing_staged_is_not_a_record(self) -> None:
        # Every ShipIt folder on the measuring Mac: the plist outlives the install it requested.
        self.stage("3.7.0", None)
        self.assertEqual(self.survey(), [])
        self.assertEqual(self.skipped, [BUNDLE_ID + ".ShipIt: nothing staged"])
        self.assertEqual(self.rows(), [])

    def test_an_app_not_installed_is_not_a_record(self) -> None:
        self.stage(None, "3.7.0")
        self.assertEqual(self.survey(), [])
        self.assertIn("is not installed", self.skipped[0])

    def test_a_request_that_is_not_json_is_named(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        with open(os.path.join(paths["shipit"], staged_updates.STATE_FILENAME), "wb") as handle:
            plistlib.dump({"targetBundleURL": "x"}, handle)
        self.assertEqual(self.survey(), [])
        self.assertIn("is not JSON", self.skipped[0])

    def test_a_folder_with_no_request_is_skipped_silently(self) -> None:
        os.makedirs(os.path.join(self.caches, "com.example.App.ShipIt"))
        os.makedirs(os.path.join(self.caches, "com.example.NotShipIt"))
        self.assertEqual(self.survey(), [])
        self.assertEqual(self.skipped, [])

    def test_a_caches_folder_that_does_not_list_is_named(self) -> None:
        records, skipped = staged_updates.survey(os.path.join(self.root, "absent"))
        self.assertEqual(records, [])
        self.assertIn("did not list (FileNotFoundError)", skipped[0])


class Removal(StagedCase):
    def test_the_command_removes_only_the_staged_folder_quoted(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        command = self.rows()[0]["items"][0]["command"]
        staged_dir = os.path.dirname(paths["staged"])
        self.assertEqual(command, "rm -rf " + staged_dir)
        self.assertNotIn(staged_updates.STATE_FILENAME, command)
        self.assertNotIn(paths["shipit"] + " ", command + " ", "never the whole ShipIt folder")

    def test_a_path_with_a_space_is_one_argument(self) -> None:
        self.caches = os.path.join(self.root, "Library Caches")
        os.makedirs(self.caches)
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        command = self.rows()[0]["items"][0]["command"]
        self.assertEqual(command, "rm -rf '{}'".format(os.path.dirname(paths["staged"])))

    def test_a_staged_bundle_outside_its_shipit_folder_gets_no_command(self) -> None:
        elsewhere = os.path.join(self.root, "Elsewhere", "GitHub Desktop.app")
        self.stage("3.7.1", "3.7.0", staged_at=elsewhere)
        records = self.survey()
        self.assertEqual(records[0]["state"], staged_updates.STATE_OLDER)
        self.assertEqual(records[0]["staged_dir"], "")
        row = self.rows()[0]
        self.assertTrue(row["blocks_light"])
        self.assertEqual(row["items"][0]["command"], "")


class TheReportReadsTheDisk(StagedCase):
    def test_a_staged_update_removed_since_the_light_ran_has_no_row(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        shutil.rmtree(os.path.dirname(paths["staged"]))
        self.assertEqual(self.rows(), [])

    def test_an_installed_copy_older_than_the_staged_one_since_reads_as_the_disk_says(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        self.bundle(paths["target"], "3.6.0")  # restored from a backup, older than the staged
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [False])


class Recheck(StagedCase):
    def test_removing_the_staged_folder_clears(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        shutil.rmtree(os.path.dirname(paths["staged"]))
        rows, unmeasured, error = staged_updates.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured, error), ([], {}, ""))

    def test_untouched_it_stays_open(self) -> None:
        self.stage("3.7.1", "3.7.0")
        self.survey()
        rows, unmeasured, _ = staged_updates.rechecked(self.status_path)
        self.assertEqual(unmeasured, {})
        self.assertTrue(rows[0]["blocks_light"])

    def test_a_staged_bundle_that_stopped_reading_is_unmeasured_not_cleared(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        os.unlink(os.path.join(paths["staged"], "Contents", "Info.plist"))
        rows, unmeasured, _ = staged_updates.rechecked(self.status_path)
        self.assertEqual(list(unmeasured), [paths["staged"]])
        self.assertTrue(rows[0]["blocks_light"], "still older as far as anything measured")

    def test_a_shipit_folder_that_cannot_be_searched_is_unmeasured_not_cleared(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        os.chmod(paths["shipit"], 0o600)
        self.addCleanup(os.chmod, paths["shipit"], 0o755)
        rows, unmeasured, _ = staged_updates.rechecked(self.status_path)
        self.assertIn(paths["staged"], unmeasured)
        self.assertTrue(rows[0]["blocks_light"])

    def test_a_missing_artifact_verifies_nothing(self) -> None:
        rows, _, error = staged_updates.rechecked(self.status_path)
        self.assertEqual(rows, [])
        self.assertTrue(error)

    def test_the_category_recheck_is_unknown_when_every_older_item_is_unmeasured(self) -> None:
        paths = self.stage("3.7.1", "3.7.0")
        self.survey()
        os.unlink(os.path.join(paths["staged"], "Contents", "Info.plist"))
        rows, note, verified = resolutions.recheck_category(
            staged_updates.CATEGORY, {}, self.status_path
        )
        self.assertEqual(rows, [])
        self.assertFalse(verified)
        self.assertIn("nothing was verified", note)


class EveryStateHasARow(StagedCase):
    def test_each_state_reaches_a_row_and_only_older_blocks(self) -> None:
        # One app per state, named for it, each record then set to that state.
        for state in staged_updates.STATES:
            self.stage("2.0", "1.0", bundle_id="com.example." + state, name=state)
        records = [dict(record) for record in staged_updates.survey(self.caches)[0]]
        for record in records:
            record["state"] = record["app"]
        rows = staged_updates.resolve(self.status_path, records)
        self.assertEqual(sum(row["count"] for row in rows), len(staged_updates.STATES))
        blocking = [row for row in rows if row["blocks_light"]]
        self.assertEqual(len(blocking), 1)
        self.assertEqual(
            [entry["name"].split()[0] for entry in blocking[0]["items"]],
            [staged_updates.STATE_OLDER],
        )


if __name__ == "__main__":
    unittest.main()
