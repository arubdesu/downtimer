"""Apps compared against their own updater's feed: every feed and bundle here is a fixture.

The fetcher raises on any URL it was not scripted for, so "never asked" is an assertion.
"""

import datetime
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import zoneinfo
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import categories
import cooldown
import dtconfig
import first_seen
import release_holds
import self_updaters

CURSOR_ID = "com.todesktop.230313mzl4w4u92"
CURSOR_URL = self_updaters.CURATED_FEEDS[CURSOR_ID]["url"]
APPCAST_URL = "https://example.com/appcast.xml"
NO_RETRY = {"attempts_per_set": 1, "sets": 1, "initial_backoff_seconds": 0}


def appcast(*items: Tuple[str, str, str], channel: str = "") -> bytes:
    """An appcast of (build, short version, minimum macOS) items, Sparkle 2 element style."""
    entries = []
    for build, short, minimum in items:
        entries.append(
            "<item><title>{1}</title>{3}<sparkle:version>{0}</sparkle:version>"
            "<sparkle:shortVersionString>{1}</sparkle:shortVersionString>"
            '{2}<enclosure url="https://example.com/a.zip" length="1"/></item>'.format(
                build,
                short,
                "<sparkle:minimumSystemVersion>{}</sparkle:minimumSystemVersion>".format(minimum)
                if minimum
                else "",
                "<sparkle:channel>{}</sparkle:channel>".format(channel) if channel else "",
            )
        )
    return (
        '<?xml version="1.0" encoding="utf-8"?><rss version="2.0" '
        'xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle"><channel>'
        + "".join(entries)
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


class UpdaterCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-updaters-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)

    def app(self, name: str, short: str, build: str) -> str:
        contents = os.path.join(self.root, "Applications", name + ".app", "Contents")
        os.makedirs(contents, exist_ok=True)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": short, "CFBundleVersion": build}, handle)
        return os.path.dirname(contents)

    def entry(
        self, path: str, state: str = "no_install_recipe", bundle_id: str = "x"
    ) -> Dict[str, Any]:
        return {
            "app": os.path.basename(path)[:-4],
            "path": path,
            "state": state,
            "bundle_id": bundle_id,
        }

    def survey(
        self,
        entries: List[Dict[str, Any]],
        feeds: ScriptedFeeds,
        updaters: Optional[Dict[str, str]] = None,
        sparkle: Optional[Dict[str, str]] = None,
        macos: str = "27.2",
    ) -> Dict[str, self_updaters.UpdaterRecord]:
        records = self_updaters.survey(
            entries, updaters or {}, sparkle or {}, macos, self.support, NO_RETRY, feeds
        )
        return {record["app"]: record for record in records}


class Survey(UpdaterCase):
    def test_cursor_behind_its_curated_service_is_behind(self) -> None:
        path = self.app("Cursor", "3.25.9", "3.25.9")
        feeds = ScriptedFeeds({CURSOR_URL: (200, b'{"version":"3.28.7","commitSha":"x"}', "")})
        record = self.survey(
            [self.entry(path, bundle_id=CURSOR_ID)], feeds, {path: self_updaters.UPDATER_SQUIRREL}
        )["Cursor"]
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)
        self.assertEqual(
            (record["installed_version"], record["latest_version"]), ("3.25.9", "3.28.7")
        )
        self.assertEqual(feeds.asked, [CURSOR_URL])

    def test_a_declared_appcast_compares_build_with_build(self) -> None:
        # Marketing versions equal, builds apart: Sparkle orders by sparkle:version.
        path = self.app("Widget", "7.0.2", "11016")
        feeds = ScriptedFeeds({APPCAST_URL: (200, appcast(("11020", "7.0.2", "13.5")), "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)

    def test_level_with_the_appcast_is_current(self) -> None:
        path = self.app("Widget", "7.0.2", "11016")
        feeds = ScriptedFeeds(
            {APPCAST_URL: (200, appcast(("11016", "7.0.2", ""), ("10509", "7.0.1", "")), "")}
        )
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_a_release_needing_a_newer_macos_is_held_not_offered(self) -> None:
        path = self.app("Widget", "1.0", "10")
        feed = appcast(("20", "2.0", "28.0"), ("10", "1.0", "14.0"))
        feeds = ScriptedFeeds({APPCAST_URL: (200, feed, "")})
        record = self.survey(
            [self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL}, macos="27.2"
        )["Widget"]
        self.assertEqual(record["state"], self_updaters.STATE_HELD)
        self.assertIn("28.0", record["note"])

    def test_a_held_item_equal_but_for_a_trailing_zero_is_not_newer(self) -> None:
        # `(5300,) < (5300, 0)` in Python, so an unpadded order calls the held item newer.
        path = self.app("Widget", "1.0", "5300")
        feed = appcast(("5300.0", "1.0", "28.0"), ("5300", "1.0", "14.0"))
        feeds = ScriptedFeeds({APPCAST_URL: (200, feed, "")})
        record = self.survey(
            [self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL}, macos="27.2"
        )["Widget"]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_a_release_capped_below_this_macos_is_not_offered(self) -> None:
        # Sparkle skips an item whose maximumSystemVersion is below the running macOS.
        path = self.app("Widget", "1.0", "10")
        feed = appcast(("20", "2.0", ""), ("10", "1.0", "")).replace(
            b"<sparkle:version>20<",
            b"<sparkle:maximumSystemVersion>26.9</sparkle:maximumSystemVersion>"
            b"<sparkle:version>20<",
        )
        feeds = ScriptedFeeds({APPCAST_URL: (200, feed, "")})
        record = self.survey(
            [self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL}, macos="27.2"
        )["Widget"]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_a_beta_channel_item_is_not_offered(self) -> None:
        path = self.app("Widget", "1.0", "10")
        beta = appcast(("20", "2.0b1", ""), channel="beta").replace(
            b"</channel></rss>", appcast(("10", "1.0", "")).split(b"<channel>")[1]
        )
        feeds = ScriptedFeeds({APPCAST_URL: (200, beta, "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_a_doctype_is_refused_before_parsing(self) -> None:
        path = self.app("Widget", "1.0", "10")
        hostile = (
            b'<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x "y">]>'
            + appcast(("20", "2.0", "")).split(b"?>", 1)[1]
        )
        feeds = ScriptedFeeds({APPCAST_URL: (200, hostile, "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_UNKNOWN)
        self.assertIn("DOCTYPE", record["note"])

    def test_a_malformed_feed_is_unknown_never_current(self) -> None:
        path = self.app("Widget", "1.0", "10")
        feeds = ScriptedFeeds({APPCAST_URL: (200, b"<rss><channel><item>", "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_UNKNOWN)

    def test_an_unreachable_feed_is_unknown(self) -> None:
        path = self.app("Cursor", "3.25.9", "3.25.9")
        feeds = ScriptedFeeds({CURSOR_URL: (0, b"", "curl 6 for x: could not resolve host")})
        record = self.survey([self.entry(path, bundle_id=CURSOR_ID)], feeds)["Cursor"]
        self.assertEqual(record["state"], self_updaters.STATE_UNKNOWN)
        self.assertFalse(self_updaters.blocking([record]))

    def test_an_updater_with_no_declared_feed_is_listed_not_asked(self) -> None:
        path = self.app("Codex", "26.1", "22391")
        feeds = ScriptedFeeds({})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"})["Codex"]
        self.assertEqual(record["state"], self_updaters.STATE_NOT_DECLARED)
        self.assertEqual(feeds.asked, [])

    def test_an_app_autopkg_or_a_manager_owns_is_never_asked(self) -> None:
        feeds = ScriptedFeeds({})
        entries = [
            self.entry(self.app("Ready", "1", "1"), state="ready", bundle_id=CURSOR_ID),
            self.entry(self.app("Munki", "1", "1"), state="munki_managed", bundle_id=CURSOR_ID),
            self.entry(self.app("Store", "1", "1"), state="mac_app_store", bundle_id=CURSOR_ID),
        ]
        updaters = {entry["path"]: "sparkle" for entry in entries}
        sparkle = {entry["path"]: APPCAST_URL for entry in entries}
        self.assertEqual(self.survey(entries, feeds, updaters, sparkle), {})
        self.assertEqual(feeds.asked, [])

    def test_a_windows_build_in_the_feed_is_never_the_newest_release(self) -> None:
        # A cross-platform appcast lists every OS; Sparkle offers only the macOS enclosures.
        path = self.app("Widget", "1.0", "10")
        feed = appcast(("30", "3.0", ""), ("10", "1.0", "")).replace(
            b'<enclosure url="https://example.com/a.zip" length="1"/></item>',
            b'<enclosure url="https://example.com/a.exe" length="1" sparkle:os="windows"/></item>',
            1,
        )
        feeds = ScriptedFeeds({APPCAST_URL: (200, feed, "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_a_build_number_against_a_marketing_shaped_feed_version_is_unknown(self) -> None:
        # sparkle:version 2.4.0 with no shortVersionString against CFBundleVersion 1234: the two
        # are different numbering schemes, so neither current nor behind was measured.
        path = self.app("Widget", "2.3.0", "1234")
        feeds = ScriptedFeeds({APPCAST_URL: (200, appcast(("2.4.0", "", "")), "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_UNKNOWN)

    def test_a_marketing_shaped_feed_version_equal_to_the_installed_one_is_current(self) -> None:
        path = self.app("Widget", "2.4.0", "1234")
        feeds = ScriptedFeeds({APPCAST_URL: (200, appcast(("2.4.0", "", "")), "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)

    def test_builds_in_two_schemes_are_ordered_as_sparkle_orders_them(self) -> None:
        # (installed version, installed build, feed build, feed version, state). Sparkle compares
        # sparkle:version with CFBundleVersion and nothing else: what it offers is what the app's
        # updater installs, and the marketing versions beside a not-offered build only show
        # current when they are equal.
        cases = (
            # 1234 orders above 2.4.0.1, so Sparkle offers nothing; 2.3.0 < 2.4.0 is no remedy.
            ("2.3.0", "1234", "2.4.0.1", "2.4.0", self_updaters.STATE_UNKNOWN),
            # 1300 orders above 2.4.0, so Sparkle offers it although the marketing versions match.
            ("2.4.0", "2.4.0", "1300", "2.4.0", self_updaters.STATE_BEHIND),
            # A plain counter against a dotted one where they are compatible: 42 < 42.1.
            ("1.0", "42", "42.1", "1.0.1", self_updaters.STATE_BEHIND),
            # Not offered, and the marketing versions agree: current.
            ("2.4.0", "1234", "2.4.0.1", "2.4.0", self_updaters.STATE_CURRENT),
        )
        for number, (
            installed_version,
            installed_build,
            feed_build,
            feed_version,
            state,
        ) in enumerate(cases):
            with self.subTest(installed=installed_build, feed=feed_build):
                # Its own app and feed URL per case, so no case is answered from another's cache.
                name, url = "Widget{}".format(number), "https://example.com/{}.xml".format(number)
                path = self.app(name, installed_version, installed_build)
                feeds = ScriptedFeeds({url: (200, appcast((feed_build, feed_version, "")), "")})
                record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: url})[
                    name
                ]
                self.assertEqual(record["latest_build"], feed_build)
                self.assertEqual(record["state"], state)

    def test_the_newest_item_is_chosen_as_sparkle_orders_builds(self) -> None:
        # version_key reads 1.2b3.1 as (1, 2, 1), above 1.2.0.1; Sparkle orders the beta below
        # the installed 1.2 and offers 1.2.0.1, so selecting by any other order calls it current.
        path = self.app("Widget", "1.2", "1.2")
        feed = appcast(("1.2b3.1", "1.2b3", ""), ("1.2.0.1", "1.2.0.1", ""))
        feeds = ScriptedFeeds({APPCAST_URL: (200, feed, "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual((record["latest_build"], record["state"]), ("1.2.0.1", "behind"))

    def test_a_held_item_is_newer_only_as_sparkle_orders_it(self) -> None:
        # The held 1.2b3.1 is older than the offered 1.2.0.1 by Sparkle's order: not held newer.
        offered = self_updaters.parse_appcast(
            appcast(("1.2b3.1", "1.2b3", "28.0"), ("1.2.0.1", "1.2.0.1", "")), "27.2"
        )
        self.assertNotIn("held_newer", offered)

    def test_a_superscript_digit_is_not_a_number_and_never_raises(self) -> None:
        # str.isdigit accepts ² and int() refuses it; Sparkle's decimalDigitCharacterSet is Nd.
        self.assertEqual(self_updaters.sparkle_kind("²"), "string")
        self.assertEqual(self_updaters.sparkle_kind("٣"), "number")
        self.assertEqual(self_updaters.sparkle_compare("1.٣", "1.3"), 0)
        self.assertEqual(self_updaters.sparkle_compare("1²", "1.2"), -1)
        path = self.app("Widget", "1²", "1²")
        feeds = ScriptedFeeds({APPCAST_URL: (200, appcast(("1.2", "1.2", "")), "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)

    def test_a_spaced_prerelease_orders_as_sparkle_orders_it_not_as_it_reads(self) -> None:
        # Sparkle 2's tail rule reads the longer version's next part, which for "1.0 beta" is the
        # space - a separator, so the longer version is newer - and its own test of the reading
        # people expect, SUAssertAscending(@"1.0 beta", @"1.0"), is commented out in
        # SUVersionComparisonTest.m. Following Sparkle, not the eye, is what keeps behind meaning
        # "the updater would offer it". Without the space, a prerelease is older.
        self.assertEqual(self_updaters.sparkle_parts("1.0 beta"), ["1", ".", "0", " ", "beta"])
        self.assertEqual(self_updaters.sparkle_compare("1.0 beta", "1.0"), 1)
        self.assertEqual(self_updaters.sparkle_compare("1.0", "1.0 beta"), -1)
        self.assertEqual(self_updaters.sparkle_compare("1.0b1", "1.0"), -1)

    def test_the_comparator_agrees_with_sparkles_own_cases(self) -> None:
        # A sample of SUVersionComparisonTest.m; the port matched all 44 of its assertions.
        for installed, latest, order in (
            ("1.0", "1.0.0", 0),
            ("0.1", "0.0.1", 1),
            ("1.5.5-335d3e2", "1.5.6-b252311", -1),
            ("1.1.0b1", "1.1.0b2", -1),
            ("1.0b1", "1.0", -1),
            ("1234", "2.4.0", 1),
        ):
            with self.subTest(installed=installed, latest=latest):
                self.assertEqual(self_updaters.sparkle_compare(installed, latest), order)

    def test_an_unused_app_is_left_to_the_removal_list(self) -> None:
        # apps_unused already blocks it with removal as the remedy; Open App would reset usage.
        path = self.app("Cursor", "3.25.9", "3.25.9")
        unused = dict(self.entry(path, bundle_id=CURSOR_ID), usage="unused")
        feeds = ScriptedFeeds({})
        self.assertEqual(self.survey([unused], feeds, {path: "squirrel"}), {})
        self.assertEqual(feeds.asked, [])

    def test_an_app_with_no_updater_and_no_curated_feed_is_not_recorded(self) -> None:
        entries = [self.entry(self.app("Plain", "1", "1"))]
        self.assertEqual(self.survey(entries, ScriptedFeeds({})), {})

    def test_a_fresh_answer_is_not_asked_again_and_a_failed_ask_carries_it(self) -> None:
        path = self.app("Cursor", "3.25.9", "3.25.9")
        entries = [self.entry(path, bundle_id=CURSOR_ID)]
        self.survey(entries, ScriptedFeeds({CURSOR_URL: (200, b'{"version":"3.28.7"}', "")}))
        quiet = ScriptedFeeds({})
        self.assertEqual(self.survey(entries, quiet)["Cursor"]["state"], self_updaters.STATE_BEHIND)
        self.assertEqual(quiet.asked, [])
        cache = self_updaters.load_cache(self.support)
        cache[CURSOR_URL]["checked_epoch"] = int(time.time()) - 13 * 3600
        self_updaters.save_cache(self.support, cache)
        record = self.survey(entries, ScriptedFeeds({CURSOR_URL: (0, b"", "curl 7")}))["Cursor"]
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)
        self.assertTrue(record["carried_from_utc"])
        self.assertIn("as fetched", record["note"])


class Rows(UpdaterCase):
    def publish(self, records: List[self_updaters.UpdaterRecord]) -> str:
        self_updaters.publish(self.support, records)
        return os.path.join(self.support, "status.json")

    def behind_cursor(self) -> self_updaters.UpdaterRecord:
        path = self.app("Cursor", "3.25.9", "3.25.9")
        feeds = ScriptedFeeds({CURSOR_URL: (200, b'{"version":"3.28.7"}', "")})
        return self.survey([self.entry(path, bundle_id=CURSOR_ID)], feeds)["Cursor"]

    def test_behind_blocks_and_hands_over_the_app_path(self) -> None:
        record = self.behind_cursor()
        rows = self_updaters.resolve(self.publish([record]))
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["blocks_light"])
        self.assertEqual(rows[0]["category"], self_updaters.CATEGORY)
        self.assertEqual(rows[0]["items"][0]["path"], record["path"])
        self.assertIn("3.25.9 -> 3.28.7", rows[0]["items"][0]["name"])

    def test_unsettled_apps_are_one_advisory_row(self) -> None:
        path = self.app("Codex", "26.1", "22391")
        record = self.survey([self.entry(path)], ScriptedFeeds({}), {path: "sparkle"})["Codex"]
        rows = self_updaters.resolve(self.publish([record]))
        self.assertEqual([row["blocks_light"] for row in rows], [False])

    def test_recheck_after_the_update_clears_and_before_it_keeps_it(self) -> None:
        record = self.behind_cursor()
        status_path = self.publish([record])
        rows, unmeasured, why = self_updaters.rechecked(status_path)
        self.assertEqual((len(rows), why), (1, ""))
        self.app("Cursor", "3.28.7", "3.28.7")
        rows, unmeasured, why = self_updaters.rechecked(status_path)
        self.assertEqual((rows, unmeasured, why), ([], {}, ""))

    def test_an_unreadable_bundle_on_recheck_is_unmeasured_not_cleared(self) -> None:
        record = self.behind_cursor()
        status_path = self.publish([record])
        os.unlink(os.path.join(record["path"], "Contents", "Info.plist"))
        rows, unmeasured, _ = self_updaters.rechecked(status_path)
        self.assertEqual(len(rows), 1)
        self.assertIn(record["path"], unmeasured)

    def test_a_recheck_that_cannot_compare_is_unmeasured_not_cleared(self) -> None:
        # The feed names a build and no short version; the relaunched bundle reports no build.
        path = self.app("Widget", "1.0", "100")
        feeds = ScriptedFeeds({APPCAST_URL: (200, appcast(("101", "", "")), "")})
        record = self.survey([self.entry(path)], feeds, {path: "sparkle"}, {path: APPCAST_URL})[
            "Widget"
        ]
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)
        status_path = self.publish([record])
        with open(os.path.join(path, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump({"CFBundleShortVersionString": "1.1"}, handle)
        rows, unmeasured, _ = self_updaters.rechecked(status_path)
        self.assertEqual([row["blocks_light"] for row in rows], [True])
        self.assertIn(path, unmeasured)

    def test_an_uninstalled_app_closes_whatever_state_it_was_in(self) -> None:
        path = self.app("Codex", "26.1", "22391")
        record = self.survey([self.entry(path)], ScriptedFeeds({}), {path: "sparkle"})["Codex"]
        self.assertEqual(record["state"], self_updaters.STATE_NOT_DECLARED)
        status_path = self.publish([record])
        shutil.rmtree(path)
        rows, unmeasured, why = self_updaters.rechecked(status_path)
        self.assertEqual((rows, unmeasured, why), ([], {}, ""))

    def test_a_missing_artifact_verifies_nothing(self) -> None:
        _, _, why = self_updaters.rechecked(os.path.join(self.support, "status.json"))
        self.assertTrue(why)

    def test_the_category_is_registered(self) -> None:
        self.assertIn(self_updaters.CATEGORY, categories.by_key())


if __name__ == "__main__":
    unittest.main()


class ScriptedOffer:
    """A `recipe_offer` answering per recipe identifier; anything unscripted fails the test."""

    def __init__(self, answers: Dict[str, Dict[str, Any]]) -> None:
        self.answers = answers
        self.asked: List[str] = []

    def __call__(self, entry: Any) -> Dict[str, Any]:
        recipe = str(entry.get("download_recipe", ""))
        self.asked.append(recipe)
        if recipe not in self.answers:
            raise AssertionError("recipe asked that was not scripted: " + recipe)
        return dict(self.answers[recipe])


class DownloadRecipe(UpdaterCase):
    """A Sparkle app that sets its feed in code is asked through its `.download` recipe."""

    RECIPE = "com.github.example.download.VirtualBuddy"

    def run_survey(self, path: str, offer: ScriptedOffer) -> self_updaters.UpdaterRecord:
        entry = dict(self.entry(path), download_recipe=self.RECIPE)
        records = self_updaters.survey(
            [entry],
            {path: "sparkle"},
            {},
            "27.2",
            self.support,
            NO_RETRY,
            ScriptedFeeds({}),
            recipe_offer=offer,
        )
        return records[0]

    def test_the_recipes_version_settles_an_undeclared_feed(self) -> None:
        path = self.app("VirtualBuddy", "2.2.1", "212")
        record = self.run_survey(path, ScriptedOffer({self.RECIPE: {"version": "2.2.1"}}))
        self.assertEqual(record["state"], self_updaters.STATE_CURRENT)
        self.assertEqual(record["feed_kind"], self_updaters.FEED_DOWNLOAD_RECIPE)
        self.assertIn(self.RECIPE, self_updaters.describe_record(record))

    def test_a_newer_release_from_the_recipe_is_behind_and_blocks(self) -> None:
        path = self.app("VirtualBuddy", "2.2.1", "212")
        record = self.run_survey(path, ScriptedOffer({self.RECIPE: {"version": "2.3.0"}}))
        self.assertEqual(record["state"], self_updaters.STATE_BEHIND)
        self.assertEqual(self_updaters.blocking([record]), [record])

    def test_a_recipe_that_could_not_answer_stays_not_declared_with_its_reason(self) -> None:
        path = self.app("VirtualBuddy", "2.2.1", "212")
        offer = ScriptedOffer({self.RECIPE: {"error": "x runs Foo, which autopkg does not ship"}})
        record = self.run_survey(path, offer)
        self.assertEqual(record["state"], self_updaters.STATE_NOT_DECLARED, "never current")
        self.assertIn("autopkg does not ship", record["note"])

    def test_a_fresh_answer_is_not_asked_again(self) -> None:
        path = self.app("VirtualBuddy", "2.2.1", "212")
        offer = ScriptedOffer({self.RECIPE: {"version": "2.2.1"}})
        self.run_survey(path, offer)
        self.run_survey(path, offer)
        self.assertEqual(offer.asked, [self.RECIPE], "a --check costs a download; cached 12h")

    def test_without_a_download_recipe_nothing_is_asked(self) -> None:
        path = self.app("VirtualBuddy", "2.2.1", "212")
        offer = ScriptedOffer({})
        records = self_updaters.survey(
            [self.entry(path)],
            {path: "sparkle"},
            {},
            "27.2",
            self.support,
            NO_RETRY,
            ScriptedFeeds({}),
            recipe_offer=offer,
        )
        self.assertEqual(records[0]["state"], self_updaters.STATE_NOT_DECLARED)
        self.assertEqual(offer.asked, [])

    def test_a_curated_appcast_answers_before_the_recipe_is_asked(self) -> None:
        # A curated appcast is the updater's own channel and one GET; the recipe is a download.
        bundle_id = "codes.rambo.VirtualBuddy"
        url = self_updaters.CURATED_FEEDS[bundle_id]["url"]
        path = self.app("VirtualBuddy", "2.2.1", "430")
        entry = dict(self.entry(path, bundle_id=bundle_id), download_recipe=self.RECIPE)
        feeds = ScriptedFeeds({url: (200, appcast(("440", "2.3", "14.0")), "")})
        offer = ScriptedOffer({})
        records = self_updaters.survey(
            [entry], {path: "sparkle"}, {}, "27.2", self.support, NO_RETRY, feeds, offer
        )
        self.assertEqual(records[0]["feed_kind"], self_updaters.FEED_SPARKLE)
        self.assertEqual(records[0]["state"], self_updaters.STATE_BEHIND)
        self.assertEqual((feeds.asked, offer.asked), ([url], []))


class CuratedTable(unittest.TestCase):
    def test_every_entry_is_a_kind_the_survey_reads(self) -> None:
        readers = {self_updaters.FEED_SPARKLE: (), self_updaters.FEED_JSON_VERSION: ("field",)}
        for bundle_id, feed in self_updaters.CURATED_FEEDS.items():
            with self.subTest(bundle_id=bundle_id):
                self.assertIn(feed["kind"], readers)
                self.assertTrue(feed["url"].startswith("https://"), feed["url"])
                for key in readers[feed["kind"]]:
                    self.assertTrue(feed.get(key), "{} needs {!r}".format(feed["kind"], key))


# An update service as CURATED_FEEDS records one, and one whose URL carries this Mac's Darwin
# release, as Slack's does. Bundle ids are fixtures, so the real table's entries are not relied on.
SERVICE_ID = "com.example.Service"
SERVICE_URL = "https://updates.example.com/service/latest?version=0.0.0"
DARWIN_ID = "com.example.Darwin"
DARWIN_URL = "https://updates.example.com/darwin?os_version={darwin}"
SERVICE_FEEDS = {
    SERVICE_ID: {"kind": self_updaters.FEED_JSON_VERSION, "url": SERVICE_URL, "field": "version"},
    DARWIN_ID: {"kind": self_updaters.FEED_JSON_VERSION, "url": DARWIN_URL, "field": "version"},
}
GITHUB_ID = "com.github.GitHubClient"
ZONE = zoneinfo.ZoneInfo("America/New_York")
HOUR = 3600.0


def at(year: int, month: int, day: int, hour: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, tzinfo=ZONE).timestamp()


def sighting(version: str, epoch: float) -> Dict[str, Any]:
    """A service's release as `first_seen.observe_version` records it: a version, no bytes."""
    stamp = first_seen.epoch_stamp(epoch)
    return {
        "version": version,
        "sha256": "",
        "first_seen_utc": stamp,
        "version_first_seen_utc": stamp,
        "file": "",
        "identity": "",
        "seeded": False,
        "restarted_from_sha256": "",
        "restarted_utc": "",
        "kept": "",
    }


class ServiceCooldown(UpdaterCase):
    """A release an update service names is held and released by light 3's cooldown rules."""

    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.dict(self_updaters.CURATED_FEEDS, SERVICE_FEEDS)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.status_path = os.path.join(self.support, "status.json")
        self.config: Dict[str, Any] = {"autopkg": {"cooldown": True, "scanner_report_path": ""}}

    def seed(
        self, releases: List[Dict[str, Any]], block_started: float = 0, bundle_id: str = SERVICE_ID
    ) -> None:
        """What earlier light runs recorded for the service, written as `finish` writes it."""
        recipes: Dict[str, Any] = {
            first_seen.service_key(bundle_id): {
                "releases": releases,
                "block_started_utc": first_seen.epoch_stamp(block_started) if block_started else "",
                "blocking": False,
            }
        }
        self.assertEqual(first_seen.save(self.support, recipes), "")

    def light(
        self,
        now: float,
        latest: str = "4.0.1",
        installed: str = "4.0.0",
        bundle_id: str = SERVICE_ID,
        url: str = SERVICE_URL,
    ) -> self_updaters.UpdaterRecord:
        """One light 3 pass: the cooldown opened, the survey, the pass finished and published."""
        path = self.app("Service", installed, installed)
        state = release_holds.open_pass(
            self.config, self.support, {}, self.root, {}, set(), now=now, zone=ZONE
        )
        # The service gives a date, as GitHub Desktop's does; nothing may read it.
        body = '{{"version": "{}", "pub_date": "2020-01-01T00:00:00Z"}}'.format(latest).encode()
        records = self_updaters.survey(
            [self.entry(path, bundle_id=bundle_id)],
            {path: self_updaters.UPDATER_SQUIRREL},
            {},
            "27.3",
            self.support,
            NO_RETRY,
            ScriptedFeeds({url: (200, body, "")}),
            holds=state,
        )
        self.lines = release_holds.finish(state)
        self_updaters.publish(self.support, records)
        return records[0]

    def rows(self) -> List[Tuple[str, bool]]:
        return [
            (row["title_key"], row["blocks_light"])
            for row in self_updaters.resolve(self.status_path)
        ]

    def test_a_release_inside_its_wait_is_held_and_blocks_nothing(self) -> None:
        now = at(2026, 12, 21, 12)  # a Monday: cooled 16h on, Tuesday 04:00
        record = self.light(now)
        hold = record["release_hold"]
        self.assertEqual((record["state"], hold["state"]), ("behind", cooldown.STATE_COOLING))
        self.assertEqual(hold["held_by"], cooldown.HELD_COOLING)
        self.assertEqual(hold["blocks_from_utc"], first_seen.epoch_stamp(now + 16 * HOUR))
        self.assertEqual(self_updaters.blocking([record]), [])
        self.assertEqual(self.rows(), [("self-updating.held-cooling", False)])
        (item,) = self_updaters.resolve(self.status_path)[0]["items"]
        self.assertIn("4.0.1 first seen here " + first_seen.epoch_stamp(now), item["name"])
        self.assertIn("starts blocking " + hold["blocks_from_utc"], item["name"])
        # Keyed apart from any recipe: a "/" is never in a recipe identifier's cache folder.
        recorded, _ = first_seen.load(self.support)
        self.assertEqual(
            [entry["version"] for entry in recorded["update-service/" + SERVICE_ID]["releases"]],
            ["4.0.1"],
        )
        self.assertNotIn("released_utc", record)
        self.assertTrue(
            any(
                "cooling: Service 4.0.1" in line
                for line in release_holds.countdown_lines([record], now, "app")
            )
        )

    def test_past_the_wait_and_the_gap_it_blocks(self) -> None:
        seen = at(2026, 12, 21, 12)  # Monday; cooled Tuesday 04:00, after the 16h wait
        now = at(2026, 12, 22, 5)
        # The last block started Monday 10:00, so the 24h gap holds it until Tuesday 10:00.
        self.seed([sighting("4.0.1", seen)], block_started=at(2026, 12, 21, 10))
        hold = self.light(now)["release_hold"]
        self.assertEqual((hold["state"], hold["held_by"]), ("cooling", cooldown.HELD_GAP))
        self.assertEqual(hold["blocks_from_utc"], first_seen.epoch_stamp(at(2026, 12, 22, 10)))
        # Past both, it blocks, and the block's start is recorded for the next gap.
        self.seed([sighting("4.0.1", seen)], block_started=at(2026, 12, 21, 0))
        record = self.light(now)
        self.assertEqual(record["release_hold"]["state"], cooldown.STATE_BLOCKING)
        self.assertEqual(self_updaters.blocking([record]), [record])
        self.assertEqual(self.rows(), [("self-updating.behind", True)])
        recorded, _ = first_seen.load(self.support)
        service = recorded[first_seen.service_key(SERVICE_ID)]
        self.assertEqual(
            (service["blocking"], service["block_started_utc"]), (True, first_seen.epoch_stamp(now))
        )

    def test_a_release_first_seen_72_hours_ago_blocks_even_when_the_gap_would_hold_it(self) -> None:
        now = at(2026, 12, 22, 12)  # a Tuesday
        # A release a day for four days, so W and the gap are 72h, and a block 30h ago.
        daily = [
            sighting("4.0.{}".format(n), now - (72 + 24 * (5 - n)) * HOUR) for n in range(1, 6)
        ]
        self.seed(daily, block_started=now - 30 * HOUR)
        hold = self.light(now, latest="4.0.5", installed="4.0.4")["release_hold"]
        self.assertEqual(hold["wait_hours"], 72.0)
        self.assertEqual(hold["state"], cooldown.STATE_BLOCKING)
        # Twelve hours younger, the gap holds it.
        younger = daily[:-1] + [sighting("4.0.5", now - 60 * HOUR)]
        self.seed(younger, block_started=now - 30 * HOUR)
        hold = self.light(now, latest="4.0.5", installed="4.0.4")["release_hold"]
        self.assertEqual((hold["state"], hold["held_by"]), ("cooling", cooldown.HELD_GAP))

    def test_a_block_due_on_another_weekday_waits_for_tuesday_or_thursday(self) -> None:
        seen = at(2026, 12, 19, 10)  # Saturday: cooled Sunday 02:00, Tuesday is 62h after seen
        self.seed([sighting("4.0.1", seen)])
        hold = self.light(seen + 16 * HOUR)["release_hold"]
        self.assertEqual((hold["state"], hold["held_by"]), ("cooling", cooldown.HELD_WEEKDAY))
        self.assertEqual(hold["blocks_from_utc"], first_seen.epoch_stamp(at(2026, 12, 22)))
        self.seed([sighting("4.0.1", seen)])
        self.assertEqual(
            self.light(at(2026, 12, 22))["release_hold"]["state"], cooldown.STATE_BLOCKING
        )

    def test_github_desktops_hold_names_its_check_for_updates(self) -> None:
        url = self_updaters.CURATED_FEEDS[GITHUB_ID]["url"]
        self.light(at(2026, 12, 21, 12), bundle_id=GITHUB_ID, url=url)
        (row,) = self_updaters.resolve(self.status_path)
        (item,) = row["items"]
        self.assertIn(
            "install early: GitHub Desktop > About GitHub Desktop > Check for Updates, which "
            "skips the staged rollout",
            item["name"],
        )
        self.assertIn("Check for Updates", row["command_note"])

    def test_a_recheck_closes_a_held_row_once_installed_and_never_makes_it_block(self) -> None:
        self.light(at(2026, 12, 21, 12))
        rows, unmeasured, why = self_updaters.rechecked(self.status_path)
        self.assertEqual(
            ([(row["title_key"], row["blocks_light"]) for row in rows], why),
            ([("self-updating.held-cooling", False)], ""),
        )
        self.app("Service", "4.0.1", "4.0.1")
        rows, unmeasured, why = self_updaters.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured, why), ([], {}, ""))

    def test_with_the_cooldown_off_it_blocks_at_once_and_still_records_the_sighting(self) -> None:
        self.config["autopkg"]["cooldown"] = False
        record = self.light(at(2026, 12, 21, 12))
        self.assertNotIn(release_holds.HOLD_KEY, record)
        self.assertEqual(self.rows(), [("self-updating.behind", True)])
        recorded, _ = first_seen.load(self.support)
        self.assertIn(first_seen.service_key(SERVICE_ID), recorded)

    def test_the_service_url_carries_this_macs_darwin_release(self) -> None:
        # The scripted fetcher refuses any URL but the filled one, so asking with the
        # placeholder, or with another Mac's release, fails here.
        filled = DARWIN_URL.replace("{darwin}", "99.1.0")
        with mock.patch.object(self_updaters.os, "uname") as uname:
            uname.return_value.release = "99.1.0"
            record = self.light(at(2026, 12, 21, 12), bundle_id=DARWIN_ID, url=filled)
        self.assertEqual(record["feed_url"], filled)


class MeasuredServiceEntries(unittest.TestCase):
    def test_slacks_service_is_asked_with_this_macs_darwin_release(self) -> None:
        slack = self_updaters.CURATED_FEEDS["com.tinyspeck.slackmacgap"]
        # Measured 2026-12-18: Slack answers `invalid_arguments` without `channel`, and only
        # with an `os_version`, which must be this Mac's rather than one written here.
        self.assertIn("os_version=" + self_updaters.DARWIN_PLACEHOLDER, slack["url"])
        self.assertIn("channel=prod", slack["url"])
        self.assertIn("version=0.0.0", slack["url"])
        filled = self_updaters.curated_url(slack, darwin="27.3.0")
        self.assertIn("os_version=27.3.0", filled)
        self.assertNotIn("{", filled)

    def test_no_fixed_rollout_grace_remains_a_setting(self) -> None:
        # The 7-day grace broke the cooldown's 72-hour maximum and was removed 2026-12-19.
        self.assertNotIn("AutopkgRolloutGraceDays", dtconfig.PREFERENCE_KEY_MAP)
        self.assertNotIn("rollout_grace_days", dtconfig.FALLBACK_DEFAULTS["autopkg"])
        catalog = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "app",
            "Sources",
            "Downtimer",
            "SettingsCatalog.swift",
        )
        with open(catalog, encoding="utf-8") as handle:
            self.assertNotIn("AutopkgRolloutGraceDays", handle.read())
