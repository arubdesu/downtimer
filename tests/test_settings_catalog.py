"""Settings → All Settings lists every preference a person may change, with the daemon's defaults.

`app/Sources/Downtimer/SettingsCatalog.swift` is the window's list. Read here as text, so a key
added to `dtconfig.PREFERENCE_KEY_MAP` with neither a field nor a listing fails the suite, as does
a path or a default the window would show differently from the one the daemon uses.
"""

import json
import os
import re
import tempfile
import unittest
from typing import Any, Dict, List, Optional, Tuple, cast

import app_provenance
import artifacts
import checks_autopkg
import dtconfig

CATALOG = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "app",
    "Sources",
    "Downtimer",
    "SettingsCatalog.swift",
)
# Keys only the app reads, so the daemon's map does not name them.
APP_ONLY = {
    "IndicatorPalette",
    "IconSize",
    "SidebarEmoji",
    "FootprintMenuEnabled",
    "TerminalBundleIdentifier",
}
# The two AutoPkg keys this Mac sets, which review 04 gave fields first, and T13's three.
AUTOPKG_FIELDS = {
    "AutopkgInHouseTeamIDs",
    "AutopkgMountDiskImagesForVersions",
    "AutopkgCooldown",
    "AutopkgScannerReportPath",
    "AutopkgScannerEndsCooldown",
}
STRING_LITERAL = re.compile(r'"((?:[^"\\]|\\.)*)"')
ENTRY_START = re.compile(r"SettingEntry\(|(?<![.\w])listed\(\"")


def balanced(source: str, opening: int) -> str:
    """The text between the parenthesis at `opening` and its match, skipping string literals."""
    depth = 0
    index = opening
    while index < len(source):
        character = source[index]
        if character == '"':
            index = source.index('"', index + 1)
            while source[index - 1] == "\\":
                index = source.index('"', index + 1)
        elif character in "([":
            depth += 1
        elif character in ")]":
            depth -= 1
            if depth == 0:
                return source[opening + 1 : index]
        index += 1
    raise ValueError("unbalanced entry at {}".format(opening))


def split_arguments(arguments: str) -> List[str]:
    """Top-level comma-separated arguments, brackets and string literals kept whole."""
    parts: List[str] = []
    depth = 0
    current = ""
    in_string = False
    for position, character in enumerate(arguments):
        if character == '"' and (position == 0 or arguments[position - 1] != "\\"):
            in_string = not in_string
        if not in_string:
            if character in "([":
                depth += 1
            elif character in ")]":
                depth -= 1
            elif character == "," and depth == 0:
                parts.append(current.strip())
                current = ""
                continue
        current += character
    if current.strip():
        parts.append(current.strip())
    return parts


def swift_value(expression: str) -> Any:
    """A `SettingValue` literal as Python: `.flag`, `.number`, `.text` (concatenation joined),
    `.list` and `.unset`."""
    expression = expression.strip()
    if expression == ".unset":
        return None
    kind, _, rest = expression.partition("(")
    inner = rest[: rest.rindex(")")]
    if kind == ".flag":
        return inner.strip() == "true"
    if kind == ".number":
        return float(inner.replace("_", ""))
    if kind == ".text":
        return "".join(STRING_LITERAL.findall(inner))
    if kind == ".list":
        return STRING_LITERAL.findall(inner)
    raise ValueError("not a SettingValue: " + expression)


def swift_path(expression: str) -> Optional[Tuple[str, ...]]:
    expression = expression.strip()
    if expression == "nil":
        return None
    return tuple(json.loads(expression))


def catalog_entries(source: str) -> List[Dict[str, Any]]:
    """Every entry: key, path, default and presentation, from both ways the file writes one."""
    entries: List[Dict[str, Any]] = []
    for match in ENTRY_START.finditer(source):
        opening = source.index("(", match.start())
        arguments = split_arguments(balanced(source, opening))
        if match.group().startswith("SettingEntry"):
            # A dict comprehension: each `label: value` argument by its label.
            labeled = {
                part.split(":", 1)[0].strip(): part.split(":", 1)[1].strip() for part in arguments
            }
            if not labeled["key"].startswith('"'):
                # The `listed` helper's own body, which builds an entry from its arguments.
                continue
            entries.append(
                {
                    "key": json.loads(labeled["key"]),
                    "path": swift_path(labeled["path"]),
                    "default": swift_value(labeled["defaultValue"]),
                    "presentation": labeled["presentation"].split("(")[0],
                    "light": labeled["light"],
                }
            )
        else:
            entries.append(
                {
                    "key": json.loads(arguments[0]),
                    "path": swift_path(arguments[1]),
                    "default": swift_value(arguments[3]),
                    "presentation": ".listed",
                    "light": ".thirdParty",
                }
            )
    return entries


def load_catalog() -> List[Dict[str, Any]]:
    with open(CATALOG) as handle:
        return catalog_entries(handle.read())


class EveryKeyIsInTheWindow(unittest.TestCase):
    def setUp(self) -> None:
        self.entries = load_catalog()
        self.by_key = {entry["key"]: entry for entry in self.entries}

    def test_the_reader_finds_entries_of_both_forms(self) -> None:
        # A parser that matched nothing would pass every comparison below vacuously.
        self.assertIn("SofaFeedURL", self.by_key)
        self.assertIn("AutopkgMunkiExemptLists", self.by_key)
        self.assertEqual(self.by_key["AutopkgMunkiExemptLists"]["presentation"], ".listed")

    def test_every_preference_key_has_a_field_or_is_listed_by_key_once(self) -> None:
        keys = [entry["key"] for entry in self.entries]
        duplicated = sorted({key for key in keys if keys.count(key) > 1})
        self.assertEqual(duplicated, [], "listed twice: {}".format(duplicated))
        missing = sorted(set(dtconfig.PREFERENCE_KEY_MAP) - set(keys))
        # A key added to the map with no entry is a setting nobody can find in the window.
        self.assertEqual(missing, [], "no field and not listed in Settings: {}".format(missing))
        unknown = sorted(set(keys) - set(dtconfig.PREFERENCE_KEY_MAP) - APP_ONLY)
        self.assertEqual(unknown, [], "not a preference key: {}".format(unknown))

    def test_each_path_is_the_daemons(self) -> None:
        for key, path in dtconfig.PREFERENCE_KEY_MAP.items():
            with self.subTest(key=key):
                self.assertEqual(self.by_key[key]["path"], path)

    def test_each_default_is_the_daemons(self) -> None:
        for key, path in dtconfig.PREFERENCE_KEY_MAP.items():
            if path[0] == "tool_paths":
                # The manifest owns a tool's default path, so the window draws none.
                self.assertIsNone(self.by_key[key]["default"], key)
                continue
            with self.subTest(key=key):
                expected = dtconfig.fallback_value(key)
                shown = self.by_key[key]["default"]
                if isinstance(expected, bool) or expected is None:
                    self.assertIs(shown, expected)
                elif isinstance(expected, (int, float)):
                    self.assertEqual(float(expected), shown)
                else:
                    self.assertEqual(shown, expected)

    def test_apple_and_git_keys_are_fields_or_written_on_another_tab(self) -> None:
        # The listed exceptions are decisions: GitUpstreamSkipRepos is command-line only.
        for entry in self.entries:
            if entry["light"] in (".apple", ".git") and entry["key"] != "GitUpstreamSkipRepos":
                with self.subTest(key=entry["key"]):
                    self.assertIn(entry["presentation"], (".field", ".elsewhere"))
        self.assertEqual(self.by_key["GitUpstreamSkipRepos"]["presentation"], ".listed")

    def test_autopkg_has_two_fields_and_lists_the_rest_by_key(self) -> None:
        autopkg = [key for key, path in dtconfig.PREFERENCE_KEY_MAP.items() if path[0] == "autopkg"]
        fields = {key for key in autopkg if self.by_key[key]["presentation"] == ".field"}
        self.assertEqual(fields, AUTOPKG_FIELDS)
        self.assertEqual(self.by_key["NvmNodejsOrgMirror"]["presentation"], ".elsewhere")
        # The Managed Packages table writes these three; All Settings points at it.
        for key in ("ManagedPackagesUnchecked", "ManagedPackagesMine", "ManagedPackagesSnoozed"):
            self.assertEqual(self.by_key[key]["presentation"], ".elsewhere", key)


class TheParserReadsWhatItIsGiven(unittest.TestCase):
    """The reader is the test's own code, so it is held to a small fixture of both forms."""

    def test_both_forms(self) -> None:
        source = """
        SettingEntry(
            key: "One", light: .git, group: "G", path: ["git", "one"], kind: .integer(0...9),
            defaultValue: .text("a" + "b"), presentation: .listed("x, y"), check: .none,
            title: "T, with a comma"
        ),
        listed("Two", ["autopkg", "two"], .list, .list(["c", "d"])),
        presentation: .listed(listedByKey)
        """
        entries = catalog_entries(source)
        self.assertEqual(
            [(entry["key"], entry["path"], entry["default"]) for entry in entries],
            [("One", ("git", "one"), "ab"), ("Two", ("autopkg", "two"), ["c", "d"])],
        )
        self.assertEqual(entries[0]["presentation"], ".listed")


class TheRecipeMapRecordsWhoSignedEachApp(unittest.TestCase):
    """The team-ID field's apps come from the map light 3 writes, not from the app's own reads."""

    def test_signing_teams_group_apps_by_team_and_leave_out_apps_with_none(self) -> None:
        installed = {
            name: checks_autopkg.InstalledApp(version="1", bundle_id="b." + name, path="/A/" + name)
            for name in ("Builder.app", "Tool.app", "Safari.app", "Other.app")
        }
        index = cast(
            app_provenance.ProvenanceIndex,
            {
                "teams": {
                    "/A/Builder.app": "ABCDE12345",
                    "/A/Tool.app": "ABCDE12345",
                    "/A/Other.app": "ZZZZZ99999",
                    "/A/Safari.app": "",
                }
            },
        )
        teams = checks_autopkg.signing_teams(installed, index)
        self.assertEqual(
            teams, {"ABCDE12345": ["Builder.app", "Tool.app"], "ZZZZZ99999": ["Other.app"]}
        )
        with tempfile.TemporaryDirectory() as scratch:
            map_path = os.path.join(scratch, "autopkg-recipe-map.json")
            checks_autopkg.write_recipe_map(map_path, [], installed, teams)
            written, error = artifacts.load(map_path, checks_autopkg.RECIPE_MAP_SCHEMA)
            self.assertEqual(error, "")
            self.assertEqual(written["signing_teams"], teams)
            checks_autopkg.write_recipe_map(map_path, [], installed)
            written, _ = artifacts.load(map_path, checks_autopkg.RECIPE_MAP_SCHEMA)
            self.assertNotIn("signing_teams", written, "absent when nothing was read")


if __name__ == "__main__":
    unittest.main()
