"""T25's per-recipe figures: what each check downloaded and how long it waited for the mount lock.

Light 3's recipe checks overlap, and their seconds alone cannot say whether a slow check was
downloading, sharing the connection with one that was, or queued behind another check's mount.
These pin that a check's download is read from its report (a new file against nothing new, and
unknown never written as 0), that the mount lock's wait is kept apart from the mount itself, that
both reach the per-recipe log line and the `autopkg: recipe checks` summary, and the one-run
`--max-parallel-checks` flag on the daemon and on `tools/footprint_run.py`.

Nothing runs autopkg or hdiutil: both are scripted per argv, and every file is under a temp folder.
"""

import contextlib
import io
import os
import plistlib
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, Iterator, List, Optional, Tuple

import check_costs
import checks_autopkg
import churn
import dependencies
import downtimer
import dtcommon
import dtconfig
import mounted_dmg
import resolutions
import test_offered_version
import test_rate_limit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import footprint_run  # noqa: E402  pylint: disable=wrong-import-position

DOWNLOAD_BYTES = 4096
# How long the first mount holds the lock, far enough above scheduling noise to be measured.
HELD_SECONDS = 0.3


def report_with(download_path: Optional[str]) -> Dict[str, Any]:
    """A `--check` report: a URLDownloader summary naming `download_path`, or none for None."""
    if download_path is None:
        return {"failures": [], "summary_results": {}}
    rows = [{"download_path": download_path}]
    return {
        "failures": [],
        "summary_results": {"url_downloader_summary_result": {"data_rows": rows}},
    }


class TheDownloadIsReadFromTheReport(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp(prefix="downtimer-check-costs-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.download = os.path.join(self.folder, "App.dmg")
        with open(self.download, "wb") as handle:
            handle.write(b"\x01" * DOWNLOAD_BYTES)

    def test_a_new_file_is_downloaded_with_its_bytes(self) -> None:
        self.assertEqual(
            check_costs.download_of(report_with(self.download)), (True, DOWNLOAD_BYTES)
        )

    def test_no_download_summary_is_nothing_downloaded(self) -> None:
        self.assertEqual(check_costs.download_of(report_with(None)), (False, 0))

    def test_unknown_is_never_zero(self) -> None:
        self.assertEqual(check_costs.download_of(None), (None, None), "no report read")
        gone = report_with(os.path.join(self.folder, "gone.dmg"))
        self.assertEqual(check_costs.download_of(gone), (True, None), "a file not there to size")
        older: Dict[str, Any] = {"summary_results": {"URLDownloader": {"data_rows": []}}}
        self.assertEqual(check_costs.download_of(older), (True, None), "a summary with no rows")


class TheStageSummary(unittest.TestCase):
    def cost(self, downloaded: Optional[bool], size: Optional[int]) -> check_costs.CheckCost:
        cost = check_costs.new_cost()
        cost["downloaded"], cost["download_bytes"] = downloaded, size
        return cost

    def test_every_download_known_is_an_exact_total(self) -> None:
        summary = check_costs.summarize({"A": self.cost(True, 100), "B": self.cost(False, 0)})
        self.assertEqual(summary, "1 of 2 downloaded, 100 bytes; mount lock not asked")

    def test_an_unknown_check_makes_the_total_a_floor(self) -> None:
        summary = check_costs.summarize({"A": self.cost(True, 100), "B": self.cost(None, None)})
        self.assertEqual(
            summary, "1 of 2 downloaded, 1 unknown, at least 100 bytes; mount lock not asked"
        )

    def test_nothing_known_says_bytes_unknown(self) -> None:
        summary = check_costs.summarize({"A": self.cost(None, None), "B": self.cost(False, 0)})
        self.assertEqual(
            summary, "0 of 2 downloaded, 1 unknown, bytes unknown; mount lock not asked"
        )
        unsized = check_costs.summarize({"A": self.cost(True, None)})
        self.assertEqual(unsized, "1 of 1 downloaded, bytes unknown; mount lock not asked")

    def test_the_lock_wait_is_totalled_apart_from_mounting(self) -> None:
        first, second = check_costs.new_cost(), check_costs.new_cost()
        check_costs.note_mount(first, 0.0, 1.25)
        check_costs.note_mount(second, 1.25, 0.5)
        check_costs.note_mount(second, 0.25, None)
        self.assertEqual(
            check_costs.describe(second), "download unknown, mount lock waited 1.5s, mounting 0.5s"
        )
        summary = check_costs.summarize({"A": first, "B": second})
        self.assertTrue(
            summary.endswith("; mount lock waited 1.5s over 3 asks, mounting 1.8s"), summary
        )


class TheMountLockWaitIsNotTheMount(unittest.TestCase):
    """Two checks mount at once: the second's wait is the first's mount, and its own is short."""

    def setUp(self) -> None:
        self.folder = tempfile.mkdtemp(prefix="downtimer-lock-wait-")
        self.addCleanup(shutil.rmtree, self.folder)
        self.image = os.path.join(self.folder, "App.dmg")
        with open(self.image, "wb") as handle:
            handle.write(b"\x01" * DOWNLOAD_BYTES)

    def test_the_second_check_waits_for_the_first_mount(self) -> None:
        gate = mounted_dmg.new_gate()
        holding = threading.Event()
        first, second = check_costs.new_cost(), check_costs.new_cost()

        def slow(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            if argv[1] != "attach":
                raise AssertionError("only an attach is expected: {}".format(argv))
            holding.set()
            time.sleep(HELD_SECONDS)
            return 1, "", "hdiutil: attach failed - image not recognized"

        def quick(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del argv, timeout
            return 1, "", "hdiutil: attach failed - image not recognized"

        def mount_first() -> None:
            mounted_dmg.version_in_mounted_image(self.image, "com.example", gate, slow, first)

        with unittest.mock.patch.object(dtcommon, "log"):
            worker = threading.Thread(target=mount_first)
            worker.start()
            self.assertTrue(holding.wait(5))
            mounted_dmg.version_in_mounted_image(self.image, "com.example", gate, quick, second)
            worker.join(5)
        self.assertEqual((first["lock_asks"], first["mounts"]), (1, 1))
        self.assertEqual((second["lock_asks"], second["mounts"]), (1, 1))
        self.assertLess(first["lock_wait_seconds"], HELD_SECONDS / 2)
        self.assertGreaterEqual(first["mount_seconds"], HELD_SECONDS * 0.9)
        self.assertGreaterEqual(second["lock_wait_seconds"], HELD_SECONDS / 2)
        self.assertLess(second["mount_seconds"], HELD_SECONDS / 2)


class ScriptedDownloads:
    """`dtcommon.run` for `autopkg run --check`: each target's report downloads its file, none,
    or fails; a target not named raises."""

    def __init__(self, downloads: Dict[str, Optional[str]], failing: Tuple[str, ...]) -> None:
        self.downloads, self.failing = downloads, failing

    def __call__(self, argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        target = argv[argv.index("--check") + 1]
        report_path = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--report-"))
        if target in self.failing:
            report = {"failures": [{"message": "Error in " + target, "recipe": target}]}
        elif target in self.downloads:
            report = report_with(self.downloads[target])
        else:
            raise AssertionError("unscripted autopkg run: {}".format(argv))
        with open(report_path, "wb") as handle:
            plistlib.dump(report, handle)
        return (1 if target in self.failing else 0), "", ""


class EachCheckLogsItsDownload(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-check-lines-")
        self.addCleanup(shutil.rmtree, self.directory)
        self.download = os.path.join(self.directory, "New.zip")
        with open(self.download, "wb") as handle:
            handle.write(b"\x01" * DOWNLOAD_BYTES)
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.directory, "status.json"),
            "autopkg": {"cache_dir": os.path.join(self.directory, "private")},
        }

    def run_checks(self) -> Tuple[Dict[str, check_costs.CheckCost], str]:
        entries = [
            test_rate_limit.ready_entry(app, "local.install." + app, "1.0")
            for app in ("New", "Same", "Broken")
        ]
        autopkg = ScriptedDownloads(
            {"local.install.New": self.download, "local.install.Same": None},
            ("local.install.Broken",),
        )
        buffer = io.StringIO()
        with (
            unittest.mock.patch.object(dtcommon, "run", autopkg),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: ""),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            unittest.mock.patch.dict(os.environ, {dtcommon.LOG_SUBSYSTEM_ENV: ""}),
            contextlib.redirect_stdout(buffer),
        ):
            _, _, _, costs = checks_autopkg.run_checks(
                entries, self.config, test_offered_version.SINGLE_ATTEMPT
            )
        return costs, buffer.getvalue()

    def line_for(self, output: str, label: str) -> str:
        lines = [line for line in output.splitlines() if " {} -> ".format(label) in line]
        self.assertEqual(len(lines), 1, output)
        return lines[0]

    def test_each_line_says_what_its_check_downloaded_and_unknown_as_unknown(self) -> None:
        costs, output = self.run_checks()
        self.assertEqual(costs["local.install.New"]["download_bytes"], DOWNLOAD_BYTES)
        self.assertEqual(costs["local.install.Same"]["downloaded"], False)
        self.assertIsNone(costs["local.install.Broken"]["download_bytes"])
        self.assertIn(
            "; downloaded {} bytes".format(DOWNLOAD_BYTES),
            self.line_for(output, "local.install.New"),
        )
        self.assertIn("; nothing downloaded", self.line_for(output, "local.install.Same"))
        broken = self.line_for(output, "local.install.Broken")
        self.assertIn("-> error", broken)
        self.assertIn("; download unknown", broken)
        self.assertEqual(
            check_costs.summarize(costs),
            "1 of 3 downloaded, 1 unknown, at least {} bytes; mount lock not asked".format(
                DOWNLOAD_BYTES
            ),
        )


class TheWorkerCountForOneRun(unittest.TestCase):
    """`--max-parallel-checks N` replaces the worker count in this process's config alone."""

    def test_the_flag_parses_inside_the_settings_range_and_defaults_to_none(self) -> None:
        self.assertIsNone(downtimer.parse_arguments(["downtimer"]).max_parallel_checks)
        parsed = downtimer.parse_arguments(["downtimer", "--max-parallel-checks", "10"])
        self.assertEqual(parsed.max_parallel_checks, 10)
        for refused in ("0", "65", "four"):
            with (
                self.assertRaises(SystemExit),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                downtimer.parse_arguments(["downtimer", "--max-parallel-checks", refused])

    def run_main(self, extra: List[str]) -> Tuple[Dict[str, Any], str]:
        directory = tempfile.mkdtemp(prefix="downtimer-max-parallel-")
        self.addCleanup(shutil.rmtree, directory)
        # What load_config returns under Essentials: the worker count fixed at 6.
        loaded: Dict[str, Any] = {
            "status_path": os.path.join(directory, "status.json"),
            "autopkg": {"max_parallel_checks": 6},
        }
        seen: List[Dict[str, Any]] = []

        def no_lights(config: Dict[str, Any], *_: Any) -> Iterator[Any]:
            seen.append(config)
            return iter(())

        buffer = io.StringIO()
        with (
            unittest.mock.patch.object(dtcommon, "open_log_file", return_value=None),
            unittest.mock.patch.object(dtconfig, "load_config", return_value=(loaded, None)),
            unittest.mock.patch.object(
                dependencies, "running_interpreter_is_approved", return_value=(True, "fixture")
            ),
            unittest.mock.patch.object(downtimer, "iter_checks", no_lights),
            unittest.mock.patch.object(downtimer, "publish_pass", return_value=([], None)),
            unittest.mock.patch.object(churn, "record", return_value=""),
            unittest.mock.patch.dict(os.environ, {dtcommon.LOG_SUBSYSTEM_ENV: ""}),
            contextlib.redirect_stdout(buffer),
        ):
            code = downtimer.main(["downtimer.py", "--no-splay", "--only", "thirdparty"] + extra)
        self.assertEqual(code, 0, buffer.getvalue())
        self.assertEqual(len(seen), 1)
        return seen[0], buffer.getvalue()

    def test_the_flag_replaces_the_essentials_value_after_load_and_says_so(self) -> None:
        config, output = self.run_main(["--max-parallel-checks", "2"])
        self.assertEqual(config["autopkg"]["max_parallel_checks"], 2)
        self.assertIn(
            "max parallel checks: 2 for this run (--max-parallel-checks), over the configured 6",
            output,
        )

    def test_without_the_flag_the_configured_count_stands(self) -> None:
        config, output = self.run_main([])
        self.assertEqual(config["autopkg"]["max_parallel_checks"], 6)
        self.assertNotIn("max parallel checks:", output)

    def test_the_pool_runs_no_more_checks_at_once_than_the_count(self) -> None:
        running, most = [0], [0]
        lock = threading.Lock()

        def one_recipe(*_: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.05)
            with lock:
                running[0] -= 1
            return "current", "fixture", checks_autopkg.no_figures("")

        directory = tempfile.mkdtemp(prefix="downtimer-pool-")
        self.addCleanup(shutil.rmtree, directory)
        config = {"autopkg": {"cache_dir": directory, "max_parallel_checks": 2}}
        entries = [
            test_rate_limit.ready_entry(app, "local.install." + app, "1.0")
            for app in ("A", "B", "C", "D", "E")
        ]
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", one_recipe),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: ""),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checks_autopkg.run_checks(entries, config, test_offered_version.SINGLE_ATTEMPT)
        self.assertEqual(most[0], 2)

    def test_the_measuring_runner_passes_it_through(self) -> None:
        command = footprint_run.light_command("thirdparty", "/tmp/x/support", "/py", 4)
        self.assertEqual(command[command.index("--max-parallel-checks") + 1], "4")
        self.assertNotIn(
            "--max-parallel-checks", footprint_run.light_command("thirdparty", "/x", "/py")
        )
        parsed = footprint_run.parse_arguments(["footprint_run.py", "--max-parallel-checks", "4"])
        self.assertEqual(parsed.max_parallel_checks, 4)
        self.assertIsNone(footprint_run.parse_arguments(["footprint_run.py"]).max_parallel_checks)

    def test_the_measuring_runner_hands_each_light_the_count_and_the_summary_names_it(
        self,
    ) -> None:
        root = tempfile.mkdtemp(prefix="downtimer-footprint-count-")
        self.addCleanup(shutil.rmtree, root)
        handed: List[Optional[int]] = []

        def ran(light: str, copy: str, logs: str, python: str, count: Optional[int]) -> Any:
            del copy, logs, python
            handed.append(count)
            return {"light": light, "exit": 0, "real": 1.0, "max_parallel_checks": count}

        with (
            unittest.mock.patch.object(footprint_run, "LIVE_SUPPORT_DIR", os.path.join(root, "l")),
            unittest.mock.patch.object(footprint_run, "LIVE_LOG_DIR", os.path.join(root, "ll")),
            unittest.mock.patch.object(footprint_run, "copy_support", return_value=""),
            unittest.mock.patch.object(footprint_run, "helper_reading", return_value={}),
            unittest.mock.patch.object(footprint_run, "run_light", ran),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            code = footprint_run.main(
                [
                    "footprint_run.py",
                    "--work-dir",
                    os.path.join(root, "work"),
                    "--lights",
                    "thirdparty",
                    "--max-parallel-checks",
                    "4",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(handed, [4])
        with open(os.path.join(root, "work", "summary.md")) as handle:
            self.assertIn("## thirdparty (exit 0, --max-parallel-checks 4)", handle.read())


if __name__ == "__main__":
    unittest.main()
