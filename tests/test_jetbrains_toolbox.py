"""JetBrains Toolbox: what it installed leaves the recipe pipeline, and currency is never assumed.

Every Toolbox directory and bundle is a fixture under a temp root, and the feed is a runner that
answers only the codes and type each URL asks for, so no test reads this Mac's Toolbox or reaches
JetBrains. The feed figures are the ones measured on 2026-10-14.
"""

import contextlib
import functools
import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
import urllib.parse
from typing import Any, ContextManager, Dict, List, Optional, Tuple

import app_usage
import artifacts
import checks_autopkg
import dtcommon
import jetbrains_toolbox
import recheck_scenes
import recipe_index
import resolution_model
import resolutions
from test_executable_absence import managed_index, provenance_index, usage_index

RELEASES = {
    "release": {
        "PCP": ("2026.2.3", "262.10968.92", "2026-09-18"),
        "GO": ("2026.2.3", "262.10968.67", "2026-09-16"),
        "IIU": ("2026.2.3", "262.10968.63", "2026-09-16"),
        "GW": ("2026.2.2", "262.10315.114", "2026-09-03"),
    },
    "eap": {"IIU": ("2026.3", "263.4567.12", "2026-10-09")},
}
# Fails once and resigns, so a feed outage costs no backoff sleep.
NO_RETRY = {"attempts_per_set": 1, "sets": 1, "initial_backoff_seconds": 0}
# The bundle and the channel each IDE gets unless a test says otherwise.
IDES = {
    "PyCharm": ("PyCharm-P", "2026.2.3", "PY-262.10968.92", "Release"),
    "GoLand": ("Goland", "2026.2.3", "GO-262.10968.67", "Release"),
    "IntelliJ IDEA": ("IDEA-U", "2026.2.3", "IU-262.10968.63", "Release"),
    "Gateway": ("Gateway", "2026.2.2", "GW-262.10315.114", "Release"),
}


class FakeFeed:
    """JetBrains' release feed, answering exactly the codes and type a URL asks for."""

    def __init__(
        self,
        releases: Optional[Dict[str, Dict[str, Tuple[str, str, str]]]] = None,
        exit_code: int = 0,
    ) -> None:
        self.releases = RELEASES if releases is None else releases
        self.exit_code = exit_code
        self.asked: List[Tuple[str, List[str]]] = []

    def __call__(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        del timeout
        url = urllib.parse.urlparse(argv[-1])
        assert url.netloc == "data.services.jetbrains.com", argv
        query = urllib.parse.parse_qs(url.query)
        feed_type, codes = query["type"][0], query["code"][0].split(",")
        assert query["latest"] == ["true"], argv
        self.asked.append((feed_type, codes))
        if self.exit_code:
            return self.exit_code, "", "curl: (22) The requested URL returned error: 503"
        # A dict comprehension over the asked codes alone, so an unasked product never answers.
        answer = {
            code: [
                {"version": figures[0], "build": figures[1], "date": figures[2], "type": feed_type}
            ]
            for code in codes
            for figures in [self.releases.get(feed_type, {}).get(code)]
            if figures
        }
        return 0, json.dumps(answer), ""


class ToolboxRoot(unittest.TestCase):
    def setUp(self) -> None:
        # realpath: /var/folders is a link to /private/var, and provenance compares real paths.
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.toolbox = os.path.join(self.root, "Toolbox")
        self.apps = os.path.join(self.root, "Applications")
        self.support = os.path.join(self.root, "support")
        for directory in (os.path.join(self.toolbox, "channels"), self.apps, self.support):
            os.makedirs(directory)
        self.status_path = os.path.join(self.support, "status.json")
        self.config: Dict[str, Any] = {
            "status_path": self.status_path,
            "retry": NO_RETRY,
            "autopkg": {"toolbox_currency_enabled": True},
        }

    def ide(self, name: str, version: str = "", bundle_version: str = "") -> str:
        """A bundle as Toolbox leaves it, with an executable so it is code to patch."""
        tool_id, default_version, default_build, _ = IDES.get(name, ("X", "1.0", "X-1.0", ""))
        contents = os.path.join(self.apps, name + ".app", "Contents")
        os.makedirs(os.path.join(contents, "MacOS"), exist_ok=True)
        with open(os.path.join(contents, "MacOS", tool_id.lower()), "w") as handle:
            handle.write("#!/bin/sh\n")
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            plistlib.dump(
                {
                    "CFBundleExecutable": tool_id.lower(),
                    "CFBundleIdentifier": "com.jetbrains." + tool_id.lower(),
                    "CFBundleShortVersionString": version or default_version,
                    "CFBundleVersion": bundle_version or default_build,
                },
                handle,
            )
        return os.path.dirname(contents)

    def state(self, tools: List[Dict[str, Any]]) -> None:
        """state.json plus each tool's channel file, as Toolbox 3.8 writes them."""
        entries = []
        for tool in tools:
            channel_id = "{}-0000".format(tool["toolId"])
            entries.append(
                {
                    "channelId": channel_id,
                    "toolId": tool["toolId"],
                    "displayName": tool["name"],
                    "displayVersion": tool.get("display", "2026.2.3"),
                    "buildNumber": tool.get("build", "262.10968.92"),
                    "installLocation": tool["path"],
                }
            )
            with open(os.path.join(self.toolbox, "channels", channel_id + ".json"), "w") as handle:
                json.dump(
                    {
                        "channel": {
                            "updateFilter": {
                                "quality_filter": {
                                    "name": tool.get("quality", "Release"),
                                    "order_value": 10000,
                                }
                            }
                        },
                        "tool": {"toolId": tool["toolId"], "salesCode": "XX"},
                    },
                    handle,
                )
        with open(os.path.join(self.toolbox, "state.json"), "w") as handle:
            json.dump({"version": 1, "appVersion": "3.8.1.88030", "tools": entries}, handle)

    def install(self, *names: str) -> None:
        """Each named IDE on disk and in state.json, as IDES describes it."""
        self.state(
            [
                {
                    "toolId": IDES[name][0],
                    "name": name,
                    "path": self.ide(name),
                    "quality": IDES[name][3],
                }
                for name in names
            ]
        )

    def run_check(
        self, feed: Optional[FakeFeed] = None, removal: Optional[set] = None
    ) -> Tuple[List[str], List[dtcommon.LightFailure]]:
        state = jetbrains_toolbox.load_state(self.toolbox)
        details, failures, _ = jetbrains_toolbox.check(
            self.config, state, removal or set(), feed or FakeFeed()
        )
        return details, failures

    def records(self) -> Dict[str, Dict[str, Any]]:
        with open(os.path.join(self.support, jetbrains_toolbox.RECORDS_NAME)) as handle:
            return {record["name"]: record for record in json.load(handle)["tools"]}


class AToolboxIDENeverReachesRecipeMatching(ToolboxRoot):
    """PyCharm matched `PyCharm.install`, a recipe that installs a different product elsewhere."""

    LOOKUP: Dict[str, Dict[str, List[recipe_index.RecipeOption]]] = {
        "pycharm": {
            "install": [
                {
                    "identifier": "com.github.hansen-m.install.pycharm",
                    "shortname": "PyCharm",
                    "recipe_type": "install",
                    "repo": "hansen-m-recipes",
                    "repo_configured": True,
                }
            ]
        }
    }

    def classify(self, toolbox_paths: Optional[set]) -> checks_autopkg.MapEntry:
        installed = checks_autopkg.scan_installed_apps([self.apps])
        entries = checks_autopkg.refresh_map_entries(
            installed,
            self.LOOKUP,
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            {},
            "",
            toolbox_paths=toolbox_paths,
        )
        return next(entry for entry in entries if entry["app"] == "PyCharm")

    def test_an_app_at_an_install_location_is_toolbox_managed(self) -> None:
        self.install("PyCharm")
        entry = self.classify(jetbrains_toolbox.load_state(self.toolbox)["paths"])
        self.assertEqual(entry["state"], checks_autopkg.STATE_TOOLBOX_MANAGED)
        self.assertEqual(entry["recipe"], "", "it never reached recipe matching")
        self.assertIn(entry["state"], checks_autopkg.COVERED_ELSEWHERE_STATES)

    def test_without_toolbox_the_same_app_reaches_the_recipe(self) -> None:
        # The control: the lookup above really would have matched, so the test above is
        # measuring precedence and not an empty lookup.
        self.install("PyCharm")
        entry = self.classify(None)
        self.assertEqual(entry["recipe"], "PyCharm.install")
        self.assertNotIn(entry["state"], checks_autopkg.COVERED_ELSEWHERE_STATES)

    def test_a_malformed_state_json_changes_nothing(self) -> None:
        self.install("PyCharm")
        control = self.classify(None)
        for shape, body in (
            ("truncated", b'{"version": 1, "tools": [{"installLoc'),
            ("an array root", b"[]"),
            ("tools not a list", b'{"version": 1, "tools": {"a": 1}}'),
            ("not JSON", b"\xff\xfe nonsense"),
        ):
            with self.subTest(shape=shape):
                with open(os.path.join(self.toolbox, "state.json"), "wb") as handle:
                    handle.write(body)
                state = jetbrains_toolbox.load_state(self.toolbox)
                self.assertEqual(state["state"], jetbrains_toolbox.STATE_UNREADABLE)
                self.assertEqual(state["paths"], set())
                self.assertEqual(self.classify(state["paths"])["state"], control["state"])

    def test_an_unreadable_state_keeps_what_the_last_run_found_toolbox_owns(self) -> None:
        self.install("PyCharm")
        previous = self.classify(jetbrains_toolbox.load_state(self.toolbox)["paths"])
        with open(os.path.join(self.toolbox, "state.json"), "wb") as handle:
            handle.write(b'{"version": 1, "tools": [{"installLoc')
        state = jetbrains_toolbox.load_state(self.toolbox)
        paths = checks_autopkg.toolbox_owned_paths(state, {"PyCharm": previous})
        entry = self.classify(paths)
        # Unread is not "Toolbox owns nothing": the IDE must not be handed PyCharm.install.
        self.assertEqual(entry["state"], checks_autopkg.STATE_TOOLBOX_MANAGED)
        self.assertEqual(entry["recipe"], "")
        # Only an unreadable state.json falls back: an absent Toolbox owns nothing.
        absent = jetbrains_toolbox.load_state(os.path.join(self.root, "nowhere"))
        self.assertEqual(checks_autopkg.toolbox_owned_paths(absent, {"PyCharm": previous}), set())

    def test_the_written_map_keeps_toolbox_entries_for_the_unreadable_fallback(self) -> None:
        # The fallback reads the previous run's map off disk, so it is exercised through the
        # writer and the loader: a Toolbox entry has no recipe, and the load must keep it.
        self.install("PyCharm")
        previous = self.classify(jetbrains_toolbox.load_state(self.toolbox)["paths"])
        self.assertEqual((previous["state"], previous["recipe"]), ("toolbox_managed", ""))
        map_path = os.path.join(self.support, "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, [previous], {})
        existing = checks_autopkg.load_recipe_map(map_path)
        with open(os.path.join(self.toolbox, "state.json"), "wb") as handle:
            handle.write(b'{"version": 1, "tools": [{"installLoc')
        state = jetbrains_toolbox.load_state(self.toolbox)
        paths = checks_autopkg.toolbox_owned_paths(state, existing)
        self.assertEqual(paths, {os.path.realpath(previous["path"])})
        self.assertEqual(self.classify(paths)["state"], checks_autopkg.STATE_TOOLBOX_MANAGED)

    def test_an_absent_toolbox_manages_nothing_and_is_examined(self) -> None:
        state = jetbrains_toolbox.load_state(os.path.join(self.root, "nowhere"))
        self.assertEqual((state["state"], state["paths"]), (jetbrains_toolbox.STATE_ABSENT, set()))
        self.run_check()
        self.assertTrue(jetbrains_toolbox.examined(self.status_path))

    def test_an_unreadable_state_is_not_examined(self) -> None:
        with open(os.path.join(self.toolbox, "state.json"), "w") as handle:
            handle.write("{")
        details, failures = self.run_check()
        self.assertEqual(failures, [], "an unreadable state.json never fails the light")
        self.assertIn("nothing was compared", details[0])
        self.assertFalse(jetbrains_toolbox.examined(self.status_path))

    def test_paths_are_compared_real_and_expanded(self) -> None:
        bundle = self.ide("PyCharm")
        link = os.path.join(self.root, "linked")
        os.symlink(self.apps, link)
        with unittest.mock.patch.dict(os.environ, {"HOME": self.root}):
            self.state([{"toolId": "PyCharm-P", "name": "PyCharm", "path": "~/linked/PyCharm.app"}])
            paths = jetbrains_toolbox.load_state(self.toolbox)["paths"]
        self.assertTrue(jetbrains_toolbox.manages(paths, bundle))
        self.assertFalse(jetbrains_toolbox.manages(paths, os.path.join(self.apps, "Other.app")))
        # The other direction: state.json has the real path and the scan reached the bundle
        # through a link, as it does when ~/Applications is itself one.
        self.state([{"toolId": "PyCharm-P", "name": "PyCharm", "path": bundle}])
        paths = jetbrains_toolbox.load_state(self.toolbox)["paths"]
        self.assertTrue(jetbrains_toolbox.manages(paths, os.path.join(link, "PyCharm.app")))


class TheToolIdMapsToAFeedCode(ToolboxRoot):
    def test_the_four_measured_tools_are_asked_under_their_feed_codes(self) -> None:
        self.install("PyCharm", "GoLand", "IntelliJ IDEA", "Gateway")
        feed = FakeFeed()
        self.run_check(feed)
        self.assertEqual(feed.asked, [("release", ["GO", "GW", "IIU", "PCP"])])
        self.assertEqual(
            {name: record["currency"] for name, record in self.records().items()},
            dict.fromkeys(IDES, jetbrains_toolbox.CURRENCY_CURRENT),
        )

    def test_an_unknown_tool_id_is_unknown_and_never_current(self) -> None:
        self.state([{"toolId": "Fleet", "name": "Fleet", "path": self.ide("Fleet", "1.40")}])
        feed = FakeFeed()
        _, failures = self.run_check(feed)
        record = self.records()["Fleet"]
        self.assertEqual(record["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)
        self.assertIn("'Fleet'", record["reason"])
        self.assertEqual(feed.asked, [], "no feed code, so nothing is asked under a guess")
        self.assertEqual(failures, [])
        self.assertEqual(jetbrains_toolbox.verifications(self.status_path), [])

    def test_a_superseded_community_edition_is_unknown_not_current_on_its_frozen_line(
        self,
    ) -> None:
        # The feed answers the frozen line at exactly the installed version, which is the case
        # that would read current while Toolbox offers the successor.
        frozen = {"release": {"PCC": ("2025.3", "253.28294.336", "2025-12-08")}}
        path = self.ide("PyCharm CE", "2025.3", "PC-253.28294.336")
        self.state([{"toolId": "PyCharm-C", "name": "PyCharm CE", "path": path}])
        feed = FakeFeed(frozen)
        _, failures = self.run_check(feed)
        record = self.records()["PyCharm CE"]
        self.assertEqual(record["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)
        self.assertEqual(feed.asked, [])
        self.assertEqual(failures, [])
        self.assertEqual(jetbrains_toolbox.verifications(self.status_path), [])

    def test_an_unmapped_channel_quality_is_unknown(self) -> None:
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "GoLand",
                    "path": self.ide("GoLand"),
                    "quality": "Nightly",
                }
            ]
        )
        self.run_check()
        self.assertEqual(self.records()["GoLand"]["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)
        self.assertIn("'Nightly'", self.records()["GoLand"]["reason"])


class OneRequestPerChannelQuality(ToolboxRoot):
    def test_an_eap_channel_is_asked_with_type_eap_in_a_batch_of_its_own(self) -> None:
        self.state(
            [
                {"toolId": "PyCharm-P", "name": "PyCharm", "path": self.ide("PyCharm")},
                {"toolId": "Goland", "name": "GoLand", "path": self.ide("GoLand")},
                {
                    "toolId": "IDEA-U",
                    "name": "IntelliJ IDEA",
                    "quality": "EAP",
                    "path": self.ide("IntelliJ IDEA", "2026.3", "IU-263.1000.1"),
                },
            ]
        )
        feed = FakeFeed()
        self.run_check(feed)
        # The EAP code is asked of the release batch too: that channel also offers releases.
        self.assertEqual(
            sorted(feed.asked),
            [
                ("eap", ["IIU"]),
                ("release", ["GO", "IIU", "PCP"]),
            ],
        )
        idea = self.records()["IntelliJ IDEA"]
        self.assertEqual((idea["channel_type"], idea["latest_build"]), ("eap", "263.4567.12"))
        self.assertEqual(idea["currency"], jetbrains_toolbox.CURRENCY_BEHIND)

    def test_an_eap_tool_without_its_eap_figure_is_unknown_not_current(self) -> None:
        self.state(
            [
                {
                    "toolId": "IDEA-U",
                    "name": "IntelliJ IDEA",
                    "quality": "EAP",
                    "path": self.ide("IntelliJ IDEA", "2026.3", "IU-263.1000.1"),
                }
            ]
        )
        self.run_check(FakeFeed({"release": RELEASES["release"]}))
        self.assertEqual(
            self.records()["IntelliJ IDEA"]["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN
        )

    def test_a_cached_answer_is_not_asked_again_inside_the_window(self) -> None:
        self.install("PyCharm", "GoLand")
        self.run_check(FakeFeed())
        again = FakeFeed()
        self.run_check(again)
        self.assertEqual(again.asked, [])
        self.assertEqual(self.records()["PyCharm"]["latest_version"], "2026.2.3")

    def test_an_expired_entry_is_asked_again(self) -> None:
        self.install("PyCharm")
        self.run_check(FakeFeed())
        cache = os.path.join(self.support, jetbrains_toolbox.RELEASES_CACHE_NAME)
        with open(cache) as handle:
            payload = json.load(handle)
        stale = int(time.time()) - jetbrains_toolbox.RELEASES_TTL_SECONDS - 60
        for release in payload["releases"].values():
            release["fetched_epoch"] = stale
        with open(cache, "w") as handle:
            json.dump(payload, handle)
        again = FakeFeed()
        self.run_check(again)
        self.assertEqual(again.asked, [("release", ["PCP"])])

    def test_a_product_the_feed_omits_is_not_remembered(self) -> None:
        self.install("PyCharm", "GoLand")
        self.run_check(FakeFeed({"release": {"PCP": RELEASES["release"]["PCP"]}}))
        self.assertEqual(self.records()["GoLand"]["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)
        again = FakeFeed()
        self.run_check(again)
        self.assertEqual(again.asked, [("release", ["GO"])], "only the miss is asked again")

    def test_a_feed_outage_leaves_every_tool_unknown_and_fails_nothing(self) -> None:
        self.install("PyCharm", "GoLand")
        _, failures = self.run_check(FakeFeed(exit_code=22))
        self.assertEqual(failures, [])
        for record in self.records().values():
            self.assertEqual(record["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)
            self.assertIn("release feed unavailable", record["reason"])
        self.assertFalse(
            os.path.exists(os.path.join(self.support, jetbrains_toolbox.RELEASES_CACHE_NAME)),
            "a failed ask caches nothing",
        )

    def test_with_currency_off_nothing_is_asked(self) -> None:
        self.install("PyCharm")
        self.config["autopkg"]["toolbox_currency_enabled"] = False
        feed = FakeFeed()
        self.run_check(feed)
        self.assertEqual(feed.asked, [])
        self.assertEqual(
            self.records()["PyCharm"]["currency"], jetbrains_toolbox.CURRENCY_NOT_ASKED
        )
        titles = [row["title"] for row in jetbrains_toolbox.verifications(self.status_path)]
        self.assertEqual(titles, ["1 app JetBrains Toolbox installs"])
        self.assertEqual(jetbrains_toolbox.resolve(self.status_path), [])


class TheInstalledVersionIsTheBundles(ToolboxRoot):
    def test_info_plist_outranks_state_json(self) -> None:
        # state.json says 2026.2.3; the bundle on disk is what runs.
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "GoLand",
                    "display": "2026.2.3",
                    "path": self.ide("GoLand", "2026.2.2", "GO-262.10315.1"),
                }
            ]
        )
        self.run_check()
        record = self.records()["GoLand"]
        self.assertEqual(
            (record["installed_version"], record["version_source"]),
            ("2026.2.2", jetbrains_toolbox.VERSION_FROM_BUNDLE),
        )
        self.assertEqual(record["currency"], jetbrains_toolbox.CURRENCY_BEHIND)

    def test_display_version_is_the_fallback_and_says_so(self) -> None:
        path = self.ide("GoLand")
        with open(os.path.join(path, "Contents", "Info.plist"), "wb") as handle:
            handle.write(b"<plist><dict><key>CFBundle")
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "GoLand",
                    "display": "2026.2.3",
                    "build": "262.10968.67",
                    "path": path,
                }
            ]
        )
        details, _ = self.run_check()
        record = self.records()["GoLand"]
        self.assertEqual(
            (record["installed_version"], record["version_source"]),
            ("2026.2.3", jetbrains_toolbox.VERSION_FROM_STATE),
        )
        self.assertTrue(any("from state.json" in line for line in details), details)

    def test_no_version_anywhere_is_unknown(self) -> None:
        path = self.ide("GoLand")
        with open(os.path.join(path, "Contents", "Info.plist"), "wb") as handle:
            handle.write(b"[]")
        self.state([{"toolId": "Goland", "name": "GoLand", "display": "", "path": path}])
        self.run_check()
        self.assertEqual(self.records()["GoLand"]["currency"], jetbrains_toolbox.CURRENCY_UNKNOWN)

    def test_the_build_is_read_after_the_product_prefix(self) -> None:
        self.assertEqual(
            jetbrains_toolbox.read_bundle_versions(self.ide("PyCharm")),
            ("2026.2.3", "262.10968.92"),
        )


class OnlyBehindBlocks(ToolboxRoot):
    def test_behind_fails_the_light_under_its_category(self) -> None:
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "GoLand",
                    "path": self.ide("GoLand", "2026.2.2", "GO-262.10315.1"),
                },
                {"toolId": "PyCharm-P", "name": "PyCharm", "path": self.ide("PyCharm")},
            ]
        )
        _, failures = self.run_check()
        self.assertEqual(
            [(failure["reason"], failure["category"], failure["count"]) for failure in failures],
            [("toolbox_tools_behind", jetbrains_toolbox.CATEGORY, 1)],
        )
        rows = jetbrains_toolbox.resolve(self.status_path)
        self.assertEqual(
            [(row["title"], row["blocks_light"]) for row in rows],
            [("1 JetBrains tool behind their Toolbox channel", True)],
        )
        self.assertEqual(rows[0]["items"][0]["name"], "GoLand 2026.2.2 -> 2026.2.3")
        self.assertIn("released 2026-09-16", rows[0]["detail"])

    def test_a_missing_figure_on_either_side_is_unknown_never_current(self) -> None:
        for installed, latest in (("2026.2.3", ""), ("", "2026.2.3"), ("", "")):
            with self.subTest(installed=installed, latest=latest):
                self.assertEqual(
                    jetbrains_toolbox.currency_of(installed, "262.1", latest, "262.1"),
                    jetbrains_toolbox.CURRENCY_UNKNOWN,
                )

    def test_the_same_version_on_an_older_build_is_behind(self) -> None:
        self.state(
            [
                {
                    "toolId": "PyCharm-P",
                    "name": "PyCharm",
                    "path": self.ide("PyCharm", "2026.2.3", "PY-262.10968.10"),
                }
            ]
        )
        _, failures = self.run_check()
        self.assertEqual(len(failures), 1)

    def test_unknown_does_not_block_and_is_not_confirmed(self) -> None:
        self.state(
            [
                {"toolId": "Fleet", "name": "Fleet", "path": self.ide("Fleet")},
                {"toolId": "PyCharm-P", "name": "PyCharm", "path": self.ide("PyCharm")},
            ]
        )
        _, failures = self.run_check()
        self.assertEqual(failures, [])
        rows = jetbrains_toolbox.resolve(self.status_path)
        self.assertEqual(
            [(row["title"], row["blocks_light"]) for row in rows],
            [("1 Toolbox tool could not be compared", False)],
        )
        confirmed = jetbrains_toolbox.verifications(self.status_path)
        self.assertEqual([entry["name"] for entry in confirmed[0]["items"]], ["PyCharm 2026.2.3"])
        self.assertEqual(confirmed[0]["category"], jetbrains_toolbox.CATEGORY)

    def test_current_is_confirmed_through_the_report(self) -> None:
        self.install("PyCharm", "Gateway")
        self.run_check()
        # Every resolver runs, so everything else they would ask this Mac - dependency
        # signatures, autopkg's preference domain - is answered by a scratch machine.
        machine = recheck_scenes.Scene(os.path.join(self.root, "machine"))
        with machine.isolated():
            report = resolutions.build_report(machine.config, self.status_path)
        groups = [
            entry
            for entry in report["verifications"]
            if entry["category"] == jetbrains_toolbox.CATEGORY
        ]
        self.assertEqual([group["count"] for group in groups], [2])
        self.assertIn(jetbrains_toolbox.CATEGORY, report["checked"])
        self.assertFalse(
            [row for row in report["resolutions"] if row["category"] == jetbrains_toolbox.CATEGORY]
        )

    def test_an_unused_tool_is_left_to_the_removal_list(self) -> None:
        path = self.ide("GoLand", "2026.2.2", "GO-262.10315.1")
        self.state([{"toolId": "Goland", "name": "GoLand", "path": path}])
        _, failures = self.run_check(removal={path})
        self.assertEqual(failures, [], "an uninstall supersedes the update")
        self.assertEqual(jetbrains_toolbox.resolve(self.status_path), [])

    def test_the_command_is_quoted_and_names_toolbox_alone(self) -> None:
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "Go$(touch x)Land",
                    "path": self.ide("GoLand", "2026.2.2", "GO-262.10315.1"),
                }
            ]
        )
        self.run_check()
        row = jetbrains_toolbox.resolve(self.status_path)[0]
        self.assertEqual(row["command"], "open -a 'JetBrains Toolbox'")
        self.assertEqual(
            row["command"],
            resolution_model.shell_command(
                "open -a", resolution_model.shell_argument(jetbrains_toolbox.TOOLBOX_APP_NAME)
            ),
        )
        self.assertEqual([entry["command"] for entry in row["items"]], [""])


class TheLightHookStaysOutOfTheRecipeLogic(ToolboxRoot):
    def test_behind_survives_the_early_return_when_nothing_is_ready(self) -> None:
        # Light 3 returns early with no `.install` override; the Toolbox reason has to be in.
        light = self.run_light_with_nothing_ready()
        reasons = [failure["reason"] for failure in light["failures"]]
        self.assertIn("toolbox_tools_behind", reasons)
        # GoLand is Toolbox's, so no app is the light's to verify and an empty set fails nothing.
        self.assertNotIn("nothing_verified", reasons)

    def test_a_clean_mac_with_only_apples_apps_and_downtimer_passes(self) -> None:
        # The first check of a clean macOS 27.3.1 VM on 2026-12-26: Safari (`apple_bundled`)
        # and Downtimer (`updates_itself`) were the only apps, and light 3 failed as
        # `nothing_verified` with no row that could close it.
        light = self.run_light_with_nothing_ready(tools=[], entries=clean_vm_map_entries())
        self.assertEqual(light["failures"], [])
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(light["summary"], checks_autopkg.NOTHING_TO_VERIFY)

    def test_an_app_no_recipe_verifies_still_fails_as_nothing_verified(self) -> None:
        # An app the light is responsible for and could not verify is still a fail-closed gap.
        unverified = dict(
            clean_vm_map_entries()[0],
            app="Thing",
            bundle_id="com.example.thing",
            path="/Applications/Thing.app",
            state=checks_autopkg.STATE_NO_RECIPE,
        )
        light = self.run_light_with_nothing_ready(
            tools=[], entries=clean_vm_map_entries() + [unverified]
        )
        reasons = [failure["reason"] for failure in light["failures"]]
        self.assertEqual(reasons, ["nothing_verified"])
        self.assertFalse(light["passed"])

    def test_nothing_ready_replaces_the_previous_passes_recipe_checks(self) -> None:
        # resolutions turns an update-available check into a blocking row; one left by an
        # earlier pass must not outlive the pass that checked nothing.
        checks_path = os.path.join(self.support, checks_autopkg.RECIPE_CHECKS_FILENAME)
        artifacts.publish(
            checks_path,
            checks_autopkg.RECIPE_CHECKS_SCHEMA,
            {"checks": [{"target": "Gone", "verdict": "update-available"}], "cache_dir": ""},
        )
        self.run_light_with_nothing_ready()
        document, error = artifacts.load(checks_path, checks_autopkg.RECIPE_CHECKS_SCHEMA)
        self.assertEqual(error, "")
        self.assertEqual(document["checks"], [])

    def run_light_with_nothing_ready(
        self,
        tools: Optional[List[Dict[str, Any]]] = None,
        entries: Optional[List[Dict[str, Any]]] = None,
    ) -> Any:
        """Light 3 with no `.install` override. `tools` are Toolbox's, GoLand behind by default;
        `entries` replace the recipe map's classification, which is empty by default."""
        self.state(
            [
                {
                    "toolId": "Goland",
                    "name": "GoLand",
                    "path": self.ide("GoLand", "2026.2.2", "GO-262.10315.1"),
                }
            ]
            if tools is None
            else tools
        )
        state = jetbrains_toolbox.load_state(self.toolbox)
        usage: app_usage.UsageIndex = usage_index()
        patches: List[ContextManager[Any]] = [
            unittest.mock.patch.object(
                checks_autopkg.dependencies, "verify_for_light", return_value=([], [])
            ),
            unittest.mock.patch.object(
                resolution_model, "reachable_override_dirs", return_value=([], [])
            ),
            unittest.mock.patch.object(
                checks_autopkg.recipe_index, "load_index", return_value=({}, "fixture", None)
            ),
            unittest.mock.patch.object(checks_autopkg, "configured_repos", return_value=[]),
            unittest.mock.patch.object(
                checks_autopkg.recipe_index, "build_lookup", return_value={}
            ),
            unittest.mock.patch.object(checks_autopkg, "scan_installed_apps", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg.pkg_receipts,
                "read_receipts",
                return_value=([], "fixture receipts", ""),
            ),
            unittest.mock.patch.object(
                checks_autopkg, "open_shared_session", return_value=(None, "", "fixture session")
            ),
            unittest.mock.patch.object(checks_autopkg.app_usage, "load_usage", return_value=usage),
            unittest.mock.patch.object(
                checks_autopkg.munki_managed, "load_managed", return_value=managed_index()
            ),
            unittest.mock.patch.object(checks_autopkg.osquery_client, "close_session"),
            unittest.mock.patch.object(
                checks_autopkg.app_provenance, "load_provenance", return_value=provenance_index([])
            ),
            unittest.mock.patch.object(
                checks_autopkg, "survey_cli_tools", return_value=([], [], 0.0)
            ),
            unittest.mock.patch.object(checks_autopkg.cli_tools, "publish"),
            unittest.mock.patch.object(resolution_model, "index_override_stems", return_value={}),
            unittest.mock.patch.object(jetbrains_toolbox, "load_state", return_value=state),
            # autopkg's own cache, which the light walks, at a fixture path rather than the Mac's.
            unittest.mock.patch.object(
                resolutions,
                "operator_autopkg_cache",
                return_value=os.path.join(self.toolbox, "no-operator-cache"),
            ),
            # The feed, answered here: the light passes no runner, so the default is real curl.
            unittest.mock.patch.object(
                jetbrains_toolbox,
                "check",
                functools.partial(jetbrains_toolbox.check, runner=FakeFeed()),
            ),
        ]
        if entries is not None:
            patches.append(
                unittest.mock.patch.object(
                    checks_autopkg, "refresh_map_entries", return_value=entries
                )
            )
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for patch in patches:
            stack.enter_context(patch)
        return checks_autopkg.check_autopkg(
            dict(self.config, autopkg={"scope_check": False, "toolbox_currency_enabled": True}),
            bootstrap=False,
        )


def clean_vm_map_entries() -> List[Dict[str, Any]]:
    """The two entries of `autopkg-recipe-map.json` from a clean macOS 27.3.1 VM's first check
    on 2026-12-26: Downtimer, which its own updater keeps, and Safari, which macOS ships."""
    common: Dict[str, Any] = {
        "available_types": [],
        "confidence": "none",
        "days_idle": None,
        "days_until_unused": None,
        "download_recipe": "",
        "download_repo": "",
        "install_target": "",
        "install_target_note": "",
        "override_identifier": "",
        "override_path": "",
        "recipe": "",
        "recipe_identifier": "",
        "recipe_note": "",
        "repo": "",
        "repo_configured": False,
        "trusted": False,
        "usage": "unknown",
    }
    return [
        dict(
            common,
            app="Downtimer",
            architectures=["arm64"],
            bundle_id="com.github.arubdesu.downtimer",
            installed_version="0.1.0 (6bb1749b)",
            path="/Applications/Downtimer.app",
            state="updates_itself",
        ),
        dict(
            common,
            app="Safari",
            architectures=["arm64", "x86_64"],
            bundle_id="com.apple.Safari",
            installed_version="27.3.1",
            path="/Applications/Safari.app",
            state="apple_bundled",
        ),
    ]


if __name__ == "__main__":
    unittest.main()
