"""One cache per product: the override's own `.download`, clones, private sizes, and duplicates.

Every override, recipe, index and cache here is a fixture under a temp directory on the system
temp volume, which is APFS on every Mac the suite runs on, so a clone and a private size are real.
Nothing reads the host's AutoPkg folders or runs autopkg.
"""

import json
import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import cache_prune
import checks_autopkg
import cli_tools
import clones
import operator_cache
import override_download
import recipe_index
from test_executable_absence import make_bundle, managed_index, provenance_index, usage_index
from typed_fixtures import cli_tool

HEADERS = {"ETag": '"one"', "Last-Modified": "Tue, 01 Dec 2026 00:00:00 GMT"}
# Large enough that its private size is well above a block, so a shared file reads as 0 beside it.
PAYLOAD_BYTES = 2 * 10**6
REPO = "com.github.autopkg.fixture-recipes"
# The index lists another family's `.download` first for both products, as autopkg/index does
# for Go (dataJAR) and Zed (dataJAR) on the Mac this was measured on.
INDEX: Dict[str, Any] = {
    "shortnames": {
        "Go.download": ["com.example.other.download.Go", "com.example.ts.download.Go"],
        "go.install": ["com.example.gg.install.go"],
        "Zed.download": ["com.example.other.download.Zed", "com.example.smith.download.Zed"],
        "Zed.install": ["com.example.smith.install.Zed"],
        "Lost.install": ["com.example.lost.install.Lost"],
        "Lost.download": ["com.example.other.download.Lost"],
    },
    "identifiers": {
        "com.example.gg.install.go": {
            "name": "Go",
            "repo": "autopkg/fixture-recipes",
            "path": "Go/go.install.recipe",
        },
        "com.example.smith.install.Zed": {
            "name": "Zed",
            "repo": "autopkg/fixture-recipes",
            "path": "Zed/Zed.install.recipe.yaml",
        },
        "com.example.other.download.Go": {"name": "Go", "repo": "autopkg/other", "path": "x"},
        "com.example.ts.download.Go": {"name": "Go", "repo": "autopkg/ts-recipes", "path": "x"},
        "com.example.other.download.Zed": {"name": "Zed", "repo": "autopkg/other", "path": "x"},
        "com.example.smith.download.Zed": {"name": "Zed", "repo": "autopkg/smith", "path": "x"},
    },
}


def write_plist(path: str, contents: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(contents, handle)


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        self.base = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-one-cache-"))
        self.addCleanup(shutil.rmtree, self.base)


class OverrideChains(TempCase):
    """Overrides for Go (plist) and Zed (YAML, through a YAML parent the index does not list)."""

    def setUp(self) -> None:
        super().setUp()
        self.overrides = os.path.join(self.base, "RecipeOverrides")
        self.repos = os.path.join(self.base, "RecipeRepos")
        checkout = os.path.join(self.repos, REPO)
        write_plist(
            os.path.join(self.overrides, "Go.install.recipe"),
            {"Identifier": "local.install.Go", "ParentRecipe": "com.example.gg.install.go"},
        )
        write_plist(
            os.path.join(checkout, "Go", "go.install.recipe"),
            {
                "Identifier": "com.example.gg.install.go",
                "ParentRecipe": "com.example.ts.download.Go",
            },
        )
        write_text(
            os.path.join(self.overrides, "Zed.install.recipe.yaml"),
            "Identifier: local.install.Zed\nParentRecipe: com.example.smith.install.Zed\n",
        )
        write_text(
            os.path.join(checkout, "Zed", "Zed.install.recipe.yaml"),
            "Identifier: com.example.smith.install.Zed\nParentRecipe: com.example.smith.pkg.Zed\n",
        )
        # Not in the index: found beside its child, as the walk finds a parent the index omits.
        write_text(
            os.path.join(checkout, "Zed", "Zed.pkg.recipe.yaml"),
            "Identifier: com.example.smith.pkg.Zed\nParentRecipe: com.example.smith.download.Zed\n",
        )
        # An override whose parent is on disk nowhere: its chain cannot reach a `.download`.
        write_plist(
            os.path.join(self.overrides, "Lost.install.recipe"),
            {"Identifier": "local.install.Lost", "ParentRecipe": "com.example.lost.install.Lost"},
        )
        self.pins = override_download.pins([self.overrides], INDEX, self.repos)

    def test_each_override_reaches_its_own_download(self) -> None:
        self.assertEqual(self.pins["go"]["download"], "com.example.ts.download.Go")
        self.assertEqual(self.pins["zed"]["download"], "com.example.smith.download.Zed")
        self.assertIn("com.example.gg.install.go", self.pins["go"]["chain"])

    def test_a_chain_that_cannot_be_walked_pins_nothing_and_says_why(self) -> None:
        self.assertEqual(self.pins["lost"]["download"], "")
        self.assertIn("com.example.lost.install.Lost", self.pins["lost"]["unknown"])

    def test_the_cli_check_runs_the_overrides_download_not_the_first_by_name(self) -> None:
        go = cli_tool(name="go", recipe="Go", install_recipe="go", recipe_types=["download"])
        lost = cli_tool(
            name="lost", recipe="Lost", install_recipe="Lost", recipe_types=["download"]
        )
        jq = cli_tool(name="jq", recipe="jq", recipe_types=["download"])
        cli_tools.pin_downloads([go, lost, jq], self.pins)
        self.assertEqual(
            cli_tools.download_check_argv(go, "/autopkg", "")[-1], "com.example.ts.download.Go"
        )
        # No override reached a `.download`, or none exists: the check runs what it ran before.
        self.assertEqual(cli_tools.download_check_argv(lost, "/autopkg", "")[-1], "Lost.download")
        self.assertEqual(cli_tools.download_check_argv(jq, "/autopkg", "")[-1], "jq.download")

    def test_a_cached_figure_from_another_recipe_is_not_served_for_a_pinned_tool(self) -> None:
        go = cli_tool(name="go", recipe="Go", install_recipe="go", recipe_types=["download"])
        cli_tools.pin_downloads([go], self.pins)
        self.assertFalse(cli_tools.same_target({"upstream_version": "1.0"}, go))
        self.assertFalse(cli_tools.same_target({"target": "Go.download"}, go))
        self.assertTrue(cli_tools.same_target({"target": "com.example.ts.download.Go"}, go))

    def test_an_apps_download_recipe_is_its_overrides_own(self) -> None:
        apps = os.path.join(self.base, "Applications")
        make_bundle(
            apps,
            "Zed",
            {"CFBundleIdentifier": "dev.zed.Zed", "CFBundleShortVersionString": "1.0"},
            executable="zed",
        )
        installed = checks_autopkg.scan_installed_apps([apps])
        lookup = recipe_index.build_lookup(INDEX, [])
        entries = checks_autopkg.refresh_map_entries(
            installed,
            lookup,
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            INDEX,
            self.repos,
            download_pins=self.pins,
        )
        self.assertEqual(entries[0]["download_recipe"], "com.example.smith.download.Zed")
        self.assertEqual(entries[0]["download_repo"], "smith")


def write_download(directory: str, name: str, payload: bytes, headers: Dict[str, str]) -> str:
    """A download and its URLDownloader sidecar."""
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, name)
    with open(path, "wb") as handle:
        handle.write(payload)
    with open(path + clones.INFO_SUFFIX, "w", encoding="utf-8") as handle:
        json.dump({"file_size": len(payload), "http_headers": headers}, handle)
    return path


def read_bytes(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


class Clones(TempCase):
    """A private copy and the operator's copy of one download, both on the temp volume."""

    def setUp(self) -> None:
        super().setUp()
        self.payload = os.urandom(PAYLOAD_BYTES)
        self.operator_root = os.path.join(self.base, "AutoPkgCache")
        self.private_root = os.path.join(self.base, "private")
        self.operator_file = write_download(
            os.path.join(self.operator_root, "local.install.Tool", "downloads"),
            "Tool.dmg",
            self.payload,
            HEADERS,
        )
        self.folder = os.path.join(self.private_root, "com.example.download.Tool")
        self.private_file = write_download(
            os.path.join(self.folder, "downloads"), "Tool.dmg", self.payload, HEADERS
        )
        os.utime(self.private_file, (1_000_000_000, 1_000_000_000))
        steps = [
            {
                "Processor": "URLDownloader",
                "Input": {},
                "Output": {"pathname": self.private_file, "file_size": str(PAYLOAD_BYTES)},
            },
            # Not EndOfCheckPhase next, so no stand-in is made and the clone pass is reached.
            {"Processor": "CodeSignatureVerifier", "Input": {}, "Output": {}},
            {"Processor": "EndOfCheckPhase", "Input": {}, "Output": {}},
        ]
        write_plist(os.path.join(self.folder, "receipts", "Tool-receipt-1.plist"), steps)
        if clones.private_size(self.private_file) is None:
            self.skipTest("the temp volume does not report a private size, so it is not APFS")

    def prune(self) -> cache_prune.Outcome:
        return cache_prune.prune(self.private_root, [], False, 0.0, None, self.operator_root)

    def test_a_clone_shares_its_blocks_and_the_original_is_untouched(self) -> None:
        before = os.lstat(self.operator_file)
        sidecar = read_bytes(self.private_file + clones.INFO_SUFFIX)
        outcome = self.prune()
        self.assertEqual(outcome["by_kind"]["clone"], 1, outcome)
        self.assertEqual(clones.private_size(self.private_file), 0)
        self.assertGreater(outcome["freed_bytes"], PAYLOAD_BYTES // 2)
        self.assertEqual(read_bytes(self.private_file), self.payload)
        # The operator's file is the same file it was: inode, length, mtime and bytes.
        after = os.lstat(self.operator_file)
        self.assertEqual(
            (after.st_ino, after.st_size, after.st_mtime_ns),
            (before.st_ino, before.st_size, before.st_mtime_ns),
        )
        self.assertEqual(read_bytes(self.operator_file), self.payload)
        # Downtimer's own dates and sidecar stay, which its next check compares the server with.
        self.assertEqual(os.lstat(self.private_file).st_mtime, 1_000_000_000)
        self.assertEqual(read_bytes(self.private_file + clones.INFO_SUFFIX), sidecar)
        # A second prune finds nothing more to clone: the copy already shares its bytes.
        self.assertEqual(self.prune()["by_kind"]["clone"], 0)

    def test_same_headers_and_different_bytes_is_not_cloned(self) -> None:
        with open(self.private_file, "r+b") as handle:
            handle.write(b"different")
        outcome = self.prune()
        self.assertEqual(outcome["by_kind"]["clone"], 0)
        self.assertIn("different bytes", " ".join(outcome["not_cloned"]))
        self.assertGreater(clones.private_size(self.private_file) or 0, 0)

    def test_another_etag_is_no_candidate(self) -> None:
        write_download(
            os.path.dirname(self.operator_file), "Tool.dmg", self.payload, {"ETag": '"two"'}
        )
        self.assertEqual(self.prune()["by_kind"]["clone"], 0)


class Sizes(TempCase):
    """What deleting would free, never a clone's shared bytes, and a caveat when unread."""

    def setUp(self) -> None:
        super().setUp()
        self.cache = os.path.join(self.base, "AutoPkgCache")
        folder = os.path.join(self.cache, "local.install.Tool", "downloads")
        self.original = write_download(folder, "Tool.dmg", os.urandom(PAYLOAD_BYTES), HEADERS)
        # The copy outside the cache shares every block with the one inside it.
        self.copy = os.path.join(self.base, "copy.dmg")
        system = clones.library()
        if system is None or clones.private_size(self.original) is None:
            self.skipTest("the temp volume does not report a private size, so it is not APFS")
        cloned = system.clonefile(
            os.fsencode(self.original), os.fsencode(self.copy), clones.CLONE_NOFOLLOW
        )
        self.assertEqual(cloned, 0)

    def survey(self) -> operator_cache.Survey:
        return operator_cache.survey(self.cache, 10**6, set())

    def test_a_shared_file_counts_as_what_deleting_it_frees(self) -> None:
        found = self.survey()
        self.assertLess(found["total_bytes"], PAYLOAD_BYTES // 2)
        self.assertEqual(found["size_unread"], 0)
        total, _, unread = cache_prune.measure(self.cache)
        self.assertLess(total, PAYLOAD_BYTES // 2)
        self.assertEqual(unread, 0)

    def test_an_unread_private_size_falls_back_to_the_length_and_says_so(self) -> None:
        with unittest.mock.patch.object(clones, "private_size", return_value=None):
            found = self.survey()
            total, _, unread = cache_prune.measure(self.cache)
        self.assertGreaterEqual(found["total_bytes"], PAYLOAD_BYTES)
        self.assertGreater(found["size_unread"], 0)
        self.assertGreaterEqual(total, PAYLOAD_BYTES)
        self.assertGreater(unread, 0)
        self.assertIn(clones.SHARED_CAVEAT, operator_cache.standing_sentence(found))
        rows = operator_cache.resolve(found)
        self.assertIn(clones.SHARED_CAVEAT, rows[0]["detail"])
        outcome = cache_prune.empty_outcome()
        outcome["size_unread"] = unread
        self.assertIn(clones.SHARED_CAVEAT, cache_prune.describe(outcome))


class Duplicates(TempCase):
    """Go cached under its override's folder and under its parent recipe's, in AutoPkg's cache."""

    def setUp(self) -> None:
        super().setUp()
        self.cache = os.path.join(self.base, "AutoPkgCache")
        for identifier in ("local.install.Go", "com.example.gg.install.go", "local.install.Jq"):
            write_download(
                os.path.join(self.cache, identifier, "downloads"),
                "file.pkg",
                b"x" * PAYLOAD_BYTES,
                HEADERS,
            )

    def pin(self, identifier: str, chain: List[str]) -> override_download.Pin:
        return {
            "override_path": "/overrides/{}.recipe".format(identifier),
            "override_identifier": identifier,
            "download": chain[-1],
            "unknown": "",
            "chain": [identifier] + chain,
        }

    def lines(
        self, pins: Optional[Dict[str, override_download.Pin]], threshold: int = 10**6
    ) -> List[Dict[str, Any]]:
        found = operator_cache.survey(self.cache, threshold, set(), pins)
        self.rows = operator_cache.resolve(found)
        # A comprehension: every line of every row that offers a second copy.
        return [
            dict(line)
            for row in self.rows
            for line in row["items"]
            if "second copy" in line["name"]
        ]

    def test_the_copy_no_override_uses_gets_one_line_with_its_command(self) -> None:
        pins = {"go": self.pin("local.install.Go", ["com.example.gg.install.go", "ts.download.Go"])}
        lines = self.lines(pins)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["command"], "autopkg clear-cache com.example.gg.install.go")
        # The spare's own per-folder line is not listed twice, across both rows.
        commands = [line["command"] for row in self.rows for line in row["items"]]
        self.assertEqual(commands.count("autopkg clear-cache com.example.gg.install.go"), 1)

    def test_a_second_copy_has_its_own_row_under_the_threshold_and_with_it_off(self) -> None:
        pins = {"go": self.pin("local.install.Go", ["com.example.gg.install.go", "ts.download.Go"])}
        for threshold in (10**12, 0):
            lines = self.lines(pins, threshold)
            self.assertEqual(len(self.rows), 1, "only the duplicates row, at {}".format(threshold))
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["command"], "autopkg clear-cache com.example.gg.install.go")
            self.assertFalse(self.rows[0]["blocks_light"])

    def test_no_command_when_the_folder_in_use_is_not_known(self) -> None:
        self.assertEqual(self.lines({}), [])
        self.assertIn("which one your runs use is not known", self.rows[0]["detail"])
        both = {
            "go": self.pin("local.install.Go", ["ts.download.Go"]),
            "gg": self.pin("com.example.gg.install.go", ["ts.download.Go"]),
        }
        self.assertEqual(self.lines(both), [])
        self.assertIn("more than one override names them", self.rows[0]["detail"])
        # Under the threshold too: the row says so, with nothing to run.
        self.assertEqual(self.lines({}, 10**12), [])
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(self.rows[0]["command"], "")


if __name__ == "__main__":
    unittest.main()
