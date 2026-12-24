"""An app behind its recipe whose package the operator's own autopkg run already built.

`autopkg run` skips its Installer step when the download did not change, so once the operator's
own cache contains the offered release the run reports success and installs nothing. The row then
hands over that package's `installer` line instead; anything the cache does not establish keeps
the run and says why. Every receipt here is a fixture shaped like the ones autopkg 3.0.0 wrote.
"""

import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import dtcommon
import host_guard
import resolutions

TARGET = "local.install.GitHubDesktop"
OFFERED = "3.7.1"


class PrebuiltPackage(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-prebuilt-")
        self.addCleanup(shutil.rmtree, self.root)
        # A space in the cache path, so the command's quoting is exercised as on a real Mac.
        self.cache = os.path.join(self.root, "Auto Pkg", "Cache")
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.package = os.path.join(self.cache, TARGET, "GitHub Desktop-darwin-arm64-3.7.1.pkg")

    def check(self, **overrides: Any) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "app": "GitHub Desktop",
            "recipe": "GitHubDesktop.install",
            "target": TARGET,
            "path": "/Applications/GitHub Desktop.app",
            "verdict": "update-available",
            "note": "installed 3.7.0; the recipe offers 3.7.1 (download)",
            "installed_version": "3.7.0",
            "installed_build": "3.7.0",
            "offered_version": OFFERED,
            "offered_build": OFFERED,
            "offered_source": "download",
            "offered_path": "/support/autopkg-cache/{}/downloads/app.zip".format(TARGET),
            "rate_limited": False,
            "carried_from_utc": "",
        }
        entry.update(overrides)
        return entry

    def receipt(
        self,
        name: str,
        version: Optional[str] = OFFERED,
        installer: bool = True,
        result: str = "SKIPPED",
        age: float = 0.0,
    ) -> str:
        """A receipt as autopkg writes one, `age` seconds old; no Installer step is a `--check`."""
        steps: List[Dict[str, Any]] = [
            {"Recipe input": {"CACHE_DIR": self.cache}},
            {"Processor": "URLDownloader", "Input": {}, "Output": {"pathname": "/d/app.zip"}},
            {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
        ]
        if installer:
            steps += [
                {
                    "Processor": "Versioner",
                    "Input": {},
                    "Output": {"version": version} if version else {},
                },
                {"Processor": "PkgCreator", "Input": {}, "Output": {"pkg_path": self.package}},
                {
                    "Processor": "Installer",
                    "Input": {"pkg_path": self.package, "download_changed": False},
                    "Output": {"install_result": result},
                },
            ]
        receipts = os.path.join(self.cache, TARGET, "receipts")
        os.makedirs(receipts, exist_ok=True)
        path = os.path.join(receipts, name)
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        stamp = time.time() - age
        os.utime(path, (stamp, stamp))
        return path

    def built(self, age: float = 3600.0) -> None:
        """The package on disk, written before the receipts that name it."""
        os.makedirs(os.path.dirname(self.package), exist_ok=True)
        with open(self.package, "wb") as handle:
            handle.write(b"xar!")
        stamp = time.time() - age
        os.utime(self.package, (stamp, stamp))

    def rows(self, *checks: Dict[str, Any]) -> List[Dict[str, Any]]:
        with open(os.path.join(self.support, "recipe-checks.json"), "w") as handle:
            json.dump(
                {
                    "schema": resolutions.RECIPE_CHECKS_SCHEMA,
                    "generated_utc": "x",
                    "checks": list(checks),
                },
                handle,
            )
        return [
            dict(row)
            for row in resolutions.resolve_autopkg_updates(
                self.status_path, operator_cache=self.cache
            )
        ]

    def test_the_measured_case_hands_over_the_package_with_sudo(self) -> None:
        # The 2026-12-01 receipts: a run that installed 3.7.1, then one that skipped it.
        self.built()
        self.receipt("local.install-receipt-20261127-102902.plist", result="DONE", age=600)
        self.receipt("local.install-receipt-20261201-181222.plist", age=60)
        rows = self.rows(self.check())
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["blocks_light"])
        self.assertTrue(row["privileged"], "the window says *needs sudo* before anyone copies it")
        self.assertIn("already built", row["title"])
        self.assertEqual(
            row["items"][0]["command"],
            "sudo /usr/sbin/installer -pkg '{}' -target /".format(self.package),
        )
        self.assertNotIn("autopkg run", row["items"][0]["command"])

    def test_a_check_newer_than_the_run_establishes_nothing(self) -> None:
        self.built()
        self.receipt("a-run.plist", age=600)
        self.receipt("b-check.plist", installer=False, age=60)
        row = self.rows(self.check())[0]
        self.assertFalse(row["privileged"])
        self.assertEqual(row["items"][0]["command"], "autopkg run " + TARGET)
        self.assertIn("gave no package to an Installer step", row["items"][0]["name"])
        self.assertIn("installs only when that download is new", row["detail"])

    def test_a_run_of_an_older_release_keeps_the_run(self) -> None:
        self.built()
        self.receipt("a-run.plist", version="3.7.0", age=60)
        item = self.rows(self.check())[0]["items"][0]
        self.assertEqual(item["command"], "autopkg run " + TARGET)
        self.assertIn("read 3.7.0, not the offered 3.7.1", item["name"])

    def test_a_run_with_no_version_keeps_the_run(self) -> None:
        self.built()
        self.receipt("a-run.plist", version=None, age=60)
        item = self.rows(self.check())[0]["items"][0]
        self.assertEqual(item["command"], "autopkg run " + TARGET)
        self.assertIn("read no version", item["name"])

    def test_a_package_gone_since_the_run_keeps_the_run(self) -> None:
        self.receipt("a-run.plist", age=60)
        item = self.rows(self.check())[0]["items"][0]
        self.assertEqual(item["command"], "autopkg run " + TARGET)
        self.assertIn("is gone", item["name"])

    def test_a_package_rewritten_after_the_run_is_not_the_one_it_read(self) -> None:
        self.receipt("a-run.plist", age=600)
        self.built(age=0)
        item = self.rows(self.check())[0]["items"][0]
        self.assertEqual(item["command"], "autopkg run " + TARGET)
        self.assertIn("rewritten after that run", item["name"])

    def test_an_unreadable_receipt_keeps_the_run(self) -> None:
        self.built()
        path = self.receipt("a-run.plist", age=60)
        with open(path, "wb") as handle:
            handle.write(b"not a plist")
        item = self.rows(self.check())[0]["items"][0]
        self.assertEqual(item["command"], "autopkg run " + TARGET)
        self.assertIn("newest receipt did not read", item["name"])

    def test_a_cache_with_no_run_downloads_anew_and_warns_of_nothing(self) -> None:
        row = self.rows(self.check())[0]
        self.assertEqual(row["items"][0]["command"], "autopkg run " + TARGET)
        self.assertEqual(row["items"][0]["name"], "GitHub Desktop " + self.check()["note"])

    def test_an_offer_by_build_alone_is_compared_by_build(self) -> None:
        self.built()
        self.receipt("a-run.plist", age=60)
        item = self.rows(self.check(offered_version=""))[0]["items"][0]
        self.assertTrue(item["command"].startswith("sudo /usr/sbin/installer -pkg "))

    def test_rows_split_by_whether_the_package_was_built(self) -> None:
        self.built()
        self.receipt("a-run.plist", age=60)
        rows = self.rows(self.check(), self.check(app="Other", target="local.install.Other"))
        self.assertEqual(
            [(row["count"], row["privileged"]) for row in rows], [(1, True), (1, False)]
        )

    def test_the_recheck_rebuilds_the_same_command(self) -> None:
        # The re-check reads the bundle again and rebuilds the rows through the same resolver.
        self.built()
        self.receipt("a-run.plist", age=60)
        bundle = os.path.join(self.root, "GitHub Desktop.app")
        os.makedirs(os.path.join(bundle, "Contents"))
        with open(os.path.join(bundle, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump(
                {"CFBundleShortVersionString": "3.7.0", "CFBundleVersion": "3.7.0"}, handle
            )
        self.rows(self.check(path=bundle))
        with unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: self.cache):
            rows, unmeasured, error = resolutions.rechecked_autopkg_updates(self.status_path)
        self.assertEqual((unmeasured, error), ({}, ""))
        self.assertTrue(rows[0]["items"][0]["command"].startswith("sudo /usr/sbin/installer"))


class OperatorCache(unittest.TestCase):
    """autopkg's own cache, from its preference, never downtimer's private one."""

    def read(self, values: Dict[str, Any]) -> str:
        reader = host_guard.preference_reader({"com.github.autopkg": values})
        with unittest.mock.patch.object(dtcommon, "read_user_domain", reader):
            return resolutions.operator_autopkg_cache()

    def test_cache_dir_is_read_from_autopkgs_preference(self) -> None:
        self.assertEqual(self.read({"CACHE_DIR": "/Volumes/Cache"}), "/Volumes/Cache")

    def test_unset_is_autopkgs_documented_default(self) -> None:
        self.assertEqual(self.read({}), os.path.expanduser("~/Library/AutoPkg/Cache"))

    def test_a_tilde_is_expanded(self) -> None:
        self.assertEqual(self.read({"CACHE_DIR": "~/c"}), os.path.expanduser("~/c"))


if __name__ == "__main__":
    unittest.main()
