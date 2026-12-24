"""What munki_info and munki_installs would add, read from the report the exemption already chose.

The extension's tables open only the live report, so while munki has rotated it into Archives/
they return no rows. These read the same keys from whichever report load_managed settled on,
and a report that cannot be parsed is *unknown*, never a run with no errors.
"""

import datetime
import os
import plistlib
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict

import munki_managed


def write_report(path: str, report: Dict[str, Any]) -> None:
    with open(path, "wb") as handle:
        plistlib.dump(report, handle)


MUNKI7_REPORT: Dict[str, Any] = {
    "ManagedInstallVersion": "7.4.2.5903",
    "StartTime": datetime.datetime(2026, 12, 14, 7, 2, 36),
    "EndTime": datetime.datetime(2026, 12, 14, 7, 2, 50),
    "Errors": ["Could not retrieve managed install primary manifest."],
    "managed_installs_list": ["munkitools", "GoogleChrome"],
    "ManagedInstalls": [
        {"name": "munkitools", "display_name": "Managed Software Center"},
        {"name": "GoogleChrome", "display_name": "Google Chrome"},
        {"name": "NotEnforcedHere", "display_name": "Somebody Else's App"},
    ],
}


class TheReportSaysWhichRunWroteIt(unittest.TestCase):
    def test_munki7_dates_version_errors_and_only_enforced_display_names(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            write_report(report, MUNKI7_REPORT)
            status, names = munki_managed.read_report_status(report, {"munkitools", "GoogleChrome"})
        assert status is not None
        self.assertEqual(status["client_version"], "7.4.2.5903")
        self.assertEqual(status["ended"], "2026-12-14T07:02:50Z")
        self.assertIsNotNone(status["ended_age_hours"])
        self.assertEqual(status["error_count"], 1)
        self.assertEqual(names, {"Managed Software Center", "Google Chrome"})

    def test_munki6_string_dates_parse_to_utc(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            write_report(
                report,
                {"ManagedInstallVersion": "6.6.5.4711", "EndTime": "2025-03-01 18:30:00 +0900"},
            )
            status, _ = munki_managed.read_report_status(report, set())
        assert status is not None
        self.assertEqual(status["ended"], "2025-03-01T09:30:00Z")
        self.assertEqual(status["error_count"], 0)

    def test_an_unreadable_report_is_unknown_not_a_clean_run(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            with open(report, "wb") as handle:
                handle.write(b"not a plist")
            status, names = munki_managed.read_report_status(report, {"munkitools"})
            disabled = {"autopkg": {"usage": {"exempt_munki_managed": False}}}
            index = munki_managed.load_managed(disabled)
        self.assertIsNone(status)
        self.assertEqual(names, set())
        index["available"] = True
        self.assertIn("munki run status unread", munki_managed.describe(index))


class AStandardUserStillMatchesByDisplayName(unittest.TestCase):
    """The catalog is root:admin 0750, so a standard user gets no display names from it.

    `munkitools` installs Managed Software Center, which its item name never reaches; the
    report's `ManagedInstalls` records carry the display name, and the report is world-readable.
    """

    def load(self, root: str, report_path: str, archive_dir: str) -> munki_managed.ManagedIndex:
        config = {
            "autopkg": {
                "usage": {
                    "munki_report_path": report_path,
                    "munki_archive_dir": archive_dir,
                    "munki_catalog_dir": os.path.join(root, "unreadable-catalogs"),
                }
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
                munki_managed, "query_managed_items", return_value=(["munkitools"], "")
            ),
            unittest.mock.patch.object(munki_managed, "resolve_inventory_helper", return_value=""),
        ):
            return munki_managed.load_managed(config)

    def test_display_name_from_the_live_report_exempts_the_app(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            report = os.path.join(root, "ManagedInstallReport.plist")
            write_report(report, MUNKI7_REPORT)
            index = self.load(root, report, os.path.join(root, "Archives"))
        self.assertTrue(
            munki_managed.is_managed(
                index, "Managed Software Center", "/Applications/Managed Software Center.app"
            )
        )
        self.assertFalse(munki_managed.is_managed(index, "Somebody Else's App", "/x.app"))
        self.assertIn("munki 7.4.2.5903", munki_managed.describe(index))
        self.assertIn("1 error", munki_managed.describe(index))

    def test_status_comes_from_the_archive_while_the_live_report_is_rotated_away(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            archive_dir = os.path.join(root, "Archives")
            os.mkdir(archive_dir)
            archived = os.path.join(archive_dir, "ManagedInstallReport-2026-12-14-160237.plist")
            write_report(archived, MUNKI7_REPORT)
            stamp = time.time() - 3600.0
            os.utime(archived, (stamp, stamp))
            index = self.load(root, os.path.join(root, "ManagedInstallReport.plist"), archive_dir)
        self.assertEqual(index["fallback_report"], archived)
        assert index["last_run"] is not None
        self.assertEqual(index["last_run"]["client_version"], "7.4.2.5903")
        self.assertIn(munki_managed.normalize("Managed Software Center"), index["mapped_names"])


if __name__ == "__main__":
    unittest.main()
