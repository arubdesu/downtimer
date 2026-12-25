"""T8: what a light costs, recorded per light and stage, the watchdog, footprint.json's windows
and periods, the flaky notice, and the measuring runner's refusal of the live support folder.

The watchdog test runs a real child, this interpreter spinning, because what it guards is a real
process being stopped before it is reaped; every other test scripts its processes.
"""

import contextlib
import datetime
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, Optional, Tuple

import categories
import child_usage
import cli_tools
import downtimer
import dtcommon
import footprint
import footprint_store
import recheck_scenes
import resolutions
import self_updaters
import transfer_bytes
import typed_fixtures

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import footprint_run  # noqa: E402  pylint: disable=wrong-import-position

NO_LIMITS: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
NOW = datetime.datetime(2026, 12, 17, 12, 0, tzinfo=datetime.timezone.utc)


@contextlib.contextmanager
def recording(
    measure: bool = False,
    limits: child_usage.Limits = NO_LIMITS,
    denylist: Optional[Dict[str, Dict[str, str]]] = None,
    light: str = "apple",
) -> Generator[List[Dict[str, Any]], None, None]:
    """A recording open for the block; the closed run row lands in the yielded list."""
    rows: List[Dict[str, Any]] = []
    footprint.begin(light, measure, limits, denylist)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            yield rows
    finally:
        row = footprint.end()
        if row is not None:
            rows.append(row)


def grouped(fake: Any) -> Any:
    """`fake`, a `subprocess.run` stand-in, as `dtcommon.run_grouped`: the one place `run` starts
    an unmeasured child."""
    # A lambda adapting run_grouped's positional arguments to subprocess.run's keywords.
    return lambda command, cwd, environment, stdin_bytes, timeout: fake(
        list(command), timeout=timeout
    )


def completed(argv: List[str], stdout: str = "", stderr: str = "", code: int = 0) -> Any:
    return subprocess.CompletedProcess(argv, code, stdout.encode(), stderr.encode())


class NetworkBytes(unittest.TestCase):
    """Rule 2: a transfer nothing counted is None and named, never 0."""

    def test_a_light_whose_transfers_nothing_counted_records_none_not_zero(self) -> None:
        def fake_run(argv: List[str], **_: Any) -> Any:
            return completed(argv, "abc123\trefs/heads/main\n")

        with (
            recording() as rows,
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(fake_run)),
        ):
            dtcommon.run(["/usr/bin/git", "-C", "/repo", "ls-remote", "origin", "main"])
            dtcommon.run(["/usr/sbin/softwareupdate", "--list"])
        (row,) = rows
        self.assertIsNone(row["network_bytes"])
        self.assertEqual(row["network_unmeasured"], {"git": 1, "softwareupdate": 1})

    def test_curl_reports_its_bytes_without_changing_what_the_caller_reads(self) -> None:
        seen: List[List[str]] = []

        def fake_run(argv: List[str], **_: Any) -> Any:
            seen.append(argv)
            return completed(argv, "{}", "\n" + transfer_bytes.SIZE_MARKER + "336214\n")

        with (
            recording() as rows,
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(fake_run)),
        ):
            code, stdout, stderr = dtcommon.run(
                ["/usr/bin/curl", "-sfL", "https://sofafeed.macadmins.io/v1/feed.json"]
            )
            dtcommon.run(["/usr/sbin/softwareupdate", "--list"])
        self.assertEqual((code, stdout, stderr), (0, "{}", ""))
        self.assertIn("--write-out", seen[0])
        (row,) = rows
        self.assertEqual(row["network_bytes"], 336214)
        self.assertEqual(row["network_by_source"], {"sofafeed.macadmins.io": 336214})
        self.assertEqual(row["network_unmeasured"], {"softwareupdate": 1})

    def test_a_curl_that_stated_no_size_is_not_measured(self) -> None:
        def fake_run(argv: List[str], **_: Any) -> Any:
            raise subprocess.TimeoutExpired(argv, 30)

        with (
            recording() as rows,
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(fake_run)),
        ):
            code, _, _ = dtcommon.run(["/usr/bin/curl", "-sfL", "https://example.com/feed"])
        self.assertEqual(code, 124)
        self.assertIsNone(rows[0]["network_bytes"])
        self.assertEqual(rows[0]["network_unmeasured"], {"example.com": 1})

    def test_an_existing_write_out_keeps_its_own_output(self) -> None:
        argv, sizing = transfer_bytes.instrument(
            ["/usr/bin/curl", "-sL", "--write-out", "\n%{http_code}", "-K", "-"]
        )
        self.assertTrue(sizing)
        self.assertEqual(argv.count("--write-out"), 1)
        self.assertTrue(argv[3].startswith("\n%{http_code}%{stderr}"))
        self.assertEqual(transfer_bytes.instrument(["/usr/bin/git", "status"])[1], False)

    def test_autopkg_bytes_from_its_report_and_receipt(self) -> None:
        folder = tempfile.mkdtemp(prefix="downtimer-footprint-bytes-")
        self.addCleanup(shutil.rmtree, folder)
        download = os.path.join(folder, "App.dmg")
        with open(download, "wb") as handle:
            handle.truncate(4096)
        report = {
            "summary_results": {
                "url_downloader_summary_result": {"data_rows": [{"download_path": download}]}
            }
        }
        self.assertEqual(transfer_bytes.report_download_bytes(report), 4096)
        self.assertEqual(transfer_bytes.report_download_bytes({"summary_results": {}}), 0)
        gone = {
            "summary_results": {
                "url_downloader_summary_result": {"data_rows": [{"download_path": "/gone.dmg"}]}
            }
        }
        self.assertIsNone(transfer_bytes.report_download_bytes(gone))
        receipt = os.path.join(folder, "Tool-receipt.plist")
        for changed, expected in ((False, 0), (True, 4096)):
            with open(receipt, "wb") as handle:
                plistlib.dump(
                    [{"Processor": "URLDownloader", "Output": {"download_changed": changed,
                                                              "pathname": download}}],
                    handle,
                )  # fmt: skip
            self.assertEqual(transfer_bytes.receipt_download_bytes(receipt), expected)
        self.assertIsNone(transfer_bytes.receipt_download_bytes(""))


class StagesAndTotals(unittest.TestCase):
    def test_a_stage_records_its_counters_and_an_unknown_mark_its_seconds_only(self) -> None:
        with recording() as rows:
            mark = dtcommon.stage_mark()
            sum(range(200000))
            mark = dtcommon.log_stage("apple: signals", mark)
            dtcommon.log_stage("apple: unmarked", 123.0)
        stages = {stage["stage"]: stage for stage in rows[0]["stages"]}
        self.assertIsNotNone(stages["apple: signals"]["cpu_seconds_daemon"])
        self.assertIsNone(stages["apple: unmarked"]["cpu_seconds_daemon"])
        self.assertIsNone(rows[0]["energy_joules_children"], "children were not measured")
        self.assertIsNone(rows[0]["disk_read_bytes_children"])

    def test_overlapping_stages_are_marked(self) -> None:
        with recording() as rows:
            first = dtcommon.stage_mark()
            second = dtcommon.stage_mark()
            dtcommon.log_stage("autopkg: recipe checks", first)
            dtcommon.log_stage("autopkg: cli asks", second)
        self.assertTrue(all(stage["overlapped"] for stage in rows[0]["stages"]))

    def test_nothing_is_recorded_outside_a_light(self) -> None:
        footprint.note_unmeasured("git")
        self.assertIsNone(footprint.end())


class Watchdog(unittest.TestCase):
    """A measured child over a limit is stopped, kept out, and the light still finishes."""

    SPIN = [sys.executable, "-c", "while True: pass"]

    def test_an_over_limit_child_is_stopped_and_kept_out(self) -> None:
        limits: child_usage.Limits = {"cpu_seconds": 0.3, "memory_bytes": 0, "wall_seconds": 20}
        with recording(measure=True, limits=limits) as rows:
            code, _, stderr = dtcommon.run(self.SPIN, timeout=30)
        self.assertEqual(code, 124, "a stop reads as a timeout to every caller")
        self.assertIn("stopped by the footprint watchdog", stderr)
        (row,) = rows
        member = footprint.member_key(self.SPIN)
        self.assertEqual([stop["member"] for stop in row["watchdog_stops"]], [member])
        self.assertIn(member, row["denylist"])

        def refuse(*_: Any, **__: Any) -> Any:
            raise AssertionError("a kept-out child was started")

        with (
            recording(measure=True, limits=limits, denylist=row["denylist"]),
            unittest.mock.patch.object(subprocess, "Popen", refuse),
        ):
            code, _, stderr = dtcommon.run(self.SPIN, timeout=30)
        self.assertEqual(code, 124)
        self.assertIn("kept out by the footprint watchdog", stderr)

    def test_the_light_finishes_and_records_the_stop(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-footprint-watchdog-")
        self.addCleanup(shutil.rmtree, support)
        status_path = os.path.join(support, "status.json")
        config: Dict[str, Any] = {
            "status_path": status_path,
            "measure_children": True,
            "footprint": {
                "watchdog_cpu_seconds": 0.3,
                "watchdog_memory_mb": 0,
                "watchdog_wall_seconds": 20,
            },
        }

        def spinning_light(light_key: str, *_: Any) -> dtcommon.Light:
            code, _output, error = dtcommon.run(self.SPIN, timeout=30)
            return dtcommon.make_light(light_key, "Apple", True, "current", [error])

        with (
            unittest.mock.patch.object(downtimer, "run_one_check", spinning_light),
            unittest.mock.patch.object(downtimer.dtconfig, "record_check_mode", lambda _: ""),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            (light,) = list(downtimer.iter_checks(config, ["apple"], False))
        self.assertTrue(light["passed"])
        self.assertIn("footprint watchdog stopped", "\n".join(light["details"]))
        with open(os.path.join(support, footprint_store.FILENAME)) as handle:
            record = json.load(handle)
        (run,) = record["lights"]["apple"]["runs"]
        self.assertEqual(len(run["watchdog_stops"]), 1)
        self.assertIn(footprint.member_key(self.SPIN), record["watchdog"])

    def test_measuring_is_off_by_default(self) -> None:
        self.assertFalse(footprint_store.measuring_children({}))
        self.assertTrue(footprint_store.measuring_children({"measure_children": True}))
        limits: child_usage.Limits = {"cpu_seconds": 600, "memory_bytes": 1, "wall_seconds": 1800}
        with recording(limits=limits) as _:
            self.assertEqual(
                footprint.child_plan(self.SPIN),
                ({"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 1800}, False, ""),
                "unmeasured, the watchdog keeps only its wall-time limit",
            )
        self.assertEqual(footprint.child_plan(self.SPIN), (None, False, ""), "outside a light")

    def test_a_hung_child_is_stopped_without_per_child_measuring(self) -> None:
        """The operator's rule: what hangs is stopped even when nothing is being recorded."""
        limits: child_usage.Limits = {"cpu_seconds": 0.1, "memory_bytes": 1, "wall_seconds": 0.5}
        with recording(limits=limits) as rows:
            code, _, stderr = dtcommon.run(self.SPIN, timeout=30)
            quick = dtcommon.run([sys.executable, "-c", "print('ok')"], timeout=30)
        self.assertEqual(code, 124, "a stop reads as a timeout to every caller")
        self.assertIn("stopped by the footprint watchdog: alive", stderr)
        self.assertEqual(quick[:2], (0, "ok\n"), "a child inside the limit runs as before")
        (row,) = rows
        member = footprint.member_key(self.SPIN)
        self.assertEqual([stop["member"] for stop in row["watchdog_stops"]], [member])
        self.assertFalse(row["children_measured"])

        def refuse(*_: Any, **__: Any) -> Any:
            raise AssertionError("a kept-out child was started")

        with (
            recording(limits=limits, denylist=row["denylist"]),
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(refuse)),
        ):
            code, _, stderr = dtcommon.run(self.SPIN, timeout=30)
        self.assertEqual(code, 124)
        self.assertIn("kept out by the footprint watchdog", stderr)

    def test_the_callers_shorter_timeout_is_still_a_timeout_not_a_stop(self) -> None:
        seen: List[float] = []

        def fake_run(argv: List[str], timeout: float, **_: Any) -> Any:
            seen.append(timeout)
            raise subprocess.TimeoutExpired(argv, timeout)

        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 1800}
        with (
            recording(limits=limits) as rows,
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(fake_run)),
        ):
            code, _, stderr = dtcommon.run(["/usr/bin/true"], timeout=120)
        self.assertEqual((code, seen), (124, [120]))
        self.assertIn("timed out after 120s", stderr)
        self.assertEqual(rows[0]["watchdog_stops"], [])

    def test_every_light_reads_the_watchdogs_denylist(self) -> None:
        held = {"until_utc": "2999-01-01T00:00:00Z", "reason": "alive 1801s"}
        config: Dict[str, Any] = {"status_path": "/nonexistent/status.json"}
        with (
            unittest.mock.patch.object(
                footprint_store, "watchdog_denylist", lambda *_: {"git -C /r log": held}
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            downtimer.begin_footprint("git", config, "/nonexistent/status.json", NOW)
            plan = footprint.child_plan(["/usr/bin/git", "-C", "/r", "log"])
            footprint.end()
        self.assertIn("kept out by the footprint watchdog", plan[2])


def run_row(started: str, network: Optional[int] = 1000, **extra: Any) -> Dict[str, Any]:
    row: Dict[str, Any] = {
        "started_utc": started,
        "seconds": 10.0,
        "cpu_seconds_daemon": 1.0,
        "cpu_seconds_children": 2.0,
        "energy_joules_daemon": 0.5,
        "energy_joules_children": None,
        "network_bytes": network,
        "peak_memory_bytes_daemon": 100,
        "stages": [{"stage": "apple: signals", "seconds": 1.0}],
        "retries": {},
        "answered": [],
        "denylist": {},
    }
    row.update(extra)
    return row


class TheRecord(unittest.TestCase):
    """50 runs, 15 months of days, and periods summed at read time with unknown kept unknown."""

    def test_fifty_runs_and_fifteen_months_of_days_are_kept(self) -> None:
        document = footprint_store.load("/nonexistent/footprint.json")
        start = NOW - datetime.timedelta(days=500)
        for day in range(501):
            moment = start + datetime.timedelta(days=day)
            footprint_store.merge(document, "apple", run_row(footprint_store.stamp(moment)), moment)
        record = document["lights"]["apple"]
        self.assertEqual(len(record["runs"]), footprint_store.RUNS_KEPT)
        self.assertEqual(len(record["daily"]), footprint_store.DAILY_KEPT_DAYS)
        self.assertEqual(record["daily"][-1]["date"], "2026-12-17")
        self.assertNotIn("stages", record["runs"][-1], "stage rows are kept for the last run")
        self.assertEqual(record["last_stages"][0]["stage"], "apple: signals")

    def test_periods_sum_the_days_and_unknown_stays_unknown(self) -> None:
        document = footprint_store.load("/nonexistent/footprint.json")
        for hours_ago, network in ((1, 1000), (2, None), (30, 4000), (24 * 40, 9000)):
            moment = NOW - datetime.timedelta(hours=hours_ago)
            row = run_row(footprint_store.stamp(moment), network)
            footprint_store.merge(document, "apple", row, moment)
        periods = footprint_store.all_periods(document, "apple", NOW.date())
        self.assertEqual(set(periods), set(footprint_store.PERIODS))
        self.assertEqual(periods["48h"]["runs"], 3)
        self.assertEqual(periods["48h"]["network_bytes"], 5000)
        self.assertEqual(periods["48h"]["not_measured"]["network_bytes"], 1)
        self.assertEqual(periods["45d"]["network_bytes"], 14000)
        self.assertEqual(periods["45d"]["cpu_seconds_children"], 8.0)
        self.assertIsNone(periods["1y"]["energy_joules_children"], "never measured is not 0")
        day = footprint_store.recent_totals(document, "apple", 24, NOW)
        self.assertEqual((day["runs"], day["network_bytes"]), (2, 1000))
        empty = footprint_store.recent_totals(document, "git", 24, NOW)
        self.assertIsNone(empty["network_bytes"])

    def test_it_is_written_atomically_and_read_back(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-footprint-record-")
        self.addCleanup(shutil.rmtree, support)
        status_path = os.path.join(support, "status.json")
        with contextlib.redirect_stdout(io.StringIO()):
            notices, error = footprint_store.record_run(
                status_path, "git", run_row(footprint_store.stamp(NOW), None), NOW
            )
        self.assertEqual((notices, error), ([], ""))
        record = footprint_store.load(footprint_store.footprint_path(status_path))
        self.assertEqual(record["schema"], footprint_store.SCHEMA)
        self.assertIsNone(record["lights"]["git"]["runs"][0]["network_bytes"])
        self.assertEqual(
            sorted(os.listdir(support)), [footprint_store.FILENAME, "status.json.lock"]
        )


def flaky_document(entries: List[Dict[str, Any]], answered: str = "") -> Dict[str, Any]:
    """A light whose runs are an hour apart, newest last, each with its retry entry or none."""
    runs = []
    for index, entry in enumerate(entries):
        started = NOW - datetime.timedelta(hours=len(entries) - index)
        runs.append(
            {
                "started_utc": footprint_store.stamp(started),
                "retries": {"sofa-feed": entry} if entry else {},
            }
        )
    results = {"sofa-feed": answered} if answered else {}
    return {"lights": {"apple": {"runs": runs, "last_result_utc": results}}}


TIMED_OUT = {"attempts": 2, "failures": 1, "gave_up": False, "kind": "timed out"}
GAVE_UP = {"attempts": 6, "failures": 6, "gave_up": True, "kind": "timed out"}


class TheFlakyRule(unittest.TestCase):
    """3 failures in the last 8 runs, or a give-up within 24 hours; a starting point to tune."""

    def notices(self, document: Dict[str, Any]) -> List[str]:
        return [notice["text"] for notice in footprint_store.flaky_notices(document, "apple", NOW)]

    def test_three_failed_runs_of_the_last_eight_is_flaky(self) -> None:
        entries: List[Dict[str, Any]] = [{}] * 5 + [TIMED_OUT] * 3
        self.assertEqual(
            self.notices(flaky_document(entries, "2026-12-16T22:00:00Z")),
            ["SOFA feed: timed out in 3 of the last 8 runs, result from 14 hours ago"],
        )

    def test_two_failed_runs_is_not(self) -> None:
        self.assertEqual(self.notices(flaky_document([{}] * 6 + [TIMED_OUT] * 2)), [])

    def test_failures_older_than_the_last_eight_runs_do_not_count(self) -> None:
        self.assertEqual(self.notices(flaky_document([TIMED_OUT] * 3 + [{}] * 8)), [])

    def test_one_give_up_within_a_day_is_flaky_and_one_older_is_not(self) -> None:
        recent = self.notices(flaky_document([{}] * 7 + [GAVE_UP]))
        self.assertEqual(
            recent, ["SOFA feed: gave up in the last 24 hours (timed out), no result in the record"]
        )
        self.assertEqual(self.notices(flaky_document([GAVE_UP] + [{}] * 25)), [])

    def test_the_thresholds_are_reviews_answer(self) -> None:
        self.assertEqual(
            (
                footprint_store.FLAKY_FAILED_RUNS,
                footprint_store.FLAKY_WINDOW_RUNS,
                footprint_store.FLAKY_GIVE_UP_HOURS,
            ),
            (3, 8, 24),
        )

    def test_the_retry_record_counts_failures_and_resignations(self) -> None:
        attempts = iter([(None, "curl 28 for https://sofa: timed out"), ("feed", None)])
        policy = {"attempts_per_set": 3, "sets": 1, "initial_backoff_seconds": 0}
        with recording() as rows:
            dtcommon.retry_with_backoff("sofa-feed", lambda: next(attempts), policy)
            dtcommon.retry_with_backoff("itunes-lookup", lambda: ("ok", None), policy)
        self.assertEqual(
            rows[0]["retries"],
            {"sofa-feed": {"attempts": 2, "failures": 1, "gave_up": False, "kind": "timed out"}},
        )
        self.assertEqual(rows[0]["answered"], ["itunes-lookup", "sofa-feed"])


class TheMeasuringRunner(unittest.TestCase):
    """It refuses to write the live support folder or the operator's logs."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-footprint-runner-")
        self.addCleanup(shutil.rmtree, self.root)
        self.live = os.path.join(self.root, "Application Support", "Downtimer")
        self.live_logs = os.path.join(self.root, "Logs", "Downtimer")
        os.makedirs(self.live)

    def refusal(self, copy: str, logs: str = "") -> str:
        logs = logs or os.path.join(self.root, "work", "logs")
        return footprint_run.refuse_live(copy, logs, self.live, self.live_logs)

    def test_the_live_folder_or_anything_inside_it_is_refused(self) -> None:
        self.assertIn("live support folder", self.refusal(self.live))
        self.assertIn("live support folder", self.refusal(os.path.join(self.live, "copy")))
        self.assertIn("live support folder", self.refusal(os.path.dirname(self.live)))
        linked = os.path.join(self.root, "link")
        os.symlink(self.live, linked)
        self.assertIn("live support folder", self.refusal(linked))
        self.assertIn(
            "would be written in",
            self.refusal(os.path.join(self.root, "work", "support"), self.live_logs),
        )
        self.assertEqual(self.refusal(os.path.join(self.root, "work", "support")), "")

    def test_main_stops_before_copying_anything(self) -> None:
        work = os.path.join(self.live, "scratch")
        with (
            unittest.mock.patch.object(footprint_run, "LIVE_SUPPORT_DIR", self.live),
            unittest.mock.patch.object(footprint_run, "copy_support") as copy,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            code = footprint_run.main(["footprint_run.py", "--work-dir", work])
        self.assertEqual(code, footprint_run.EXIT_LIVE_TARGET)
        copy.assert_not_called()

    def test_each_light_runs_against_the_copy_with_its_cache_and_logs_moved(self) -> None:
        command = footprint_run.light_command("thirdparty", "/tmp/x/support", "/py")
        self.assertEqual(command[:4], [footprint_run.TIME, "-l", footprint_run.TASKPOLICY, "-b"])
        for flag in ("--relocate-cache", "--measure-children", "--no-splay"):
            self.assertIn(flag, command)
        self.assertEqual(command[command.index("--status") + 1], "/tmp/x/support/status.json")

    def test_time_output_is_read(self) -> None:
        figures = footprint_run.parse_time(
            "       12.34 real         5.67 user         1.23 sys\n"
            "           345678912  maximum resident set size\n"
            "           123456789  peak memory footprint\n"
        )
        self.assertEqual((figures["real"], figures["user"], figures["sys"]), (12.34, 5.67, 1.23))
        self.assertEqual(figures["max_rss_bytes"], 345678912)
        self.assertEqual(figures["peak_footprint_bytes"], 123456789)


class FollowUpsFromTheFirstRun(unittest.TestCase):
    """What the operator's 2026-12-17 measuring run showed, each pinned."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-footprint-followups-")
        self.addCleanup(shutil.rmtree, self.root)

    def test_a_git_light_with_no_live_ask_is_not_measured_never_zero(self) -> None:
        """The run read `0 (not counted: none)`: every tip came from the cache, so nothing named
        git, and 0 claimed a measurement of bytes git moves, which nothing counts."""
        with recording(light="git") as rows:
            pass
        self.assertIsNone(rows[0]["network_bytes"])
        self.assertEqual(rows[0]["network_unmeasured"], {"git": 0})

        def fake_run(argv: List[str], **_: Any) -> Any:
            return completed(argv, "abc\trefs/heads/main\n")

        with (
            recording(light="git") as rows,
            unittest.mock.patch.object(dtcommon, "run_grouped", grouped(fake_run)),
        ):
            dtcommon.run(["/usr/bin/git", "-C", "/repo", "ls-remote", "origin", "main"])
        self.assertEqual(rows[0]["network_unmeasured"], {"git": 1}, "one live ask, counted")
        self.assertEqual(
            footprint_run.network_cell({"network_bytes": None, "network_unmeasured": {"git": 0}}),
            "not measured (not counted: git (0 asks))",
        )
        self.assertEqual(
            footprint_run.network_cell({"network_bytes": 0, "network_unmeasured": {}}),
            "0 (every transfer counted)",
        )

    def receipt(self, folder: str, name: str, steps: List[Dict[str, Any]]) -> str:
        receipts = os.path.join(folder, "receipts")
        os.makedirs(receipts, exist_ok=True)
        path = os.path.join(receipts, name)
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        return path

    def download(self, folder: str, name: str, size: int) -> str:
        downloads = os.path.join(folder, "downloads")
        os.makedirs(downloads, exist_ok=True)
        path = os.path.join(downloads, name)
        with open(path, "wb") as handle:
            handle.truncate(size)
        return path

    def test_an_autopkg_3_receipt_counts_unchanged_as_zero_and_a_download_as_its_size(self) -> None:
        """autopkg writes only truthy outputs into a receipt, so an unchanged download has no
        `download_changed` key: v1 read that as no download step and counted nothing."""
        folder = os.path.join(self.root, "com.github.homebysix.download.AWSCLI")
        package = self.download(folder, "AWSCLIV2.pkg", 4096)
        unchanged = self.receipt(
            folder,
            "unchanged.plist",
            [
                {"Recipe input": {"CACHE_DIR": self.root}},
                {"Processor": "URLDownloader", "Output": {"pathname": package, "file_size": 4096}},
                {"Processor": "EndOfCheckPhase", "Output": {}},
            ],
        )
        self.assertEqual(transfer_bytes.receipt_download_bytes(unchanged), 0)
        summary = {"summary_text": "new", "data": {"download_path": package}}
        downloaded = self.receipt(
            folder,
            "downloaded.plist",
            [
                {
                    "Processor": "URLDownloaderPython",
                    "Output": {
                        "pathname": package,
                        "download_changed": True,
                        "url_downloader_summary_result": summary,
                    },
                }
            ],
        )
        self.assertEqual(transfer_bytes.receipt_download_bytes(downloaded), 4096)
        pruned = self.receipt(
            folder,
            "pruned.plist",
            [
                {
                    "Processor": "URLDownloader",
                    "Output": {
                        "pathname": "/gone/Zed.dmg",
                        "file_size": 96082832,
                        "url_downloader_summary_result": {"data": {"download_path": "/gone"}},
                    },
                }
            ],
        )
        self.assertEqual(transfer_bytes.receipt_download_bytes(pruned), 96082832)
        failed = self.receipt(folder, "failed.plist", [{"RecipeError": "no bearer token"}])
        self.assertIsNone(transfer_bytes.receipt_download_bytes(failed), "no download step ran")

    def test_a_pinned_cli_ask_reads_the_receipt_its_identifier_wrote(self) -> None:
        """A pinned ask runs `com.github.homebysix.download.AWSCLI`, whose receipt is named
        `com.github.homebysix.download-receipt-…`: v1 looked for `AWSCLI-receipt-…`."""
        cache = os.path.join(self.root, "cache")
        identifier = "com.github.homebysix.download.AWSCLI"
        folder = os.path.join(cache, identifier)
        package = self.download(folder, "AWSCLIV2.pkg", 8192)
        tool = typed_fixtures.cli_tool(
            name="aws",
            path="/usr/local/bin/aws",
            version="2.33.20",
            recipe="AWSCLI",
            recipe_types=["download"],
        )
        tool["download_identifier"] = identifier
        written: List[str] = []

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            if argv[:2] != ["/usr/local/bin/autopkg", "run"]:
                raise AssertionError("unexpected program: {}".format(argv))
            name = "com.github.homebysix.download-receipt-{}.plist".format(
                time.strftime("%Y%m%d-%H%M%S")
            )
            summary = {"data": {"download_path": package}}
            written.append(
                self.receipt(
                    folder,
                    name,
                    [
                        {
                            "Processor": "URLDownloader",
                            "Output": {
                                "pathname": package,
                                "url_downloader_summary_result": summary,
                            },
                        }
                    ],
                )
            )
            return 0, "Version: 2.44.2\n", ""

        with recording(light="thirdparty") as rows, unittest.mock.patch.object(dtcommon, "log"):
            cli_tools.check_upstream([tool], "/usr/local/bin/autopkg", cache, runner)
        self.assertEqual(len(written), 1)
        self.assertEqual(rows[0]["network_by_source"], {"autopkg": 8192})
        self.assertEqual(rows[0]["network_unmeasured"], {})

    def test_a_rows_flaky_notice_follows_the_source_its_verdict_rests_on(self) -> None:
        sofa = {"source": "sofa-feed", "text": "SOFA feed: timed out", "kept_result_utc": ""}
        recipe = {
            "source": "autopkg-local.install.MunkiAdmin",
            "text": "MunkiAdmin recipe check: timed out",
            "kept_result_utc": "",
        }
        status = {
            "lights": [
                {"key": "apple", "notices": [sofa]},
                {"key": "thirdparty", "notices": [recipe]},
            ]
        }
        apple_row: Dict[str, Any] = {"category": "apple-updates", "light": "apple", "items": []}
        store_row: Dict[str, Any] = {"category": "mac-app-store", "light": "apple", "items": []}
        failed_row: Dict[str, Any] = {
            "category": "autopkg-checks",
            "light": "thirdparty",
            "items": [{"name": "MunkiAdmin", "source": "autopkg-local.install.MunkiAdmin"}],
        }
        other_row: Dict[str, Any] = {
            "category": "autopkg-checks",
            "light": "thirdparty",
            "items": [{"name": "Orion", "source": "autopkg-local.install.Orion"}],
            "notices": [recipe],
        }
        rows = [apple_row, store_row, failed_row, other_row]
        self.assertEqual(footprint_store.attach_row_notices(rows, status), 2)
        self.assertEqual(apple_row["notices"], [sofa])
        self.assertNotIn("notices", store_row, "the App Store rows do not read the SOFA feed")
        self.assertEqual(failed_row["notices"], [recipe])
        self.assertNotIn("notices", other_row, "a notice from an earlier publish is not kept")

    def test_every_source_category_is_a_category_of_the_light_that_retries_it(self) -> None:
        lights = {entry["key"]: entry["light"] for entry in categories.CATEGORIES}
        retried_on = {"sofa": "apple", "softwareupdate": "apple", "itunes": "apple"}
        for label, owned in footprint_store.SOURCE_CATEGORIES.items():
            for category in owned:
                self.assertIn(category, lights, label)
                self.assertEqual(lights[category], retried_on[label.split("-")[0]], label)
        for _, owned in footprint_store.SOURCE_CATEGORY_PREFIXES:
            self.assertTrue(all(lights[category] == "thirdparty" for category in owned))

    def test_recipe_check_and_self_updater_items_name_their_source(self) -> None:
        status_path = os.path.join(self.root, "status.json")
        with open(os.path.join(self.root, "recipe-checks.json"), "w") as handle:
            json.dump(
                {
                    "schema": 2,
                    "cache_dir": "",
                    "checks": [
                        {
                            "app": "MunkiAdmin",
                            "target": "local.install.MunkiAdmin",
                            "verdict": "error",
                            "note": "timed out",
                        }
                    ],
                },
                handle,
            )
        failed = [
            entry
            for row in resolutions.resolve_recipe_checks(status_path)
            for entry in row["items"]
        ]
        self.assertEqual(
            [entry.get("source") for entry in failed], ["autopkg-local.install.MunkiAdmin"]
        )
        rows = self_updaters.resolve(
            status_path,
            [
                {
                    "app": "Widget",
                    "state": self_updaters.STATE_UNKNOWN,
                    "path": "/Applications/W.app",
                }
            ],
        )
        self.assertEqual(
            [entry.get("source") for row in rows for entry in row["items"]],
            ["self-updater-Widget"],
        )

    def test_publish_puts_the_lights_notice_on_the_row_in_resolutions_json(self) -> None:
        scene = recheck_scenes.Scene(self.root)
        with open(os.path.join(scene.support, "recipe-checks.json"), "w") as handle:
            json.dump(
                {
                    "schema": 2,
                    "cache_dir": "",
                    "checks": [
                        {
                            "app": "MunkiAdmin",
                            "target": "local.install.MunkiAdmin",
                            "verdict": "error",
                            "note": "timed out",
                        }
                    ],
                },
                handle,
            )
        notice = {
            "source": "autopkg-local.install.MunkiAdmin",
            "text": "MunkiAdmin recipe check: timed out in 3 of the last 8 runs",
            "kept_result_utc": "",
        }
        with scene.isolated(), contextlib.redirect_stdout(io.StringIO()):
            scene.lights["thirdparty"]["notices"] = [notice]
            scene.publish_light_view()
        with open(scene.report_path) as handle:
            report = json.load(handle)
        noticed = [row for row in report["resolutions"] if row.get("notices")]
        self.assertEqual([row["category"] for row in noticed], ["autopkg-checks"])
        self.assertEqual(noticed[0]["notices"], [notice])

    def test_the_whole_process_is_recorded_beside_its_lights(self) -> None:
        """Apple's light read 0.83 CPU s against `time -l`'s 3.8: the rest was before and after
        the light, which no light row covers."""
        status_path = os.path.join(self.root, "status.json")
        row = footprint.process_row(None, ["apple"])
        self.assertGreater(row["seconds"], 0, "from the process's own start")
        self.assertGreater(row["cpu_seconds_daemon"], 0)
        self.assertEqual(row["lights"], ["apple"])
        for _ in range(footprint_store.RUNS_KEPT + 2):
            self.assertEqual(footprint_store.record_process(status_path, row, NOW), "")
        with open(footprint_store.footprint_path(status_path)) as handle:
            record = json.load(handle)
        self.assertEqual(len(record["process_runs"]), footprint_store.RUNS_KEPT)
        later = footprint.process_row(footprint.process_snapshot(), ["git"])
        self.assertLess(later["seconds"], row["seconds"] + 5, "a later pass measures from its mark")
        light = {"seconds": 7.7, "cpu_seconds_daemon": 0.195}
        whole = {"seconds": 12.0, "cpu_seconds_daemon": 2.0, "lights": ["apple"]}
        self.assertEqual(footprint_run.outside(whole, light, "seconds"), 4.3)
        self.assertEqual(footprint_run.process_pass([whole], "apple"), whole)
        self.assertIsNone(footprint_run.outside({}, light, "seconds"), "unknown is not zero")

    def test_main_records_the_process_after_its_lights(self) -> None:
        status_path = os.path.join(self.root, "status.json")
        recorded: List[Dict[str, Any]] = []

        def keep(_: str, row: Dict[str, Any], __: Any) -> str:
            recorded.append(row)
            return ""

        light = dtcommon.make_light("apple", "Apple", True, "current", [])
        with unittest.mock.patch.object(footprint_store, "record_process", keep):
            downtimer.record_process(status_path, [light], None)
            downtimer.record_process(status_path, [], None)
        self.assertEqual([row["lights"] for row in recorded], [["apple"]])


class TheRunnersOwnChildrenAreGrouped(unittest.TestCase):
    """The runner's `cp` and helper go through `dtcommon.run`, in sessions of their own, recorded
    and stopped by group, as every child the daemon starts is."""

    def test_the_copy_and_the_helper_run_through_the_daemons_runner(self) -> None:
        asked: List[List[str]] = []

        def run(argv: List[str], timeout: int = 0) -> Tuple[int, str, str]:
            asked.append(list(argv))
            return 0, "{}", ""

        directory = tempfile.mkdtemp(prefix="dt-footprint-runner-")
        self.addCleanup(shutil.rmtree, directory, True)
        with unittest.mock.patch.object(footprint_run.dtcommon, "run", run):
            self.assertEqual(
                footprint_run.copy_support(directory, os.path.join(directory, "copy")), ""
            )
            self.assertEqual(footprint_run.helper_reading(sys.executable), {})
        self.assertEqual([argv[0] for argv in asked], [footprint_run.CP, sys.executable])

    def test_a_helper_that_times_out_is_an_error_not_a_raise(self) -> None:
        with unittest.mock.patch.object(
            footprint_run.dtcommon, "run", lambda argv, timeout=0: (124, "", "timed out after 30s")
        ):
            reading = footprint_run.helper_reading(sys.executable)
        self.assertIn("timed out", reading["error"])


if __name__ == "__main__":
    unittest.main()
