"""T7: on a low data connection, light 3 skips each `--check` whose last download was large.

Measured on this Mac 2026-12-17 (apparent sizes, stand-ins at full size): ChatGPT 555 MB, Docker
539, GitHub Desktop 531, Command Line Tools 514, OrbStack 448, Claude 336, Orion 234, JetBrains
Toolbox 201, Vault 199, node 100, against the 200 MB default. Every download here is a sparse
file, which is what cache_prune's stand-in is, so its size is apparent and holds no bytes; the
connection is the helper's answer, scripted. Nothing reaches the network.
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple, cast

import artifacts
import checks_autopkg
import cli_tools
import download_gate
import download_versions
import downtimer
import dtcommon
import dtconfig
import recipe_index
import resolutions
import test_rate_limit
from test_light_promise import disagreements
from test_rate_limit import ScriptedAutopkg, ready_entry
from typed_fixtures import cli_tool

MB = download_gate.BYTES_PER_MB
LARGE = "local.install.ChatGPT"
SMALL = "local.install.Secretive"
LOW_DATA = json.dumps(
    {"status": "satisfied", "expensive": True, "constrained": False, "interfaces": [],
     "timed_out": False}
)  # fmt: skip
NORMAL = json.dumps(
    {"status": "satisfied", "expensive": False, "constrained": False, "interfaces": [],
     "timed_out": False}
)  # fmt: skip
# T8: Low Power Mode on a normal connection, and with a monitor that never answered.
LOW_POWER = json.dumps(
    {"status": "satisfied", "expensive": False, "constrained": False, "interfaces": [],
     "timed_out": False, "low_power": True}
)  # fmt: skip
LOW_POWER_NO_PATH = json.dumps(
    {"status": "unknown", "expensive": None, "constrained": None, "interfaces": [],
     "timed_out": True, "low_power": True}
)  # fmt: skip


def sparse_download(cache: str, folder: str, name: str, size: int) -> str:
    """A download of `size` apparent bytes and none stored: a stand-in, as cache_prune makes."""
    downloads = os.path.join(cache, folder, "downloads")
    os.makedirs(downloads, exist_ok=True)
    path = os.path.join(downloads, name)
    with open(path, "wb") as handle:
        handle.truncate(size)
    with open(path + download_gate.SIDECAR_SUFFIX, "w") as handle:
        handle.write("{}")
    return path


def helper_answering(stdout: str, code: int = 0) -> download_gate.Runner:
    def runner(argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        if argv[1:] != [download_gate.NETWORK_PATH_FLAG]:
            raise AssertionError("not the network path ask: {}".format(argv))
        return code, stdout, ""

    return runner


def gate_for(answer: str, check_anyway: bool = False, **autopkg: Any) -> download_gate.Gate:
    config: Dict[str, Any] = {"autopkg": dict(autopkg)}
    with contextlib.redirect_stdout(io.StringIO()):
        return download_gate.open_gate(
            config, "/helper", helper_answering(answer), check_anyway=check_anyway
        )


class TheReading(unittest.TestCase):
    """Unknown is a state of its own, never "not low data"."""

    def test_expensive_or_constrained_is_low_data_and_the_reading_says_which(self) -> None:
        reading = download_gate.parse_reading(LOW_DATA)
        self.assertEqual(reading["state"], download_gate.CONNECTION_LOW_DATA)
        self.assertIn("expensive", reading["note"])
        constrained = download_gate.parse_reading(
            json.dumps({"expensive": False, "constrained": True, "timed_out": False})
        )
        self.assertEqual(constrained["state"], download_gate.CONNECTION_LOW_DATA)
        self.assertIn("Low Data Mode", constrained["note"])

    def test_no_answer_is_unknown_and_skips_nothing(self) -> None:
        for answer in (
            "",
            "not json",
            json.dumps({"expensive": None, "constrained": None, "timed_out": True}),
            json.dumps({"expensive": True}),
        ):
            gate = gate_for(answer)
            self.assertEqual(gate["reading"]["state"], download_gate.CONNECTION_UNKNOWN, answer)
            self.assertFalse(download_gate.skips(gate), answer)
            self.assertIn("connection type unknown", download_gate.describe(gate)[0], answer)
        missing = download_gate.read_connection("")
        self.assertEqual(missing["state"], download_gate.CONNECTION_UNKNOWN)
        self.assertIn("missing", missing["note"])

    def test_the_preference_off_skips_nothing_on_low_data(self) -> None:
        gate = gate_for(LOW_DATA, skip_downloads_on_low_data=False)
        self.assertFalse(download_gate.skips(gate))
        self.assertIn("SkipDownloadsOnLowData is off", download_gate.describe(gate)[0])

    def test_both_preferences_default_on_at_200_mb(self) -> None:
        self.assertIs(dtconfig.fallback_value("SkipDownloadsOnLowData"), True)
        self.assertEqual(dtconfig.fallback_value("LowDataSkipThresholdMB"), 200)
        self.assertEqual(gate_for(NORMAL)["threshold_bytes"], 200 * MB)


class TheSize(unittest.TestCase):
    def setUp(self) -> None:
        self.cache = tempfile.mkdtemp(prefix="downtimer-low-data-size-")
        self.addCleanup(shutil.rmtree, self.cache)

    def test_a_stand_in_counts_at_its_full_apparent_size(self) -> None:
        path = sparse_download(self.cache, LARGE, "OpenAI-ChatGPT.dmg", 555 * MB)
        self.assertTrue(download_versions.is_stand_in(path), "the fixture is not a stand-in")
        self.assertEqual(download_gate.last_download_bytes(self.cache, LARGE), 555 * MB)

    def test_a_folder_beside_the_catalog_is_summed_and_sidecars_are_not(self) -> None:
        sparse_download(self.cache, "applecltools", "catalog.gz", 1 * MB)
        sparse_download(
            self.cache, os.path.join("applecltools", "downloads", "products"), "CLT.pkg", 513 * MB
        )
        self.assertEqual(download_gate.last_download_bytes(self.cache, "applecltools"), 514 * MB)

    def test_no_download_recorded_is_none_not_zero(self) -> None:
        self.assertIsNone(download_gate.last_download_bytes(self.cache, LARGE))
        os.makedirs(os.path.join(self.cache, LARGE, "downloads"))
        self.assertIsNone(download_gate.last_download_bytes(self.cache, LARGE))


class ThePlan(unittest.TestCase):
    """`plan_download_checks`: what runs, and what is settled `skipped`."""

    def setUp(self) -> None:
        self.cache = tempfile.mkdtemp(prefix="downtimer-low-data-plan-")
        self.addCleanup(shutil.rmtree, self.cache)
        sparse_download(self.cache, LARGE, "OpenAI-ChatGPT.dmg", 555 * MB)
        sparse_download(self.cache, SMALL, "Secretive.zip", 24 * MB)
        self.ready = [
            ready_entry("ChatGPT", LARGE, "1.2025"),
            ready_entry("Secretive", SMALL, "2.4"),
            ready_entry("Never", "local.install.Never", "1.0"),
        ]

    def plan(self, gate: download_gate.Gate) -> Tuple[List[str], List[Tuple[str, str, str]]]:
        to_run, settled = checks_autopkg.plan_download_checks(self.ready, self.cache, gate)
        return [entry["override_identifier"] for entry in to_run], settled

    def test_over_the_threshold_is_skipped_on_low_data_and_the_small_one_runs(self) -> None:
        to_run, settled = self.plan(gate_for(LOW_DATA))
        self.assertEqual(to_run, [SMALL])
        skipped = {label: note for label, verdict, note in settled}
        self.assertEqual(
            skipped[LARGE], "not asked: low data connection; last download 555 MB, over 200 MB"
        )
        self.assertTrue(all(verdict == checks_autopkg.VERDICT_SKIPPED for _, verdict, _ in settled))

    def test_an_unknown_last_size_is_skipped_on_low_data(self) -> None:
        _, settled = self.plan(gate_for(LOW_DATA))
        skipped = {label: note for label, _, note in settled}
        self.assertEqual(
            skipped["local.install.Never"],
            "not asked: low data connection; no recorded download size",
        )

    def test_every_check_runs_on_a_normal_or_unknown_connection(self) -> None:
        for answer in (NORMAL, ""):
            to_run, settled = self.plan(gate_for(answer))
            self.assertEqual(to_run, [LARGE, SMALL, "local.install.Never"], answer)
            self.assertEqual(settled, [], answer)

    def test_check_anyway_runs_every_check_on_low_data(self) -> None:
        to_run, settled = self.plan(gate_for(LOW_DATA, check_anyway=True))
        self.assertEqual(to_run, [LARGE, SMALL, "local.install.Never"])
        self.assertEqual(settled, [])


class TheIndex(unittest.TestCase):
    """The 4.9 MB index refetches past 24 hours on a low data connection, not 6."""

    def test_light_three_asks_for_a_day_old_copy_on_low_data_only(self) -> None:
        self.assertEqual(
            checks_autopkg.index_max_age(gate_for(LOW_DATA)),
            recipe_index.LOW_DATA_INDEX_MAX_AGE_SECONDS,
        )
        self.assertEqual(
            checks_autopkg.index_max_age(gate_for(LOW_DATA, check_anyway=True)),
            recipe_index.LOW_DATA_INDEX_MAX_AGE_SECONDS,
            "Check anyway runs the skipped checks; the index is not one of them",
        )
        for answer in (NORMAL, ""):
            self.assertEqual(
                checks_autopkg.index_max_age(gate_for(answer)), recipe_index.INDEX_MAX_AGE_SECONDS
            )
        self.assertEqual(recipe_index.LOW_DATA_INDEX_MAX_AGE_SECONDS, 24 * 3600)

    def test_a_ten_hour_old_copy_is_used_on_low_data_and_refetched_otherwise(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-low-data-index-")
        self.addCleanup(shutil.rmtree, support)
        cache_path = os.path.join(support, "autopkg-search-index.json")
        index: Dict[str, Any] = {"shortnames": {"Fixture": []}, "identifiers": {}}
        with open(cache_path, "w") as handle:
            json.dump(index, handle)
        with open(recipe_index.sentinel_path(cache_path), "w") as handle:
            json.dump(
                {
                    "fetched_epoch": int(time.time()) - 10 * 3600,
                    "source": recipe_index.INDEX_RAW_URL,
                    "index_identity": artifacts.file_identity(cache_path),
                },
                handle,
            )
        fetched: List[str] = []

        def fetch(retry_policy: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
            fetched.append("index")
            return None, "no network in tests"

        with (
            unittest.mock.patch.object(recipe_index, "fetch_index", fetch),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            loaded, source, _ = recipe_index.load_index(
                cache_path, {}, recipe_index.LOW_DATA_INDEX_MAX_AGE_SECONDS
            )
            self.assertEqual((fetched, loaded), ([], index))
            self.assertTrue(source.startswith("downtimer cache"), source)
            recipe_index.load_index(cache_path, {})
            self.assertEqual(fetched, ["index"])


class LightThreeOnLowData(unittest.TestCase):
    """The whole light, as test_rate_limit's LightThree runs it, with the connection scripted."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-low-data-light-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.entries = [
            ready_entry("ChatGPT", LARGE, "1.2025"),
            ready_entry("Secretive", SMALL, "2.4"),
        ]
        cache = os.path.join(self.root, "cache")
        sparse_download(cache, LARGE, "OpenAI-ChatGPT.dmg", 555 * MB)
        sparse_download(cache, SMALL, "Secretive.zip", 24 * MB)
        self.check_anyway = False

    def earlier(self, records: List[Dict[str, Any]]) -> None:
        test_rate_limit.LightThree.earlier(cast(Any, self), records)

    def run_light(
        self, answers: Dict[str, str], connection: str = LOW_DATA
    ) -> Tuple[Dict[str, Any], ScriptedAutopkg]:
        reading = download_gate.parse_reading(connection)
        real_open = download_gate.open_gate

        def opened(config: Dict[str, Any], helper: str, **keywords: Any) -> download_gate.Gate:
            self.configs.append(config)
            # The connection is scripted, and `check_anyway` is the test's, as `--check-anyway`
            # sets it on the process's config.
            config["check_anyway"] = self.check_anyway
            with unittest.mock.patch.object(download_gate, "read_connection", lambda *_: reading):
                return real_open(config, helper, check_anyway=self.check_anyway)

        self.configs: List[Dict[str, Any]] = []
        with unittest.mock.patch.object(download_gate, "open_gate", opened):
            return test_rate_limit.LightThree.run_light(cast(Any, self), answers)

    def published(self) -> Dict[str, Dict[str, Any]]:
        return test_rate_limit.LightThree.published(cast(Any, self))

    def rows(self) -> List[Dict[str, Any]]:
        return test_rate_limit.LightThree.rows(cast(Any, self))

    def test_the_large_check_is_skipped_keeps_its_result_and_fails_no_light(self) -> None:
        self.earlier(
            [
                {
                    "app": "ChatGPT",
                    "target": LARGE,
                    "installed_version": "1.2025",
                    "verdict": "current",
                    "note": "the recipe offers 1.2025 (recipe)",
                    "measured_utc": "2026-12-17T01:00:00Z",
                }
            ]
        )
        light, autopkg = self.run_light({SMALL: ""})
        self.assertEqual(autopkg.calls, [SMALL])
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(light["failures"], [])
        self.assertIn(
            "not checked: third-party recipe checks (low data connection)", light["summary"]
        )
        self.assertIn("1 current as last measured", light["summary"])
        record = self.published()["ChatGPT"]
        self.assertEqual(record["verdict"], "current")
        self.assertEqual(record["carried_from_utc"], "2026-12-17T01:00:00Z")
        self.assertTrue(record["skipped"].startswith("not asked: low data connection"))
        details = "\n".join(light["details"])
        self.assertIn("1 check not run on a low data connection", details)
        self.assertIn("expensive: cellular or a personal hotspot", details)
        (gap,) = [gap for gap in light["coverage"] if gap["tool"] == download_gate.GAP_TOOL]
        self.assertEqual((gap["tool_state"], gap["would_add_count"]), ("low_data", 1))
        self.assertFalse(gap["blocks"])
        rows = self.rows()
        (skipped_row,) = [row for row in rows if "low data connection" in row["title"]]
        self.assertFalse(skipped_row["blocks_light"])
        self.assertIn("current, measured 2026-12-17T01:00:00Z", skipped_row["items"][0]["name"])
        self.assertEqual(disagreements([light], rows), [])

    def test_a_skipped_check_whose_last_result_failed_is_not_checked_and_fails_nothing(
        self,
    ) -> None:
        self.earlier(
            [
                {
                    "app": "ChatGPT",
                    "target": LARGE,
                    "installed_version": "1.2025",
                    "verdict": "error",
                    "note": "Error in local.install.ChatGPT",
                    "measured_utc": "2026-12-17T01:00:00Z",
                }
            ]
        )
        light, _ = self.run_light({SMALL: ""})
        self.assertTrue(light["passed"], light["summary"])
        record = self.published()["ChatGPT"]
        self.assertEqual(record["verdict"], checks_autopkg.VERDICT_NOT_CHECKED)
        self.assertIn("last result error, measured 2026-12-17T01:00:00Z", record["note"])
        self.assertIn("1 not checked", light["summary"])
        self.assertEqual(disagreements([light], self.rows()), [])

    def test_a_kept_update_still_blocks_because_it_was_measured(self) -> None:
        self.earlier(
            [
                {
                    "app": "ChatGPT",
                    "target": LARGE,
                    "installed_version": "1.2025",
                    "verdict": "update-available",
                    "note": "installed 1.2025; the recipe offers 1.2026 (recipe)",
                    "measured_utc": "2026-12-17T01:00:00Z",
                    "offered_version": "1.2026",
                    "offered_source": "recipe",
                }
            ]
        )
        light, _ = self.run_light({SMALL: ""})
        self.assertFalse(light["passed"])
        self.assertEqual(
            [failure["reason"] for failure in light["failures"]], ["updates_available"]
        )
        self.assertEqual(disagreements([light], self.rows()), [])

    def test_on_a_normal_connection_every_check_runs(self) -> None:
        self.earlier([])
        light, autopkg = self.run_light({LARGE: "", SMALL: ""}, connection=NORMAL)
        self.assertEqual(sorted(autopkg.calls), [LARGE, SMALL])
        self.assertNotIn("low data", light["summary"])
        self.assertFalse(any(record["skipped"] for record in self.published().values()))

    def test_check_anyway_runs_them_once_and_stores_nothing(self) -> None:
        self.earlier([])
        self.check_anyway = True
        light, autopkg = self.run_light({LARGE: "", SMALL: ""})
        self.assertEqual(sorted(autopkg.calls), [LARGE, SMALL])
        self.assertNotIn("not checked: third-party", light["summary"])
        self.assertIn("Check anyway", "\n".join(light["details"]))
        # The one-shot rides on the process's config; the preference is untouched.
        self.assertIs(self.configs[0]["autopkg"].get("skip_downloads_on_low_data", True), True)
        self.check_anyway = False
        _, again = self.run_light({SMALL: ""})
        self.assertEqual(again.calls, [SMALL], "the next run skips again")

    def test_low_power_mode_postpones_every_check_and_fails_no_light(self) -> None:
        self.earlier(
            [
                {
                    "app": "ChatGPT",
                    "target": LARGE,
                    "installed_version": "1.2025",
                    "verdict": "current",
                    "note": "the recipe offers 1.2025 (recipe)",
                    "measured_utc": "2026-12-17T01:00:00Z",
                }
            ]
        )
        light, autopkg = self.run_light({}, connection=LOW_POWER)
        self.assertEqual(autopkg.calls, [], "the small recipe is postponed too")
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(light["failures"], [])
        self.assertIn("not checked: third-party recipe checks (Low Power Mode)", light["summary"])
        (gap,) = [gap for gap in light["coverage"] if gap["tool"] in download_gate.GAP_TOOLS]
        self.assertEqual((gap["tool"], gap["tool_state"]), ("power", "low_power"))
        self.assertFalse(gap["blocks"])
        self.assertIn("Low Power Mode on", "\n".join(light["details"]))
        (row,) = [row for row in self.rows() if "Low Power Mode" in row["title"]]
        self.assertFalse(row["blocks_light"])
        self.assertEqual(disagreements([light], self.rows()), [])
        self.check_anyway = True
        _, anyway = self.run_light({LARGE: "", SMALL: ""}, connection=LOW_POWER)
        self.assertEqual(sorted(anyway.calls), [LARGE, SMALL], "Check anyway covers it")

    def test_low_power_mode_is_read_when_the_path_is_not(self) -> None:
        gate = gate_for(LOW_POWER_NO_PATH)
        self.assertEqual(gate["reading"]["state"], download_gate.CONNECTION_UNKNOWN)
        self.assertEqual(gate["reasons"], [download_gate.REASON_LOW_POWER])
        self.assertEqual(
            download_gate.skip_note(gate, 1), "not asked: Low Power Mode", "size is not read"
        )
        self.assertEqual(gate_for(NORMAL)["reasons"], [], "absent is unknown, nothing postponed")

    def test_the_daemon_flag_is_one_run_only(self) -> None:
        self.assertTrue(downtimer.parse_arguments(["downtimer", "--check-anyway"]).check_anyway)
        self.assertFalse(downtimer.parse_arguments(["downtimer"]).check_anyway)


class TheCliAsks(unittest.TestCase):
    """A CLI tool's `.download` is sized by the folder its last ask by shortname wrote into."""

    def test_a_large_download_is_not_asked_and_keeps_its_figure(self) -> None:
        support = tempfile.mkdtemp(prefix="downtimer-low-data-cli-")
        self.addCleanup(shutil.rmtree, support)
        cache = os.path.join(support, "cache")
        folder = "com.github.smithjw.download.Docker"
        sparse_download(cache, folder, "Docker-arm64.dmg", 539 * MB)
        receipts = os.path.join(cache, folder, "receipts")
        os.makedirs(receipts)
        with open(os.path.join(receipts, "Docker-receipt-1.plist"), "w") as handle:
            handle.write("")
        sparse_download(cache, "com.github.homebysix.download.jq", "jq-arm64", 1 * MB)
        jq_receipts = os.path.join(cache, "com.github.homebysix.download.jq", "receipts")
        os.makedirs(jq_receipts)
        with open(os.path.join(jq_receipts, "jq-receipt-1.plist"), "w") as handle:
            handle.write("")
        with open(os.path.join(support, cli_tools.UPSTREAM_CACHE_FILENAME), "w") as handle:
            json.dump(
                {
                    "schema": 1,
                    "tools": {"docker": {"upstream_version": "4.50", "fetched_epoch": 1761300000}},
                },
                handle,
            )
        asked: List[str] = []

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            target = argv[argv.index("--check") + 1]
            if target != "jq.download":
                raise AssertionError("asked on a low data connection: " + target)
            asked.append(target)
            return 0, "{'version': '1.8.1'}\n", ""

        docker = cli_tool("docker", recipe="Docker", recipe_types=["download"], version="4.49")
        jq = cli_tool("jq", recipe="jq", recipe_types=["download"], version="1.8.1")
        gate = gate_for(LOW_DATA)
        with contextlib.redirect_stdout(io.StringIO()):
            cli_tools.check_upstream(
                [docker, jq], "/x/autopkg", cache, runner, support, downloads=gate
            )
        self.assertEqual(asked, ["jq.download"])
        self.assertEqual(docker["upstream_version"], "4.50")
        self.assertEqual(
            docker["upstream_refused"],
            "not asked: low data connection; last download 539 MB, over 200 MB",
        )
        self.assertEqual(download_gate.skipped_count(gate), 1)


class TheCoverageLine(unittest.TestCase):
    def test_a_condition_reads_as_its_words(self) -> None:
        gate = gate_for(LOW_DATA)
        download_gate.record_skip(gate, "app recipe checks", LARGE)
        self.assertEqual(
            dtcommon.coverage_summary(download_gate.coverage_gap(gate)),
            "not checked: third-party recipe checks (low data connection)",
        )
        self.assertEqual(download_gate.coverage_gap(gate_for(LOW_DATA)), [])

    def test_the_window_accounts_for_the_not_checked_verdict(self) -> None:
        self.assertIn(checks_autopkg.VERDICT_NOT_CHECKED, resolutions.RECIPE_VERDICTS_QUIET)


if __name__ == "__main__":
    unittest.main()
