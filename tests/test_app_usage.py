"""Tests for the disuse check. The verdict tests are pure: no osquery, no clock, no installed app.

`remeasure` is the exception, since its whole job is to ask the sources again; it runs against a
temp directory, a fixed clock, and an osquery and subprocess layer scripted per question.
"""

import datetime
import os
import tempfile
import unittest
import unittest.mock

import app_usage

# A verdict that falls through to `depended_on` stats the bundle's helper executables, so a path
# under /Applications asks the Mac running the suite - Falcon.app is a real bundle on a managed
# Mac - and any helper newer than the fixed clock turns `unknown` into `depended_on`. Nothing can
# exist under this root.
NO_APPS = "/nonexistent/Applications"


def index(**overrides):
    """A UsageIndex with the fields these tests care about; `now_epoch` is fixed, never `now`."""
    base = {
        "available": True,
        "reason": "",
        "db_path": "/dev/null",
        "threshold_days": 90,
        "coverage_days": 300,
        "unmonitored_unused": False,
        "approaching_days": 14,
        "now_epoch": 1_000_000_000,
        "record_count": 0,
        "spotlight_count": 0,
        "last_used": {},
        "live_roots": set(),
        "developer_bundle": "",
    }
    base.update(overrides)
    return base


def days_ago(index_dict, days):
    return index_dict["now_epoch"] - days * app_usage.SECONDS_PER_DAY


class BundlePartitioning(unittest.TestCase):
    """The rule that decides whether a live process means *the app* is alive."""

    def test_main_executable_counts(self):
        roots = app_usage.live_bundle_roots(["/Applications/UTC Time.app/Contents/MacOS/UTC Time"])
        self.assertEqual(roots, {"/Applications/UTC Time.app"})

    def test_bundled_login_item_counts(self):
        path = (
            "/Applications/Secretive.app/Contents/Library/LoginItems/"
            "SecretAgent.app/Contents/MacOS/SecretAgent"
        )
        # Credited to the outer bundle, not to SecretAgent: the app on disk is what gets removed.
        self.assertEqual(app_usage.live_bundle_roots([path]), {"/Applications/Secretive.app"})

    def test_vendored_tool_does_not_count(self):
        # Xcode's bundled python, invoked by some other editor, says nothing about Xcode.
        path = (
            "/Applications/Xcode.app/Contents/Developer/Library/Frameworks/"
            "Python3.framework/Versions/3.9/bin/python3.9"
        )
        self.assertEqual(app_usage.live_bundle_roots([path]), set())

    def test_app_extension_does_not_count(self):
        path = "/Applications/UTC Time.app/Contents/PlugIns/Widgets.appex/Contents/MacOS/Widgets"
        self.assertEqual(app_usage.live_bundle_roots([path]), set())

    def test_path_outside_any_bundle(self):
        self.assertEqual(app_usage.live_bundle_roots(["/usr/sbin/cfprefsd"]), set())

    def test_partition_splits_at_outermost_bundle(self):
        root, remainder = app_usage.partition_bundle(
            "/Applications/A.app/Contents/Library/LoginItems/B.app/Contents/MacOS/B"
        )
        self.assertEqual(root, "/Applications/A.app")
        self.assertTrue(remainder.startswith("Contents/Library/LoginItems/"))


class RowIndexing(unittest.TestCase):
    """osquery hands every value back as a string, including the integer this all turns on."""

    def test_bundle_id_and_path_both_key(self):
        rows = [{"bundle_id": "com.x", "app_path": "/Applications/X.app", "last_used": "500"}]
        self.assertEqual(app_usage.index_rows(rows), {"com.x": 500, "/Applications/X.app": 500})

    def test_latest_wins_for_a_repeated_key(self):
        rows = [
            {"bundle_id": "com.x", "app_path": "", "last_used": "500"},
            {"bundle_id": "com.x", "app_path": "", "last_used": "900"},
        ]
        self.assertEqual(app_usage.index_rows(rows)["com.x"], 900)

    def test_unparseable_and_zero_epochs_are_dropped_not_defaulted(self):
        # A zero would read as 1970 and condemn a perfectly current app.
        rows = [
            {"bundle_id": "a", "app_path": "", "last_used": "not-a-number"},
            {"bundle_id": "b", "app_path": "", "last_used": "0"},
            {"bundle_id": "c", "app_path": "", "last_used": None},
        ]
        indexed = app_usage.index_rows(
            # Malformed on purpose: a None where osquery promises a string column.
            rows  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
        )
        self.assertEqual(indexed, {})


class VerdictPrecedence(unittest.TestCase):
    """The order these are checked in is the whole correctness story."""

    def test_unavailable_index_is_always_unknown(self):
        self.assertEqual(
            app_usage.classify(index(available=False), "com.x", "/Applications/X.app"),
            (app_usage.VERDICT_UNKNOWN, None),
        )

    def test_recent_record_is_in_use(self):
        idx = index()
        idx["last_used"] = {"com.x": days_ago(idx, 3)}
        self.assertEqual(
            app_usage.classify(idx, "com.x", "/Applications/X.app"),
            (app_usage.VERDICT_IN_USE, 3),
        )

    def test_old_record_with_nothing_running_is_unused(self):
        idx = index()
        idx["last_used"] = {"com.x": days_ago(idx, 195)}
        verdict, idle = app_usage.classify(idx, "com.x", NO_APPS + "/X.app")
        self.assertEqual(verdict, app_usage.VERDICT_UNUSED)
        self.assertEqual(idle, 195)

    def test_live_process_outranks_a_stale_record(self):
        idx = index(live_roots={"/Applications/X.app"})
        idx["last_used"] = {"com.x": days_ago(idx, 293)}
        verdict, idle = app_usage.classify(idx, "com.x", "/Applications/X.app")
        self.assertEqual(verdict, app_usage.VERDICT_RUNNING)
        # The idle count survives, because it is the evidence the verdict overruled.
        self.assertEqual(idle, 293)

    def test_selected_developer_dir_outranks_a_stale_record(self):
        idx = index(developer_bundle="/Applications/Xcode.app")
        idx["last_used"] = {"com.apple.dt.Xcode": days_ago(idx, 174)}
        verdict, idle = app_usage.classify(idx, "com.apple.dt.Xcode", "/Applications/Xcode.app")
        self.assertEqual(verdict, app_usage.VERDICT_DEPENDED_ON)
        self.assertEqual(idle, 174)

    def test_running_beats_depended_on_when_both_apply(self):
        idx = index(
            live_roots={"/Applications/Xcode.app"}, developer_bundle="/Applications/Xcode.app"
        )
        idx["last_used"] = {"com.apple.dt.Xcode": days_ago(idx, 174)}
        verdict, _ = app_usage.classify(idx, "com.apple.dt.Xcode", "/Applications/Xcode.app")
        self.assertEqual(verdict, app_usage.VERDICT_RUNNING)

    def test_no_record_is_unknown_by_default(self):
        # Silence is not evidence: a background agent never reaches the window server.
        self.assertEqual(
            app_usage.classify(index(), "com.crowdstrike.falcon", NO_APPS + "/Falcon.app"),
            (app_usage.VERDICT_UNKNOWN, None),
        )

    def test_no_record_is_unused_only_when_asked(self):
        self.assertEqual(
            app_usage.classify(index(unmonitored_unused=True), "com.x", NO_APPS + "/Nope.app"),
            (app_usage.VERDICT_UNUSED, None),
        )

    def test_threshold_boundary_is_inclusive(self):
        idx = index(threshold_days=90)
        idx["last_used"] = {"com.x": days_ago(idx, 90)}
        verdict, _ = app_usage.classify(idx, "com.x", "/Applications/X.app")
        self.assertEqual(verdict, app_usage.VERDICT_IN_USE)


class Describe(unittest.TestCase):
    def test_off_says_nothing_is_named_for_removal(self):
        line = app_usage.describe(index(available=False, reason="no database"))[0]
        self.assertIn("OFF", line)
        self.assertIn("nothing is named for removal", line)

    def test_on_reports_the_threshold(self):
        self.assertIn("90 day", app_usage.describe(index())[0])


if __name__ == "__main__":
    unittest.main()


class TwoDatedSources(unittest.TestCase):
    """Munki keys by bundle id and path; Spotlight keys by path only."""

    def test_fresher_path_date_beats_a_stale_bundle_id_record(self):
        # The bug this pins: an `or` chain took the bundle-id record whenever it existed, so a
        # fresher Spotlight date on the path was never consulted.
        idx = index()
        idx["last_used"] = {
            "com.sindresorhus.UTC-Time": days_ago(idx, 293),  # munki's stale record
            "/Applications/UTC Time.app": days_ago(idx, 3),  # Spotlight's launch date
        }
        verdict, idle = app_usage.classify(
            idx, "com.sindresorhus.UTC-Time", "/Applications/UTC Time.app"
        )
        self.assertEqual(verdict, app_usage.VERDICT_IN_USE)
        self.assertEqual(idle, 3)

    def test_a_stale_path_date_does_not_shadow_a_fresh_bundle_record(self):
        idx = index()
        idx["last_used"] = {
            "com.x": days_ago(idx, 2),
            "/Applications/X.app": days_ago(idx, 400),
        }
        verdict, idle = app_usage.classify(idx, "com.x", "/Applications/X.app")
        self.assertEqual(verdict, app_usage.VERDICT_IN_USE)
        self.assertEqual(idle, 2)

    def test_absent_from_both_is_still_unknown(self):
        self.assertEqual(
            app_usage.classify(index(), "com.absent", NO_APPS + "/Absent.app"),
            (app_usage.VERDICT_UNKNOWN, None),
        )


class ApproachingTheThreshold(unittest.TestCase):
    """A light going red should be foreseeable, so warn before the verdict changes."""

    def test_warns_inside_the_window(self):
        idx = index(threshold_days=90)
        self.assertEqual(app_usage.days_until_unused(idx, app_usage.VERDICT_IN_USE, 85), 5)

    def test_silent_outside_the_window(self):
        idx = index(threshold_days=90)
        self.assertIsNone(app_usage.days_until_unused(idx, app_usage.VERDICT_IN_USE, 60))

    def test_boundary_day_still_warns(self):
        idx = index(threshold_days=90, approaching_days=14)
        self.assertEqual(app_usage.days_until_unused(idx, app_usage.VERDICT_IN_USE, 76), 14)

    def test_already_over_is_not_approaching(self):
        # It has crossed; the removal list owns it now.
        idx = index(threshold_days=90)
        self.assertIsNone(app_usage.days_until_unused(idx, app_usage.VERDICT_UNUSED, 195))

    def test_verdicts_held_by_something_other_than_a_date_are_not_on_the_clock(self):
        # Liveness and the toolchain check do not expire on a date, so a countdown would lie.
        idx = index(threshold_days=90)
        for verdict in (
            app_usage.VERDICT_RUNNING,
            app_usage.VERDICT_DEPENDED_ON,
            app_usage.VERDICT_UNKNOWN,
        ):
            self.assertIsNone(app_usage.days_until_unused(idx, verdict, 85), verdict)

    def test_zero_window_disables_the_warning(self):
        idx = index(threshold_days=90, approaching_days=0)
        self.assertIsNone(app_usage.days_until_unused(idx, app_usage.VERDICT_IN_USE, 85))
        # Except the day it actually lands, which is still a real answer.
        self.assertEqual(app_usage.days_until_unused(idx, app_usage.VERDICT_IN_USE, 90), 0)


class MeasuredAgainForARecheck(unittest.TestCase):
    """`remeasure`: the light's chain on a fresh index, for apps somebody may have just opened.

    The machine is answered per question: osquery by which table the statement reads, the
    subprocesses by which binary is run. Anything else asked fails the test, and so does the
    Spotlight table, which the bare osqueryi a re-check spawns does not have.
    """

    NOW = datetime.datetime(2026, 10, 22, tzinfo=datetime.timezone.utc)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = scratch.name
        self.database = os.path.join(self.root, "application_usage.sqlite")
        open(self.database, "w").close()
        # Fixture bundles, so the helper-atime probe reads nothing on the Mac running the suite.
        self.app = os.path.join(self.root, "Mactracker.app")
        os.makedirs(self.app)
        self.config = {"autopkg": {"usage": {"db_path": self.database}}}
        self.records = {"com.example.Old": 300, "com.mactrackerapp.Mactracker": 100}
        self.processes = []
        self.spotlight = {}
        self.asked = []

    def epoch(self, days):
        return int(self.NOW.timestamp()) - int(days * app_usage.SECONDS_PER_DAY)

    def answer_query(self, session, osqueryi, statement, *arguments, **keywords):
        del session, osqueryi, arguments, keywords
        if app_usage.ATC_TABLE in statement:
            self.asked.append("usage")
            return [
                {"bundle_id": bundle_id, "app_path": "", "last_used": str(self.epoch(days))}
                for bundle_id, days in self.records.items()
            ], None
        if "FROM processes" in statement:
            self.asked.append("processes")
            return [{"path": path} for path in self.processes], None
        raise AssertionError("unscripted osquery statement: " + statement)

    def answer_subprocess(self, argv, *arguments, **keywords):
        del arguments, keywords
        if argv[0] == app_usage.XCODE_SELECT:
            return 0, "/Library/Developer/CommandLineTools\n", ""
        if argv[0] == app_usage.MDLS:
            self.asked.append("mdls " + argv[-1])
            return 0, self.spotlight.get(argv[-1], app_usage.MDLS_NULL), ""
        raise AssertionError("unscripted subprocess: " + " ".join(argv))

    def remeasure(self):
        with (
            unittest.mock.patch.object(
                app_usage.osquery_client, "query_or_spawn", self.answer_query
            ),
            unittest.mock.patch.object(app_usage.dtcommon, "run", self.answer_subprocess),
            unittest.mock.patch.object(app_usage.dtcommon, "utc_now", lambda: self.NOW),
            unittest.mock.patch.object(
                app_usage.dependencies, "verify_dependency", lambda *_: (True, "fixture")
            ),
        ):
            return app_usage.remeasure(self.config, [("com.mactrackerapp.Mactracker", self.app)])

    def test_an_app_opened_since_the_light_ran_reads_in_use(self):
        self.records["com.mactrackerapp.Mactracker"] = 0
        self.assertEqual(self.remeasure(), ({self.app: (app_usage.VERDICT_IN_USE, 0)}, ""))

    def test_an_app_still_open_reads_running_on_its_old_record(self):
        self.processes = [self.app + "/Contents/MacOS/Mactracker"]
        self.assertEqual(self.remeasure(), ({self.app: (app_usage.VERDICT_RUNNING, 100)}, ""))

    def test_a_spotlight_launch_alone_is_enough(self):
        self.spotlight[self.app] = self.NOW.strftime(app_usage.MDLS_DATE_FORMAT) + " +0000"
        self.assertEqual(self.remeasure(), ({self.app: (app_usage.VERDICT_IN_USE, 0)}, ""))

    def test_an_app_nobody_opened_still_reads_unused(self):
        self.assertEqual(self.remeasure(), ({self.app: (app_usage.VERDICT_UNUSED, 100)}, ""))
        # Every source the light reads was read again, and Spotlight per app rather than through
        # a table the re-check's osqueryi would not have.
        self.assertEqual(self.asked, ["usage", "processes", "mdls " + self.app])

    def test_a_source_that_cannot_be_read_is_said_rather_than_guessed(self):
        os.unlink(self.database)
        measured, reason = self.remeasure()
        self.assertEqual(measured, {})
        self.assertIn("usage could not be measured (munki usage database not present", reason)
        self.assertEqual(self.asked, [])

    def test_nothing_asked_about_measures_nothing(self):
        with unittest.mock.patch.object(app_usage, "load_usage", side_effect=AssertionError):
            self.assertEqual(app_usage.remeasure(self.config, []), ({}, ""))
