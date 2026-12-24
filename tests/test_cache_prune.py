"""Light 3's private autopkg cache is pruned to what the next check reads, and nothing else.

Every cache here is a temp directory of fake downloads, `.info.json` sidecars and receipts in the
shapes autopkg 3.0.0 writes them; nothing reads the host's caches or runs autopkg.
"""

import contextlib
import errno
import fcntl
import io
import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
import zipfile
from typing import Any, ContextManager, Dict, List, Optional

import artifacts
import cache_prune
import checks_autopkg
import download_versions
import dtconfig
import mounted_dmg
import version_memo

LIGHT = "thirdparty"
HOUR = 3600.0
DAY = 86400.0
HEADERS = {"ETag": '"abc"', "Last-Modified": "Tue, 01 Dec 2026 00:00:00 GMT"}


class CacheFixture(unittest.TestCase):
    """A support directory containing a private cache, and builders for one recipe folder in it."""

    def setUp(self) -> None:
        self.base = tempfile.mkdtemp(prefix="downtimer-prune-")
        self.addCleanup(shutil.rmtree, self.base)
        self.support = os.path.join(self.base, "support")
        self.root = os.path.join(self.support, "autopkg-cache")
        os.makedirs(self.root)
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.support, "status.json"),
            "autopkg": {"cache_dir": self.root, "mount_disk_images_for_versions": False},
        }
        self.now = time.time()

    def folder(self, identifier: str) -> str:
        path = os.path.join(self.root, identifier)
        os.makedirs(os.path.join(path, "downloads"), exist_ok=True)
        os.makedirs(os.path.join(path, "receipts"), exist_ok=True)
        return path

    def download(
        self,
        folder: str,
        name: str,
        age: float,
        headers: Optional[Dict[str, Any]] = None,
        content: bytes = b"disk image bytes",
        file_size: Optional[int] = None,
    ) -> str:
        """A download and its sidecar; `file_size`, when given, is the size the sidecar records."""
        path = os.path.join(folder, "downloads", name)
        with open(path, "wb") as handle:
            handle.write(content)
        metadata: Dict[str, Any] = {
            "file_name": name,
            "http_headers": dict(HEADERS if headers is None else headers),
        }
        if file_size is not None:
            metadata["file_size"] = file_size
        with open(path + cache_prune.INFO_SUFFIX, "w") as handle:
            json.dump(metadata, handle)
        self.age(path, age)
        self.age(path + cache_prune.INFO_SUFFIX, age)
        return path

    def receipt(
        self,
        folder: str,
        age: float,
        pathname: str = "",
        processor: str = "URLDownloader",
        inputs: Optional[Dict[str, Any]] = None,
        version: str = "",
        next_step: str = "",
        file_size: str = "16",
    ) -> str:
        """One `--check` receipt: a provider, the download step (or a failure), EndOfCheckPhase.

        `next_step` puts a processor between the download step and EndOfCheckPhase, and
        `file_size` is the size the download step output ("" for none).
        """
        steps: List[Dict[str, Any]] = [{"Recipe input": {"NAME": "Fixture"}}]
        if version:
            steps.append({"Processor": "Provider", "Input": {}, "Output": {"version": version}})
        if pathname:
            steps.append(
                {
                    "Processor": processor,
                    "Input": dict(inputs or {}),
                    "Output": {"pathname": pathname, "etag": '"abc"', "file_size": file_size},
                }
            )
            if next_step:
                steps.append({"Processor": next_step, "Input": {}, "Output": {}})
        else:
            steps.append({"RecipeError": "Error in Fixture: Processor: Provider: Error: boom"})
        steps.append({"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}})
        path = os.path.join(folder, "receipts", "Fixture-receipt-{:.0f}.plist".format(age))
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        self.age(path, age)
        return path

    def age(self, path: str, seconds: float) -> None:
        os.utime(path, (self.now - seconds, self.now - seconds), follow_symlinks=False)

    def prune(self, mount_on: bool = False) -> cache_prune.Outcome:
        return cache_prune.prune(self.root, [], mount_on, self.now)

    def stale_pair(self) -> str:
        """An older download the newest one's receipt supersedes; returns the older."""
        folder = self.folder("com.example.download.Locked")
        old = self.download(folder, "Locked-1.dmg", 9 * DAY)
        newest = self.download(folder, "Locked-2.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest)
        return old

    def locked(self) -> ContextManager[str]:
        return artifacts.run_lock(self.support, LIGHT)

    def prune_after_checks(self) -> List[str]:
        with contextlib.redirect_stdout(io.StringIO()):
            return cache_prune.prune_after_checks(self.config, self.support, LIGHT, lambda: ())


class KeepsWhatTheNextCheckReads(CacheFixture):
    def test_the_newest_download_stays_and_older_versions_go_with_their_sidecars(self) -> None:
        folder = self.folder("com.example.download.Zed")
        old = self.download(folder, "Zed-1.30.2.dmg", 12 * DAY)
        newest = self.download(folder, "Zed-1.31.0.dmg", 5 * DAY)
        stale_receipt = self.receipt(folder, 6 * DAY, pathname=old)
        receipts = [self.receipt(folder, hours * HOUR, pathname=newest) for hours in (1, 2, 3, 4)]
        removed = [old, old + cache_prune.INFO_SUFFIX, receipts[3], stale_receipt]
        # The newest becomes a stand-in, which frees its bytes and keeps the file.
        expected_bytes = sum(os.path.getsize(path) for path in removed + [newest])
        outcome = self.prune()
        self.assertTrue(os.path.exists(newest))
        self.assertTrue(os.path.exists(newest + cache_prune.INFO_SUFFIX))
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(old + cache_prune.INFO_SUFFIX))
        self.assertEqual([os.path.exists(path) for path in receipts], [True, True, True, False])
        self.assertEqual(outcome["by_kind"]["superseded"], 2)
        self.assertEqual(outcome["by_kind"]["receipt"], 2)
        self.assertEqual(outcome["freed_bytes"], expected_bytes)

    def test_a_run_of_failures_keeps_the_newest_receipt_that_names_a_download(self) -> None:
        folder = self.folder("com.example.download.Tailscale")
        newest = self.download(folder, "Tailscale.zip", 30 * DAY)
        anchor = self.receipt(folder, 20 * DAY, pathname=newest)
        older = self.receipt(folder, 25 * DAY, pathname=newest)
        failures = [self.receipt(folder, days * DAY) for days in (1, 2, 3, 4)]
        self.prune()
        self.assertTrue(os.path.exists(newest), "the failures name nothing, so nothing is older")
        self.assertTrue(os.path.exists(anchor))
        self.assertFalse(os.path.exists(older))
        self.assertEqual([os.path.exists(path) for path in failures], [True, True, True, False])

    def test_every_download_a_kept_receipt_names_stays(self) -> None:
        # GPG Suite downloads an image and its signature in one run, with two URLDownloaders.
        folder = self.folder("com.example.GPGSuite.download")
        image = self.download(folder, "GPGSuite.dmg", 3 * DAY)
        signature = self.download(folder, "GPGSuite.dmg.sig", 2 * DAY)
        steps = [
            {"Processor": "URLDownloader", "Input": {}, "Output": {"pathname": image}},
            {"Processor": "URLDownloader", "Input": {}, "Output": {"pathname": signature}},
            {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
        ]
        with open(os.path.join(folder, "receipts", "GPG-receipt-1.plist"), "wb") as handle:
            plistlib.dump(steps, handle)
        self.prune()
        self.assertTrue(os.path.exists(image))
        self.assertTrue(os.path.exists(signature))

    def test_a_download_no_newer_than_the_newest_named_one_and_without_a_sidecar_stays(
        self,
    ) -> None:  # noqa: E501
        folder = self.folder("com.example.download.Other")
        newest = self.download(folder, "Other-2.zip", 5 * DAY)
        self.receipt(folder, HOUR, pathname=newest)
        unnamed_newer = self.download(folder, "Other-3.zip", HOUR)
        foreign = os.path.join(folder, "downloads", "made-by-a-custom-processor.pkg")
        with open(foreign, "wb") as handle:
            handle.write(b"x")
        self.age(foreign, 30 * DAY)
        self.prune()
        self.assertTrue(os.path.exists(unnamed_newer), "newer than anything named: not superseded")
        self.assertTrue(os.path.exists(foreign), "no sidecar: not URLDownloader's to supersede")

    def test_an_unreadable_newest_receipt_leaves_the_downloads_alone(self) -> None:
        folder = self.folder("com.example.download.Torn")
        old = self.download(folder, "Torn-1.dmg", 9 * DAY)
        newest = self.download(folder, "Torn-2.dmg", 2 * DAY)
        self.receipt(folder, 2 * DAY, pathname=newest)
        torn = os.path.join(folder, "receipts", "Torn-receipt-now.plist")
        with open(torn, "wb") as handle:
            handle.write(b"<?xml version")
        outcome = self.prune()
        self.assertTrue(os.path.exists(old), "what the unread receipt names is unknown")
        self.assertTrue(os.path.exists(torn))
        self.assertTrue(outcome["errors"])

    def test_temp_files_go_once_idle_and_work_directories_go(self) -> None:
        folder = self.folder("com.example.download.Temps")
        newest = self.download(folder, "Temps.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest)
        stale = os.path.join(folder, "downloads", "tmpa1b2_c3d")
        fresh = os.path.join(folder, "downloads", "tmpz9y8x7w6")
        for path, age in ((stale, 2 * HOUR), (fresh, 60.0)):
            with open(path, "wb") as handle:
                handle.write(b"partial")
            self.age(path, age)
        work = os.path.join(folder, "unpack")
        os.makedirs(os.path.join(work, "payload"))
        outside = os.path.join(self.base, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "keep.txt"), "w") as handle:
            handle.write("not the cache's")
        os.symlink(outside, os.path.join(work, "payload", "link-out"))
        self.prune()
        self.assertFalse(os.path.exists(stale))
        self.assertTrue(os.path.exists(fresh), "an hour idle is the line; a minute is in flight")
        self.assertFalse(os.path.exists(work))
        self.assertTrue(os.path.exists(os.path.join(outside, "keep.txt")), "a link is not followed")


class TheNewestBinary(CacheFixture):
    """Released only where autopkg leaves an absent file absent and nothing here reads it."""

    def no_refetch(
        self,
        name: str,
        headers: Optional[Dict[str, Any]] = None,
        content: bytes = b"disk image bytes",
        version: str = "",
    ) -> str:  # noqa: E501
        folder = self.folder("com.example.download." + name)
        newest = self.download(folder, name, DAY, headers=headers, content=content)
        self.receipt(
            folder,
            HOUR,
            pathname=newest,
            processor="com.example/URLDownloaderPython",
            inputs={"DOWNLOAD_MISSING_FILE": ""},
            version=version,
        )
        return newest

    def test_urldownloader_keeps_a_file_because_an_absent_one_is_fetched_again(self) -> None:
        folder = self.folder("com.example.download.Curl")
        newest = self.download(folder, "Curl.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest, inputs={"DOWNLOAD_MISSING_FILE": ""})
        outcome = self.prune()
        self.assertTrue(os.path.exists(newest), "a stand-in, never absent")
        self.assertEqual(outcome["by_kind"]["released"], 0)

    def test_urldownloaderpython_without_refetch_keeps_only_the_sidecar(self) -> None:
        newest = self.no_refetch("Docker.dmg")
        outcome = self.prune()
        self.assertFalse(os.path.exists(newest))
        self.assertTrue(os.path.exists(newest + cache_prune.INFO_SUFFIX))
        self.assertEqual(outcome["by_kind"]["released"], 1)

    def test_a_refetch_left_on_keeps_it(self) -> None:
        folder = self.folder("com.example.download.Claude")
        newest = self.download(folder, "Claude.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest, processor="URLDownloaderPython")
        self.prune()
        self.assertTrue(os.path.exists(newest), "no DOWNLOAD_MISSING_FILE input is autopkg's True")

    def test_a_server_with_no_etag_or_last_modified_keeps_it(self) -> None:
        newest = self.no_refetch("Headerless.dmg", headers={"Content-Length": 16})
        folder = os.path.dirname(os.path.dirname(newest))
        older = self.download(folder, "Headerless-old.dmg", 9 * DAY, headers={})
        self.prune()
        self.assertTrue(os.path.exists(newest), "a length alone cannot say what latest was")
        self.assertFalse(os.path.exists(older), "an older one is still nobody's comparison")

    def test_a_file_downtimer_reads_a_version_from_keeps_it(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Tool.app/Contents/Info.plist", "<plist/>")
        zipped = self.no_refetch("Tool.zip", content=buffer.getvalue())
        package = self.no_refetch("Node.pkg", content=b"xar!" + b"\x00" * 24)
        self.prune()
        self.assertTrue(os.path.exists(zipped))
        self.assertTrue(os.path.exists(package))

    def test_with_mounting_on_an_image_is_kept_unless_a_version_was_stated(self) -> None:
        unstated = self.no_refetch("Unstated.dmg")
        stated = self.no_refetch("Stated.dmg", version="1.31.0")
        self.prune(mount_on=True)
        self.assertTrue(os.path.exists(unstated), "the mount would read it")
        self.assertFalse(os.path.exists(stated), "read_offer returns the stated one first")


class StandIns(CacheFixture):
    """A URLDownloader download nothing reads becomes a sparse file of its exact size."""

    def curl(
        self,
        name: str,
        content: bytes = b"disk image bytes",
        headers: Optional[Dict[str, Any]] = None,
        version: str = "",
        processor: str = "URLDownloader",
        next_step: str = "",
        sidecar_size: Optional[int] = None,
        receipt_size: Optional[str] = None,
    ) -> str:
        folder = self.folder("com.example.download." + name)
        path = self.download(
            folder, name, DAY, headers=headers, content=content, file_size=sidecar_size
        )
        self.receipt(
            folder,
            HOUR,
            pathname=path,
            processor=processor,
            version=version,
            next_step=next_step,
            file_size=str(len(content)) if receipt_size is None else receipt_size,
        )
        return path

    def assert_real(self, path: str, content: bytes = b"disk image bytes") -> None:
        self.assertFalse(download_versions.is_stand_in(path))
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), content)

    def test_an_eligible_download_becomes_a_size_exact_stand_in(self) -> None:
        content = b"disk image bytes" * 1000
        path = self.curl("Zed.dmg", content=content, sidecar_size=len(content))
        before = os.lstat(path)
        with open(path + cache_prune.INFO_SUFFIX) as handle:
            sidecar = handle.read()
        outcome = self.prune()
        after = os.lstat(path)
        self.assertTrue(download_versions.is_stand_in(path))
        self.assertEqual(after.st_size, len(content), "the size is what curl's compare reads")
        self.assertEqual(after.st_mtime_ns, before.st_mtime_ns)
        with open(path + cache_prune.INFO_SUFFIX) as handle:
            self.assertEqual(handle.read(), sidecar)
        self.assertEqual(outcome["by_kind"]["stand-in"], 1)
        self.assertEqual(outcome["freed_bytes"], len(content))
        self.assertLess(outcome["size_bytes"], len(content), "a stand-in holds no bytes")
        self.assertEqual(len(os.listdir(os.path.dirname(path))), 2, "no temp left behind")

    def test_a_stand_in_that_still_qualifies_is_left_alone(self) -> None:
        path = self.curl("Steady.dmg")
        self.prune()
        outcome = self.prune()
        self.assertTrue(download_versions.is_stand_in(path))
        self.assertEqual(outcome["removed"], 0)

    def test_only_core_urldownloader(self) -> None:
        for processor in ("URLDownloaderPython", "com.example/URLDownloader", "CURLDownloader"):
            with self.subTest(processor=processor):
                path = self.curl(processor.replace("/", "-") + ".dmg", processor=processor)
                self.prune()
                self.assert_real(path)

    def test_only_when_the_next_step_is_end_of_check_phase(self) -> None:
        read_after = self.curl("Signed.dmg", next_step="CodeSignatureVerifier")
        folder = self.folder("com.example.download.Failed")
        failed = self.download(folder, "Failed.dmg", DAY)
        output = {"pathname": failed, "file_size": "16"}
        steps = [
            {"Processor": "URLDownloader", "Input": {}, "Output": output},
            {"RecipeError": "Error in Fixture: Processor: Unarchiver: Error: boom"},
        ]
        with open(os.path.join(folder, "receipts", "Failed-receipt-1.plist"), "wb") as handle:
            plistlib.dump(steps, handle)
        self.prune()
        self.assert_real(read_after)
        self.assert_real(failed)

    def test_never_a_file_version_in_download_reads(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Tool.app/Contents/Info.plist", "<plist/>")
        package_bytes = b"xar!" + b"\x00" * 24
        zipped = self.curl("Tool.zip", content=buffer.getvalue())
        package = self.curl("Node.pkg", content=package_bytes)
        self.prune()
        self.assert_real(zipped, buffer.getvalue())
        self.assert_real(package, package_bytes)

    def test_with_mounting_on_only_an_image_with_a_stated_version(self) -> None:
        unstated = self.curl("Unstated.dmg")
        stated = self.curl("Stated.dmg", version="1.31.0")
        binary = self.curl("kubectl")
        self.prune(mount_on=True)
        self.assert_real(unstated)
        self.assertTrue(download_versions.is_stand_in(stated), "read_offer takes the stated one")
        self.assertTrue(download_versions.is_stand_in(binary), "only a .dmg is mounted")

    def test_only_with_an_etag_or_last_modified(self) -> None:
        path = self.curl("Headerless.dmg", headers={"Content-Length": 16})
        self.prune()
        self.assert_real(path)

    def test_only_at_a_size_something_recorded(self) -> None:
        for name, sidecar_size, receipt_size in (
            ("sidecar-differs.dmg", 17, None),
            ("receipt-differs.dmg", None, "17"),
            ("unrecorded.dmg", None, ""),
        ):
            with self.subTest(name=name):
                path = self.curl(name, sidecar_size=sidecar_size, receipt_size=receipt_size)
                self.prune()
                self.assert_real(path)
        recorded = self.curl("sidecar-only.dmg", sidecar_size=16, receipt_size="")
        self.prune()
        self.assertTrue(download_versions.is_stand_in(recorded))

    def test_turning_mounting_on_withdraws_an_image_stand_in(self) -> None:
        path = self.curl("Mounted.dmg")
        self.prune()
        self.assertTrue(download_versions.is_stand_in(path))
        outcome = self.prune(mount_on=True)
        self.assertFalse(os.path.exists(path), "the next check downloads the real image")
        self.assertTrue(os.path.exists(path + cache_prune.INFO_SUFFIX))
        self.assertEqual(outcome["by_kind"]["withdrawn"], 1)
        self.assertEqual(outcome["refetched"], ["Mounted.dmg"])
        self.assertIn("downloads 1 in full again: Mounted.dmg", cache_prune.describe(outcome))

    def test_a_step_that_reads_the_file_withdraws_its_stand_in(self) -> None:
        path = self.curl("Changed.dmg")
        self.prune()
        folder = os.path.dirname(os.path.dirname(path))
        self.receipt(folder, 60.0, pathname=path, next_step="CodeSignatureVerifier")
        outcome = self.prune()
        self.assertFalse(os.path.exists(path))
        self.assertEqual(outcome["by_kind"]["withdrawn"], 1)

    def test_a_stand_in_no_receipt_vouches_for_is_withdrawn(self) -> None:
        path = self.curl("Torn.dmg")
        self.prune()
        torn = os.path.join(os.path.dirname(os.path.dirname(path)), "receipts", "Torn-now.plist")
        with open(torn, "wb") as handle:
            handle.write(b"<?xml version")
        self.prune()
        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(path + cache_prune.INFO_SUFFIX))

    def test_a_stand_in_under_a_processor_that_releases_is_withdrawn_not_released(self) -> None:
        path = self.curl("Switched.dmg")
        self.prune()
        folder = os.path.dirname(os.path.dirname(path))
        self.receipt(
            folder,
            60.0,
            pathname=path,
            processor="URLDownloaderPython",
            inputs={"DOWNLOAD_MISSING_FILE": False},
        )
        outcome = self.prune()
        self.assertFalse(os.path.exists(path))
        self.assertEqual((outcome["by_kind"]["withdrawn"], outcome["freed_bytes"]), (1, 0))

    def test_a_volume_that_writes_the_zeros_keeps_the_original(self) -> None:
        path = self.curl("Dense.dmg")
        with unittest.mock.patch.object(download_versions, "is_stand_in", return_value=False):
            outcome = self.prune()
        self.assert_real(path)
        self.assertIn("did not make a sparse file", outcome["errors"][0])
        self.assertEqual(len(os.listdir(os.path.dirname(path))), 2, "no temp left behind")


class TheMemoFreesWhatItRemembers(CacheFixture):
    """A download every reader answers from the version memo becomes a stand-in, zip or image."""

    URL = "https://downloads.example.com/file"

    def curl(self, name: str, content: bytes, version: str = "") -> str:
        folder = self.folder("com.example.download." + name)
        path = self.download(folder, name, DAY, content=content, file_size=len(content))
        self.receipt(
            folder,
            HOUR,
            pathname=path,
            inputs={"url": self.URL},
            version=version,
            file_size=str(len(content)),
        )
        return path

    def zipped(self) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Tool.app/Contents/Info.plist", "<plist/>")
        return buffer.getvalue()

    def receipt_of(self, path: str) -> str:
        receipts = os.path.join(os.path.dirname(os.path.dirname(path)), "receipts")
        return cache_prune.newest_first(receipts)[0][0]

    def remember(self, path: str, figures: tuple = ("1.0", "", "bundle"), reader: str = "") -> None:
        memo = version_memo.open_memo(self.support, version_memo.MODE_LIVE)
        key, why = version_memo.download_key(self.receipt_of(path), "bundle:com.example.Tool")
        self.assertEqual(why, "")
        version_memo.settle(memo, key, reader or version_memo.READER_DOWNLOAD, figures, "unread")
        version_memo.save(memo)

    def memo(self) -> Optional[version_memo.Memo]:
        return version_memo.open_memo(self.support, version_memo.MODE_LIVE)

    def prune(self, mount_on: bool = False, memo: Any = "live") -> cache_prune.Outcome:
        opened = self.memo() if memo == "live" else memo
        return cache_prune.prune(self.root, [], mount_on, self.now, opened)

    def recorded(self) -> List[str]:
        document, _ = artifacts.load(
            os.path.join(self.root, cache_prune.STAND_IN_RECORD), cache_prune.STAND_IN_RECORD_SCHEMA
        )
        return list(document.get("stand_ins", []))

    def test_a_zip_the_memo_answers_for_becomes_a_recorded_stand_in(self) -> None:
        content = self.zipped()
        path = self.curl("Tool.zip", content)
        self.remember(path)
        outcome = self.prune()
        self.assertTrue(download_versions.is_stand_in(path))
        self.assertEqual(os.lstat(path).st_size, len(content))
        self.assertEqual(outcome["by_kind"]["stand-in"], 1)
        self.assertEqual(self.recorded(), [os.path.realpath(path)])
        with unittest.mock.patch.object(download_versions, "version_in_download") as opened:
            with contextlib.redirect_stdout(io.StringIO()):
                figures, unread = checks_autopkg.read_offer(
                    self.receipt_of(path), "com.example.Tool", memo=self.memo()
                )
        opened.assert_not_called()
        self.assertEqual((figures["offered_version"], unread), ("1.0", ""))

    def test_without_the_memo_a_zip_stays_real(self) -> None:
        content = self.zipped()
        path = self.curl("Tool.zip", content)
        self.prune()
        self.assertFalse(download_versions.is_stand_in(path))
        self.remember(path)
        self.prune(memo=None)
        self.assertFalse(download_versions.is_stand_in(path), "memo off covers nothing")

    def test_an_image_a_mount_answered_becomes_a_stand_in_with_mounting_on(self) -> None:
        path = self.curl("Tool.dmg", b"disk image bytes")
        self.prune(mount_on=True)
        self.assertFalse(download_versions.is_stand_in(path))
        self.remember(path, ("3.5", "1105", "mounted-dmg"), version_memo.READER_MOUNT)
        self.prune(mount_on=True)
        self.assertTrue(download_versions.is_stand_in(path))
        self.assertEqual(self.recorded(), [os.path.realpath(path)])

    def test_a_recorded_stand_in_is_withdrawn_once_the_memo_stops_covering_it(self) -> None:
        for name, stop in (
            ("off.zip", lambda path: None),
            ("unanswered.zip", lambda path: self.remember(path, ("", "", ""))),
        ):
            with self.subTest(name=name):
                path = self.curl(name, self.zipped())
                self.remember(path)
                self.prune()
                self.assertTrue(download_versions.is_stand_in(path))
                stop(path)
                outcome = self.prune(memo=None if name == "off.zip" else "live")
                self.assertFalse(os.path.exists(path), "the next check downloads it again")
                self.assertTrue(os.path.exists(path + cache_prune.INFO_SUFFIX))
                self.assertEqual(outcome["refetched"], [name])
                self.assertNotIn(os.path.realpath(path), self.recorded())

    def test_a_stand_in_of_a_new_copy_read_as_unknown_is_withdrawn(self) -> None:
        """The heal: a copy nobody asked about reads the stand-in once, and is recorded."""
        path = self.curl("Tool.zip", self.zipped())
        self.remember(path)
        self.prune()
        memo = self.memo()
        figures, unread = checks_autopkg.read_offer(
            self.receipt_of(path), "com.example.Newcomer", memo=memo
        )
        version_memo.save(memo)
        self.assertEqual(figures["offered_version"], "")
        self.assertIn("is a stand-in", unread)
        self.prune()
        self.assertFalse(os.path.exists(path))

    def test_an_unreadable_record_holds_every_stand_in_to_the_memo(self) -> None:
        image = self.curl("Plain.dmg", b"disk image bytes")
        self.prune()
        self.assertTrue(download_versions.is_stand_in(image), "a stand-in on its own terms")
        with open(os.path.join(self.root, cache_prune.STAND_IN_RECORD), "w") as handle:
            handle.write("{torn")
        outcome = self.prune()
        self.assertFalse(os.path.exists(image), "the memo does not cover it, so it is fetched")
        self.assertIn("every stand-in needs the memo", "; ".join(outcome["errors"]))

    def test_a_stand_in_on_its_own_terms_is_not_recorded(self) -> None:
        image = self.curl("Plain.dmg", b"disk image bytes")
        self.remember(image, ("3.5", "1105", "mounted-dmg"), version_memo.READER_MOUNT)
        self.prune()
        self.assertTrue(download_versions.is_stand_in(image))
        self.assertFalse(os.path.exists(os.path.join(self.root, cache_prune.STAND_IN_RECORD)))
        self.prune(memo=None)
        self.assertTrue(download_versions.is_stand_in(image), "the memo was never needed")


class AStandInIsRecognized(CacheFixture):
    def file(self, name: str, content: bytes = b"", size: int = 0) -> str:
        path = os.path.join(self.base, name)
        with open(path, "wb") as handle:
            handle.write(content)
            if size:
                handle.truncate(size)
        return path

    def test_only_a_sized_file_with_no_data_is_one(self) -> None:
        sparse = self.file("sparse.dmg", size=1 << 20)
        link = os.path.join(self.base, "link.dmg")
        os.symlink(sparse, link)
        self.assertTrue(download_versions.is_stand_in(sparse))
        self.assertFalse(download_versions.is_stand_in(self.file("zeros.dmg", b"\x00" * 8192)))
        self.assertFalse(download_versions.is_stand_in(self.file("empty.dmg")))
        self.assertFalse(download_versions.is_stand_in(link))
        tail = self.file("tail.dmg", size=1 << 20)
        with open(tail, "r+b") as handle:
            handle.seek((1 << 20) - 1)
            handle.write(b"x")
        self.assertFalse(download_versions.is_stand_in(tail), "one byte of data anywhere")

    def test_each_proof_is_required_on_its_own(self) -> None:
        # APFS makes the two proofs agree; each fake here is a volume where one of them lies.
        zeros = self.file("zeros.dmg", b"\x00" * 8192)
        real_lstat = os.lstat

        def no_blocks(path: str) -> Any:
            status = list(real_lstat(path))
            return unittest.mock.Mock(st_mode=status[0], st_size=status[6], st_blocks=0, st_flags=0)

        with unittest.mock.patch.object(download_versions.os, "lstat", no_blocks):
            self.assertFalse(download_versions.is_stand_in(zeros), "SEEK_DATA finds data at 0")

        def no_data(descriptor: int, offset: int, whence: int) -> int:
            raise OSError(errno.ENXIO, "no data")

        with unittest.mock.patch.object(download_versions.os, "lseek", no_data):
            self.assertFalse(download_versions.is_stand_in(zeros), "it allocates blocks")
        sparse = self.file("compressed.dmg", size=4096)
        compressed = unittest.mock.Mock(
            st_mode=real_lstat(sparse).st_mode,
            st_size=4096,
            st_blocks=0,
            st_flags=download_versions.NOT_STAND_IN_FLAGS,
        )
        with unittest.mock.patch.object(download_versions.os, "lstat", return_value=compressed):
            self.assertFalse(download_versions.is_stand_in(sparse), "compressed or dataless")

    def test_the_download_reader_answers_unknown_for_one(self) -> None:
        sparse = self.file("Tool.dmg", size=4096)

        def never(argv: List[str], timeout: int) -> Any:
            raise AssertionError("ran {}".format(argv))

        short, build, source, why = download_versions.version_in_download(sparse, runner=never)
        self.assertEqual((short, build, source), ("", "", ""))
        self.assertEqual(why, "Tool.dmg is a stand-in the cache prune left, not the download")

    def test_the_mount_reader_never_attaches_one(self) -> None:
        sparse = self.file("Image.dmg", size=4096)

        def never(argv: List[str], timeout: int) -> Any:
            raise AssertionError("ran {}".format(argv))

        gate = mounted_dmg.new_gate()
        short, build, why = mounted_dmg.version_in_mounted_image(sparse, "com.example", gate, never)
        self.assertEqual((short, build), ("", ""))
        self.assertIn("is a stand-in the cache prune left", why)
        self.assertEqual(gate["stopped"], "", "one stand-in closes nothing for the real images")


class StaysInsideTheRoot(CacheFixture):
    def outside_file(self, name: str) -> str:
        outside = os.path.join(self.base, "outside")
        os.makedirs(outside, exist_ok=True)
        path = os.path.join(outside, name)
        with open(path, "wb") as handle:
            handle.write(b"the operator's")
        self.age(path, 40 * DAY)
        return path

    def test_a_recipe_folder_that_is_a_symlink_out_is_not_entered(self) -> None:
        outside = os.path.join(self.base, "elsewhere")
        os.makedirs(os.path.join(outside, "downloads"))
        os.makedirs(os.path.join(outside, "receipts"))
        old = self.download(outside, "Old.dmg", 9 * DAY)
        newest = self.download(outside, "New.dmg", DAY)
        self.receipt(outside, HOUR, pathname=newest)
        os.symlink(outside, os.path.join(self.root, "com.example.download.Escape"))
        self.prune()
        self.assertTrue(os.path.exists(old))

    def test_a_downloads_directory_that_is_a_symlink_out_is_not_entered(self) -> None:
        folder = os.path.join(self.root, "com.example.download.Linked")
        os.makedirs(os.path.join(folder, "receipts"))
        outside = os.path.join(self.base, "outside-downloads")
        os.makedirs(outside)
        os.symlink(outside, os.path.join(folder, "downloads"))
        old = self.download(folder, "Old.dmg", 9 * DAY)
        newest = self.download(folder, "New.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest)
        self.prune()
        self.assertTrue(os.path.exists(old))
        self.assertTrue(os.path.exists(os.path.join(outside, "Old.dmg")))

    def test_a_symlinked_download_is_never_followed_to_its_target(self) -> None:
        folder = self.folder("com.example.download.Pointer")
        newest = self.download(folder, "New.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest)
        target = self.outside_file("Old.dmg")
        with open(target + cache_prune.INFO_SUFFIX, "w") as handle:
            json.dump({"http_headers": HEADERS}, handle)
        self.age(target + cache_prune.INFO_SUFFIX, 40 * DAY)
        for member in ("Old.dmg", "Old.dmg" + cache_prune.INFO_SUFFIX):
            os.symlink(
                os.path.join(os.path.dirname(target), member),
                os.path.join(folder, "downloads", member),
            )
        self.prune()
        self.assertTrue(os.path.exists(target))
        self.assertTrue(os.path.exists(target + cache_prune.INFO_SUFFIX))

    def test_remove_refuses_a_planned_path_whose_parent_resolves_outside(self) -> None:
        target = self.outside_file("victim.dmg")
        folder = self.folder("com.example.download.Swap")
        swapped = os.path.join(folder, "swapped")
        os.symlink(os.path.dirname(target), swapped)
        planned: cache_prune.Removal = {
            "path": os.path.join(swapped, "victim.dmg"),
            "kind": "superseded",
            "bytes": 1,
            "exact": True,
        }
        error = cache_prune.remove(planned, os.path.realpath(self.root))
        self.assertIn("outside", error)
        self.assertTrue(os.path.exists(target))

    def test_a_root_overlapping_the_operators_autopkg_is_refused(self) -> None:
        operator = os.path.join(self.base, "Library", "AutoPkg")
        inside_operator = os.path.join(operator, "Cache")
        os.makedirs(inside_operator)
        for root, protected in ((inside_operator, operator), (self.base, operator)):
            with self.subTest(root=root):
                refusal = cache_prune.root_refusal(root, [protected])
                self.assertIn("overlaps", refusal)
        self.assertEqual(cache_prune.root_refusal(self.root, [operator]), "")

    def test_an_empty_cache_dir_setting_is_refused(self) -> None:
        self.assertIn("autopkg's own cache", cache_prune.root_refusal("", []))


class OnlyUnderTheRunLock(CacheFixture):
    def test_a_run_holding_the_lock_prunes(self) -> None:
        old = self.stale_pair()
        with self.locked() as holder:
            self.assertEqual(holder, "")
            details = self.prune_after_checks()
        self.assertFalse(os.path.exists(old))
        self.assertRegex(details[0], r"this run freed \S+ \S+ \(\d+ item")

    def test_without_the_lock_nothing_is_removed(self) -> None:
        old = self.stale_pair()
        details = self.prune_after_checks()
        self.assertTrue(os.path.exists(old))
        self.assertIn("not pruned: this run does not hold the thirdparty run lock", details[0])

    def test_while_another_holder_has_the_lock_nothing_is_removed(self) -> None:
        old = self.stale_pair()
        # A second descriptor's flock conflicts with this process's own, as another process's would.
        lock_path = os.path.join(self.support, artifacts.RUN_LOCK_TEMPLATE.format(LIGHT))
        other = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(os.close, other)
        fcntl.flock(other, fcntl.LOCK_EX)
        with self.locked() as holder:
            self.assertNotEqual(holder, "")
            details = self.prune_after_checks()
        self.assertTrue(os.path.exists(old))
        self.assertIn("not pruned", details[0])

    def test_a_nested_refusal_does_not_erase_the_holders_record(self) -> None:
        with self.locked():
            with self.locked() as nested:
                self.assertNotEqual(nested, "")
            self.assertTrue(artifacts.holds_run_lock(self.support, LIGHT))
        self.assertFalse(artifacts.holds_run_lock(self.support, LIGHT))


class OnlyTheCacheTheLockCovers(CacheFixture):
    """`--status` moves the support directory, and with it the lock, but not `cache_dir`."""

    def scratch_run(self, cache_dir: str = "") -> str:
        scratch = os.path.join(self.base, "scratch")
        os.makedirs(scratch, exist_ok=True)
        if cache_dir:
            self.config["autopkg"]["cache_dir"] = cache_dir
        dtconfig.relocate_status(self.config, os.path.join(scratch, "status.json"))
        return scratch

    def prune_from(self, support_dir: str) -> List[str]:
        with artifacts.run_lock(support_dir, LIGHT), contextlib.redirect_stdout(io.StringIO()):
            return cache_prune.prune_after_checks(self.config, support_dir, LIGHT, lambda: ())

    def test_a_scratch_run_does_not_prune_the_configured_cache(self) -> None:
        old = self.stale_pair()
        scratch = self.scratch_run()
        details = self.prune_from(scratch)
        self.assertTrue(os.path.exists(old))
        self.assertIn("not pruned: the cache {} is outside".format(self.root), details[0])

    def test_a_scratch_run_prunes_a_cache_inside_its_own_directory(self) -> None:
        scratch_cache = os.path.join(self.base, "scratch", "autopkg-cache")
        self.root = scratch_cache
        old = self.stale_pair()
        details = self.prune_from(self.scratch_run(cache_dir=scratch_cache))
        self.assertFalse(os.path.exists(old))
        self.assertRegex(details[0], r"this run freed")

    def test_a_configured_run_prunes_a_cache_the_operator_placed_elsewhere(self) -> None:
        self.root = os.path.join(self.base, "elsewhere-cache")
        self.config["autopkg"]["cache_dir"] = self.root
        old = self.stale_pair()
        dtconfig.relocate_status(self.config, os.path.join(self.support, "status.json"))
        details = self.prune_from(self.support)
        self.assertFalse(os.path.exists(old))
        self.assertRegex(details[0], r"this run freed")


class AFailureIsLoggedNotFatal(CacheFixture):
    def test_a_raising_prune_returns_its_error_as_a_details_line(self) -> None:
        with (
            self.locked(),
            unittest.mock.patch.object(
                cache_prune, "prune", side_effect=RuntimeError("disk went away")
            ),
        ):
            details = self.prune_after_checks()
        self.assertIn("1 not pruned: RuntimeError: disk went away", details[0])

    def test_a_file_that_will_not_delete_is_named_and_the_rest_still_go(self) -> None:
        folder = self.folder("com.example.download.Stuck")
        stuck = self.download(folder, "Stuck-1.dmg", 9 * DAY)
        newest = self.download(folder, "Stuck-3.dmg", DAY)
        self.receipt(folder, HOUR, pathname=newest)
        real_unlink = os.unlink

        def refusing(path: str, *arguments: Any, **keywords: Any) -> None:
            if os.path.basename(path) == "Stuck-1.dmg":
                raise PermissionError(1, "Operation not permitted", path)
            real_unlink(path, *arguments, **keywords)

        with unittest.mock.patch.object(cache_prune.os, "unlink", refusing):
            outcome = self.prune()
        self.assertTrue(os.path.exists(stuck))
        self.assertFalse(os.path.exists(stuck + cache_prune.INFO_SUFFIX))
        self.assertEqual(len(outcome["errors"]), 1)
        self.assertIn("Operation not permitted", cache_prune.describe(outcome))


if __name__ == "__main__":
    unittest.main()
