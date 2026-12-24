"""The flat tool-directory walk, and the two filters it was missing.

Both were found by comparing row counts against the Go extension on a real machine:
`/usr/local/bin` contains 21 executable files, of which 5 are Mach-O and 15 are symlinks, and the
first draft of this walk reported all 21.
"""

import ast
import glob
import os
import sys
import tempfile
import types
import unittest
import unittest.mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module() -> types.ModuleType:
    """Import the extension, or skip.

    The extension needs the vendored osquery Thrift bindings, which build.sh puts in the app
    bundle - so this runs against a built tree and skips cleanly against a fresh clone rather
    than failing. The functions under test are pure; only the plugin class needs osquery.
    """
    vendor = os.path.join(REPO_ROOT, "build", "Downtimer.app", "Contents", "Resources", "vendor")
    if os.path.isdir(vendor):
        os.environ.setdefault("DOWNTIMER_VENDOR_DIR", vendor)
    for directory in ("daemon", "osquery-extensions"):
        candidate = os.path.join(REPO_ROOT, directory)
        if candidate not in sys.path:
            sys.path.insert(0, candidate)
    try:
        import home_toolchains
    except SystemExit as missing:  # require_osquery raises this, not ImportError
        raise unittest.SkipTest(
            "vendored osquery bindings unavailable: {}".format(missing)
        ) from missing
    return home_toolchains


class ToolDirectoryWalk(unittest.TestCase):
    module: types.ModuleType

    @classmethod
    def setUpClass(cls) -> None:
        cls.module = load_module()

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-tooldir-")
        # The walk's directory list is a fixture: the real one is this Mac's /usr/local/bin and
        # /opt/homebrew/bin, and on a Mac with neither the shared-directory case asserted nothing.
        self.shared = tempfile.mkdtemp(prefix="downtimer-shared-bin-")
        patcher = unittest.mock.patch.object(
            self.module, "TOOL_DIRECTORIES", ("~/bin", self.shared, "/nonexistent/sbin")
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.macho = os.path.join(self.directory, "realtool")
        with open(self.macho, "wb") as handle:
            handle.write(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
        os.chmod(self.macho, 0o755)

    def names(self):
        return sorted(
            os.path.basename(path) for path, _kind in self.module.list_executables(self.directory)
        )

    def test_a_mach_o_binary_is_reported(self):
        self.assertEqual(self.names(), ["realtool"])

    def test_a_shell_script_is_not(self):
        script = os.path.join(self.directory, "wrapper")
        with open(script, "w") as handle:
            handle.write('#!/bin/sh\nexec realtool "$@"\n')
        os.chmod(script, 0o755)
        # A wrapper has no signature of its own, so a row for it would have an empty
        # signing column and imply something was checked that was not.
        self.assertEqual(self.names(), ["realtool"])

    def test_a_symlink_is_skipped_not_followed(self):
        os.symlink(self.macho, os.path.join(self.directory, "linked"))
        # Following it would report the target's signature and version under the link's name,
        # duplicating the target. 15 of 21 entries in /usr/local/bin are symlinks, so this is
        # the difference between 5 rows and 20.
        self.assertEqual(self.names(), ["realtool"])

    def test_a_non_executable_mach_o_is_skipped(self):
        library = os.path.join(self.directory, "libthing")
        with open(library, "wb") as handle:
            handle.write(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
        os.chmod(library, 0o644)
        self.assertEqual(self.names(), ["realtool"])

    def test_a_shared_directory_reports_the_system_sentinel_and_no_home(self):
        # SYSTEM_USER and an empty home, because inventing a home for /usr/local/bin would lie
        # about where the file lives. The absent entry reports nothing, and so does ~/bin, which
        # this fake home does not have.
        self.assertEqual(
            list(self.module.tool_directories([self.directory])),
            [(self.shared, "", self.module.SYSTEM_USER)],
        )

    def test_a_home_relative_directory_keeps_its_owner(self):
        home_bin = os.path.join(self.directory, "bin")
        os.mkdir(home_bin)
        matches = [
            row for row in self.module.tool_directories([self.directory]) if row[0] == home_bin
        ]
        self.assertEqual(len(matches), 1, "~/bin under the fake home was found")
        self.assertEqual(matches[0][1], self.directory, "home is the real home")
        self.assertEqual(matches[0][2], os.path.basename(self.directory), "owner is its basename")


class TheExtensionsStillParseAsPython39(unittest.TestCase):
    """osqueryi starts an extension by its `env python3` shebang, which is not managed_python3.

    The suite runs under managed_python3 alone, so nothing else here would notice an extension, or
    the daemon module it imports, gaining syntax /usr/bin/python3 (3.9) cannot parse. A parse, not
    a run: an annotation 3.9 cannot evaluate, such as `int | None`, still passes this.
    """

    def test_every_extension_and_binary_version_parses_at_3_9(self) -> None:
        paths = sorted(glob.glob(os.path.join(REPO_ROOT, "osquery-extensions", "*.py")))
        paths.append(os.path.join(REPO_ROOT, "daemon", "binary_version.py"))
        self.assertGreater(len(paths), 1)
        for path in paths:
            with open(path, encoding="utf-8") as handle:
                source = handle.read()
            with self.subTest(path=os.path.relpath(path, REPO_ROOT)):
                ast.parse(source, path, feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
