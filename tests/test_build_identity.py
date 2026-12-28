"""tools/source_fingerprint.py and tools/build_is_current.py, over fixture trees and bundles only.

Every bundle here is built under a temp directory and passed with --app, so nothing reads the
installed ~/Applications/Downtimer.app.
"""

import contextlib
import io
import json
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from typing import Dict, List, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import build_is_current  # noqa: E402  pylint: disable=wrong-import-position
import source_fingerprint  # noqa: E402  pylint: disable=wrong-import-position

TREE_FILES = {
    "build.sh": "#!/bin/bash\n",
    "LICENSE": "MIT\n",
    "vendor-requirements.txt": "osquery==3.1.1\n",
    "daemon/run_checks.py": "print('checks')\n",
    "daemon/dtcommon.py": "VALUE = 1\n",
    "app/Package.swift": "// package\n",
    "app/Sources/Downtimer/AppDelegate.swift": "import AppKit\n",
    "app/Sources/DowntimerInventory/main.swift": "print(1)\n",
    "app/LaunchAgents/com.example.app.plist": "<plist/>\n",
    "docs/common-downtime-tasks.md": "# Tasks\n",
    "docs/work-mac.md": "# Managed\n",
    "docs/help/front-page.md": "# Help\n",
    "docs/help/lights.md": "# Lights\n",
    "docs/help/images/squares.png": "an image a Help page shows\n",
    "tools/help_book.py": "print('book')\n",
    "docs/resolution-ranking.md": "# Ranking\n",
    "tools/resolution_ranking.py": "print(1)\n",
}


def write_tree(root: str, files: Dict[str, str]) -> None:
    for relative, content in files.items():
        path = os.path.join(root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write(content)


class SourceFingerprint(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)
        write_tree(self.root, TREE_FILES)

    def fingerprint(self) -> str:
        return source_fingerprint.combined_fingerprint(source_fingerprint.file_digests(self.root))

    def test_stable_across_runs_and_twelve_hex(self) -> None:
        first = self.fingerprint()
        self.assertEqual(first, self.fingerprint())
        self.assertRegex(first, r"^[0-9a-f]{12}$")

    def test_covers_exactly_the_bundled_files(self) -> None:
        write_tree(self.root, {"README.md": "x", "tests/test_x.py": "x", "daemon/sub/deep.py": "x"})
        self.assertEqual(sorted(source_fingerprint.file_digests(self.root)), sorted(TREE_FILES))

    def test_changes_when_any_bundled_file_changes(self) -> None:
        before = self.fingerprint()
        for relative in TREE_FILES:
            with self.subTest(relative=relative):
                write_tree(self.root, {relative: TREE_FILES[relative] + "edited\n"})
                self.assertNotEqual(self.fingerprint(), before)
                write_tree(self.root, {relative: TREE_FILES[relative]})
                self.assertEqual(self.fingerprint(), before)

    def test_a_rename_changes_it(self) -> None:
        before = self.fingerprint()
        daemon = os.path.join(self.root, "daemon")
        os.rename(os.path.join(daemon, "dtcommon.py"), os.path.join(daemon, "other.py"))
        self.assertNotEqual(self.fingerprint(), before)

    def test_ignores_caches_and_gitignored_files(self) -> None:
        before = self.fingerprint()
        write_tree(
            self.root,
            {
                ".gitignore": "# comment\nbuild/\n*.orig\napp/Sources/Downtimer/Scratch.swift\n",
                "daemon/__pycache__/dtcommon.cpython-314.pyc": "bytecode",
                "app/Sources/Downtimer/__pycache__/x.pyc": "bytecode",
                "app/Sources/Downtimer/.DS_Store": "finder",
                "app/Sources/Downtimer/AppDelegate.swift.orig": "backup",
                "app/Sources/Downtimer/Scratch.swift": "scratch",
                "app/Sources/build/Generated.swift": "generated",
            },
        )
        self.assertEqual(self.fingerprint(), before)

    def test_list_prints_every_file_the_build_reads_gitignored_ones_included(self) -> None:
        # tools/release.sh holds this list to the commit: build.sh's globs copy an ignored file.
        write_tree(
            self.root,
            {
                ".gitignore": "daemon/scratch.py\n",
                "daemon/scratch.py": "copied all the same",
                "daemon/__pycache__/dtcommon.cpython-314.pyc": "bytecode",
                "app/Sources/Downtimer/.DS_Store": "finder",
                "README.md": "not read by the build",
            },
        )
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = source_fingerprint.main(["--root", self.root, "--list"])
        self.assertEqual(status, 0)
        self.assertEqual(output.getvalue().splitlines(), sorted([*TREE_FILES, "daemon/scratch.py"]))

    def test_list_names_a_symlinked_folder_the_walk_does_not_enter(self) -> None:
        outside = tempfile.mkdtemp(prefix="linked-folder.")
        self.addCleanup(shutil.rmtree, outside)
        write_tree(outside, {"Linked.swift": "reached through the link"})
        os.symlink(outside, os.path.join(self.root, "app", "Sources", "Linked"))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = source_fingerprint.main(["--root", self.root, "--list"])
        self.assertEqual(status, 0)
        self.assertIn("app/Sources/Linked", output.getvalue().splitlines())
        # The fingerprint reads files only, and the folder is not one.
        self.assertNotIn("app/Sources/Linked", source_fingerprint.file_digests(self.root))

    def test_independent_of_the_order_paths_are_found(self) -> None:
        digests = source_fingerprint.file_digests(self.root)
        reversed_digests = dict(reversed(list(digests.items())))
        self.assertEqual(
            source_fingerprint.combined_fingerprint(reversed_digests),
            source_fingerprint.combined_fingerprint(digests),
        )

    def test_cli_prints_it_and_writes_the_manifest(self) -> None:
        manifest = os.path.join(self.root, "manifest.json")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = source_fingerprint.main(["--root", self.root, "--manifest", manifest])
        self.assertEqual(code, 0)
        self.assertEqual(output.getvalue().strip(), self.fingerprint())
        with open(manifest) as handle:
            written = json.load(handle)
        self.assertEqual(written["schema"], source_fingerprint.MANIFEST_SCHEMA)
        self.assertEqual(written["fingerprint"], self.fingerprint())
        self.assertEqual(sorted(written["files"]), sorted(TREE_FILES))


class BuildIsCurrent(unittest.TestCase):
    def setUp(self) -> None:
        self.work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.work)
        self.root = os.path.join(self.work, "tree")
        self.app = os.path.join(self.work, "Downtimer.app")
        write_tree(self.root, TREE_FILES)

    def build(self, info_extra: Dict[str, object], manifest: bool = True) -> None:
        """A bundle stamped the way build.sh stamps one, from the tree as it is now."""
        resources = os.path.join(self.app, "Contents", "Resources")
        os.makedirs(resources, exist_ok=True)
        if manifest:
            with contextlib.redirect_stdout(io.StringIO()):
                source_fingerprint.main(
                    [
                        "--root",
                        self.root,
                        "--manifest",
                        os.path.join(resources, "source-manifest.json"),
                    ]
                )
        info: Dict[str, object] = {"CFBundleVersion": "20261209.0600"}
        info.update(info_extra)
        with open(os.path.join(self.app, "Contents", "Info.plist"), "wb") as handle:
            plistlib.dump(info, handle)

    def stamped(self, manifest: bool = True) -> str:
        fingerprint = source_fingerprint.combined_fingerprint(
            source_fingerprint.file_digests(self.root)
        )
        self.build(
            {
                build_is_current.FINGERPRINT_KEY: fingerprint,
                build_is_current.BUILD_TIME_KEY: "2026-12-09T06:00:00Z",
            },
            manifest=manifest,
        )
        return fingerprint

    def check(self) -> Tuple[int, List[str], str]:
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = build_is_current.main(["--app", self.app, "--root", self.root])
        return code, output.getvalue().splitlines(), errors.getvalue()

    def test_current(self) -> None:
        fingerprint = self.stamped()
        code, lines, _ = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(lines, ["current: built 2026-12-09T06:00:00Z, fingerprint " + fingerprint])

    def test_stale_names_each_changed_file(self) -> None:
        installed = self.stamped()
        write_tree(self.root, {"daemon/dtcommon.py": "VALUE = 2\n", "daemon/new_module.py": "x\n"})
        os.remove(os.path.join(self.root, "LICENSE"))
        code, lines, _ = self.check()
        self.assertEqual(code, build_is_current.EXIT_STALE)
        tree = source_fingerprint.combined_fingerprint(source_fingerprint.file_digests(self.root))
        expected = "stale: installed {} built 2026-12-09T06:00:00Z; tree is {}"
        self.assertEqual(lines[0], expected.format(installed, tree))
        # Sorted by path, whatever the kind of change.
        self.assertEqual(
            lines[1:],
            [
                "  removed  LICENSE",
                "  modified daemon/dtcommon.py",
                "  added    daemon/new_module.py",
            ],
        )

    def test_stale_without_a_manifest_says_the_files_are_unknown(self) -> None:
        self.stamped(manifest=False)
        write_tree(self.root, {"build.sh": "#!/bin/bash\necho edited\n"})
        code, lines, _ = self.check()
        self.assertEqual(code, build_is_current.EXIT_STALE)
        self.assertIn("changed files unknown", lines[1])

    def test_no_bundle_is_unreadable(self) -> None:
        code, lines, errors = self.check()
        self.assertEqual(code, build_is_current.EXIT_BUNDLE_UNREADABLE)
        self.assertEqual(lines, [])
        self.assertIn("unreadable", errors)

    def test_a_bundle_without_a_fingerprint_is_unreadable_not_stale(self) -> None:
        self.build({})
        code, lines, errors = self.check()
        self.assertEqual(code, build_is_current.EXIT_BUNDLE_UNREADABLE)
        self.assertEqual(lines, [])
        self.assertIn("built before builds were fingerprinted", errors)

    def test_a_corrupt_info_plist_is_unreadable(self) -> None:
        os.makedirs(os.path.join(self.app, "Contents"))
        with open(os.path.join(self.app, "Contents", "Info.plist"), "w") as handle:
            handle.write("not a plist")
        self.assertEqual(self.check()[0], build_is_current.EXIT_BUNDLE_UNREADABLE)

    def test_a_root_that_is_not_a_checkout_is_not_compared(self) -> None:
        self.stamped()
        os.remove(os.path.join(self.root, "build.sh"))
        self.assertEqual(self.check()[0], build_is_current.EXIT_TREE_UNREADABLE)


if __name__ == "__main__":
    unittest.main()
