"""What runs under Rosetta, what closes it, and the arm64-only side quest, from fixtures only.

Every executable is a Mach-O header built here, fat and thin, arm64, arm64e and x86_64; every
recipe, override and Launch Services preference is a file under the test's own temp directory.
Nothing reads /Applications or the developer's preferences.
"""

import os
import plistlib
import shutil
import struct
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple

import resolutions
import rosetta
import typed_fixtures
from resolution_model import shell_argument

ARM64 = rosetta.CPU_ARM64
X86_64 = rosetta.CPU_X86_64
REPO = "autopkg/example-recipes"
CHECKOUT = "com.github.autopkg.example-recipes"


def thin(cpu: int, subtype: int = 0, padding: int = 0) -> bytes:
    """A mach_header_64, little-endian as on every Mac: magic, cputype, cpusubtype, filetype."""
    return (
        b"\xcf\xfa\xed\xfe" + struct.pack("<IIIIIII", cpu, subtype, 2, 0, 0, 0, 0) + bytes(padding)
    )


def fat(slices: List[Tuple[int, int, int]], wide: bool = False) -> bytes:
    """A fat header, big-endian, naming (cputype, cpusubtype, size) per slice; no slice bodies."""
    header = struct.pack(">II", rosetta.FAT_MAGIC_64 if wide else rosetta.FAT_MAGIC, len(slices))
    for position, (cpu, subtype, size) in enumerate(slices):
        offset = 0x4000 * (position + 1)
        if wide:
            header += struct.pack(">IIQQII", cpu, subtype, offset, size, 14, 0)
        else:
            header += struct.pack(">IIIII", cpu, subtype, offset, size, 14)
    return header


class RosettaCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-rosetta-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        self.repos = os.path.join(self.root, "RecipeRepos")
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        for folder in (self.support, self.repos, self.overrides):
            os.makedirs(folder)
        self.status_path = os.path.join(self.support, "status.json")
        self.preferences = os.path.join(self.root, "com.apple.LaunchServices.plist")
        self.index: Dict[str, Any] = {"identifiers": {}, "shortnames": {}}
        self.stems: Dict[str, Tuple[str, str]] = {}

    def write(self, name: str, content: bytes, mode: int = 0o755) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        os.chmod(path, mode)
        return path

    def recipe(self, identifier: str, inputs: Dict[str, str], description: str = "") -> None:
        """A parent recipe whose one step reads every input it declares."""
        relative = identifier.split(".")[-1] + "/" + identifier + ".recipe"
        path = os.path.join(self.repos, CHECKOUT, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        steps = "-".join("%{}%".format(name) for name in inputs)
        with open(path, "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": identifier,
                    "Description": description,
                    "Input": inputs,
                    "Process": [{"Processor": "URLDownloader", "Arguments": {"url": steps}}],
                },
                handle,
            )
        self.index["identifiers"][identifier] = {"repo": REPO, "path": relative}

    def override(self, stem: str, parent: str, inputs: Dict[str, str]) -> str:
        path = os.path.join(self.overrides, stem + ".recipe")
        with open(path, "wb") as handle:
            plistlib.dump(
                {"Identifier": "local." + stem, "ParentRecipe": parent, "Input": inputs}, handle
            )
        self.stems[stem.lower().replace("-", "").replace(".", "")] = (path, "local." + stem)
        return path

    def forced(self, bundle_ids: List[str]) -> None:
        with open(self.preferences, "wb") as handle:
            plistlib.dump(
                {
                    rosetta.ROSETTA_PREFERENCE_KEY: {
                        bundle_id: [b"book", ["x86_64"]] for bundle_id in bundle_ids
                    },
                    "LSGameModeDisabledIsPreferred": {"com.apple.Chess": [b"book", 2]},
                },
                handle,
            )

    def survey(
        self,
        entries: Optional[List[Any]] = None,
        tools: Optional[List[Any]] = None,
        spotlight: Optional[Dict[str, List[str]]] = None,
        header: Optional[Dict[str, List[str]]] = None,
        lookup: Optional[Dict[str, Any]] = None,
        requires_native: Optional[set] = None,
    ) -> List[Dict[str, Any]]:
        tool_list = list(tools or [])
        slices = rosetta.read_tools(tool_list)
        records, self.counts, self.note = rosetta.survey(
            list(entries or []),
            dict(spotlight or {}),
            typed_fixtures.provenance_index(architectures=header, requires_native=requires_native),
            tool_list,
            slices,
            self.stems,
            lookup or {},
            self.index,
            self.repos,
            self.preferences,
        )
        rosetta.publish(self.support, records, self.counts, self.note)
        return [dict(record) for record in records]

    def rows(self) -> List[Dict[str, Any]]:
        return [dict(row) for row in rosetta.resolve(self.status_path)]

    def git_lfs(self) -> Any:
        """The measured case: git-lfs, Intel-only, its override setting BITS to amd64."""
        self.recipe(
            "com.example.download.git-lfs",
            {"ARCHITECTURE": "darwin", "BITS": "amd64"},
            "Download either 64bit (amd64) or 32bit (386) build.",
        )
        self.override("git-lfs.install", "com.example.download.git-lfs", {"BITS": "amd64"})
        tool = self.write("bin/git-lfs", thin(X86_64, padding=64))
        return typed_fixtures.cli_tool(name="git-lfs", path=tool, install_recipe="git-lfs")


class ReadsTheHeader(RosettaCase):
    def test_thin_and_fat_headers_name_their_slices(self) -> None:
        cases = {
            "thin-arm64": (thin(ARM64), {"arm64"}),
            "thin-intel": (thin(X86_64), {"x86_64"}),
            "universal": (fat([(X86_64, 3, 100), (ARM64, 0, 200)]), {"arm64", "x86_64"}),
            "arm64e": (fat([(X86_64, 3, 100), (ARM64, 2, 300)]), {"arm64e", "x86_64"}),
            "fat64": (fat([(ARM64, 0, 5)], wide=True), {"arm64"}),
        }
        for name, (content, expected) in cases.items():
            slices, note = rosetta.read_slices(self.write(name, content))
            self.assertEqual((set(slices), note), (expected, ""), name)
        universal, _ = rosetta.read_slices(os.path.join(self.root, "universal"))
        self.assertEqual(universal, {"x86_64": 100, "arm64": 200}, "a fat slice's size is its own")

    def test_a_script_a_class_file_and_a_missing_file_read_nothing(self) -> None:
        script = self.write("script", b"#!/usr/bin/env python3\nprint()\n")
        # A Java class file: CAFEBABE, then minor 0 and major 52 - a slice count of 52.
        java = self.write("Main.class", b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + bytes(32))
        for path in (script, java, os.path.join(self.root, "absent")):
            slices, note = rosetta.read_slices(path)
            self.assertEqual(slices, {})
            self.assertTrue(note, path)
        self.assertIn("script", rosetta.read_slices(script)[1])


class States(RosettaCase):
    def test_the_measured_case_an_intel_tool_with_an_amd64_input_blocks(self) -> None:
        records = self.survey(tools=[self.git_lfs()])
        self.assertEqual(len(records), 1)
        record = records[0]
        self.assertEqual((record["state"], record["fix"]), (rosetta.STATE_FIXABLE, "input"))
        self.assertEqual(
            (record["input_name"], record["arm64_value"], record["value_source"]),
            ("BITS", "arm64", rosetta.SOURCE_CONVENTION),
        )
        self.assertEqual(len(rosetta.blocking(records)), 1)
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [True])
        self.assertEqual(
            rows[0]["items"][0]["command"],
            "/usr/libexec/PlistBuddy -c {} {} && autopkg run -v {}".format(
                shell_argument("Set :Input:BITS arm64"),
                shell_argument(record["override_path"]),
                shell_argument("local.git-lfs.install"),
            ),
        )

    def test_a_value_the_recipe_names_is_added_when_a_parent_sets_it(self) -> None:
        # GitHub Desktop: `darwin` is Intel, and the recipe's description names darwin-arm64.
        self.recipe(
            "com.example.download.GitHubDesktop",
            {"BUILD": "darwin"},
            'Valid BUILD arguments are:\n- "darwin": Intel\n- "darwin-arm64": Apple Silicon',
        )
        override = self.override("GitHubDesktop.install", "com.example.download.GitHubDesktop", {})
        app = os.path.join(self.root, "Applications", "GitHub Desktop.app")
        os.makedirs(app)
        entry = typed_fixtures.map_entry(
            app="GitHub Desktop",
            path=app,
            state="ready",
            recipe="GitHubDesktop.install",
            override_path=override,
            override_identifier="local.GitHubDesktop.install",
        )
        record = self.survey(entries=[entry], spotlight={app: ["x86_64"]})[0]
        self.assertEqual(record["state"], rosetta.STATE_FIXABLE)
        self.assertEqual(record["architecture_source"], rosetta.SOURCE_SPOTLIGHT)
        self.assertEqual(
            (record["arm64_value"], record["value_source"], record["input_in_override"]),
            ("darwin-arm64", rosetta.SOURCE_RECIPE, False),
        )
        self.assertIn(
            shell_argument("Add :Input:BUILD string darwin-arm64"), rosetta.fix_command(record)
        )  # noqa: E501

    def test_an_intel_recipe_with_an_arm64_sibling_hands_over_the_sibling(self) -> None:
        app = os.path.join(self.root, "Applications", "Foo.app")
        os.makedirs(app)
        entry = typed_fixtures.map_entry(
            app="Foo", path=app, state="needs_override", recipe="Foo-amd64.install"
        )
        lookup = {
            "foo": {
                "install": [
                    typed_fixtures.recipe_option(
                        "x.install.Foo-amd64", "Foo-amd64", "install", "x", True
                    ),  # noqa: E501
                    typed_fixtures.recipe_option(
                        "x.install.Foo-arm64", "Foo-arm64", "install", "x", True
                    ),  # noqa: E501
                ]
            }
        }
        record = self.survey(entries=[entry], header={app: ["x86_64"]}, lookup=lookup)[0]
        self.assertEqual((record["state"], record["fix"]), (rosetta.STATE_FIXABLE, "sibling"))
        self.assertEqual(record["architecture_source"], rosetta.SOURCE_HEADER)
        self.assertEqual(
            rosetta.fix_command(record),
            "autopkg make-override {0} && autopkg run -v {0}".format(
                shell_argument("Foo-arm64.install")
            ),
        )

    def test_an_intel_install_with_no_known_fix_is_reported_and_fails_nothing(self) -> None:
        tool = self.write("bin/nmap", thin(X86_64))
        app = os.path.join(self.root, "Applications", "Zenmap.app")
        os.makedirs(app)
        entry = typed_fixtures.map_entry(app="Zenmap", path=app, state="in_house")
        records = self.survey(
            entries=[entry],
            tools=[typed_fixtures.cli_tool(name="nmap", path=tool)],
            spotlight={app: ["x86_64"]},
        )
        self.assertEqual([record["state"] for record in records], [rosetta.STATE_NO_FIX] * 2)
        self.assertEqual(rosetta.blocking(records), [])
        rows = self.rows()
        self.assertEqual([(row["blocks_light"], row["count"]) for row in rows], [(False, 2)])
        self.assertTrue(all(not entry["command"] for entry in rows[0]["items"]))

    def test_an_intel_value_with_no_arm64_counterpart_is_no_fix(self) -> None:
        # `intel` names no arm64 spelling in its own convention, and the recipe names none.
        self.recipe("com.example.download.Thing", {"ARCH": "intel"})
        self.override("Thing.install", "com.example.download.Thing", {})
        tool = self.write("bin/thing", thin(X86_64))
        record = self.survey(
            tools=[typed_fixtures.cli_tool(name="thing", path=tool, install_recipe="Thing")]
        )[0]
        self.assertEqual(record["state"], rosetta.STATE_NO_FIX)
        self.assertIn("no architecture input", record["note"])

    def test_a_universal_app_set_to_open_using_rosetta_blocks_with_no_command(self) -> None:
        self.forced(["com.example.Forced", "com.example.Native"])
        forced = os.path.join(self.root, "Applications", "Forced.app")
        native = os.path.join(self.root, "Applications", "Native.app")
        entries = [
            typed_fixtures.map_entry(app="Forced", path=forced, bundle_id="com.example.Forced"),
            typed_fixtures.map_entry(app="Native", path=native, bundle_id="com.example.Native"),
        ]
        both = ["arm64", "x86_64"]
        records = self.survey(
            entries=entries,
            spotlight={forced: both, native: both},
            requires_native={native},
        )
        # LSRequiresNativeExecution wins over the preference, so Native is universal and counted.
        self.assertEqual([record["name"] for record in records], ["Forced"])
        self.assertEqual(
            (records[0]["state"], records[0]["fix"]), (rosetta.STATE_FORCED, "setting")
        )  # noqa: E501
        self.assertEqual(len(rosetta.blocking(records)), 1, "the Rosetta setting fails light 3")
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [True])
        self.assertEqual(rows[0]["items"][0]["command"], "")
        self.assertEqual(rows[0]["walkthrough"], "clear-open-using-rosetta")

    def test_an_unreadable_preference_is_said_and_forces_nothing(self) -> None:
        self.write("com.apple.LaunchServices.plist", b"not a plist")
        forced, note = rosetta.rosetta_forced(self.preferences)
        self.assertEqual(forced, set())
        self.assertIn("did not read", note)
        self.assertEqual(rosetta.rosetta_forced(os.path.join(self.root, "absent")), (set(), ""))

    def test_a_universal_install_whose_recipe_names_an_arm64_only_build_is_a_side_quest(
        self,
    ) -> None:  # noqa: E501
        self.recipe(
            "com.example.download.Zed",
            {"DOWNLOAD_TYPE": "universal"},
            "DOWNLOAD_TYPE is universal, x86_64 or aarch64.",
        )
        override = self.override("Zed.install", "com.example.download.Zed", {})
        app = os.path.join(self.root, "Applications", "Zed.app")
        self.write(
            "Applications/Zed.app/Contents/MacOS/zed", fat([(X86_64, 3, 4000), (ARM64, 0, 5000)])
        )  # noqa: E501
        self.write(
            "Applications/Zed.app/Contents/Frameworks/lib.dylib",
            fat([(X86_64, 3, 600), (ARM64, 0, 700)]),
        )  # noqa: E501
        entry = typed_fixtures.map_entry(
            app="Zed", path=app, state="ready", recipe="Zed.install", override_path=override
        )
        record = self.survey(entries=[entry], spotlight={app: ["arm64", "x86_64"]})[0]
        self.assertEqual(record["state"], rosetta.STATE_SLIMMABLE)
        self.assertEqual((record["arm64_value"], record["x86_64_bytes"]), ("aarch64", 4600))
        self.assertEqual(rosetta.blocking([record]), [])
        rows = self.rows()
        self.assertEqual([row["blocks_light"] for row in rows], [False])
        self.assertIn(
            shell_argument("Add :Input:DOWNLOAD_TYPE string aarch64"),
            rows[0]["items"][0]["command"],
        )  # noqa: E501

    def test_spotlight_answers_ahead_of_the_header_and_its_absence_is_unknown(self) -> None:
        indexed = os.path.join(self.root, "Applications", "Indexed.app")
        unknown = os.path.join(self.root, "Applications", "Unknown.app")
        entries = [
            typed_fixtures.map_entry(app="Indexed", path=indexed),
            typed_fixtures.map_entry(app="Unknown", path=unknown),
        ]
        records = self.survey(
            entries=entries, spotlight={indexed: ["arm64"]}, header={indexed: ["x86_64"]}
        )
        self.assertEqual(
            [(r["name"], r["state"]) for r in records], [("Unknown", rosetta.STATE_UNREAD)]
        )  # noqa: E501
        self.assertEqual(self.counts[rosetta.STATE_NATIVE], 1)
        self.assertEqual(self.rows(), [], "unknown is not Intel, so it makes no row")


class Recheck(RosettaCase):
    def test_an_arm64_install_clears_the_row_from_disk(self) -> None:
        tool = self.git_lfs()
        self.survey(tools=[tool])
        self.write("bin/git-lfs", thin(ARM64))
        rows, note, verified = resolutions.recheck_category(rosetta.CATEGORY, {}, self.status_path)
        self.assertEqual([row for row in rows if row["blocks_light"]], [])
        self.assertTrue(verified, note)

    def test_an_unreadable_executable_verifies_nothing(self) -> None:
        tool = self.git_lfs()
        self.survey(tools=[tool])
        os.unlink(tool["path"])
        os.mkdir(tool["path"])
        rows, note, verified = resolutions.recheck_category(rosetta.CATEGORY, {}, self.status_path)
        self.assertEqual(rows, [])
        self.assertFalse(verified)
        self.assertIn("nothing was verified", note)

    def test_clearing_the_preference_clears_a_forced_app(self) -> None:
        self.forced(["com.example.Forced"])
        app = os.path.join(self.root, "Applications", "Forced.app")
        os.makedirs(app)
        entry = typed_fixtures.map_entry(app="Forced", path=app, bundle_id="com.example.Forced")
        records = self.survey(entries=[entry], spotlight={app: ["arm64", "x86_64"]})
        reader = lambda paths: {path: ["arm64", "x86_64"] for path in paths}  # noqa: E731
        still, unmeasured = rosetta.refreshed(records, reader, self.preferences)
        self.assertEqual(([r["state"] for r in still], unmeasured), ([rosetta.STATE_FORCED], {}))
        self.forced([])
        cleared, _ = rosetta.refreshed(records, reader, self.preferences)
        self.assertEqual(cleared, [])
        # A bundle whose architectures no longer read keeps its row, named as unmeasured.
        kept, unmeasured = rosetta.refreshed(records, lambda paths: {}, self.preferences)
        self.assertEqual(len(kept), 1)
        self.assertIn(app, unmeasured)


class EveryStateIsAccountedFor(RosettaCase):
    def test_each_recorded_state_reaches_a_row_or_is_counted_only(self) -> None:
        records = [
            dict(rosetta.new_record("tool", state, "/p/" + state, "/p/" + state, ""), state=state)
            for state in rosetta.STATES
        ]
        rows = rosetta.resolve(self.status_path, records)
        listed = {entry["name"].split()[0] for row in rows for entry in row["items"]}
        silent = set(rosetta.STATES) - listed
        self.assertEqual(silent, set(rosetta.COUNTED_ONLY) | {rosetta.STATE_UNREAD})
        blocking = {
            entry["name"].split()[0]
            for row in rows
            if row["blocks_light"]
            for entry in row["items"]
        }  # noqa: E501
        self.assertEqual(blocking, {rosetta.STATE_FIXABLE, rosetta.STATE_FORCED})


if __name__ == "__main__":
    unittest.main()
