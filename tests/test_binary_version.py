"""Reading a version off a bare binary, and the execution boundary in the middle of it.

These moved out of test_cli_tools when the readers moved to `binary_version`: the osquery
extensions import the byte scan and must never inherit the exec fallback, so the boundary is
worth testing where it lives rather than through a caller.
"""

import datetime
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock

import binary_version


class VersionPattern(unittest.TestCase):
    """One regex over the first line, across every format actually observed."""

    def test_extracts_the_first_version_shaped_token(self):
        cases = {
            b"glab 1.92.1 (fcecef55)": "1.92.1",
            b"gh version 2.93.0 (2026-05-27)": "2.93.0",
            b"ripgrep 15.1.0 (rev af60c2de9d)": "15.1.0",
            b"jq-1.7.1": "1.7.1",
            b"ffmpeg version 9.0.1-9.0.1 Copyright (c)": "9.0.1",
            b"yq (https://github.com/mikefarah/yq/) version v4.44.3": "4.44.3",
        }
        for line, expected in cases.items():
            match = binary_version.VERSION_PATTERN.search(line)
            assert match is not None, line
            self.assertEqual(match.group(1).decode(), expected, line)

    def test_a_line_with_no_version_yields_nothing(self):
        self.assertIsNone(binary_version.VERSION_PATTERN.search(b"command not found"))

    def test_a_bare_integer_is_not_mistaken_for_a_version(self):
        # Needs at least one dot, or every build number and year becomes a version.
        self.assertIsNone(binary_version.VERSION_PATTERN.search(b"tool 2026"))


class GoBuildInfo(unittest.TestCase):
    def test_a_non_go_binary_yields_nothing(self):
        # /bin/sh is not Go; the magic must be absent rather than mis-parsed.
        self.assertEqual(binary_version.version_from_buildinfo("/bin/sh"), ("", ""))

    def test_an_unreadable_path_is_not_fatal(self):
        self.assertEqual(binary_version.version_from_buildinfo("/nonexistent/binary"), ("", ""))

    def test_a_go_binary_reports_module_and_version_without_executing(self):
        glab = shutil.which("glab", path="/usr/local/bin:/opt/homebrew/bin")
        if not glab:
            self.skipTest("no glab on this host")
        version, module = binary_version.version_from_buildinfo(glab)
        self.assertRegex(version, r"^\d+(\.\d+)+$")
        self.assertIn("gitlab", module)

    def test_the_v_prefix_is_stripped(self):
        # Go records v1.92.1; a version string must not bring the prefix into a comparison.
        gh = shutil.which("gh", path=os.path.expanduser("~/bin") + ":/usr/local/bin")
        if not gh:
            self.skipTest("no gh on this host")
        version, _ = binary_version.version_from_buildinfo(gh)
        self.assertFalse(version.startswith("v"), version)


if __name__ == "__main__":
    unittest.main()


class RealWorldVersionShapes(unittest.TestCase):
    """Shapes found on this machine that the original fixtures missed entirely."""

    def blob(self, version: str) -> bytes:
        return (
            b"padding"
            + binary_version.GO_BUILDINFO_MAGIC
            + b"\x00\x00\nmod\texample.com/thing\t"
            + version.encode()
            + b"\th1:hash=\n"
        )

    def read(self, version: str) -> tuple:
        import tempfile

        handle = tempfile.NamedTemporaryFile(delete=False, suffix=".bin")
        handle.write(self.blob(version))
        handle.close()
        return binary_version.version_from_buildinfo(handle.name)

    def test_the_devel_placeholder_is_reported_verbatim(self):
        # `vault` in ~/bin reports this. Kept as found, matching the Go table: "local build" is
        # more useful than an empty cell. Keeping it out of a comparison is release_shaped's job.
        version, module = self.read("(devel)")
        self.assertEqual(version, "(devel)")
        self.assertEqual(module, "example.com/thing")

    def test_a_placeholder_is_not_release_shaped_but_a_real_version_is(self):
        # The guard that stops (devel) being ordered. version_tuple turns it into (0,), which
        # sorts below every release, so without this a local build reads as behind forever.
        self.assertFalse(binary_version.release_shaped("(devel)"))
        self.assertFalse(binary_version.release_shaped(""))
        self.assertTrue(binary_version.release_shaped("1.92.1"))
        self.assertTrue(binary_version.release_shaped("0.1.2-0.20260114212452-3805e25add06"))

    def test_a_pseudo_version_survives_intact(self):
        # `examplectl` in ~/bin. Untidy but true: an untagged commit after 0.1.2. Truncating it
        # to "0.1.2" would claim a release that was never cut.
        version, _module = self.read("v0.1.2-0.20260114212452-3805e25add06")
        self.assertEqual(version, "0.1.2-0.20260114212452-3805e25add06")


class HardenedRead(unittest.TestCase):
    """The read refuses what a walk should already have filtered, as a second line of defense."""

    def setUp(self) -> None:
        import tempfile

        self.directory = tempfile.mkdtemp(prefix="downtimer-hardened-")
        self.real = os.path.join(self.directory, "real")
        with open(self.real, "wb") as handle:
            handle.write(
                binary_version.GO_BUILDINFO_MAGIC + b"\x00\nmod\texample.com/x\tv2.0.0\th1:=\n"
            )

    def test_a_symlink_is_refused_rather_than_followed(self):
        link = os.path.join(self.directory, "link")
        os.symlink(self.real, link)
        # O_NOFOLLOW. Reading through the link would report the target's version under the
        # link's name, which is how a planted symlink launders a version into a table.
        self.assertEqual(binary_version.version_from_buildinfo(link), ("", ""))
        self.assertEqual(
            binary_version.version_from_buildinfo(self.real),
            ("2.0.0", "example.com/x"),
            "the target itself still reads",
        )

    def test_a_fifo_does_not_hang_the_read(self):
        fifo = os.path.join(self.directory, "pipe")
        os.mkfifo(fifo)
        # O_NONBLOCK plus the regular-file test. Without O_NONBLOCK this open blocks forever
        # waiting for a writer, which would wedge a whole osquery query.
        self.assertEqual(binary_version.version_from_buildinfo(fifo), ("", ""))

    def test_a_directory_is_not_read(self):
        self.assertEqual(binary_version.version_from_buildinfo(self.directory), ("", ""))


class FourSourcesOnTheSafeSideOfTheBoundary(unittest.TestCase):
    """Go build info answers for Go binaries, which is a small minority of a real path.

    Measured on this machine: 7 of 85 executables have Go build info, and layering a pkg
    receipt, an enclosing app bundle and a path token takes that to 49 — all without executing
    anything. The ordering is by how much each source actually knows: build info and a receipt
    are records of what was built or installed, a bundle states its own version, and a path
    token is an inference from a name somebody chose.
    """

    def test_a_receipt_answers_for_the_symlink_target_not_the_link(self) -> None:
        # Load-bearing rather than tidy: most of /usr/local/bin is a symlink into somewhere
        # else, and a receipt covers the real path. Asking about the link finds nothing.
        asked = []

        def runner(argv, timeout=0):
            del timeout
            asked.append(argv)
            if "--file-info" in argv:
                return 0, "volume: /\npkgid: ai.coderabbit.cli\n", ""
            return 0, "package-id: ai.coderabbit.cli\nversion: 0.6.5\n", ""

        with tempfile.TemporaryDirectory() as directory:
            real = os.path.join(directory, "real-binary")
            with open(real, "w") as handle:
                handle.write("x")
            link = os.path.join(directory, "shim")
            os.symlink(real, link)
            version = binary_version.version_from_receipt(link, runner)
        self.assertEqual(version, "0.6.5")
        # realpath also resolves /var to /private/var here, so compare against it.
        self.assertIn(
            os.path.realpath(real).lstrip("/"),
            asked[0],
            "pkgutil must be asked about the target, not the link",
        )
        self.assertNotIn("shim", asked[0][-1])

    def test_a_failed_receipt_lookup_reports_nothing(self) -> None:
        self.assertEqual(
            binary_version.version_from_receipt("/nope", lambda *a, **k: (1, "", "not found")), ""
        )

    def test_a_receipt_with_no_version_line_reports_nothing(self) -> None:
        def runner(argv, timeout=0):
            del timeout
            return (0, "pkgid: x\n", "") if "--file-info" in argv else (0, "package-id: x\n", "")

        self.assertEqual(binary_version.version_from_receipt("/x", runner), "")

    def test_a_bundle_states_its_own_version(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            contents = os.path.join(directory, "Kaleidoscope.app", "Contents")
            os.makedirs(os.path.join(contents, "MacOS"))
            with open(os.path.join(contents, "Info.plist"), "wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": "6.3"}, handle)
            target = os.path.join(contents, "MacOS", "ksdiff")
            with open(target, "w") as handle:
                handle.write("x")
            self.assertEqual(binary_version.version_from_bundle(target), "6.3")

    def test_the_outermost_bundle_wins(self) -> None:
        # Same rule partition_bundle applies: a login item nested inside an app is the app's
        # version, not its own.
        with tempfile.TemporaryDirectory() as directory:
            outer = os.path.join(directory, "Outer.app", "Contents")
            inner = os.path.join(outer, "Library", "LoginItems", "Inner.app", "Contents")
            os.makedirs(os.path.join(inner, "MacOS"))
            for path, version in ((outer, "9.9"), (inner, "1.1")):
                os.makedirs(path, exist_ok=True)
                with open(os.path.join(path, "Info.plist"), "wb") as handle:
                    plistlib.dump({"CFBundleShortVersionString": version}, handle)
            target = os.path.join(inner, "MacOS", "agent")
            with open(target, "w") as handle:
                handle.write("x")
            self.assertEqual(binary_version.version_from_bundle(target), "9.9")

    def test_an_unreadable_bundle_plist_reports_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            contents = os.path.join(directory, "Broken.app", "Contents")
            os.makedirs(contents)
            with open(os.path.join(contents, "Info.plist"), "w") as handle:
                handle.write("not a plist")
            self.assertEqual(binary_version.version_from_bundle(os.path.join(contents, "tool")), "")

    def test_a_path_token_reads_a_hand_pinned_version(self) -> None:
        self.assertEqual(binary_version.version_from_path_token("/x/examplectl-1.3.2"), "1.3.2")
        self.assertEqual(
            binary_version.version_from_path_token("/x/node-v24.18.0-darwin-arm64/bin/node"),
            "24.18.0",
        )
        self.assertEqual(
            binary_version.version_from_path_token("/x/.nvm/versions/node/v26.13.1/bin/node"),
            "26.13.1",
        )
        self.assertEqual(
            binary_version.version_from_path_token("/x/Cellar/jq/1.8.1/bin/jq"), "1.8.1"
        )

    def test_a_link_names_the_binary_its_versioned_target_is(self) -> None:
        # The self-updater's file is named for its version alone; the link on PATH names it.
        with tempfile.TemporaryDirectory() as directory:
            versions = os.path.join(directory, "share", "claude", "versions")
            os.makedirs(versions)
            target = os.path.join(versions, "2.1.272")
            with open(target, "w") as handle:
                handle.write("x")
            link = os.path.join(directory, "claude")
            os.symlink(target, link)
            self.assertEqual(binary_version.version_from_path_token(link), "2.1.272")
        self.assertEqual(
            binary_version.version_from_path_token("/x/claude/versions/2.1.272/claude"), "2.1.272"
        )

    def test_a_directory_named_for_another_program_gives_no_version(self) -> None:
        # npm 12.2.0 ships inside node's directory, pip3 inside python's; neither is that version.
        for path in (
            "/x/node-v24.18.0-darwin-arm64/bin/npm",
            "/x/node-v24.18.0-darwin-arm64/bin/npx",
            "/x/node-v24.18.0-darwin-arm64/bin/corepack",
            "/x/Cellar/python@3.14/3.14.5/bin/pip3",
            "/x/.nvm/versions/node/v26.13.1/lib/node_modules/npm/bin/npm-cli.js",
            "/x/Library/Python/3.10/bin/pre-commit",
            "/x/claude/versions/2.1.272",
        ):
            self.assertEqual(binary_version.version_from_path_token(path), "", path)

    def test_a_digit_inside_a_word_is_not_a_version(self) -> None:
        # Anchored to a separator, so `base64` and `sha256sum` cannot match.
        self.assertEqual(binary_version.version_from_path_token("/usr/bin/base64"), "")

    def test_the_safe_reader_never_reports_the_flag_source(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            target = os.path.join(directory, "tool")
            with open(target, "w") as handle:
                handle.write("#!/bin/sh\necho 9.9.9\n")
            os.chmod(target, 0o755)
            _, source, _ = binary_version.read_version_without_executing(
                target, lambda *a, **k: (1, "", "")
            )
        self.assertNotEqual(source, binary_version.SOURCE_FLAG)


class ReceiptsOfLastResort(unittest.TestCase):
    """The receipt database, reached the way `pkgutil --file-info` sometimes cannot.

    `com.amazon.aws.cli2` lists `aws-cli/aws` and installs at `usr/local`, so
    `/usr/local/aws-cli/aws` sits squarely inside it — and `--file-info` on that path returns no
    package. The bill of materials still says so, which is the only way `aws` gets a version
    without being executed.
    """

    def sweep(self, catalog: dict, listings: dict, paths: list) -> dict:
        def fake_run(argv, timeout=30):
            del timeout
            return 0, listings.get(argv[-1], ""), ""

        with unittest.mock.patch.object(binary_version, "receipt_catalog", lambda: catalog):
            return binary_version.versions_from_receipt_boms(paths, fake_run)

    def test_a_claimed_path_takes_the_receipts_version(self):
        answers = self.sweep(
            {"com.amazon.aws.cli2": ("/usr/local", "2.33.20", 0.0)},
            {"com.amazon.aws.cli2": "aws-cli\naws-cli/aws\n"},
            ["/usr/local/aws-cli/aws"],
        )
        self.assertEqual(answers["/usr/local/aws-cli/aws"], "2.33.20")

    def test_an_unclaimed_path_is_answered_empty_rather_than_omitted(self):
        # "Nothing owns this" is an answer worth caching. Omitting it makes the caller sweep
        # again every run for the tools that can never be resolved.
        answers = self.sweep(
            {"com.amazon.aws.cli2": ("/usr/local", "2.33.20", 0.0)},
            {"com.amazon.aws.cli2": "aws-cli/aws\n"},
            ["/usr/local/bin/ruff"],
        )
        self.assertEqual(answers, {"/usr/local/bin/ruff": ""})

    def test_receipts_whose_prefix_cannot_hold_the_path_are_never_asked(self):
        asked = []

        def counting_run(argv, timeout=30):
            del timeout
            asked.append(argv[-1])
            return 0, "", ""

        with unittest.mock.patch.object(
            binary_version,
            "receipt_catalog",
            lambda: {
                "com.apple.pkg.Thing": ("/Library", "1.0", 0.0),
                "com.amazon.aws.cli2": ("/usr/local", "2.33.20", 0.0),
            },
        ):
            binary_version.versions_from_receipt_boms(["/usr/local/aws-cli/aws"], counting_run)
        self.assertEqual(asked, ["com.amazon.aws.cli2"], "the /Library receipt cannot contain it")

    def test_a_file_written_after_its_install_is_not_that_installs_version(self):
        """A receipt records what was installed, not what is there now.

        `coderabbit` is the live example: receipt 0.6.5, binary 0.7.8 and seventy days newer
        than the install, because the tool replaces itself. Taking the receipt at its word
        reported a current tool as behind — a finding invented by the reader, not found on the
        machine.
        """
        directory = tempfile.mkdtemp(prefix="downtimer-receipt-age-")
        binary = os.path.join(directory, "tool")
        with open(binary, "w") as handle:
            handle.write("#!/bin/sh\n")
        installed = os.stat(binary).st_mtime - 86400 * 70
        answers = self.sweep(
            {"com.example.tool": (directory, "0.6.5", installed)},
            {"com.example.tool": "tool\n"},
            [binary],
        )
        self.assertEqual(answers[binary], "", "the receipt cannot speak for a replaced file")

    def test_a_file_untouched_since_its_install_still_counts(self):
        directory = tempfile.mkdtemp(prefix="downtimer-receipt-age-")
        binary = os.path.join(directory, "tool")
        with open(binary, "w") as handle:
            handle.write("#!/bin/sh\n")
        installed = os.stat(binary).st_mtime + 60  # the package run finished just after
        answers = self.sweep(
            {"com.example.tool": (directory, "2.33.20", installed)},
            {"com.example.tool": "tool\n"},
            [binary],
        )
        self.assertEqual(answers[binary], "2.33.20")

    def test_a_receipt_with_no_date_is_still_believed(self):
        # Nothing to compare against is not evidence the file was replaced.
        directory = tempfile.mkdtemp(prefix="downtimer-receipt-age-")
        binary = os.path.join(directory, "tool")
        with open(binary, "w") as handle:
            handle.write("#!/bin/sh\n")
        answers = self.sweep(
            {"com.example.tool": (directory, "1.0", 0.0)}, {"com.example.tool": "tool\n"}, [binary]
        )
        self.assertEqual(answers[binary], "1.0")

    def test_two_names_for_one_file_both_get_an_answer(self):
        # `~/bin/cr` and `/usr/local/bin/coderabbit` are one file; keying by real path dropped
        # one of the asked paths entirely.
        directory = tempfile.mkdtemp(prefix="downtimer-receipt-alias-")
        binary = os.path.join(directory, "tool")
        with open(binary, "w") as handle:
            handle.write("#!/bin/sh\n")
        link = os.path.join(directory, "alias")
        os.symlink(binary, link)
        answers = self.sweep(
            {"com.example.tool": (directory, "1.0", 0.0)},
            {"com.example.tool": "tool\n"},
            [binary, link],
        )
        self.assertEqual(answers, {binary: "1.0", link: "1.0"})

    def test_nothing_is_asked_when_nothing_is_wanted(self):
        self.assertEqual(binary_version.versions_from_receipt_boms([], None), {})


class ReceiptInstallDate(unittest.TestCase):
    """A receipt's InstallDate is UTC; plistlib hands it back naive, and naive reads as local."""

    def test_the_install_epoch_does_not_move_with_the_time_zone(self) -> None:
        receipts = tempfile.mkdtemp(prefix="downtimer-install-date-")
        self.addCleanup(shutil.rmtree, receipts)
        install_date = datetime.datetime(2026, 2, 12, 6, 23, 29)
        with open(os.path.join(receipts, "com.hashicorp.Packer.plist"), "wb") as handle:
            plistlib.dump({"PackageVersion": "1.15.0", "InstallDate": install_date}, handle)
        # Nine hours east of UTC, where the offset was measured; restored for the next test.
        previous = os.environ.get("TZ")
        self.addCleanup(time.tzset)
        if previous is None:
            self.addCleanup(os.environ.pop, "TZ", None)
        else:
            self.addCleanup(os.environ.__setitem__, "TZ", previous)
        os.environ["TZ"] = "Asia/Tokyo"
        time.tzset()
        _, _, installed = binary_version.receipt_catalog(receipts)["com.hashicorp.Packer"]
        # What `pkgutil --pkg-info com.hashicorp.Packer` reports as install-time for that date.
        self.assertEqual(installed, 1770877409.0)
