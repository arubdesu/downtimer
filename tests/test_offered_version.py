"""A recipe check is decided by the version its recipe offered against the bundle installed.

Two measured failures of the verdict it replaced, which read a download as an update and no
download as current:

- 2026-10-21..11-27, `thirdparty.log`: four `update-available` verdicts, each `current` on the
  next run. The first check that sees a release downloads it into downtimer's private cache, so
  the next finds nothing newer than that copy, while the installed app is still behind.
- 2026-12-01: Kaleidoscope.install was run in the operator's own cache at 05:12-05:15Z and
  installed 7.1.1 (11287). Light 3's check at 06:00:13Z downloaded
  Kaleidoscope-7.1.1-11287.app.zip into the private cache, which contained 7.0 and 7.1, and recorded
  `update-available` beside `installed_version` 7.1.1: a failing light for an installed update.

Every autopkg run is scripted, and every bundle, receipt and download is a fixture.
"""

import contextlib
import io
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
import zipfile
from typing import Any, Dict, List, Optional, Tuple, cast

import checks_autopkg
import download_versions
import dtcommon
import recheck_scenes
import recipe_feeds
import resolutions
import test_rate_limit
from test_light_promise import disagreements

TARGET = "local.install.Kaleidoscope"
BUNDLE_ID = "app.kaleidoscope.v4"
SINGLE_ATTEMPT = {"attempts_per_set": 1, "sets": 1}
APPCAST = "https://updates.example.com/v7/prod/appcast"


def bundle(root: str, name: str, short: str, build: str, bundle_id: str = BUNDLE_ID) -> str:
    contents = os.path.join(root, "Applications", name + ".app", "Contents")
    os.makedirs(contents, exist_ok=True)
    with open(os.path.join(contents, "Info.plist"), "wb") as handle:
        plistlib.dump(
            {
                "CFBundleIdentifier": bundle_id,
                "CFBundleShortVersionString": short,
                "CFBundleVersion": build,
            },
            handle,
        )
    return os.path.dirname(contents)


def zipped_app(path: str, name: str, short: str, build: str, bundle_id: str = BUNDLE_ID) -> str:
    """A vendor's `.app.zip`: the bundle at the top, its Info.plist the only member read."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    info = {
        "CFBundleIdentifier": bundle_id,
        "CFBundleShortVersionString": short,
        "CFBundleVersion": build,
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name + ".app/Contents/Info.plist", plistlib.dumps(info))
        archive.writestr(name + ".app/Contents/MacOS/" + name, b"\xcf\xfa\xed\xfe")
    return path


def receipt_steps(version: str, pathname: str) -> List[Dict[str, Any]]:
    """A `--check` receipt as autopkg 3.0.0 writes one: provider, downloader, end of check."""
    steps: List[Dict[str, Any]] = [{"Recipe input": {"CACHE_DIR": "/fixture"}}]
    if version:
        steps.append(
            {
                "Processor": "SparkleUpdateInfoProvider",
                "Input": {"appcast_url": APPCAST},
                "Output": {"url": "https://updates.example.com/x.zip", "version": version},
            }
        )
    steps.append(
        {"Processor": "URLDownloader", "Input": {}, "Output": {"pathname": pathname}},
    )
    steps.append({"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}})
    return steps


class OneCheck(unittest.TestCase):
    """`check_one_recipe` against a private cache, a scripted autopkg and a fixture bundle."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-offer-")
        self.addCleanup(shutil.rmtree, self.root)
        self.cache = os.path.join(self.root, "cache")
        self.downloads = os.path.join(self.cache, TARGET, "downloads")
        self.receipts = os.path.join(self.cache, TARGET, "receipts")
        os.makedirs(self.downloads)
        os.makedirs(self.receipts)

    def cached(self, version: str, build: str) -> str:
        return zipped_app(
            os.path.join(self.downloads, "Kaleidoscope-{}-{}.app.zip".format(version, build)),
            "Kaleidoscope",
            version,
            build,
        )

    def check(
        self,
        installed: Tuple[str, str],
        steps: Optional[List[Dict[str, Any]]],
        downloaded: str = "",
        bundle_id: str = BUNDLE_ID,
        operator_cache: str = "",
    ) -> Tuple[str, str, checks_autopkg.CheckFigures]:
        """The verdict for one run that writes `steps` as its receipt (None: writes none)."""
        path = bundle(self.root, "Kaleidoscope", installed[0], installed[1])
        entry = dict(
            test_rate_limit.ready_entry("Kaleidoscope", TARGET, installed[0]),
            path=path,
            bundle_id=bundle_id,
        )
        summary: Dict[str, Any] = {}
        if downloaded:
            summary["url_downloader_summary_result"] = {
                "summary_text": "The following new items were downloaded:",
                "data_rows": [{"download_path": downloaded}],
            }

        def autopkg(argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
            del timeout
            if argv[0] == download_versions.XAR:
                # What /usr/bin/xar says of a file that starts like a package and is not one.
                return 1, "", "Error opening xar archive: " + argv[2]
            report_path = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--report-"))
            with open(report_path, "wb") as handle:
                plistlib.dump({"failures": [], "summary_results": summary}, handle)
            if steps is not None:
                name = "local.install-receipt-{}.plist".format(time.strftime("%Y%m%d-%H%M%S"))
                with open(os.path.join(self.receipts, name), "wb") as handle:
                    plistlib.dump(steps, handle)
            return 0, "", ""

        with (
            unittest.mock.patch.object(dtcommon, "run", autopkg),
            unittest.mock.patch.object(dtcommon, "log"),
        ):
            return checks_autopkg.check_one_recipe(
                cast(checks_autopkg.MapEntry, entry),
                "/nonexistent/autopkg",
                [],
                SINGLE_ATTEMPT,
                self.cache,
                operator_cache,
            )


class TheMeasuredFailures(OneCheck):
    def test_a_release_already_cached_still_blocks_until_it_is_installed(self) -> None:
        # T38: the release was downloaded on an earlier run, so this run downloads nothing.
        offered = self.cached("7.1.1", "11287")
        verdict, note, figures = self.check(("7.1", "11253"), receipt_steps("7.1.1", offered))
        self.assertEqual(verdict, "update-available", note)
        self.assertEqual(
            (figures["offered_version"], figures["offered_build"], figures["offered_source"]),
            ("7.1.1", "11287", recipe_feeds.OFFER_FROM_DOWNLOAD),
        )
        self.assertEqual(figures["offered_path"], offered)
        self.assertEqual(note, "installed 7.1; the recipe offers 7.1.1 (11287) (download)")

    def test_an_update_installed_from_another_cache_is_current_on_the_run_that_downloads_it(
        self,
    ) -> None:
        # 2026-12-01: the private cache contained 7.0 and 7.1, and the operator had installed 7.1.1.
        self.cached("7.0", "10499")
        self.cached("7.1", "11253")
        offered = self.cached("7.1.1", "11287")
        verdict, note, _ = self.check(
            ("7.1.1", "11287"), receipt_steps("7.1.1", offered), downloaded=offered
        )
        self.assertEqual(verdict, "current", note)


class AnOfferThatCannotBeRead(OneCheck):
    def disk_image(self) -> str:
        path = os.path.join(self.downloads, "Kaleidoscope.dmg")
        with open(path, "wb") as handle:
            handle.write(b"koly fixture, not a zip")
        return path

    def test_a_new_download_with_no_version_is_unconfirmed_not_an_update(self) -> None:
        image = self.disk_image()
        verdict, note, figures = self.check(
            ("7.1", "11253"), receipt_steps("", image), downloaded=image
        )
        self.assertEqual(verdict, "update-unconfirmed")
        self.assertIn("not compared", note)
        self.assertIn("Kaleidoscope.dmg is a disk image", note)
        self.assertEqual(figures["offered_source"], "")
        self.assertEqual(figures["offered_version"], "", "no version is invented")

    def test_no_download_and_no_version_is_unchanged_never_current(self) -> None:
        image = self.disk_image()
        verdict, note, _ = self.check(("7.1", "11253"), receipt_steps("", image))
        self.assertEqual(verdict, "unchanged")
        self.assertIn("installed 7.1 not compared", note)

    def test_a_cold_cache_with_no_version_is_still_seeded(self) -> None:
        image = self.disk_image()
        os.unlink(image)  # the cache contained nothing before the run
        verdict, _, _ = self.check(("7.1", "11253"), receipt_steps("", image), downloaded=image)
        self.assertEqual(verdict, "seeded")

    def test_a_cold_cache_with_a_version_is_decided_on_its_first_run(self) -> None:
        offered = os.path.join(self.downloads, "Kaleidoscope-7.1.1-11287.app.zip")
        verdict, _, _ = self.check(
            ("7.1", "11253"), receipt_steps("7.1.1", offered), downloaded=offered
        )
        self.assertEqual(verdict, "update-available", "the recipe's version needs no baseline")

    def test_a_placeholder_in_the_version_slot_is_not_a_version(self) -> None:
        image = self.disk_image()
        steps = receipt_steps("NotSetBySparkleUpdateInfoProvider", image)
        verdict, _, figures = self.check(("7.1", "11253"), steps)
        self.assertEqual(verdict, "unchanged")
        self.assertEqual(figures["offered_version"], "")

    def test_no_receipt_from_this_run_is_unread_even_with_an_older_one_beside_it(self) -> None:
        offered = self.cached("7.1.1", "11287")
        old = os.path.join(self.receipts, "local.install-receipt-20261130-120000.plist")
        with open(old, "wb") as handle:
            plistlib.dump(receipt_steps("7.1.1", offered), handle)
        an_hour_ago = time.time() - 3600
        os.utime(old, (an_hour_ago, an_hour_ago))
        verdict, note, _ = self.check(("7.1", "11253"), None)
        self.assertEqual(verdict, "unchanged")
        self.assertIn("autopkg wrote no receipt for this run", note)

    def test_a_zip_holding_another_bundle_falls_back_to_the_recipes_version(self) -> None:
        other = zipped_app(
            os.path.join(self.downloads, "Helper.zip"), "Helper", "9.9", "999", "com.example.helper"
        )
        verdict, note, figures = self.check(("7.1", "11253"), receipt_steps("7.1.1", other))
        self.assertEqual(verdict, "update-available", note)
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_RECIPE)
        self.assertEqual(figures["offered_version"], "7.1.1")


class TheRecipesOwnVersion(OneCheck):
    """A disk image or a package: only the version a recipe step output can answer."""

    def image(self) -> str:
        path = os.path.join(self.downloads, "Pique.pkg")
        with open(path, "wb") as handle:
            handle.write(b"xar! fixture")
        return path

    def test_a_beta_installed_behind_a_release_is_behind(self) -> None:
        # Measured 2026-12-01: Pique 0.1.0b4 installed, GitHubReleasesInfoProvider 1.0.0.
        verdict, note, figures = self.check(
            ("0.1.0b4", "134"), receipt_steps("1.0.0", self.image())
        )
        self.assertEqual(verdict, "update-available", note)
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_RECIPE)

    def test_a_feed_with_only_a_build_is_set_against_the_build(self) -> None:
        # SparkleUpdateInfoProvider outputs sparkle:version when the feed has no short version.
        verdict, note, _ = self.check(("7.1.1", "11287"), receipt_steps("11287", self.image()))
        self.assertEqual(verdict, "current", note)
        verdict, note, _ = self.check(("7.1", "11253"), receipt_steps("11287", self.image()))
        self.assertEqual(verdict, "update-available", note)

    def test_a_dotless_tag_is_not_ordered_against_a_dotted_build(self) -> None:
        # Secretive's CFBundleVersion is 1.35554366823; a tag `4` is its marketing version.
        verdict, note, _ = self.check(("4.0.0", "1.35554366823"), receipt_steps("4", self.image()))
        self.assertEqual(verdict, "current", note)


class TheLightAndTheWindow(unittest.TestCase):
    """Light 3 over scripted verdicts: what fails it, and the rows that say so."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-offer-light-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.entries = [
            test_rate_limit.ready_entry("MunkiAdmin", "local.install.MunkiAdmin", "1.9"),
            test_rate_limit.ready_entry("Secretive", "local.install.Secretive", "2.4"),
        ]

    def run_light(self, verdicts: Dict[str, str]) -> Dict[str, Any]:
        def scripted(
            entry: checks_autopkg.MapEntry, *_: Any
        ) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            figures = checks_autopkg.no_figures("/cache/{}.dmg".format(entry["app"]))
            return verdicts[entry["override_identifier"]], "fixture", figures

        with unittest.mock.patch.object(checks_autopkg, "check_one_recipe", scripted):
            light, _ = test_rate_limit.LightThree.run_light(cast(Any, self), {})
        return light

    def rows(self) -> List[Dict[str, Any]]:
        # An operator cache with no run of anything, rather than the host's.
        operator = os.path.join(self.root, "operator-cache")
        found = resolutions.resolve_autopkg_updates(self.status_path, operator_cache=operator)
        return [dict(row) for row in found]

    def test_an_unconfirmed_download_fails_the_light_with_its_row(self) -> None:
        light = self.run_light(
            {"local.install.MunkiAdmin": "update-unconfirmed", "local.install.Secretive": "current"}
        )
        self.assertFalse(light["passed"])
        self.assertEqual(
            [
                (failure["reason"], failure["category"], failure["text"])
                for failure in light["failures"]
            ],
            [
                (
                    "updates_available",
                    "autopkg-updates",
                    "1 update available (1 not compared with the installed copy)",
                )
            ],
        )
        (row,) = self.rows()
        self.assertTrue(row["blocks_light"])
        self.assertEqual(row["items"][0]["command"], "autopkg run local.install.MunkiAdmin")
        self.assertEqual(disagreements([light], self.rows()), [])

    def test_an_unchanged_check_fails_nothing_and_is_never_called_current(self) -> None:
        light = self.run_light(
            {"local.install.MunkiAdmin": "unchanged", "local.install.Secretive": "current"}
        )
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(
            light["summary"],
            "2 apps ready: 1 current, 1 unchanged upstream, installed copy not compared",
        )
        (row,) = self.rows()
        self.assertFalse(row["blocks_light"], "nothing shows the app is behind")
        # Optional: with no run of it in the operator's cache, the run downloads and installs.
        self.assertTrue(row["actionable"])
        self.assertEqual(row["items"][0]["command"], "autopkg run -v local.install.MunkiAdmin")
        confirmed = [
            entry["name"]
            for row in resolutions.build_verifications(self.status_path)
            if row["category"] == "autopkg-recipes"
            for entry in row["items"]
        ]
        self.assertEqual([name.split()[0] for name in confirmed], ["Secretive"])


class TheRecheck(unittest.TestCase):
    """The offered version is recorded, so the re-check compares a re-read bundle with it."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-offer-recheck-")
        self.addCleanup(shutil.rmtree, self.root)
        self.scene = recheck_scenes.Scene(self.root)

    def publish(self, verdict: str, source: str) -> str:
        path = bundle(self.scene.root, "Kaleidoscope", "7.1", "11253")
        download = os.path.join(self.scene.support, "Kaleidoscope.dmg")
        self.scene.write_artifact(
            "recipe-checks.json",
            resolutions.RECIPE_CHECKS_SCHEMA,
            {
                "checks": [
                    {
                        "app": "Kaleidoscope",
                        "target": TARGET,
                        "path": path,
                        "installed_version": "7.1",
                        "installed_build": "11253",
                        "verdict": verdict,
                        "note": "fixture",
                        "offered_version": "7.1.1" if source else "",
                        "offered_build": "",
                        "offered_source": source,
                        "offered_path": download,
                    }
                ]
            },
        )
        self.scene.fail(
            "thirdparty", recheck_scenes.failure("updates_available", "autopkg-updates")
        )
        with self.scene.isolated():
            self.scene.publish_light_view()
        return path

    def recheck(self) -> Tuple[List[Any], str, bool]:
        with self.scene.isolated(), contextlib.redirect_stdout(io.StringIO()):
            return resolutions.recheck_category(
                "autopkg-updates", self.scene.config, self.scene.status_path
            )

    def test_the_installed_release_clears_and_an_older_one_does_not(self) -> None:
        path = self.publish("update-available", recipe_feeds.OFFER_FROM_RECIPE)
        rows, note, verified = self.recheck()
        self.assertTrue(verified, note)
        self.assertEqual([row["blocks_light"] for row in rows], [True])
        bundle(self.scene.root, "Kaleidoscope", "7.1.1", "11287")
        self.assertTrue(os.path.isdir(path))
        rows, note, verified = self.recheck()
        self.assertTrue(verified, note)
        self.assertEqual(rows, [])

    def test_an_unreadable_bundle_is_not_cleared(self) -> None:
        path = self.publish("update-available", recipe_feeds.OFFER_FROM_RECIPE)
        os.unlink(os.path.join(path, "Contents", "Info.plist"))
        rows, note, verified = self.recheck()
        self.assertFalse(verified, note)
        self.assertIn("Kaleidoscope.dmg (bundle unreadable)", note)

    def test_an_unconfirmed_download_is_never_cleared_offline(self) -> None:
        self.publish("update-unconfirmed", "")
        bundle(self.scene.root, "Kaleidoscope", "7.1.1", "11287")
        rows, note, verified = self.recheck()
        self.assertFalse(verified, note)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
