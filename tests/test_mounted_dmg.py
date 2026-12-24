"""A disk image's offered version read by mounting it, only when the operator turns it on.

Apparency, ChatGPT and Suspicious Package download a `.dmg` whose version no step before
EndOfCheckPhase outputs; on 2026-12-08 a read-only mount found all three behind. Every hdiutil
call here is scripted by `Hdiutil`, which builds the volume's contents in the mount point the
reader asked for; no image is attached and nothing outside a temporary directory is read.
"""

import contextlib
import io
import os
import plistlib
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Set, Tuple, cast

import checks_autopkg
import dependencies
import dtcommon
import dtconfig
import mounted_dmg
import recipe_feeds
import resolutions
import test_offered_version
import test_rate_limit

BUNDLE_ID = "com.mothersruin.Apparency"
TARGET = "local.install.Apparency"
# What macOS 27's hdiutil prints first on every call, the same text `checks_autopkg` strips.
DEPRECATED = (
    "hdiutil: WARNING: 'attach' is deprecated. Please use 'diskutil image attach' instead.\n"
)


def attach_plist(mount_point: str) -> str:
    """What `hdiutil attach -plist` prints for an HFS+ image mounted where it was asked."""
    entities = [
        {"content-hint": "GUID_partition_scheme", "dev-entry": "/dev/disk9"},
        {"content-hint": "Apple_HFS", "dev-entry": "/dev/disk9s1", "mount-point": mount_point},
    ]
    return plistlib.dumps({"system-entities": entities}).decode()


class Hdiutil:
    """hdiutil, scripted: `attach` is one of ok, timeout, refused, unrecognized, unreadable, or
    landed (timed out after the volume appeared); `detach` is ok, force, or stuck."""

    def __init__(self, attach: str = "ok", detach: str = "ok", short: str = "3.5") -> None:
        self.attach, self.detach, self.short = attach, detach, short
        self.calls: List[List[str]] = []
        self.mounted: Set[str] = set()

    def __call__(self, argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        if argv[0] != mounted_dmg.HDIUTIL:
            raise AssertionError("not hdiutil: {}".format(argv))
        self.calls.append(list(argv))
        if argv[1] == "attach":
            return self.attached(argv[argv.index("-mountpoint") + 1], timeout)
        if argv[1] == "detach":
            forced = "-force" in argv
            if self.detach == "stuck" or (self.detach == "force" and not forced):
                return 16, "", 'hdiutil: couldn\'t unmount "disk9" - Resource busy'
            self.unmount(argv[-1])
            return 0, '"disk9" ejected.', ""
        raise AssertionError("unexpected hdiutil verb: {}".format(argv))

    def attached(self, mount_point: str, timeout: int) -> Tuple[int, str, str]:
        if self.attach in ("timeout", "landed"):
            if self.attach == "landed":
                self.mounted.add(mount_point)
            return 124, "", "timed out after {}s: hdiutil attach".format(timeout)
        if self.attach == "refused":
            # What a denied mount(2) reads as; macOS 27 prints its deprecation notice first.
            return 1, "", DEPRECATED + "hdiutil: attach failed - Operation not permitted\n"
        if self.attach == "unrecognized":
            # The notice last, so the error is found by what it says rather than where it is.
            return 1, "", "hdiutil: attach failed - image not recognized\n" + DEPRECATED
        contents = os.path.join(mount_point, "Apparency.app", "Contents")
        os.makedirs(contents)
        with open(os.path.join(contents, "Info.plist"), "wb") as handle:
            info = {
                "CFBundleIdentifier": BUNDLE_ID,
                "CFBundleShortVersionString": self.short,
                "CFBundleVersion": "1105",
            }
            plistlib.dump(info, handle)
        if self.attach == "unreadable":
            os.chmod(mount_point, 0)
        self.mounted.add(mount_point)
        return 0, attach_plist(mount_point), DEPRECATED

    def ismount(self) -> Any:
        """A patch answering `os.path.ismount` from what this hdiutil has mounted."""
        return unittest.mock.patch.object(mounted_dmg.os.path, "ismount", self.mounted.__contains__)

    def unmount(self, mount_point: str) -> None:
        """The volume's files go with it, leaving the empty directory it was mounted on."""
        self.mounted.discard(mount_point)
        if os.path.isdir(mount_point):
            os.chmod(mount_point, stat.S_IRWXU)
            for name in os.listdir(mount_point):
                shutil.rmtree(os.path.join(mount_point, name))

    def verbs(self) -> List[str]:
        # A comprehension: each call's verb, with -force marked, in call order.
        return [call[1] + (" -force" if "-force" in call else "") for call in self.calls]


class MountedImage(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-dmg-test-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.image = os.path.join(self.root, "Apparency.dmg")
        with open(self.image, "wb") as handle:
            handle.write(b"koly")
        self.logged: List[str] = []

    def read(self, hdiutil: Hdiutil, gate: Optional[Dict[str, Any]] = None) -> Tuple[str, str, str]:
        with (
            unittest.mock.patch.object(dtcommon, "run", hdiutil),
            unittest.mock.patch.object(dtcommon, "log", self.logged.append),
            hdiutil.ismount(),
        ):
            answer = mounted_dmg.version_in_mounted_image(
                self.image, BUNDLE_ID, gate if gate is not None else mounted_dmg.new_gate()
            )
        for call in hdiutil.calls:
            if call[1] == "attach":
                point = call[call.index("-mountpoint") + 1]
                # The mount point is unmade once the volume is gone; restore it to clean up.
                if os.path.exists(point):
                    os.chmod(point, stat.S_IRWXU)
                self.assertFalse(os.path.exists(point), "mount point left behind: " + point)
        self.assertEqual(hdiutil.mounted, set(), "an image was left mounted")
        return answer

    def test_the_bundle_inside_answers_and_the_image_is_detached(self) -> None:
        hdiutil = Hdiutil()
        self.assertEqual(self.read(hdiutil), ("3.5", "1105", ""))
        self.assertEqual(hdiutil.verbs(), ["attach", "detach"])
        attach = hdiutil.calls[0]
        for flag in ("-readonly", "-nobrowse", "-noautoopen", "-noverify", "-plist"):
            self.assertIn(flag, attach)
        self.assertEqual(attach[-1], self.image)
        self.assertEqual(len(self.logged), 1)
        self.assertIn("3.5 (1105)", self.logged[0])

    def test_another_bundle_on_the_volume_does_not_answer(self) -> None:
        hdiutil = Hdiutil()
        with (
            unittest.mock.patch.object(dtcommon, "run", hdiutil),
            unittest.mock.patch.object(dtcommon, "log"),
            hdiutil.ismount(),
        ):
            short, _, why = mounted_dmg.version_in_mounted_image(
                self.image, "com.example.Other", mounted_dmg.new_gate()
            )
        self.assertEqual(short, "")
        self.assertIn("0 bundles identified as com.example.Other", why)

    def test_a_stalled_mount_is_named_and_stops_the_run(self) -> None:
        gate = mounted_dmg.new_gate()
        hdiutil = Hdiutil(attach="timeout")
        short, _, why = self.read(hdiutil, gate)
        self.assertEqual(short, "")
        self.assertIn("did not finish in 30s", why)
        self.assertIn("scanning software", why)
        self.assertEqual(hdiutil.verbs(), ["attach"])
        # The next image this run is not attached at all, and says why.
        later = Hdiutil()
        _, _, later_why = self.read(later, gate)
        self.assertEqual(later.calls, [])
        self.assertIn("was not mounted, because the mount did not finish", later_why)

    def test_a_volume_that_appeared_after_the_timeout_is_still_detached(self) -> None:
        hdiutil = Hdiutil(attach="landed")
        self.read(hdiutil)
        self.assertEqual(hdiutil.verbs(), ["attach", "detach"])

    def test_a_refused_mount_is_named_without_guessing_who_refused_it(self) -> None:
        gate = mounted_dmg.new_gate()
        hdiutil = Hdiutil(attach="refused")
        _, _, why = self.read(hdiutil, gate)
        self.assertEqual(
            why,
            "the mount was refused (hdiutil: attach failed - Operation not permitted), by macOS "
            "or by security software on this Mac",
        )
        self.assertEqual(hdiutil.verbs(), ["attach"])
        self.assertEqual(gate["stopped"], why)

    def test_an_unreadable_image_is_about_itself_and_does_not_stop_the_run(self) -> None:
        gate = mounted_dmg.new_gate()
        _, _, why = self.read(Hdiutil(attach="unrecognized"), gate)
        self.assertIn("could not read the image (hdiutil: attach failed - image not recogn", why)
        self.assertEqual(gate["stopped"], "")

    def test_a_volume_this_process_may_not_read_is_named_and_detached(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads a mode-000 directory")
        gate = mounted_dmg.new_gate()
        hdiutil = Hdiutil(attach="unreadable")
        _, _, why = self.read(hdiutil, gate)
        self.assertIn("macOS denied access to the mounted volume (PermissionError)", why)
        self.assertEqual(hdiutil.verbs(), ["attach", "detach"])
        self.assertEqual(gate["stopped"], why)

    def test_a_failed_detach_is_forced(self) -> None:
        hdiutil = Hdiutil(detach="force")
        self.assertEqual(self.read(hdiutil)[0], "3.5")
        self.assertEqual(hdiutil.verbs(), ["attach", "detach", "detach -force"])
        self.assertTrue(any("only by force" in line for line in self.logged), self.logged)

    def test_an_image_still_mounted_after_force_is_reported_and_stops_the_run(self) -> None:
        gate = mounted_dmg.new_gate()
        hdiutil = Hdiutil(detach="stuck")
        with (
            unittest.mock.patch.object(dtcommon, "run", hdiutil),
            unittest.mock.patch.object(dtcommon, "log", self.logged.append),
            hdiutil.ismount(),
        ):
            mounted_dmg.version_in_mounted_image(self.image, BUNDLE_ID, gate)
        self.assertEqual(hdiutil.verbs(), ["attach", "detach", "detach -force"])
        self.assertIn("stayed mounted at", gate["stopped"])
        self.assertTrue(any("stayed mounted at" in line for line in self.logged), self.logged)
        # The mount point is not removed while something is mounted on it.
        point = hdiutil.calls[0][hdiutil.calls[0].index("-mountpoint") + 1]
        self.assertTrue(os.path.isdir(point))
        shutil.rmtree(point)

    def test_a_reader_that_raises_still_detaches(self) -> None:
        hdiutil = Hdiutil()

        def broken(*_: Any) -> Tuple[str, str, str, str]:
            raise RuntimeError("fixture: the read failed outright")

        with (
            unittest.mock.patch.object(mounted_dmg, "read_bundle", broken),
            self.assertRaises(RuntimeError),
        ):
            self.read(hdiutil)
        self.assertEqual(hdiutil.verbs(), ["attach", "detach"])
        self.assertEqual(hdiutil.mounted, set())


def dmg_check_steps(pathname: str) -> List[Dict[str, Any]]:
    """A `--check` receipt for a disk image: the download and nothing that read a version."""
    return [
        {"Recipe input": {}},
        {"Processor": "URLDownloader", "Input": {}, "Output": {"pathname": pathname}},
        {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
    ]


class TheCheckUsesIt(unittest.TestCase):
    """`check_one_recipe` with a scripted autopkg and hdiutil, and a fixture installed bundle."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-dmg-check-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.cache = os.path.join(self.root, "cache")
        self.receipts = os.path.join(self.cache, TARGET, "receipts")
        os.makedirs(self.receipts)
        self.image = os.path.join(self.cache, TARGET, "downloads", "Apparency.dmg")
        os.makedirs(os.path.dirname(self.image))
        with open(self.image, "wb") as handle:
            handle.write(b"koly")

    def check(
        self, hdiutil: Any, mount_gate: Optional[Dict[str, Any]]
    ) -> Tuple[str, str, checks_autopkg.CheckFigures]:
        installed = test_offered_version.bundle(self.root, "Apparency", "3.3", "1080", BUNDLE_ID)
        entry = dict(
            test_rate_limit.ready_entry("Apparency", TARGET, "3.3"),
            path=installed,
            bundle_id=BUNDLE_ID,
        )

        def run(argv: List[str], timeout: int = 0, **extra: Any) -> Tuple[int, str, str]:
            if argv[0] == mounted_dmg.HDIUTIL:
                return cast(Tuple[int, str, str], hdiutil(argv, timeout, **extra))
            report = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("--report-"))
            with open(report, "wb") as handle:
                plistlib.dump({"failures": [], "summary_results": {}}, handle)
            with open(os.path.join(self.receipts, "Apparency-receipt-1.plist"), "wb") as handle:
                plistlib.dump(dmg_check_steps(self.image), handle)
            return 0, "", ""

        with (
            unittest.mock.patch.object(dtcommon, "run", run),
            unittest.mock.patch.object(dtcommon, "log"),
        ):
            return checks_autopkg.check_one_recipe(
                cast(checks_autopkg.MapEntry, entry),
                "/nonexistent/autopkg",
                [],
                test_offered_version.SINGLE_ATTEMPT,
                self.cache,
                "",
                mount_gate,
            )

    def test_an_update_inside_the_image_blocks_with_its_source(self) -> None:
        hdiutil = Hdiutil()
        with hdiutil.ismount():
            verdict, note, figures = self.check(hdiutil, mounted_dmg.new_gate())
        self.assertEqual(verdict, "update-available", note)
        self.assertEqual(
            (figures["offered_version"], figures["offered_build"], figures["offered_source"]),
            ("3.5", "1105", recipe_feeds.OFFER_FROM_MOUNTED_DMG),
        )
        self.assertIn("3.5 (1105) (mounted-dmg)", note)

    def test_a_failed_mount_is_unknown_with_its_reason_and_blocks_nothing(self) -> None:
        hdiutil = Hdiutil(attach="refused")
        verdict, note, figures = self.check(hdiutil, mounted_dmg.new_gate())
        self.assertEqual(verdict, "unchanged", note)
        self.assertEqual(figures["offered_source"], "")
        self.assertIn("the mount was refused", note)

    def test_off_never_runs_hdiutil(self) -> None:
        def refuse(*arguments: Any, **_: Any) -> Tuple[int, str, str]:
            raise AssertionError("hdiutil ran with the preference off: {}".format(arguments))

        with unittest.mock.patch.object(mounted_dmg, "version_in_mounted_image", refuse):
            verdict, note, _ = self.check(refuse, None)
        self.assertEqual(verdict, "unchanged", note)
        self.assertIn("is a disk image, which cannot be read without mounting it", note)


class ThePreference(unittest.TestCase):
    def gates(self, config: Dict[str, Any]) -> List[Any]:
        handed: List[Any] = []

        def one_recipe(*arguments: Any) -> Tuple[str, str, checks_autopkg.CheckFigures]:
            handed.append(arguments[6])
            return "current", "fixture", checks_autopkg.no_figures("")

        entry = test_rate_limit.ready_entry("Apparency", TARGET, "3.3")
        with (
            unittest.mock.patch.object(checks_autopkg, "check_one_recipe", one_recipe),
            unittest.mock.patch.object(resolutions, "operator_autopkg_cache", lambda: ""),
            unittest.mock.patch.object(dependencies, "resolve_path", return_value="/fixture"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            checks_autopkg.run_checks([entry], config, test_offered_version.SINGLE_ATTEMPT)
        return handed

    def test_it_is_off_unless_set(self) -> None:
        root = tempfile.mkdtemp(prefix="downtimer-dmg-pref-")
        self.addCleanup(shutil.rmtree, root)
        cache = {"cache_dir": os.path.join(root, "private")}
        self.assertEqual(self.gates({"autopkg": dict(cache)}), [None])
        on = self.gates({"autopkg": dict(cache, mount_disk_images_for_versions=True)})
        self.assertEqual(on[0]["stopped"], "")
        self.assertFalse(dtconfig.FALLBACK_DEFAULTS["autopkg"]["mount_disk_images_for_versions"])
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["AutopkgMountDiskImagesForVersions"],
            ("autopkg", "mount_disk_images_for_versions"),
        )


if __name__ == "__main__":
    unittest.main()
