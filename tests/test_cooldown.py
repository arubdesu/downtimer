"""T13: a release newer than the installed copy waits before it blocks, and the window says so.

`cooldown.decide` is pure, so the wait, the gap, the 72-hour limit and the Tuesday/Thursday
preference are held to fixed epochs in a fixed zone (America/New_York, across both daylight
saving changes). `first_seen` and `release_holds` run against a support directory and a private
cache built here, under the run lock this test takes, and the rows come from `resolutions`.
"""

import datetime
import hashlib
import json
import os
import plistlib
import shutil
import tempfile
import unittest
import zoneinfo
from typing import Any, Dict, List, Optional

import artifacts
import checks_autopkg
import cli_tools
import cooldown
import first_seen
import override_download
import release_holds
import resolutions

ZONE = zoneinfo.ZoneInfo("America/New_York")
HOUR = 3600.0
TARGET = "local.install.ChatGPT"
CORE = {"URLDownloader", "CodeSignatureVerifier", "EndOfCheckPhase", "InstallFromDMG"}


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, tzinfo=ZONE).timestamp()


def release(
    version: str, clock: float, sha: str = "", first: Optional[float] = None
) -> Dict[str, Any]:
    return {
        "version": version,
        "sha256": sha or hashlib.sha256(version.encode()).hexdigest(),
        "first_seen_utc": first_seen.epoch_stamp(clock),
        "version_first_seen_utc": first_seen.epoch_stamp(clock if first is None else first),
        "file": "f.dmg",
        "identity": "",
        "seeded": False,
        "restarted_from_sha256": "",
        "restarted_utc": "",
        "kept": "",
    }


def weekday(epoch: float) -> int:
    return datetime.datetime.fromtimestamp(epoch, ZONE).weekday()


class TheWait(unittest.TestCase):
    """W from a recipe's own release history, between 16 and 72 hours."""

    def epochs(self, hours: float, count: int) -> List[float]:
        return [index * hours * HOUR for index in range(count)]

    def test_daily_or_faster_waits_72_hours_and_weekly_or_slower_16(self) -> None:
        self.assertEqual(cooldown.wait_hours(self.epochs(24, 6)), 72.0)
        self.assertEqual(cooldown.wait_hours(self.epochs(3, 6)), 72.0)
        self.assertEqual(cooldown.wait_hours(self.epochs(168, 6)), 16.0)
        self.assertEqual(cooldown.wait_hours(self.epochs(24 * 30, 6)), 16.0)

    def test_fewer_than_three_releases_wait_16_hours(self) -> None:
        self.assertEqual(cooldown.wait_hours(self.epochs(1, 2)), 16.0)
        self.assertEqual(cooldown.wait_hours([]), 16.0)

    def test_between_them_the_scale_is_logarithmic(self) -> None:
        geometric_mean = (24 * 168) ** 0.5
        self.assertAlmostEqual(cooldown.wait_hours(self.epochs(geometric_mean, 5)), 44.0, places=6)
        waits = [cooldown.wait_hours(self.epochs(hours, 5)) for hours in range(24, 169, 12)]
        self.assertEqual(waits, sorted(waits, reverse=True))
        self.assertTrue(all(16.0 <= wait <= 72.0 for wait in waits))

    def test_the_median_ignores_one_outlier(self) -> None:
        epochs = [0, 24 * HOUR, 48 * HOUR, 72 * HOUR, 72 * HOUR + 24 * 30 * HOUR]
        self.assertEqual(cooldown.wait_hours(epochs), 72.0)


class TheBlock(unittest.TestCase):
    """When a cooled release blocks: the gap, the 72-hour limit and the preferred weekdays."""

    def decide(self, releases: List[Dict[str, Any]], now: float, **options: Any) -> Any:
        options.setdefault("zone", ZONE)
        return cooldown.decide(releases, "1.0", options.pop("last", None), False, now, **options)

    def test_nothing_newer_than_installed_holds_nothing(self) -> None:
        self.assertIsNone(cooldown.decide([release("1.0", 0)], "1.0", None, False, HOUR, zone=ZONE))

    def test_a_block_waits_a_full_gap_after_the_last_one_started(self) -> None:
        last = at(2026, 12, 14, 10)  # a Monday, so the gap ends on a Tuesday
        self.assertEqual(weekday(last + 24 * HOUR), 1)
        releases = [release("1.1", last - HOUR)]
        held = self.decide(releases, last + 20 * HOUR, last=last)
        self.assertEqual(held["state"], cooldown.STATE_COOLING)
        self.assertEqual(held["held_by"], cooldown.HELD_GAP)
        # W is 16h with one release recorded, so the gap is the one-a-day floor, 24h.
        self.assertEqual(held["blocks_from_epoch"], last + 24 * HOUR)
        self.assertEqual(self.decide(releases, last + 24 * HOUR, last=last)["state"], "blocking")

    def test_a_daily_releaser_blocks_every_three_days(self) -> None:
        start = at(2026, 12, 1, 9)  # a Tuesday
        history = [release("1.{}".format(day), start + day * 24 * HOUR) for day in range(1, 8)]
        last = start + 72 * HOUR
        held = self.decide(history, last + 30 * HOUR, last=last)
        self.assertEqual(held["wait_hours"], 72.0)
        self.assertEqual(held["state"], cooldown.STATE_COOLING)
        self.assertGreaterEqual(held["blocks_from_epoch"], last + 48 * HOUR)

    def test_the_72_hour_limit_overrides_the_weekday_preference(self) -> None:
        seen = at(2026, 12, 17, 20)  # Thursday evening: cooled Friday noon, Tuesday is 84h on
        self.assertEqual(weekday(seen + 16 * HOUR), 4)
        held = self.decide([release("1.1", seen)], seen + 16 * HOUR)
        self.assertEqual(held["state"], cooldown.STATE_BLOCKING)
        self.assertEqual(held["held_by"], "")

    def test_a_block_due_on_another_weekday_waits_for_tuesday(self) -> None:
        seen = at(2026, 12, 19, 10)  # Saturday: cooled Sunday 02:00, Tuesday is 62h after seen
        held = self.decide([release("1.1", seen)], seen + 16 * HOUR)
        self.assertEqual(held["state"], cooldown.STATE_COOLING)
        self.assertEqual(held["held_by"], cooldown.HELD_WEEKDAY)
        self.assertEqual(held["blocks_from_epoch"], at(2026, 12, 22))
        self.assertEqual(self.decide([release("1.1", seen)], at(2026, 12, 22))["state"], "blocking")

    def test_a_block_due_on_tuesday_or_thursday_is_not_deferred(self) -> None:
        seen = at(2026, 12, 21, 18)  # Monday evening: cooled Tuesday 10:00
        held = self.decide([release("1.1", seen)], seen + 16 * HOUR)
        self.assertEqual(held["state"], cooldown.STATE_BLOCKING)

    def test_the_weekday_is_local_across_the_autumn_change(self) -> None:
        seen = at(2026, 10, 31, 10)  # Saturday EDT; Sunday 2026-11-01 is the change to EST
        held = self.decide([release("1.1", seen)], seen + 16 * HOUR)
        self.assertEqual(held["held_by"], cooldown.HELD_WEEKDAY)
        tuesday = datetime.datetime.fromtimestamp(held["blocks_from_epoch"], ZONE)
        self.assertEqual((tuesday.weekday(), tuesday.hour, tuesday.minute), (1, 0, 0))
        self.assertEqual(tuesday.utcoffset(), datetime.timedelta(hours=-5))

    def test_the_weekday_is_local_across_the_spring_change(self) -> None:
        seen = at(2027, 3, 13, 9)  # Saturday EST; Sunday 2027-03-14 is the change to EDT
        held = self.decide([release("1.1", seen)], seen + 16 * HOUR)
        tuesday = datetime.datetime.fromtimestamp(held["blocks_from_epoch"], ZONE)
        self.assertEqual((tuesday.weekday(), tuesday.hour), (1, 0))
        self.assertEqual(tuesday.utcoffset(), datetime.timedelta(hours=-4))

    def test_the_block_installs_the_newest_cooled_release(self) -> None:
        now = at(2026, 12, 22, 12)  # a Tuesday
        # Weekly by version history, so W is 16h.
        releases = [
            release("1.1", now - 40 * HOUR, sha="a" * 64, first=now - 400 * HOUR),
            release("1.2", now - 20 * HOUR, sha="b" * 64, first=now - 220 * HOUR),
            release("1.3", now - 2 * HOUR, sha="c" * 64, first=now - 40 * HOUR),
        ]
        held = self.decide(releases, now, pinnable={"a" * 64, "b" * 64})
        self.assertEqual((held["state"], held["install_version"]), ("blocking", "1.2"))

    def test_with_nothing_kept_only_the_newest_can_block_so_it_cools(self) -> None:
        now = at(2026, 12, 22, 12)
        releases = [release("1.1", now - 40 * HOUR), release("1.2", now - 2 * HOUR)]
        held = self.decide(releases, now)
        self.assertEqual((held["state"], held["install_version"]), ("cooling", "1.2"))

    def test_off_blocks_the_newest_at_once(self) -> None:
        now = at(2026, 12, 19, 12)
        held = self.decide([release("1.1", now - HOUR)], now, enabled=False)
        self.assertEqual((held["state"], held["install_version"]), ("blocking", "1.1"))

    def test_a_detection_is_never_installed(self) -> None:
        now = at(2026, 12, 22, 12)
        newest = release("1.1", now - 30 * HOUR)
        held = self.decide([newest], now, detected={newest["sha256"]})
        self.assertEqual((held["state"], held["install_version"]), ("withheld", ""))

    def test_a_clean_verdict_ends_the_wait_only_when_asked(self) -> None:
        now = at(2026, 12, 22, 12)
        newest = release("1.1", now - HOUR)
        self.assertEqual(self.decide([newest], now)["state"], "cooling")
        ended = self.decide([newest], now, clean_ends_wait={newest["sha256"]})
        self.assertEqual(ended["state"], "blocking")


class TheRecord(unittest.TestCase):
    """first_seen: the clock is the first sighting, keyed on recipe, version and sha256."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-first-seen-")
        self.addCleanup(shutil.rmtree, self.root)
        self.path = os.path.join(self.root, "cache", TARGET, "downloads", "ChatGPT.dmg")
        os.makedirs(os.path.dirname(self.path))

    def write(self, content: bytes, mtime: Optional[float] = None) -> None:
        with open(self.path, "wb") as handle:
            handle.write(content)
        if mtime is not None:
            os.utime(self.path, (mtime, mtime))

    def observe(self, recipes: Dict[str, Any], version: str, now: float) -> List[str]:
        seen: first_seen.Observation = {"folder": TARGET, "version": version, "path": self.path}
        return first_seen.observe(recipes, [seen], now)

    def test_a_new_recipe_is_seeded_from_its_download_once(self) -> None:
        now = at(2026, 12, 18, 12)
        self.write(b"one", mtime=now - 50 * HOUR)
        recipes: Dict[str, Any] = {}
        self.observe(recipes, "1.0", now)
        first = recipes[TARGET]["releases"][0]
        self.assertTrue(first["seeded"])
        self.assertEqual(first["first_seen_utc"], first_seen.epoch_stamp(now - 50 * HOUR))
        self.write(b"two", mtime=now - 40 * HOUR)
        self.observe(recipes, "1.1", now)
        second = recipes[TARGET]["releases"][1]
        self.assertFalse(second["seeded"])
        self.assertEqual(second["first_seen_utc"], first_seen.epoch_stamp(now))

    def test_new_bytes_under_a_recorded_version_restart_its_clock_and_say_so(self) -> None:
        now = at(2026, 12, 18, 12)
        self.write(b"original", mtime=now - 30 * HOUR)
        recipes: Dict[str, Any] = {}
        self.observe(recipes, "1.0", now - 20 * HOUR)
        before = dict(recipes[TARGET]["releases"][0])
        self.write(b"swapped")
        notes = self.observe(recipes, "1.0", now)
        after = recipes[TARGET]["releases"][0]
        self.assertEqual(len(recipes[TARGET]["releases"]), 1)
        self.assertEqual(after["sha256"], hashlib.sha256(b"swapped").hexdigest())
        self.assertEqual(after["restarted_from_sha256"], before["sha256"])
        self.assertEqual(after["first_seen_utc"], first_seen.epoch_stamp(now))
        self.assertEqual(after["version_first_seen_utc"], before["version_first_seen_utc"])
        self.assertTrue(any("cooldown starts again" in note for note in notes), notes)

    def test_the_same_bytes_seen_again_keep_their_first_sighting(self) -> None:
        now = at(2026, 12, 18, 12)
        self.write(b"same", mtime=now - 5 * HOUR)
        recipes: Dict[str, Any] = {}
        self.observe(recipes, "1.0", now - 4 * HOUR)
        first = recipes[TARGET]["releases"][0]["first_seen_utc"]
        self.write(b"same", mtime=now - HOUR)
        self.assertEqual(self.observe(recipes, "1.0", now), [])
        self.assertEqual(recipes[TARGET]["releases"][0]["first_seen_utc"], first)

    def test_the_record_round_trips_through_its_artifact(self) -> None:
        self.write(b"x")
        recipes: Dict[str, Any] = {}
        self.observe(recipes, "1.0", at(2026, 12, 18))
        self.assertEqual(first_seen.save(self.root, recipes), "")
        loaded, error = first_seen.load(self.root)
        self.assertEqual((loaded, error), (recipes, ""))


def write_plist(path: str, content: Dict[str, Any]) -> None:
    with open(path, "wb") as handle:
        plistlib.dump(content, handle)


class KeptCopyLabels(unittest.TestCase):
    """`--pkg <kept copy>` only for a chain that cannot label the install with another version."""

    def refusal(self, *processors: Any) -> str:
        steps = [
            processor if isinstance(processor, dict) else {"Processor": processor}
            for processor in processors
        ]
        core = CORE | {"PkgCreator", "AppPkgCreator", "Versioner", "Installer"}
        return override_download.kept_copy_refusal(steps, core)

    def test_a_disk_image_install_is_pinnable(self) -> None:
        self.assertEqual(
            self.refusal(
                "URLDownloader", "CodeSignatureVerifier", "EndOfCheckPhase", "InstallFromDMG"
            ),
            "",
        )

    def test_a_package_labeled_with_the_providers_version_is_not(self) -> None:
        creator = {
            "Processor": "PkgCreator",
            "Arguments": {"pkg_request": {"version": "%version%"}},
        }
        self.assertIn("%version%", self.refusal("URLDownloader", "EndOfCheckPhase", creator))
        self.assertIn("AppPkgCreator", self.refusal("URLDownloader", "AppPkgCreator", "Installer"))

    def test_a_version_read_from_the_file_first_makes_it_pinnable(self) -> None:
        creator = {
            "Processor": "PkgCreator",
            "Arguments": {"pkg_request": {"version": "%version%"}},
        }
        self.assertEqual(self.refusal("URLDownloader", "Versioner", creator), "")

    def test_a_processor_autopkg_does_not_ship_refuses(self) -> None:
        self.assertIn(
            "not a processor autopkg ships",
            self.refusal("URLDownloader", "com.github.someone.shared/Custom"),
        )

    def test_the_chain_is_read_root_first_from_beside_the_override(self) -> None:
        root = tempfile.mkdtemp(prefix="dt-chain-")
        self.addCleanup(shutil.rmtree, root)
        write_plist(
            os.path.join(root, "ChatGPT.download.recipe"),
            {
                "Identifier": "com.example.download.ChatGPT",
                "Process": [{"Processor": "URLDownloader"}],
            },
        )
        override = os.path.join(root, "ChatGPT.install.recipe")
        write_plist(
            override,
            {
                "Identifier": TARGET,
                "ParentRecipe": "com.example.download.ChatGPT",
                "Input": {"ARCH": "arm64", "CACHE_DIR": "/elsewhere", "COUNT": 3},
                "Process": [{"Processor": "InstallFromDMG"}],
            },
        )
        steps, unread = override_download.chain_steps(override, {}, root)
        self.assertEqual(unread, "")
        self.assertEqual([step["Processor"] for step in steps], ["URLDownloader", "InstallFromDMG"])
        self.assertEqual(override_download.read_inputs(override), {"ARCH": "arm64"})


class InstallInputs(unittest.TestCase):
    """A CLI tool's check runs with its `.install` override's inputs, and only an `.install`'s."""

    def tool(self) -> Any:
        return {
            "name": "gh",
            "recipe": "GitHubCLI",
            "install_recipe": "GitHubCLI",
            "recipe_types": ["download", "install"],
        }

    def pin(self, name: str) -> override_download.Pin:
        return {
            "override_path": "/overrides/" + name,
            "override_identifier": "local.GitHubCLI",
            "download": "com.example.download.GitHubCLI",
            "unknown": "",
            "chain": [],
            "inputs": {"ARCH": "arm64"},
        }

    def test_the_install_overrides_inputs_go_before_the_private_cache(self) -> None:
        tool = self.tool()
        pins: Any = {"githubcli": self.pin("GitHubCLI.install.recipe")}
        cli_tools.pin_downloads([tool], pins)
        self.assertEqual(tool["download_inputs"], {"ARCH": "arm64"})
        argv = cli_tools.download_check_argv(tool, "autopkg", "/cache")
        self.assertEqual(argv[-4:], ["-k", "ARCH=arm64", "-k", "CACHE_DIR=/cache"])

    def test_another_overrides_inputs_are_not_passed(self) -> None:
        tool = self.tool()
        pins: Any = {"githubcli": self.pin("GitHubCLI.pkg.recipe")}
        cli_tools.pin_downloads([tool], pins)
        self.assertNotIn("download_inputs", tool)

    def test_a_figure_asked_without_the_inputs_is_not_served(self) -> None:
        tool: Any = dict(self.tool(), download_identifier="", download_inputs={"ARCH": "arm64"})
        self.assertFalse(cli_tools.same_target({"target": "GitHubCLI.download"}, tool))
        remembered = {"target": "GitHubCLI.download", "inputs": {"ARCH": "arm64"}}
        self.assertTrue(cli_tools.same_target(remembered, tool))


class TheLightAndTheWindow(unittest.TestCase):
    """End to end: two releases recorded, the older cooled and kept, the newest cooling."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-holds-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        self.downloads = os.path.join(self.support, "autopkg-cache", TARGET, "downloads")
        os.makedirs(self.downloads)
        recipes = os.path.join(self.root, "overrides")
        os.makedirs(recipes)
        write_plist(
            os.path.join(recipes, "ChatGPT.download.recipe"),
            {
                "Identifier": "com.example.download.ChatGPT",
                "Process": [
                    {"Processor": "URLDownloader"},
                    {"Processor": "CodeSignatureVerifier"},
                    {"Processor": "EndOfCheckPhase"},
                ],
            },
        )
        self.override = os.path.join(recipes, "ChatGPT.install.recipe")
        write_plist(
            self.override,
            {
                "Identifier": TARGET,
                "ParentRecipe": "com.example.download.ChatGPT",
                "Process": [{"Processor": "InstallFromDMG"}],
            },
        )
        self.pins: Dict[str, override_download.Pin] = {
            "chatgpt": override_download.download_in_chain(self.override, {}, recipes, {})
        }
        self.dmg = os.path.join(self.downloads, "ChatGPT.dmg")
        self.now = at(2026, 12, 22, 12)  # a Tuesday
        self.config: Dict[str, Any] = {"autopkg": {"cooldown": True, "scanner_report_path": ""}}

    def check(self, version: str) -> Dict[str, Any]:
        return {
            "app": "ChatGPT",
            "target": TARGET,
            "path": "/Applications/ChatGPT.app",
            "verdict": "update-available",
            "note": "",
            "installed_version": "1.0",
            "offered_version": version,
            "offered_source": "mounted-dmg",
            "offered_path": self.dmg,
            "offered_etag": "",
            "offered_size": "",
            "carried_from_utc": "",
        }

    def light(self, version: str, content: bytes, now: float) -> Dict[str, Any]:
        """One light 3 pass for one check, under the run lock, as check_autopkg sequences it."""
        with open(self.dmg, "wb") as handle:
            handle.write(content)
        # Downloaded at the pass's own moment, so a seed from the mtime is that moment.
        os.utime(self.dmg, (now, now))
        with artifacts.run_lock(self.support, release_holds.LIGHT_KEY) as holder:
            self.assertEqual(holder, "")
            state = release_holds.open_pass(
                self.config, self.support, {}, self.root, self.pins, CORE, now=now, zone=ZONE
            )
            record = self.check(version)
            release_holds.apply_to_checks(state, [record])
            self.lines = release_holds.finish(state)
        return record

    def rows(self, record: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [
            dict(row)
            for row in resolutions.resolve_autopkg_updates(
                os.path.join(self.support, "status.json"),
                checks=[record],
                operator_cache=os.path.join(self.root, "operator"),
            )
        ]

    def test_the_kept_copy_of_the_cooled_release_is_what_the_command_installs(self) -> None:
        self.light("1.1", b"release one-one", self.now - 40 * HOUR)
        record = self.light("1.2", b"release one-two", self.now)
        hold = record[release_holds.HOLD_KEY]
        self.assertEqual((hold["state"], hold["install_version"]), ("blocking", "1.1"))
        kept = hold["kept_copy"]
        recorded, _ = first_seen.load(self.support)
        sha = next(
            entry["sha256"] for entry in recorded[TARGET]["releases"] if entry["version"] == "1.1"
        )
        with open(kept, "rb") as handle:
            self.assertEqual(hashlib.sha256(handle.read()).hexdigest(), sha)
        commands = [entry["command"] for row in self.rows(record) for entry in row["items"]]
        self.assertEqual(
            commands, ["autopkg run --pkg {} {}".format(resolutions.shell_argument(kept), TARGET)]
        )
        self.assertNotEqual(kept, self.dmg)
        self.assertTrue(recorded[TARGET]["blocking"])
        self.assertEqual(recorded[TARGET]["block_started_utc"], first_seen.epoch_stamp(self.now))

    def test_a_cooling_update_blocks_nothing_and_offers_install_early(self) -> None:
        record = self.light("1.1", b"fresh", self.now)
        hold = record[release_holds.HOLD_KEY]
        self.assertEqual(hold["state"], "cooling")
        rows = self.rows(record)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["blocks_light"])
        self.assertTrue(rows[0]["actionable"])
        (entry,) = rows[0]["items"]
        self.assertEqual(entry.get("command_label"), "install early")
        self.assertTrue(entry["command"].startswith("autopkg run --pkg "), entry["command"])
        self.assertIn("starts blocking " + hold["blocks_from_utc"], entry["name"])
        self.assertIn("first seen here " + first_seen.epoch_stamp(self.now), entry["name"])
        record.update(rate_limited=False, measured_utc="", refusal="", not_asked="", skipped="")
        records: Any = [record]
        _, failures = checks_autopkg.recipe_check_findings(records, [], [])
        self.assertEqual([failure["reason"] for failure in failures], [])
        self.assertTrue(
            any(
                "cooling: ChatGPT 1.1" in line
                for line in release_holds.countdown_lines([record], self.now, "app")
            )
        )

    def test_a_scanner_detection_removes_the_command(self) -> None:
        report = os.path.join(self.root, "scanner.json")
        sha = hashlib.sha256(b"bad bytes").hexdigest()
        with open(report, "w") as handle:
            json.dump({"schema": 1, "verdicts": {sha: {"verdict": "detected"}}}, handle)
        self.config["autopkg"]["scanner_report_path"] = report
        record = self.light("1.1", b"bad bytes", self.now - 40 * HOUR)
        hold = record[release_holds.HOLD_KEY]
        self.assertEqual((hold["state"], hold["detected"]), ("withheld", ["1.1"]))
        rows = self.rows(record)
        (entry,) = [entry for row in rows for entry in row["items"]]
        self.assertEqual(entry["command"], "")
        self.assertNotIn("command_label", entry)
        self.assertIn("detection", entry["name"])
        self.assertFalse(any(row["blocks_light"] for row in rows))

    def test_without_a_report_a_verdict_is_unknown_not_clean(self) -> None:
        self.config["autopkg"]["scanner_report_path"] = os.path.join(self.root, "missing.json")
        record = self.light("1.1", b"x", self.now)
        self.assertEqual(record[release_holds.HOLD_KEY]["scanner"], "report not read")
        self.assertTrue(any("every verdict is unknown" in line for line in self.lines))

    def test_with_the_cooldown_off_and_no_report_nothing_changes(self) -> None:
        self.config["autopkg"]["cooldown"] = False
        record = self.light("1.1", b"x", self.now)
        self.assertNotIn(release_holds.HOLD_KEY, record)
        recorded, _ = first_seen.load(self.support)
        self.assertEqual([entry["version"] for entry in recorded[TARGET]["releases"]], ["1.1"])
        self.assertFalse(os.path.exists(first_seen.kept_root(self.support)))

    def test_an_installed_release_loses_its_kept_copy(self) -> None:
        first = self.light("1.1", b"one", self.now - 40 * HOUR)
        self.assertTrue(first[release_holds.HOLD_KEY])
        recorded, _ = first_seen.load(self.support)
        kept = recorded[TARGET]["releases"][0]["kept"]
        self.assertTrue(os.path.isfile(kept))
        with open(self.dmg, "wb") as handle:
            handle.write(b"one")
        with artifacts.run_lock(self.support, release_holds.LIGHT_KEY):
            state = release_holds.open_pass(
                self.config, self.support, {}, self.root, self.pins, CORE, now=self.now, zone=ZONE
            )
            current = dict(self.check("1.1"), verdict="current", installed_version="1.1")
            release_holds.apply_to_checks(state, [current])
            release_holds.finish(state)
        self.assertFalse(os.path.exists(kept))


if __name__ == "__main__":
    unittest.main()
