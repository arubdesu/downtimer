"""A disk image's offered version, read from the operator's own run of the same download.

A `--check` stops at EndOfCheckPhase, before any step that mounts a `.dmg`, so for the five apps
whose recipes download one and output no version (Apparency, ChatGPT, JetBrains Toolbox,
OrbStack, Suspicious Package, measured 2026-12-08) nothing the check wrote names a version. A
full run of the same override in autopkg's own cache goes on to a Versioner, which does. These
fixtures are shaped on that day's receipts: Toolbox's and OrbStack's private `--check` named the
ETag and length their operator runs had downloaded, ChatGPT's named a newer file than its
operator run had.

Every receipt, cache and bundle is a fixture; autopkg is scripted by `OneCheck`.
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
from typing import Any, Dict, List, Tuple

import checks_autopkg
import dependencies
import download_versions
import recipe_feeds
import resolutions
import test_offered_version
import test_rate_limit
from test_offered_version import TARGET, OneCheck

ETAG = '"a61c3939f6e676212fb1ba4265b2d81e-17"'
SIZE = "138272617"
DMG = "/fixture/private-cache/{}/downloads/JetBrains Toolbox-macM1.dmg".format(TARGET)


def check_steps(etag: str = ETAG, size: str = SIZE) -> List[Dict[str, Any]]:
    """A `--check` receipt for a disk image: the downloader's identity, and no version."""
    return [
        {"Recipe input": {"CACHE_DIR": "/fixture/private-cache"}},
        {
            "Processor": "URLDownloader",
            "Input": {},
            "Output": {"pathname": DMG, "etag": etag, "file_size": size},
        },
        {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
    ]


def full_run_steps(
    version: str, etag: str = ETAG, size: str = SIZE, extra: str = ""
) -> List[Dict[str, Any]]:
    """An `.install` run in the operator's cache: the same steps, then Versioner and an install."""
    steps = check_steps(etag, size)
    steps.append({"Processor": "CodeSignatureVerifier", "Input": {}, "Output": {}})
    steps.append({"Processor": "Versioner", "Input": {}, "Output": {"version": version}})
    if extra:
        steps.append({"Processor": "AppPkgCreator", "Input": {}, "Output": {"version": extra}})
    steps.append({"Processor": "InstallFromDMG", "Input": {}, "Output": {"install_result": "DONE"}})
    return steps


class OperatorRunAnswers(OneCheck):
    def setUp(self) -> None:
        super().setUp()
        self.operator = os.path.join(self.root, "operator-cache")
        self.operator_receipts = os.path.join(self.operator, TARGET, "receipts")
        os.makedirs(self.operator_receipts)

    def operator_receipt(self, name: str, steps: List[Dict[str, Any]], age: float) -> None:
        path = os.path.join(self.operator_receipts, name)
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def test_the_same_download_read_at_the_installed_version_is_current(self) -> None:
        self.operator_receipt("local.install-receipt-1.plist", full_run_steps("3.10.0.90010"), 60)
        verdict, note, figures = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "current", note)
        self.assertEqual(figures["offered_version"], "3.10.0.90010")
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_OPERATOR_RUN)

    def test_the_same_download_read_newer_than_installed_is_behind(self) -> None:
        # An operator run that downloaded and read the release, and whose install did not land.
        self.operator_receipt("local.install-receipt-1.plist", full_run_steps("3.11.0.91000"), 60)
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "update-available", note)
        self.assertIn("3.11.0.91000 (operator-run)", note)

    def test_a_different_file_at_the_same_url_answers_nothing(self) -> None:
        # ChatGPT on 2026-12-08: the check's ETag and length were not the ones the operator's
        # run had installed, so that run's version says nothing about this download.
        self.operator_receipt(
            "local.install-receipt-1.plist",
            full_run_steps("26.1123.92249", etag='"0x8DF505F93C11547"', size="524767706"),
            60,
        )
        verdict, note, figures = self.check(
            ("26.1123.92249", "26.1123.92249"),
            check_steps(etag='"0x8DF525E0A2850BA"', size="521005943"),
            operator_cache=self.operator,
        )
        self.assertEqual(verdict, "unchanged", note)
        self.assertEqual(figures["offered_source"], "")
        self.assertIn("no run of it in your AutoPkg cache downloaded the same file", note)
        # Recorded so the window can tell the operator's run of another file from this one.
        self.assertEqual(
            (figures["offered_etag"], figures["offered_size"]), ('"0x8DF525E0A2850BA"', "521005943")
        )
        state, _, _ = resolutions.operator_run_of_download(
            self.operator, TARGET, figures["offered_etag"], figures["offered_size"]
        )
        self.assertEqual(state, resolutions.OPERATOR_RUN_OTHER, "so `autopkg run` downloads it")

    def test_another_etag_with_the_same_length_is_another_file(self) -> None:
        self.operator_receipt(
            "local.install-receipt-1.plist", full_run_steps("3.10.0.90010", etag='"other"'), 60
        )
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "unchanged", note)

    def test_the_same_etag_with_another_length_is_another_file(self) -> None:
        self.operator_receipt(
            "local.install-receipt-1.plist", full_run_steps("3.10.0.90010", size="1"), 60
        )
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "unchanged", note)

    def test_no_operator_cache_asks_nothing(self) -> None:
        self.operator_receipt("local.install-receipt-1.plist", full_run_steps("3.10.0.90010"), 60)
        verdict, note, _ = self.check(("3.10.0.90010", "3.10.0.90010"), check_steps())
        self.assertEqual(verdict, "unchanged", note)
        self.assertNotIn("AutoPkg cache", note)

    def test_a_check_in_the_operator_cache_is_passed_over_for_the_full_run_before_it(self) -> None:
        # The newest receipt is a `--check` of the same file, which reads no version; the full
        # run before it does, and decides.
        self.operator_receipt("local.install-receipt-2.plist", check_steps(), 10)
        self.operator_receipt("local.install-receipt-1.plist", full_run_steps("3.10.0.90010"), 60)
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "current", note)

    def test_only_checks_of_the_same_file_say_no_version_was_read(self) -> None:
        self.operator_receipt("local.install-receipt-1.plist", check_steps(), 60)
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "unchanged", note)
        self.assertIn("read a version from the same file", note)

    def test_the_newest_matching_run_decides(self) -> None:
        self.operator_receipt("local.install-receipt-old.plist", full_run_steps("3.9.0"), 600)
        self.operator_receipt("local.install-receipt-new.plist", full_run_steps("3.10.0.90010"), 60)
        verdict, note, figures = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "current", note)
        self.assertEqual(figures["offered_version"], "3.10.0.90010")

    def test_a_run_stating_two_versions_is_unknown(self) -> None:
        self.operator_receipt(
            "local.install-receipt-1.plist",
            full_run_steps("3.10.0.90010", extra="3.11.0.91000"),
            60,
        )
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(), operator_cache=self.operator
        )
        self.assertEqual(verdict, "unchanged", note)
        self.assertIn("output 2 versions", note)

    def test_a_check_naming_no_etag_is_not_matched(self) -> None:
        self.operator_receipt(
            "local.install-receipt-1.plist", full_run_steps("3.10.0.90010", etag=""), 60
        )
        verdict, note, _ = self.check(
            ("3.10.0.90010", "3.10.0.90010"), check_steps(etag=""), operator_cache=self.operator
        )
        self.assertEqual(verdict, "unchanged", note)
        self.assertIn("named no ETag", note)


class TheLightAsksTheOperatorCache(unittest.TestCase):
    def test_run_checks_hands_every_check_the_operator_cache(self) -> None:
        asked: List[str] = []

        def one_recipe(*arguments: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            asked.append(arguments[5])
            return "current", "fixture", checks_autopkg.no_figures("")

        root = tempfile.mkdtemp(prefix="downtimer-operator-")
        self.addCleanup(shutil.rmtree, root)
        entry = test_rate_limit.ready_entry("JetBrains Toolbox", TARGET, "3.10.0.90010")
        config = {"autopkg": {"cache_dir": os.path.join(root, "private")}}
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", one_recipe),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: root),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checks_autopkg.run_checks([entry], config, test_offered_version.SINGLE_ATTEMPT)
        self.assertEqual(asked, [root])


class VersionsAfterDownload(unittest.TestCase):
    def test_a_version_before_the_matching_download_does_not_count(self) -> None:
        # A provider's version for an earlier download, then a download of this file and nothing.
        earlier = {"pathname": "/a", "etag": '"x"', "file_size": "1"}
        this_file = {"pathname": "/b", "etag": ETAG, "file_size": SIZE}
        steps: List[Dict[str, Any]] = [
            {"Processor": "URLDownloader", "Output": earlier},
            {"Processor": "Versioner", "Output": {"version": "1.0"}},
            {"Processor": "URLDownloader", "Output": this_file},
        ]
        self.assertEqual(download_versions.versions_after_download(steps, ETAG, SIZE), set())

    def test_no_matching_download_is_none(self) -> None:
        self.assertIsNone(download_versions.versions_after_download([], ETAG, SIZE))

    def test_a_cache_without_the_target_says_so(self) -> None:
        root = tempfile.mkdtemp(prefix="downtimer-operator-")
        self.addCleanup(shutil.rmtree, root)
        self.assertEqual(
            download_versions.version_from_operator_run(root, TARGET, ETAG, SIZE),
            ("", "your AutoPkg cache has no run of it"),
        )


if __name__ == "__main__":
    unittest.main()
