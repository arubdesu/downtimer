"""A download's version, remembered by the recipe, URL, strong ETag and exact length it came with.

Every receipt, download and memo is a fixture under the test's own temp directory. A reader that
must not run on a memo hit is replaced by one that raises, so a hit is an assertion that the file
was neither opened nor mounted, not merely that the answer looked right.
"""

import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
import zipfile
from typing import Any, Dict, List, Optional, cast

import checks_autopkg
import cli_tools
import download_versions
import dtcommon
import mounted_dmg
import recipe_feeds
import version_memo

RECIPE = "local.download.Example"
BUNDLE = "com.example.App"
URL = "https://downloads.example.com/Example.zip"
ETAG = '"5f1e-abc"'
SIZE = "4096"


def never(*_: Any, **__: Any) -> Any:
    raise AssertionError("the file was read on a memo hit")


class MemoFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-memo-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.logged: List[str] = []
        patcher = unittest.mock.patch.object(dtcommon, "log", self.logged.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def download(self, version: str, recipe: str = RECIPE, name: str = "Example.zip") -> str:
        folder = os.path.join(self.root, "cache", recipe, "downloads")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, name)
        info = {"CFBundleIdentifier": BUNDLE, "CFBundleShortVersionString": version}
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("Example.app/Contents/Info.plist", plistlib.dumps(info))
        return path

    def receipt(
        self,
        pathname: str,
        recipe: str = RECIPE,
        url: str = URL,
        etag: str = ETAG,
        size: str = SIZE,
        stated: str = "",
        name: str = "Example-receipt-1.plist",
    ) -> str:
        folder = os.path.join(self.root, "cache", recipe, "receipts")
        os.makedirs(folder, exist_ok=True)
        steps: List[Dict[str, Any]] = [{"Recipe input": {}}]
        if stated:
            steps.append({"Processor": "Provider", "Input": {}, "Output": {"version": stated}})
        output: Dict[str, Any] = {"pathname": pathname}
        if etag:
            output["etag"] = etag
        if size:
            output["file_size"] = size
        steps.append({"Processor": "URLDownloader", "Input": {"url": url}, "Output": output})
        steps.append({"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}})
        path = os.path.join(folder, name)
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        return path

    def memo(self, mode: str = version_memo.MODE_LIVE) -> Optional[version_memo.Memo]:
        return version_memo.open_memo(self.support, mode)

    def offer(self, receipt: str, memo: Optional[version_memo.Memo]) -> checks_autopkg.CheckFigures:
        figures, unread = checks_autopkg.read_offer(receipt, BUNDLE, memo=memo)
        self.assertEqual(unread, "")
        return figures

    def seed(self, version: str = "1.0", **receipt_args: Any) -> str:
        """A first run that reads `version` from the file and saves it; returns the receipt."""
        receipt = self.receipt(self.download(version), **receipt_args)
        memo = self.memo()
        self.assertEqual(self.offer(receipt, memo)["offered_version"], version)
        version_memo.save(memo)
        return receipt

    def written(self) -> Dict[str, Any]:
        with open(os.path.join(self.support, version_memo.FILENAME)) as handle:
            document: Dict[str, Any] = json.load(handle)
        return document


class LiveMemo(MemoFixture):
    def test_a_first_read_is_remembered_with_its_whole_key(self) -> None:
        self.seed("1.0")
        document = self.written()
        self.assertEqual(document["schema"], version_memo.SCHEMA)
        (entry,) = document["entries"]
        self.assertEqual(
            {key: entry[key] for key in ("recipe", "match", "url", "etag", "size", "version")},
            {
                "recipe": RECIPE,
                "match": "bundle:" + BUNDLE,
                "url": URL,
                "etag": ETAG,
                "size": SIZE,
                "version": "1.0",
            },
        )
        self.assertEqual(entry["source"], recipe_feeds.OFFER_FROM_DOWNLOAD)
        self.assertTrue(entry["read_utc"])

    def test_the_same_download_answers_from_the_memo_without_opening_it(self) -> None:
        receipt = self.seed("1.0")
        with unittest.mock.patch.object(download_versions, "version_in_download", never):
            figures = self.offer(receipt, self.memo())
        self.assertEqual(figures["offered_version"], "1.0")
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_DOWNLOAD)
        self.assertEqual(figures["offered_memo_utc"], self.written()["entries"][0]["read_utc"])
        # One line per hit, naming the recipe and the version it answered.
        hits = [line for line in self.logged if line.startswith("version memo: hit")]
        self.assertEqual(len(hits), 1)
        self.assertIn(RECIPE, hits[0])
        self.assertIn("1.0", hits[0])

    def assert_read_again(self, receipt: str) -> None:
        """The file is read and its new answer replaces the entry."""
        memo = self.memo()
        figures = self.offer(receipt, memo)
        self.assertEqual(figures["offered_version"], "2.0")
        self.assertEqual(figures["offered_memo_utc"], "")
        version_memo.save(memo)

    def test_a_new_etag_reads_the_file_again_and_replaces_the_entry(self) -> None:
        self.seed("1.0")
        self.assert_read_again(self.receipt(self.download("2.0"), etag='"5f1e-def"'))
        (entry,) = self.written()["entries"]
        self.assertEqual((entry["etag"], entry["version"]), ('"5f1e-def"', "2.0"))

    def test_a_new_length_reads_the_file_again(self) -> None:
        self.seed("1.0")
        self.assert_read_again(self.receipt(self.download("2.0"), size="4097"))

    def test_a_new_url_reads_the_file_again(self) -> None:
        self.seed("1.0")
        moved = "https://downloads.example.com/arm64/Example.zip"
        self.assert_read_again(self.receipt(self.download("2.0"), url=moved))

    def test_another_recipe_with_the_same_download_reads_its_own_file(self) -> None:
        self.seed("1.0")
        other = "local.download.ExampleBeta"
        self.assert_read_again(self.receipt(self.download("2.0", recipe=other), recipe=other))

    def test_another_bundle_read_from_the_same_download_is_not_answered(self) -> None:
        receipt = self.seed("1.0")
        key, remembered = version_memo.consult(self.memo(), receipt, "bundle:com.example.Other")
        self.assertIsNotNone(key)
        self.assertEqual(remembered, {})

    def test_a_weak_etag_makes_no_memo(self) -> None:
        receipt = self.seed("1.0", etag='W/"5f1e-abc"')
        self.assertFalse(os.path.exists(os.path.join(self.support, version_memo.FILENAME)))
        self.download("2.0")
        self.assertEqual(self.offer(receipt, self.memo())["offered_version"], "2.0")

    def test_no_length_makes_no_memo(self) -> None:
        receipt = self.seed("1.0", size="")
        self.assertFalse(os.path.exists(os.path.join(self.support, version_memo.FILENAME)))
        self.download("2.0")
        self.assertEqual(self.offer(receipt, self.memo())["offered_version"], "2.0")

    def test_a_read_that_established_nothing_is_not_remembered(self) -> None:
        receipt = self.receipt(self.download("1.0"))
        memo = self.memo()
        with unittest.mock.patch.object(
            download_versions, "version_in_download", return_value=("", "", "", "no bundle")
        ):
            checks_autopkg.read_offer(receipt, BUNDLE, memo=memo)
        version_memo.save(memo)
        self.assertEqual(self.written()["entries"], [], "unknown is not remembered as a version")
        (asked,) = self.written()["unanswered"]
        self.assertEqual((asked["match"], asked["reason"]), ("bundle:" + BUNDLE, "no bundle"))


class UnusableArtifact(MemoFixture):
    def write_memo(self, content: str) -> None:
        with open(os.path.join(self.support, version_memo.FILENAME), "w") as handle:
            handle.write(content)

    def entry(self, version: str) -> Dict[str, str]:
        return {
            "recipe": RECIPE,
            "match": "bundle:" + BUNDLE,
            "url": URL,
            "etag": ETAG,
            "size": SIZE,
            "version": version,
            "build": "",
            "source": recipe_feeds.OFFER_FROM_DOWNLOAD,
            "reader": version_memo.READER_DOWNLOAD,
            "read_utc": "2026-12-01T00:00:00Z",
        }

    def assert_file_read(self) -> None:
        receipt = self.receipt(self.download("2.0"))
        memo = self.memo()
        figures = self.offer(receipt, memo)
        self.assertEqual((figures["offered_version"], figures["offered_memo_utc"]), ("2.0", ""))
        version_memo.save(memo)
        # Replaced by what this run read, under the schema this code writes.
        self.assertEqual(self.written()["schema"], version_memo.SCHEMA)
        self.assertEqual(self.written()["entries"][0]["version"], "2.0")

    def test_a_missing_memo_reads_the_file(self) -> None:
        self.assert_file_read()

    def test_an_unreadable_memo_reads_the_file(self) -> None:
        self.write_memo("{not json")
        self.assert_file_read()

    def test_a_memo_of_another_schema_reads_the_file(self) -> None:
        payload = {"schema": version_memo.SCHEMA + 1, "entries": [self.entry("1.0")]}
        self.write_memo(json.dumps(payload))
        self.assert_file_read()

    def test_the_same_entry_under_the_right_schema_answers(self) -> None:
        """The control for the case above: only the schema differs."""
        self.write_memo(json.dumps({"schema": version_memo.SCHEMA, "entries": [self.entry("1.0")]}))
        receipt = self.receipt(self.download("2.0"))
        with unittest.mock.patch.object(download_versions, "version_in_download", never):
            self.assertEqual(self.offer(receipt, self.memo())["offered_version"], "1.0")


class ShadowAndOff(MemoFixture):
    def test_shadow_reads_the_file_and_logs_agreement(self) -> None:
        receipt = self.seed("1.0")
        memo = self.memo(version_memo.MODE_SHADOW)
        figures = self.offer(receipt, memo)
        self.assertEqual((figures["offered_version"], figures["offered_memo_utc"]), ("1.0", ""))
        self.assertTrue(any(line.startswith("version memo agreement") for line in self.logged))
        self.assertFalse(any(line.startswith("version memo: hit") for line in self.logged))

    def test_shadow_uses_the_file_and_logs_a_disagreement_to_grep_for(self) -> None:
        receipt = self.seed("1.0")
        self.download("2.0")
        memo = self.memo(version_memo.MODE_SHADOW)
        self.assertEqual(self.offer(receipt, memo)["offered_version"], "2.0")
        (line,) = [line for line in self.logged if line.startswith(version_memo.DISAGREEMENT)]
        for part in (RECIPE, "bundle:" + BUNDLE, URL, ETAG, SIZE, "memo 1.0", "read 2.0"):
            self.assertIn(part, line)
        version_memo.save(memo)
        self.assertEqual(self.written()["entries"][0]["version"], "2.0")

    def test_off_reads_the_file_and_writes_nothing(self) -> None:
        receipt = self.receipt(self.download("1.0"))
        memo = self.memo(version_memo.MODE_OFF)
        self.assertIsNone(memo)
        self.assertEqual(self.offer(receipt, memo)["offered_version"], "1.0")
        version_memo.save(memo)
        self.assertFalse(os.path.exists(os.path.join(self.support, version_memo.FILENAME)))

    def test_an_unknown_mode_is_off(self) -> None:
        config = {"autopkg": {"version_memo": "sometimes"}}
        self.assertEqual(version_memo.mode_of(config), version_memo.MODE_OFF)
        self.assertEqual(version_memo.mode_of({}), version_memo.MODE_LIVE)


class MountedImage(MemoFixture):
    def mounted_seed(self, version: str = "3.5") -> str:
        image = os.path.join(self.root, "cache", RECIPE, "downloads", "Example.dmg")
        os.makedirs(os.path.dirname(image), exist_ok=True)
        with open(image, "wb") as handle:
            handle.write(b"\0" * 16)
        receipt = self.receipt(image)
        memo = self.memo()
        with unittest.mock.patch.object(
            mounted_dmg, "version_in_mounted_image", return_value=(version, "1105", "")
        ):
            figures, _ = checks_autopkg.read_offer(
                receipt, BUNDLE, mount_gate=mounted_dmg.new_gate(), memo=memo
            )
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_MOUNTED_DMG)
        version_memo.save(memo)
        return receipt

    def test_a_mounted_answer_is_used_without_mounting_again(self) -> None:
        receipt = self.mounted_seed()
        with unittest.mock.patch.object(mounted_dmg, "version_in_mounted_image", never):
            with unittest.mock.patch.object(download_versions, "version_in_download", never):
                figures, unread = checks_autopkg.read_offer(
                    receipt, BUNDLE, mount_gate=mounted_dmg.new_gate(), memo=self.memo()
                )
        self.assertEqual(unread, "")
        self.assertEqual((figures["offered_version"], figures["offered_build"]), ("3.5", "1105"))
        self.assertEqual(figures["offered_source"], recipe_feeds.OFFER_FROM_MOUNTED_DMG)
        self.assertTrue(figures["offered_memo_utc"])

    def test_with_mounting_off_a_mounted_answer_is_not_used(self) -> None:
        receipt = self.mounted_seed()
        figures, unread = checks_autopkg.read_offer(receipt, BUNDLE, memo=self.memo())
        self.assertEqual(figures["offered_version"], "")
        self.assertIn("disk image", unread)


class CliDownload(MemoFixture):
    def tool(self) -> cli_tools.CliTool:
        return cast(
            cli_tools.CliTool,
            {"name": "example", "recipe": "Example", "receipt_package": "com.example.pkg"},
        )

    def test_a_cli_download_already_read_is_not_opened_again(self) -> None:
        cache = os.path.join(self.root, "cache")
        started = time.time()
        self.receipt(self.download("1.0"))
        memo = self.memo()
        first = cli_tools.upstream_from_download(self.tool(), cache, started, never, memo)
        self.assertEqual(first[:3], ("1.0", download_versions.SOURCE_BUNDLE, ""))
        self.assertEqual(first[3], "")
        version_memo.save(memo)
        with unittest.mock.patch.object(download_versions, "version_in_download", never):
            again = cli_tools.upstream_from_download(
                self.tool(), cache, started, never, self.memo()
            )
        self.assertEqual(again[:3], ("1.0", download_versions.SOURCE_BUNDLE, ""))
        self.assertEqual(again[3], self.written()["entries"][0]["read_utc"])
        self.assertEqual(self.written()["entries"][0]["match"], "package:com.example.pkg")


class Covers(MemoFixture):
    def test_covers_only_a_download_every_reader_of_its_recipe_answers_from_live(self) -> None:
        receipt = self.seed("1.0")
        self.assertTrue(version_memo.covers(self.memo(), receipt))
        self.assertFalse(version_memo.covers(self.memo(version_memo.MODE_SHADOW), receipt))
        self.assertFalse(version_memo.covers(None, receipt))
        newer = self.receipt(
            self.download("2.0"), etag='"5f1e-def"', name="Example-receipt-2.plist"
        )
        self.assertFalse(version_memo.covers(self.memo(), newer))

    def test_a_reader_left_unanswered_keeps_the_file_until_a_read_answers_it(self) -> None:
        receipt = self.seed("1.0")
        memo = self.memo()
        key, _ = version_memo.download_key(receipt, "bundle:com.example.Other")
        version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, ("", "", ""), "no bundle")
        version_memo.save(memo)
        self.assertFalse(version_memo.covers(self.memo(), receipt), "that reader opens it")
        memo = self.memo()
        version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, ("1.0", "", "bundle"))
        version_memo.save(memo)
        self.assertEqual(self.written()["unanswered"], [])
        self.assertTrue(version_memo.covers(self.memo(), receipt))

    def test_an_unanswered_read_of_another_file_does_not_count(self) -> None:
        receipt = self.seed("1.0")
        older = self.receipt(self.download("0.9"), etag='"old"', name="Example-receipt-0.plist")
        memo = self.memo()
        key, _ = version_memo.download_key(older, "bundle:com.example.Other")
        version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, ("", "", ""), "no bundle")
        version_memo.save(memo)
        self.assertTrue(version_memo.covers(self.memo(), receipt))

    def test_a_package_entry_without_a_version_does_not_cover(self) -> None:
        """`upstream_from_download` answers only from a version, so it would open the file."""
        receipt = self.receipt(self.download("1.0"))
        memo = self.memo()
        key, _ = version_memo.download_key(receipt, "package:com.example.pkg")
        version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, ("", "345", "package"))
        version_memo.save(memo)
        self.assertFalse(version_memo.covers(self.memo(), receipt))

    def test_an_unchanged_unanswered_read_writes_nothing(self) -> None:
        receipt = self.receipt(self.download("1.0"))
        key, _ = version_memo.download_key(receipt, "bundle:" + BUNDLE)
        memo = self.memo()
        version_memo.settle(memo, key, version_memo.READER_DOWNLOAD, ("", "", ""), "no bundle")
        version_memo.save(memo)
        again = self.memo()
        version_memo.settle(again, key, version_memo.READER_DOWNLOAD, ("", "", ""), "no bundle")
        self.assertIsNotNone(again)
        assert again is not None
        self.assertEqual((again["unanswered_written"], again["answered"]), ({}, set()))


if __name__ == "__main__":
    unittest.main()
