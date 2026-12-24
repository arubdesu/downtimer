"""Recipe-judged apps against their own update feed: every input a fixture.

Bundles, overrides, recipe chains and appcasts are built under a temp directory, and the fetcher
raises on any URL it was not scripted for, so "never asked" is an assertion. Nothing here reaches
curl: host_guard refuses it, and the scripted fetcher stands in front of it.
"""

import datetime
import os
import plistlib
import shlex
import shutil
import tempfile
import unittest
import zoneinfo
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import artifacts
import categories
import cooldown
import first_seen
import recipe_feeds
import release_holds
import resolutions
import self_updaters

APP_FEED = "https://updates.example.com/v7/prod/appcast"
RECIPE_FEED = "https://updates.example.com/v3/prod/appcast"
NO_RETRY = {"attempts_per_set": 1, "sets": 1, "initial_backoff_seconds": 0}
TARGET = "local.install.Widget"
DOWNLOAD_ID = "com.example.download.Widget"
INSTALL_ID = "com.example.install.Widget"
REPO_DIR = "com.github.autopkg.example-recipes"
SERVICE = "https://updates.example.com/api/desktop/latest?version=0.0.0"
ZONE = zoneinfo.ZoneInfo("America/New_York")


def at(year: int, month: int, day: int, hour: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, tzinfo=ZONE).timestamp()


# A Squirrel-style service for the fixture bundle id, as CURATED_FEEDS records a measured one.
CURATED = {
    "com.example.Widget": {
        "kind": self_updaters.FEED_JSON_VERSION,
        "url": SERVICE,
        "field": "version",
    }
}


def appcast(*items: Tuple[str, str]) -> bytes:
    """An appcast of (build, short version) items, Sparkle 2 element style."""
    entries = "".join(
        "<item><sparkle:version>{}</sparkle:version><sparkle:shortVersionString>{}"
        '</sparkle:shortVersionString><enclosure url="https://example.com/a.zip" length="1"/>'
        "</item>".format(build, short)
        for build, short in items
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0" '
        'xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>'
        + entries
        + "</channel></rss>"
    ).encode()


class ScriptedFeeds:
    def __init__(self, answers: Dict[str, Tuple[int, bytes, str]]) -> None:
        self.answers = answers
        self.asked: List[str] = []

    def __call__(self, url: str) -> Tuple[int, bytes, str]:
        self.asked.append(url)
        if url not in self.answers:
            raise AssertionError("feed asked that was not scripted: " + url)
        return self.answers[url]


class FeedCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-recipe-feeds-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.repos = os.path.join(self.root, "RecipeRepos")
        # A space in the override directory, so the command's quoting is exercised.
        self.overrides = os.path.join(self.root, "Recipe Overrides")
        os.makedirs(self.overrides)
        self.path = self.bundle("7.1", "11253")
        self.index: Dict[str, Any] = {"identifiers": {}}

    def bundle(self, short: str, build: str) -> str:
        contents = os.path.join(self.root, "Applications", "Widget.app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": short, "CFBundleVersion": build}, handle)
        return os.path.dirname(contents)

    def recipe(self, identifier: str, payload: Dict[str, Any]) -> None:
        relative = os.path.join("Widget", identifier.split(".")[-2] + ".recipe")
        target = os.path.join(self.repos, REPO_DIR, relative)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as handle:
            plistlib.dump(dict(payload, Identifier=identifier), handle)
        self.index["identifiers"][identifier] = {
            "repo": "autopkg/example-recipes",
            "path": relative,
        }

    def chain(self, reads_feed: bool = True, parent_sets_feed: bool = True) -> None:
        """A download recipe reading %SPARKLE_FEED_URL%, and the install parented onto it."""
        download_input: Dict[str, Any] = {"NAME": "Widget"}
        if parent_sets_feed:
            download_input["SPARKLE_FEED_URL"] = RECIPE_FEED
        process: List[Dict[str, Any]] = [{"Processor": "URLDownloader"}]
        if reads_feed:
            process.insert(
                0,
                {
                    "Processor": "SparkleUpdateInfoProvider",
                    "Arguments": {"appcast_url": "%SPARKLE_FEED_URL%"},
                },
            )
        else:
            process[0]["Arguments"] = {"url": "https://example.com/Widget.dmg"}
        self.recipe(DOWNLOAD_ID, {"Input": download_input, "Process": process})
        self.recipe(
            INSTALL_ID,
            {
                "Input": {"NAME": "Widget"},
                "ParentRecipe": DOWNLOAD_ID,
                "Process": [{"Processor": "InstallFromDMG"}],
            },
        )

    def override(self, sets_feed: bool = True) -> str:
        path = os.path.join(self.overrides, "Widget.install.recipe")
        payload: Dict[str, Any] = {
            "Identifier": TARGET,
            "ParentRecipe": INSTALL_ID,
            "Input": {"NAME": "Widget"},
        }
        if sets_feed:
            payload["Input"]["SPARKLE_FEED_URL"] = RECIPE_FEED
        with open(path, "wb") as handle:
            plistlib.dump(payload, handle)
        return path

    def entry(self, override_path: str) -> Dict[str, Any]:
        return {
            "app": "Widget",
            "path": self.path,
            "bundle_id": "com.example.Widget",
            "installed_version": "7.1",
            "recipe": "Widget.install",
            "recipe_identifier": INSTALL_ID,
            "override_identifier": TARGET,
            "override_path": override_path,
            "state": "ready",
        }

    def survey(
        self,
        feeds: ScriptedFeeds,
        verdict: str = "current",
        override_path: Optional[str] = None,
        declared: str = APP_FEED,
    ) -> recipe_feeds.FeedCheck:
        override_path = self.override() if override_path is None else override_path
        checks = [{"target": TARGET, "app": "Widget", "verdict": verdict}]
        records = recipe_feeds.survey(
            [self.entry(override_path)],
            checks,
            {self.path: declared} if declared else {},
            "27.2",
            self.support,
            NO_RETRY,
            self.index,
            self.repos,
            feeds,
        )
        self.assertEqual(len(records), 1)
        recipe_feeds.publish(self.support, records)
        return records[0]

    def publish_checks(self, verdict: str) -> None:
        error = artifacts.publish(
            os.path.join(self.support, "recipe-checks.json"),
            resolutions.RECIPE_CHECKS_SCHEMA,
            {
                "checks": [
                    {
                        "app": "Widget",
                        "recipe": "Widget.install",
                        "target": TARGET,
                        "installed_version": "7.1",
                        "verdict": verdict,
                        "note": "installed 7.1; the recipe offers 7.1.1 (recipe)"
                        if verdict == "update-available"
                        else "",
                        "offered_path": "/tmp/Widget-7.1.1.dmg",
                        "rate_limited": False,
                        "carried_from_utc": "",
                    }
                ],
                "cache_dir": "",
            },
        )
        self.assertEqual(error, "")

    def stale_feeds(self) -> ScriptedFeeds:
        return ScriptedFeeds(
            {
                APP_FEED: (200, appcast(("11287", "7.1.1"), ("11253", "7.1")), ""),
                RECIPE_FEED: (200, appcast(("11253", "7.1")), ""),
            }
        )


class StaleRecipeFeed(FeedCase):
    def test_a_newer_release_on_the_apps_own_feed_blocks_with_the_set_command(self) -> None:
        self.chain()
        override_path = self.override(sets_feed=True)
        record = self.survey(self.stale_feeds(), override_path=override_path)
        self.assertEqual(record["state"], recipe_feeds.STATE_STALE)
        self.assertEqual(record["recipe_feed_input"], recipe_feeds.INPUT_OVERRIDE)
        self.assertEqual(
            (record["recipe_latest_version"], record["recipe_latest_build"]), ("7.1", "11253")
        )
        self.assertEqual(len(recipe_feeds.blocking([record])), 1)
        rows = recipe_feeds.resolve(self.status_path)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["category"], recipe_feeds.CATEGORY)
        self.assertTrue(row["blocks_light"])
        name = row["items"][0]["name"]
        for expected in ("Widget", "7.1 (11253)", APP_FEED, "7.1.1 (11287)", RECIPE_FEED):
            self.assertIn(expected, name)
        self.assertEqual(
            shlex.split(row["items"][0]["command"]),
            [
                "/usr/libexec/PlistBuddy",
                "-c",
                "Set :Input:SPARKLE_FEED_URL " + APP_FEED,
                override_path,
                "&&",
                "autopkg",
                "run",
                "-v",
                TARGET,
            ],
        )

    def test_an_override_without_the_key_gets_add(self) -> None:
        self.chain(parent_sets_feed=True)
        override_path = self.override(sets_feed=False)
        record = self.survey(self.stale_feeds(), override_path=override_path)
        self.assertEqual(record["recipe_feed_input"], recipe_feeds.INPUT_CHAIN)
        self.assertEqual(record["recipe_feed_url"], RECIPE_FEED)
        command = recipe_feeds.resolve(self.status_path)[0]["items"][0]["command"]
        self.assertEqual(
            shlex.split(command)[:4],
            [
                "/usr/libexec/PlistBuddy",
                "-c",
                "Add :Input:SPARKLE_FEED_URL string " + APP_FEED,
                override_path,
            ],
        )

    def test_a_recipe_reading_no_feed_input_blocks_with_no_command(self) -> None:
        self.chain(reads_feed=False, parent_sets_feed=False)
        feeds = ScriptedFeeds({APP_FEED: (200, appcast(("11287", "7.1.1")), "")})
        record = self.survey(feeds, override_path=self.override(sets_feed=False))
        self.assertEqual(record["state"], recipe_feeds.STATE_STALE)
        self.assertEqual(record["recipe_feed_input"], recipe_feeds.INPUT_NOT_TAKEN)
        # Only the app's feed: there is no recipe feed to read.
        self.assertEqual(feeds.asked, [APP_FEED])
        row = recipe_feeds.resolve(self.status_path)[0]
        self.assertTrue(row["blocks_light"])
        self.assertEqual(row["items"][0]["command"], "")
        self.assertIn("Check for Updates", row["command_note"])

    def test_a_yaml_override_is_unread_and_hands_over_no_command(self) -> None:
        self.chain()
        yaml_path = os.path.join(self.overrides, "Widget.install.recipe.yaml")
        with open(yaml_path, "w") as handle:
            handle.write("Identifier: local.install.Widget\n")
        record = self.survey(self.stale_feeds(), override_path=yaml_path)
        self.assertEqual(record["recipe_feed_input"], recipe_feeds.INPUT_UNREAD)
        self.assertIn("YAML", record["recipe_feed_note"])
        self.assertEqual(recipe_feeds.resolve(self.status_path)[0]["items"][0]["command"], "")

    def test_the_stale_app_is_not_also_confirmed_current(self) -> None:
        self.chain()
        self.survey(self.stale_feeds())
        self.publish_checks("current")
        confirmed = [
            row
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
        ]
        self.assertEqual(confirmed, [])


class CuratedServiceFeed(FeedCase):
    """A Squirrel app declares no appcast, so its measured CURATED_FEEDS service is asked."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(self_updaters.CURATED_FEEDS, CURATED, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        # A chain that reads SPARKLE_FEED_URL, so a PlistBuddy command would be built if the
        # curated feed were treated as an appcast.
        self.chain()

    def service(self, version: str) -> ScriptedFeeds:
        body = '{{"url": "https://example.com/Widget.zip", "version": "{}"}}'.format(version)
        return ScriptedFeeds({SERVICE: (200, body.encode(), "")})

    def test_a_newer_release_on_the_service_blocks_with_no_command(self) -> None:
        feeds = self.service("7.1.1")
        record = self.survey(feeds, declared="")
        self.assertEqual(record["app_feed_url"], SERVICE)
        self.assertEqual(record["state"], recipe_feeds.STATE_STALE)
        self.assertEqual(record["latest_version"], "7.1.1")
        self.assertEqual(record["recipe_feed_input"], recipe_feeds.INPUT_NOT_APPCAST)
        # Only the service: no recipe feed is read for a feed no recipe input can take.
        self.assertEqual(feeds.asked, [SERVICE])
        row = recipe_feeds.resolve(self.status_path)[0]
        self.assertTrue(row["blocks_light"])
        self.assertIn(SERVICE, row["items"][0]["name"])
        self.assertEqual(row["items"][0]["command"], "")
        self.assertIn("Check for Updates", row["command_note"])

    def test_a_service_level_with_the_bundle_agrees(self) -> None:
        record = self.survey(self.service("7.1"), declared="")
        self.assertEqual(record["state"], recipe_feeds.STATE_AGREES)
        self.assertEqual(recipe_feeds.resolve(self.status_path), [])

    def test_a_declared_appcast_is_asked_rather_than_the_service(self) -> None:
        feeds = ScriptedFeeds({APP_FEED: (200, appcast(("11253", "7.1")), "")})
        record = self.survey(feeds)
        self.assertEqual(record["state"], recipe_feeds.STATE_AGREES)
        self.assertEqual(feeds.asked, [APP_FEED])

    def test_an_app_with_neither_is_no_feed_and_asks_nothing(self) -> None:
        with mock.patch.dict(self_updaters.CURATED_FEEDS, {}, clear=True):
            record = self.survey(ScriptedFeeds({}), declared="")
        self.assertEqual(record["state"], recipe_feeds.STATE_NO_FEED)


class CuratedServiceCooldown(FeedCase):
    """Behind its curated service, a recipe-judged app is held by light 3's cooldown."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(self_updaters.CURATED_FEEDS, CURATED, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chain()
        self.config: Dict[str, Any] = {"autopkg": {"cooldown": True, "scanner_report_path": ""}}

    def survey_at(
        self, now: float, verdict: str = "current", offered_path: str = ""
    ) -> recipe_feeds.FeedCheck:
        """One light 3 pass: the cooldown opened, the cross-check, the pass finished."""
        state = release_holds.open_pass(
            self.config, self.support, self.index, self.repos, {}, set(), now=now, zone=ZONE
        )
        check: Dict[str, Any] = {"target": TARGET, "app": "Widget", "verdict": verdict}
        if offered_path:
            check.update(offered_path=offered_path, offered_version="7.1.1")
        records = recipe_feeds.survey(
            [self.entry(self.override())],
            [check],
            {},
            "27.3",
            self.support,
            NO_RETRY,
            self.index,
            self.repos,
            ScriptedFeeds({SERVICE: (200, b'{"version": "7.1.1"}', "")}),
            holds=state,
        )
        release_holds.finish(state)
        recipe_feeds.publish(self.support, records)
        return records[0]

    def test_inside_its_wait_it_is_held_and_not_confirmed_current(self) -> None:
        now = at(2026, 12, 21, 12)  # a Monday: cooled 16h on, Tuesday 04:00
        record = self.survey_at(now)
        self.assertEqual(record["state"], recipe_feeds.STATE_STALE)
        self.assertEqual(record["release_hold"]["state"], cooldown.STATE_COOLING)
        self.assertEqual(recipe_feeds.blocking([record]), [])
        rows = recipe_feeds.resolve(self.status_path)
        self.assertEqual(
            [(row["title_key"], row["blocks_light"]) for row in rows],
            [("recipe-feeds.held-cooling", False)],
        )
        self.assertIn("offers 7.1.1", rows[0]["items"][0]["name"])
        self.assertIn("starts blocking", rows[0]["items"][0]["name"])
        self.publish_checks("current")
        confirmed = [
            row
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
        ]
        self.assertEqual(confirmed, [])

    def test_past_its_wait_it_is_stale_and_blocks(self) -> None:
        self.survey_at(at(2026, 12, 21, 12))
        record = self.survey_at(at(2026, 12, 22, 5))
        self.assertEqual(record["release_hold"]["state"], cooldown.STATE_BLOCKING)
        rows = recipe_feeds.resolve(self.status_path)
        self.assertEqual([row["blocks_light"] for row in rows], [True])

    def test_an_update_the_recipe_found_is_held_by_the_recipe_not_the_service(self) -> None:
        record = self.survey_at(at(2026, 12, 21, 12), "update-available")
        self.assertEqual(record["state"], recipe_feeds.STATE_UPDATE_CONFIRMED)
        self.assertNotIn(release_holds.HOLD_KEY, record)
        # Still recorded, so the service's history exists when the app is next behind it alone.
        recorded, _ = first_seen.load(self.support)
        self.assertIn(first_seen.service_key("com.example.Widget"), recorded)

    def test_the_recipes_earlier_sighting_of_the_same_release_is_the_clock(self) -> None:
        earlier = at(2026, 12, 18, 9)
        folder = os.path.join(self.root, "cache", TARGET, "downloads")
        recipes: Dict[str, Any] = {
            TARGET: {
                "releases": [
                    {
                        "version": "7.1.1",
                        "sha256": "ab" * 32,
                        "first_seen_utc": first_seen.epoch_stamp(earlier),
                        "version_first_seen_utc": first_seen.epoch_stamp(earlier),
                        "file": "Widget.dmg",
                        "identity": "",
                        "seeded": False,
                        "restarted_from_sha256": "",
                        "restarted_utc": "",
                        "kept": "",
                    }
                ],
                "block_started_utc": "",
                "blocking": False,
            }
        }
        self.assertEqual(first_seen.save(self.support, recipes), "")
        now = at(2026, 12, 21, 12)
        record = self.survey_at(now, offered_path=os.path.join(folder, "Widget.dmg"))
        hold = record["release_hold"]
        self.assertEqual(hold["install_first_seen_utc"], first_seen.epoch_stamp(earlier))
        self.assertEqual(hold["state"], cooldown.STATE_BLOCKING)

    def test_a_recheck_closes_a_held_row_once_installed_and_never_makes_it_block(self) -> None:
        self.survey_at(at(2026, 12, 21, 12))
        rows, unmeasured, _ = recipe_feeds.rechecked(self.status_path)
        self.assertEqual([row["blocks_light"] for row in rows], [False])
        self.bundle("7.1.1", "11287")
        rows, unmeasured, _ = recipe_feeds.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured), ([], {}))


class MeasuredSquirrelEntries(unittest.TestCase):
    def test_github_desktops_entry_lifts_the_rollout_gate_and_names_a_version(self) -> None:
        # Measured 2026-12-15: without skipGuidCheck the service answers 204 to any version, and
        # without a version 404, so a URL missing either reads as unread, never as current.
        url = self_updaters.CURATED_FEEDS["com.github.GitHubClient"]["url"]
        self.assertIn("skipGuidCheck=1", url)
        self.assertIn("version=0.0.0", url)


class FeedAgreesOrIsUnread(FeedCase):
    def test_an_agreeing_feed_is_no_finding_and_the_confirmation_says_both(self) -> None:
        self.chain()
        feeds = ScriptedFeeds({APP_FEED: (200, appcast(("11253", "7.1")), "")})
        record = self.survey(feeds)
        self.assertEqual(record["state"], recipe_feeds.STATE_AGREES)
        self.assertEqual(recipe_feeds.resolve(self.status_path), [])
        # The recipe's feed is read only for a stale record.
        self.assertEqual(feeds.asked, [APP_FEED])
        self.publish_checks("current")
        confirmed = [
            row
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
        ][0]
        self.assertIn("verified against that feed", confirmed["detail"])
        self.assertEqual(confirmed["items"][0]["name"], "Widget 7.1 (its own feed agrees)")

    def test_an_unread_feed_leaves_the_recipe_verdict_and_says_it_was_not_read(self) -> None:
        self.chain()
        feeds = ScriptedFeeds({APP_FEED: (503, b"", "")})
        record = self.survey(feeds)
        self.assertEqual(record["state"], recipe_feeds.STATE_UNREAD)
        self.assertEqual(recipe_feeds.blocking([record]), [])
        self.assertEqual(recipe_feeds.resolve(self.status_path), [])
        self.publish_checks("current")
        confirmed = [
            row
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
        ][0]
        name = confirmed["items"][0]["name"]
        self.assertTrue(name.startswith("Widget 7.1 (its own feed was not read: "), name)
        self.assertIn("HTTP 503", name)
        self.assertNotIn("agrees", name)

    def test_no_cross_check_artifact_claims_no_agreement(self) -> None:
        self.publish_checks("current")
        confirmed = [
            row
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
        ][0]
        self.assertEqual(
            confirmed["items"][0]["name"], "Widget 7.1 (its own feed was not cross-checked)"
        )

    def test_a_bundle_declaring_no_feed_is_never_fetched(self) -> None:
        record = self.survey(ScriptedFeeds({}), declared="")
        self.assertEqual(record["state"], recipe_feeds.STATE_NO_FEED)

    def test_a_check_with_no_verdict_is_not_compared_and_not_fetched(self) -> None:
        for verdict in ("seeded", "error", "unknown"):
            with self.subTest(verdict=verdict):
                record = self.survey(ScriptedFeeds({}), verdict=verdict)
                self.assertEqual(record["state"], recipe_feeds.STATE_NOT_COMPARED)


class UpdateAvailableIsNotCountedTwice(FeedCase):
    def test_an_update_the_feed_confirms_is_a_note_on_the_update_row_only(self) -> None:
        self.chain()
        record = self.survey(self.stale_feeds(), verdict="update-available")
        self.assertEqual(record["state"], recipe_feeds.STATE_UPDATE_CONFIRMED)
        self.assertEqual(recipe_feeds.blocking([record]), [])
        self.assertEqual(recipe_feeds.resolve(self.status_path), [])
        self.publish_checks("update-available")
        rows = resolutions.resolve_autopkg_updates(
            self.status_path, operator_cache=os.path.join(self.root, "operator-cache")
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            rows[0]["items"][0]["name"],
            "Widget installed 7.1; the recipe offers 7.1.1 (recipe) "
            "(its own feed agrees: it offers 7.1.1 (11287))",
        )


class Recheck(FeedCase):
    def test_the_installed_release_clears_and_an_unreadable_bundle_does_not(self) -> None:
        self.chain()
        self.survey(self.stale_feeds())
        rows, unmeasured, not_looked = recipe_feeds.rechecked(self.status_path)
        self.assertEqual((len(rows), unmeasured, not_looked), (1, {}, ""))
        os.unlink(os.path.join(self.path, "Contents", "Info.plist"))
        rows, unmeasured, _ = recipe_feeds.rechecked(self.status_path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(unmeasured, {self.path: "bundle unreadable"})
        self.bundle("7.1.1", "11287")
        rows, unmeasured, _ = recipe_feeds.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured), ([], {}))

    def test_a_missing_artifact_verifies_nothing(self) -> None:
        _, _, not_looked = recipe_feeds.rechecked(self.status_path)
        self.assertNotEqual(not_looked, "")


class Registered(unittest.TestCase):
    def test_the_category_blocks_light_three_and_rechecks_from_disk(self) -> None:
        entry = categories.by_key()[recipe_feeds.CATEGORY]
        self.assertEqual(
            (entry["light"], entry["blocks"], entry["recheck"]),
            (categories.LIGHT_THIRDPARTY, True, categories.RECHECK_ARTIFACT_AND_DISK),
        )

    def test_every_reading_maps_to_a_declared_state(self) -> None:
        self.assertTrue(set(recipe_feeds.STATE_BY_READING.values()) <= set(recipe_feeds.STATES))
        # Every self_updaters state a Sparkle reading can reach, under both compared verdicts, is
        # mapped or deliberately unread; not_declared never arises for a feed that was asked.
        for verdict in recipe_feeds.COMPARED_VERDICTS:
            for state in (
                self_updaters.STATE_BEHIND,
                self_updaters.STATE_CURRENT,
                self_updaters.STATE_HELD,
            ):
                self.assertIn((verdict, state), recipe_feeds.STATE_BY_READING)
            self.assertNotIn((verdict, self_updaters.STATE_UNKNOWN), recipe_feeds.STATE_BY_READING)


if __name__ == "__main__":
    unittest.main()
