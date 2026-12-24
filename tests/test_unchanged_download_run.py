"""An app whose recipe download's version was not read: optional work, never a failing light.

Rule 2 keeps the row from blocking, since no version was compared. It is still work where a run
can install the release: `autopkg run -v` while the operator's own AutoPkg cache has no run of
the override or its last run fetched another file. Where that run fetched this same file,
`autopkg run` finds it unchanged and skips its install, so the row hands over the package that
run built, or no command and says why. Every receipt is a fixture shaped like autopkg 3.0.0's.
"""

import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
from typing import Any, Dict, List

import resolutions

TARGET = "local.install.Apparency"
ETAG = '"0x8DF525E0A2850BA"'
SIZE = "6291456"


class UnchangedDownloadRun(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-unchanged-")
        self.addCleanup(shutil.rmtree, self.root)
        # A space in the cache path, so the command's quoting is exercised as on a real Mac.
        self.cache = os.path.join(self.root, "Auto Pkg", "Cache")
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.package = os.path.join(self.cache, TARGET, "Apparency-3.5.pkg")

    def check(self, **overrides: Any) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "app": "Apparency",
            "recipe": "Apparency.install",
            "target": TARGET,
            "path": "/Applications/Apparency.app",
            "verdict": "unchanged",
            "note": "nothing new upstream since the cached download; installed 3.3 not compared",
            "installed_version": "3.3",
            "installed_build": "918",
            "offered_version": "",
            "offered_build": "",
            "offered_source": "",
            "offered_path": "/support/autopkg-cache/{}/downloads/Apparency.dmg".format(TARGET),
            "offered_etag": ETAG,
            "offered_size": SIZE,
            "rate_limited": False,
            "carried_from_utc": "",
        }
        entry.update(overrides)
        return entry

    def receipt(self, etag: str = ETAG, package: bool = False, age: float = 60.0) -> None:
        steps: List[Dict[str, Any]] = [
            {"Recipe input": {"CACHE_DIR": self.cache}},
            {
                "Processor": "URLDownloader",
                "Input": {},
                "Output": {"pathname": "/d/Apparency.dmg", "etag": etag, "file_size": int(SIZE)},
            },
            {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
        ]
        if package:
            steps.append(
                {
                    "Processor": "Installer",
                    "Input": {"pkg_path": self.package, "download_changed": False},
                    "Output": {"install_result": "DONE"},
                }
            )
        receipts = os.path.join(self.cache, TARGET, "receipts")
        os.makedirs(receipts, exist_ok=True)
        path = os.path.join(receipts, "local.install-receipt-20261208-132221.plist")
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))

    def built(self) -> None:
        os.makedirs(os.path.dirname(self.package), exist_ok=True)
        with open(self.package, "wb") as handle:
            handle.write(b"xar!")
        stamp = time.time() - 3600
        os.utime(self.package, (stamp, stamp))

    def row(self, *checks: Dict[str, Any]) -> Dict[str, Any]:
        with open(os.path.join(self.support, "recipe-checks.json"), "w") as handle:
            document = {"schema": resolutions.RECIPE_CHECKS_SCHEMA, "generated_utc": "x"}
            json.dump(dict(document, checks=checks), handle)
        rows = resolutions.resolve_autopkg_updates(self.status_path, operator_cache=self.cache)
        self.assertEqual(len(rows), 1)
        return dict(rows[0])

    def test_no_run_of_its_own_hands_over_the_verbose_run_as_optional_work(self) -> None:
        row = self.row(self.check())
        self.assertFalse(row["blocks_light"], "rule 2: no version was compared")
        self.assertTrue(row["actionable"], "a run that installs the release is work, not waiting")
        self.assertNotIn("nothing to do", row["title"])
        command = row["items"][0]["command"]
        self.assertEqual(command, "autopkg run -v local.install.Apparency")
        self.assertIn("downtimer did not read that version", row["items"][0]["name"])
        self.assertIn("AutopkgMountDiskImagesForVersions -bool true", row["detail"])
        self.assertEqual(row["command"], "", "the mount setting is detail, not the command")

    def test_a_last_run_of_another_file_still_runs_the_override(self) -> None:
        self.receipt(etag='"0x8DF505F93C11547"')
        row = self.row(self.check())
        self.assertTrue(row["actionable"])
        self.assertEqual(row["items"][0]["command"], "autopkg run -v local.install.Apparency")

    def test_the_same_file_already_run_with_no_package_hands_over_nothing(self) -> None:
        self.receipt()
        row = self.row(self.check())
        self.assertEqual(row["items"][0]["command"], "", "`autopkg run` would skip its install")
        self.assertIn("would skip its install", row["items"][0]["name"])
        self.assertFalse(row["actionable"], "no item does anything, so nothing is work")

    def test_the_same_file_already_run_hands_over_the_package_it_built(self) -> None:
        self.built()
        self.receipt(package=True)
        row = self.row(self.check())
        self.assertEqual(
            row["items"][0]["command"],
            "sudo /usr/sbin/installer -pkg '{}' -target /".format(self.package),
        )
        self.assertTrue(row["actionable"])
        self.assertTrue(row["privileged"])

    def test_an_unknown_identity_keeps_the_run_and_says_what_was_not_established(self) -> None:
        self.receipt()
        row = self.row(self.check(offered_etag="", offered_size=""))
        self.assertEqual(row["items"][0]["command"], "autopkg run -v local.install.Apparency")
        self.assertIn("named no ETag", row["items"][0]["name"])

    def test_a_record_with_no_identifier_gets_no_command(self) -> None:
        # The shortname can resolve to the public recipe and its defaults instead of the override.
        row = self.row(self.check(target=""))
        self.assertEqual(row["items"][0]["command"], "")
        self.assertFalse(row["actionable"])


if __name__ == "__main__":
    unittest.main()
