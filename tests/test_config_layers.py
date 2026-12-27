"""Settings precedence and the pure helpers around it.

`dtconfig` decides what every light is even pointed at, so a bug here mis-scopes all three
silently. It is also entirely pure, which makes it the highest value per line in the suite.
"""

import ast
import copy
import glob
import importlib
import json
import os
import tempfile
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

import coverage_report
import dependencies
import dtcommon
import dtconfig

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(REPO_ROOT, "daemon")


class SectionMerging(unittest.TestCase):
    def test_a_partial_section_keeps_the_other_defaults(self):
        merged = {"autopkg": {"app_dirs": ["/Applications"], "max_parallel_checks": 4}}
        dtconfig.apply_nested_overrides(merged, {"autopkg": {"max_parallel_checks": 1}})
        self.assertEqual(merged["autopkg"]["max_parallel_checks"], 1)
        self.assertEqual(merged["autopkg"]["app_dirs"], ["/Applications"], "sibling survived")

    def test_a_non_dict_value_replaces_rather_than_merges(self):
        merged = {"splay_seconds": 0}
        dtconfig.apply_nested_overrides(merged, {"splay_seconds": 300})
        self.assertEqual(merged["splay_seconds"], 300)

    def test_an_unknown_section_is_added_not_dropped(self):
        merged = {}
        dtconfig.apply_nested_overrides(merged, {"future": {"key": 1}})
        self.assertEqual(merged["future"], {"key": 1})

    def test_merging_is_one_level_deep_only(self):
        # Documented behavior, and why every consumer of a nested block reads with .get():
        # a partial `usage` block replaces the whole dict rather than merging into it.
        merged = {"autopkg": {"usage": {"enabled": True, "unused_after_days": 90}}}
        dtconfig.apply_nested_overrides(merged, {"autopkg": {"usage": {"unused_after_days": 30}}})
        self.assertEqual(merged["autopkg"]["usage"], {"unused_after_days": 30})


class PreferenceMapping(unittest.TestCase):
    def test_a_flat_key_lands_on_its_nested_path(self):
        merged = {"autopkg": {"usage": {}}}
        applied = dtconfig.apply_preference_layer(merged, {"AutopkgUnusedAfterDays": 30})
        self.assertEqual(merged["autopkg"]["usage"]["unused_after_days"], 30)
        self.assertEqual(applied, ["AutopkgUnusedAfterDays"])

    def test_an_unknown_preference_is_ignored_not_fatal(self):
        merged = {}
        applied = dtconfig.apply_preference_layer(merged, {"SomethingNobodyDefined": 1})
        self.assertEqual(applied, [])
        self.assertEqual(merged, {})

    def test_missing_intermediate_levels_are_created(self):
        merged = {}
        dtconfig.apply_preference_layer(merged, {"AutopkgExemptMunkiManaged": False})
        self.assertIs(merged["autopkg"]["usage"]["exempt_munki_managed"], False)

    def test_every_mapped_section_exists_in_the_defaults(self):
        # Guards a typo'd section name, which would otherwise fail silently at runtime:
        # apply_preference_layer creates missing levels with setdefault, so a misspelled section
        # quietly builds a parallel branch nobody reads.
        for key, path in dtconfig.PREFERENCE_KEY_MAP.items():
            node = dtconfig.FALLBACK_DEFAULTS
            for segment in path[:-1]:
                self.assertIsInstance(node, dict, key)
                self.assertIn(segment, node, "{} -> {}".format(key, segment))
                node = node[segment]

    def test_every_leaf_has_a_default_except_the_override_only_surfaces(self):
        # `tool_paths` is deliberately empty: the real defaults are each dependency's
        # `default_path` in dependencies.py, and a preference here is purely an override. Every
        # other leaf should ship a value, or the setting has no documented starting point.
        override_only = {"tool_paths"}
        for key, path in dtconfig.PREFERENCE_KEY_MAP.items():
            if path[0] in override_only:
                continue
            node = dtconfig.FALLBACK_DEFAULTS
            for segment in path[:-1]:
                node = node[segment]
            self.assertIn(path[-1], node, key)

    def test_the_override_only_surface_really_is_empty(self):
        # If this ever gains entries, the test above is hiding a missing default rather than
        # describing a deliberate design.
        self.assertEqual(dtconfig.FALLBACK_DEFAULTS["tool_paths"], {})


class DefaultsSanity(unittest.TestCase):
    def test_no_default_points_at_a_user_specific_absolute_path(self):
        # Anything machine-specific belongs in the preference domain, not in shipped defaults.
        for root in dtconfig.FALLBACK_DEFAULTS["git"]["roots"]:
            self.assertFalse(root.startswith("/Users/"), root)

    def test_no_repo_is_opted_in_to_toolchain_checks_by_default(self):
        """Reports are read once a repo is ticked; no repo is ticked, and no switch can fail one.

        Decision *Pre-commit and Terraform findings never fail a light, and a repo is checked
        only when ticked*: the two switches that let a pin or an old report fail the light are
        gone, so nothing under `pin_reports` names one.
        """
        git_defaults = dtconfig.FALLBACK_DEFAULTS["git"]
        self.assertEqual(git_defaults["toolchain_repos"], [])
        self.assertTrue(git_defaults["pin_reports"]["enabled"])
        for retired in ("stale_pins_fail", "stale_report_fails"):
            self.assertNotIn(retired, git_defaults["pin_reports"])
        self.assertNotIn("report_pin_currency", git_defaults)

    def test_json_config_layer_is_optional(self):
        overrides, error = dtconfig.read_json_config("/nonexistent/config.json")
        self.assertEqual(overrides, {})
        self.assertIsNone(error, "a missing config.json is normal, not an error")

    def test_a_config_that_is_not_an_object_is_an_error(self):
        import tempfile

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("[1, 2, 3]")
            name = handle.name
        overrides, error = dtconfig.read_json_config(name)
        self.assertEqual(overrides, {})
        self.assertIn("top level", error or "")


def default_at(path: Tuple[str, ...]) -> Tuple[bool, Any]:
    """(whether FALLBACK_DEFAULTS contains `path`, the value there)."""
    node: Any = dtconfig.FALLBACK_DEFAULTS
    for segment in path:
        if not isinstance(node, dict) or segment not in node:
            return False, None
        node = node[segment]
    return True, node


def plain(value: Any) -> Any:
    """Tuples as lists, so `TRACKED_DEFAULT` compares equal to the list the table contains."""
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    return value


# What a fallback may be written as and still be evaluated without running anything: literals,
# a module's own constants, and a builtin constructor around them. Anything else is reported.
EVALUABLE = (
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.Name,
    ast.Attribute,
    ast.Load,
    ast.UnaryOp,
    ast.USub,
    ast.Call,
)
CONSTRUCTORS = {"list", "tuple", "dict", "set", "int", "float", "str", "bool"}


def evaluate(node: ast.expr, namespace: Dict[str, Any]) -> Any:
    for part in ast.walk(node):
        if not isinstance(part, EVALUABLE):
            raise ValueError("cannot evaluate " + ast.unparse(node))
        if isinstance(part, ast.Call) and not (
            isinstance(part.func, ast.Name) and part.func.id in CONSTRUCTORS
        ):
            raise ValueError("cannot evaluate " + ast.unparse(node))
    expression = ast.fix_missing_locations(ast.Expression(node))
    return eval(compile(expression, "<fallback>", "eval"), namespace)  # noqa: S307


def is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, (str, list, tuple, dict)) and not value)


def fallback_sites() -> List[Tuple[str, int, str, Any]]:
    """(file, line, setting name, the value a missing key reads as) for every `.get` of one.

    A `.get("<setting>", <fallback>)` with a falsy fallback that is the left side of an `or` reads
    as whatever the `or` supplies - `usage.get("db_path", "") or MUNKI_USAGE_DB` is the module's
    constant, not the empty string - so the `or` chain is followed as Python would follow it.
    """
    leaves = {path[-1] for path in dtconfig.PREFERENCE_KEY_MAP.values() if default_at(path)[0]}
    sites: List[Tuple[str, int, str, Any]] = []
    for path in sorted(glob.glob(os.path.join(DAEMON_DIR, "*.py"))):
        module = importlib.import_module(os.path.basename(path)[: -len(".py")])
        with open(path) as handle:
            tree = ast.parse(handle.read())
        # The operands after each `.get` call that opens an `or`, keyed by the call's node id.
        or_rest = {
            id(node.values[0]): node.values[1:]
            for node in ast.walk(tree)
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or)
        }
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and node.args
            ):
                continue
            key = node.args[0]
            if not (
                isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value in leaves
            ):
                continue
            namespace = vars(module)
            fallback = evaluate(node.args[1], namespace) if len(node.args) > 1 else None
            for operand in or_rest.get(id(node), []):
                if fallback:
                    break
                fallback = evaluate(operand, namespace)
            sites.append((os.path.basename(path), node.lineno, key.value, fallback))
    return sites


class FallbacksAgree(unittest.TestCase):
    """Every daemon `.get("<setting>", <fallback>)` answers what FALLBACK_DEFAULTS answers.

    `load_config` starts from a copy of the table and merges config.json one level deep, so a
    key inside a nested block - `autopkg.usage`, `git.pin_reports` - goes missing whenever
    config.json supplies that block, and the reader's fallback decides. Those fallbacks must equal
    the table outright. A section-level key is always present after `load_config`, so its
    fallback is reached only by a config built by hand; an empty one there (`""`, `[]`, `None`)
    is the reader's "not configured", and is allowed because `status_path` falling back to the
    table's real path would point every such test at the operator's support directory. A
    non-empty section-level fallback is checked against the table like the rest.

    A setting name shared by two paths (`enabled`) passes when it agrees with either.
    """

    def disagreements(self, sites: List[Tuple[str, int, str, Any]]) -> List[str]:
        candidates: Dict[str, List[Tuple[Tuple[str, ...], Any]]] = {}
        for path in dtconfig.PREFERENCE_KEY_MAP.values():
            present, value = default_at(path)
            if present:
                candidates.setdefault(path[-1], []).append((path, value))
        found: List[str] = []
        for filename, line, name, fallback in sites:
            # Agreeing with any path the name reaches, or empty where only section level applies.
            if any(
                plain(fallback) == plain(value) or (is_empty(fallback) and len(path) <= 2)
                for path, value in candidates[name]
            ):
                continue
            found.append(
                "{}:{} .get({!r}) falls back to {!r}; FALLBACK_DEFAULTS says {}".format(
                    filename,
                    line,
                    name,
                    fallback,
                    ", ".join(
                        "{}={!r}".format(".".join(path), value) for path, value in candidates[name]
                    ),
                )
            )
        return found

    def test_every_fallback_agrees_with_the_table(self) -> None:
        sites = fallback_sites()
        # Proof the walk matched something: an AST walk that silently matched nothing would pass.
        names = {name for _, _, name, _ in sites}
        self.assertGreater(len(sites), 50)
        for name in (
            "enabled",
            "db_path",
            "max_report_age_hours",
            "munki_exempt_lists",
        ):
            self.assertIn(name, names)
        self.assertEqual(self.disagreements(sites), [])

    def test_every_accessor_path_is_in_the_table(self) -> None:
        # `dtconfig.setting` raises on a path the table lacks only when a config also lacks it,
        # which a run may never hit; read statically, a misspelled path fails here instead.
        paths: List[Tuple[str, ...]] = []
        for path in sorted(glob.glob(os.path.join(DAEMON_DIR, "*.py"))):
            with open(path) as handle:
                tree = ast.parse(handle.read())
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setting"
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "dtconfig"
                ):
                    # The literal segments after `config`, which is every call's first argument.
                    segments = tuple(
                        argument.value
                        for argument in node.args[1:]
                        if isinstance(argument, ast.Constant) and isinstance(argument.value, str)
                    )
                    self.assertEqual(len(segments), len(node.args) - 1, ast.unparse(node))
                    paths.append(segments)
        self.assertGreaterEqual(len(paths), 9)
        for segments in paths:
            self.assertTrue(default_at(segments)[0], ".".join(segments))

    def test_a_disagreeing_fallback_is_named(self) -> None:
        # The check above against a site that breaks it, so a pass there is not a test that
        # cannot fail: the shapes the daemon actually had, a nested switch and a floor.
        planted = [
            ("pin_reports.py", 1, "max_report_age_hours", 24),
            ("checks_git.py", 2, "reference_clone_floor_mb", 0),
            ("checks_apple.py", 3, "app_dirs", ["/Applications"]),
            ("checks_git.py", 4, "status_path", ""),
        ]
        found = self.disagreements(planted)
        self.assertEqual(len(found), 3, found)
        self.assertIn("pin_reports.py:1 .get('max_report_age_hours') falls back to 24", found[0])
        self.assertIn("checks_git.py:2", found[1])
        self.assertIn("checks_apple.py:3", found[2])

    def test_an_or_supplies_the_fallback_for_an_empty_one(self) -> None:
        statement = ast.parse('usage.get("db_path", "") or MUNKI_USAGE_DB').body[0]
        assert isinstance(statement, ast.Expr) and isinstance(statement.value, ast.BoolOp)
        boolean = statement.value
        self.assertEqual(evaluate(boolean.values[1], {"MUNKI_USAGE_DB": "/x.sqlite"}), "/x.sqlite")
        call = ast.parse("compute()").body[0]
        assert isinstance(call, ast.Expr)
        with self.assertRaises(ValueError):
            evaluate(call.value, {})


class SettingAccessor(unittest.TestCase):
    """`dtconfig.setting`: the reader's one fallback, so it cannot disagree with the table."""

    def test_a_present_value_wins(self) -> None:
        config = {"git": {"pin_reports": {"max_report_age_hours": 24}}}
        self.assertEqual(dtconfig.setting(config, "git", "pin_reports", "max_report_age_hours"), 24)

    def test_a_block_config_json_replaced_falls_back_to_the_table(self) -> None:
        # The real-run case: config.json supplies `git.pin_reports` without the switch, and the
        # one-level merge leaves the block with only what config.json wrote.
        merged = copy.deepcopy(dtconfig.FALLBACK_DEFAULTS)
        dtconfig.apply_nested_overrides(merged, {"git": {"pin_reports": {"enabled": True}}})
        self.assertNotIn("max_report_age_hours", merged["git"]["pin_reports"])
        self.assertEqual(
            dtconfig.setting(merged, "git", "pin_reports", "max_report_age_hours"),
            dtconfig.FALLBACK_DEFAULTS["git"]["pin_reports"]["max_report_age_hours"],
        )

    def test_a_missing_section_falls_back_too(self) -> None:
        self.assertEqual(dtconfig.setting({}, "git", "reference_clone_floor_mb"), 200)

    def test_an_unknown_setting_is_an_error(self) -> None:
        with self.assertRaises(KeyError):
            dtconfig.setting({}, "git", "no_such_setting")

    def test_a_returned_default_is_a_copy(self) -> None:
        dtconfig.setting({}, "autopkg", "app_dirs").append("/elsewhere")
        self.assertNotIn("/elsewhere", dtconfig.FALLBACK_DEFAULTS["autopkg"]["app_dirs"])


class ExampleConfigAgrees(unittest.TestCase):
    """config/config.example.json shows the defaults, and says where it deliberately does not."""

    def setUp(self) -> None:
        with open(os.path.join(REPO_ROOT, "config", "config.example.json")) as handle:
            self.example: Dict[str, Any] = json.load(handle)

    def walk(
        self, example: Dict[str, Any], prefix: Tuple[str, ...] = ()
    ) -> List[Tuple[Tuple[str, ...], Any]]:
        """(path, value) for every leaf the example sets, nested blocks descended."""
        leaves: List[Tuple[Tuple[str, ...], Any]] = []
        for key, value in example.items():
            if key == "_comment":
                continue
            if isinstance(value, dict) and key != "tool_paths":
                leaves.extend(self.walk(value, prefix + (key,)))
            else:
                leaves.append((prefix + (key,), value))
        return leaves

    def test_every_value_it_sets_is_the_default(self) -> None:
        # The app reads `indicator_palette` from config.json itself; the daemon has no copy.
        app_only = {("indicator_palette",)}
        mismatches: List[str] = []
        for path, value in self.walk(self.example):
            if path == ("tool_paths",) or path in app_only:
                continue
            present, default = default_at(path)
            if not present or plain(value) != plain(default):
                mismatches.append("{}: {!r} against {!r}".format(".".join(path), value, default))
        self.assertEqual(mismatches, [])

    def test_its_tool_paths_are_the_manifest_defaults(self) -> None:
        # FALLBACK_DEFAULTS leaves tool_paths empty; the defaults live in the manifest.
        for name, path in self.example["tool_paths"].items():
            self.assertEqual(path, dependencies.DEPENDENCIES_BY_NAME[name]["default_path"], name)

    def test_the_deliberate_differences_are_stated(self) -> None:
        comment = " ".join(self.example["_comment"])
        self.assertIn("tool_paths", comment)
        self.assertIn("indicator_palette", comment)
        self.assertIn("daemon/dtconfig.py", comment)


class DocumentedSurface(unittest.TestCase):
    """docs/configuration.md's table is the only place a user learns these key names exist."""

    def test_every_preference_key_appears_in_the_configuration_page(self):
        import os
        import re

        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        readme = os.path.join(repo_root, "docs", "configuration.md")
        with open(readme) as handle:
            body = handle.read()
        documented = set(re.findall(r"\| `(\w+)`\s+\|", body))
        missing = sorted(key for key in dtconfig.PREFERENCE_KEY_MAP if key not in documented)
        # A partial table reads as a complete one, so a key added to the map without a row is a
        # setting nobody can discover. Two had drifted out this way before this test existed.
        self.assertEqual(missing, [], "undocumented preference keys: {}".format(missing))


class EssentialsSettings(unittest.TestCase):
    """`EssentialsSettings`, on unless set false, fixes every key it does not leave open."""

    def load(
        self, values: Dict[str, Any], sources: Dict[str, str]
    ) -> Tuple[Dict[str, Any], List[str]]:
        logged: List[str] = []
        preferences = mock.patch.object(
            dtcommon, "effective_preferences", return_value=(values, sources)
        )
        with tempfile.TemporaryDirectory() as scratch, preferences:
            with mock.patch.object(dtcommon, "log", side_effect=logged.append):
                merged, error = dtconfig.load_config(os.path.join(scratch, "config.json"))
        self.assertIsNone(error)
        return merged, logged

    def test_the_key_is_read_from_the_domain_and_on_by_default(self):
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["EssentialsSettings"], ("essentials_settings",)
        )
        self.assertIs(dtconfig.FALLBACK_DEFAULTS["essentials_settings"], True)
        merged, _ = self.load({"EssentialsSettings": False}, {"EssentialsSettings": "user"})
        self.assertIs(merged["essentials_settings"], False)

    def test_every_key_is_fixed_or_left_open_and_the_counts_are_decided(self):
        # A key added to the map is fixed until ESSENTIALS_OPEN names it; these counts fail so
        # that sorting it is done on purpose. 99 keys: 60 fixed, 38 open, and the selector.
        # T35's GitHookToolVirtualenvs is open: where this Mac keeps its virtualenvs.
        # AutopkgHomebrewCaskHints is fixed on: Low Power Mode and the low data skip still apply.
        # NvmNodejsOrgMirrorCredential is fixed off, beside the mirror it belongs to; T17's five
        # cache thresholds are open.
        # T13's AutopkgCooldown and AutopkgScannerReportPath are open (the person's trade of
        # interruptions against delay, and where this Mac's processor writes);
        # AutopkgScannerEndsCooldown is fixed off, the stricter choice. The three Managed
        # Packages keys are open: per-package choices only this Mac can make.
        # SkipDownloadsOnLowData and LowDataSkipThresholdMB are fixed: Check anyway is the escape.
        # T8's four footprint keys are fixed: per-child measurement stays off, and the measuring
        # runner turns it on for its copy with `--measure-children`, as Check anyway does.
        fixed = set(dtconfig.ESSENTIALS_SETTINGS)
        left_open = set(dtconfig.ESSENTIALS_OPEN)
        self.assertEqual(len(dtconfig.ESSENTIALS_OPEN), len(left_open), "a key is listed twice")
        self.assertEqual(fixed & left_open, set())
        self.assertEqual(
            fixed | left_open | {"EssentialsSettings"}, set(dtconfig.PREFERENCE_KEY_MAP)
        )
        self.assertEqual(
            (len(dtconfig.PREFERENCE_KEY_MAP), len(fixed), len(left_open)), (99, 60, 38)
        )

    def test_every_fixed_value_is_the_settings_one_default(self):
        for key, value in dtconfig.ESSENTIALS_SETTINGS.items():
            with self.subTest(key=key):
                self.assertEqual(value, dtconfig.fallback_value(key))

    def test_the_operators_answers(self):
        fixed = dtconfig.ESSENTIALS_SETTINGS
        self.assertEqual(fixed["NvmNodejsOrgMirror"], "")
        self.assertIs(fixed["NvmNodejsOrgMirrorCredential"], False)
        self.assertEqual(fixed["AutopkgVersionMemo"], "live")
        for key in (
            "AutopkgScopeCheck",
            "GitToolchainRepos",
            "AutopkgMountDiskImagesForVersions",
            "AutopkgOperatorCacheThresholdGB",
            "GitLightEnabled",
            "GitPath",
            "StatusPath",
            "GitOverrideRepoHelpers",
        ):
            with self.subTest(key=key):
                self.assertIn(key, dtconfig.ESSENTIALS_OPEN)

    def test_on_by_default_it_replaces_a_fixed_key_and_keeps_an_open_one(self):
        values = {
            "SplaySeconds": 300,
            "NvmNodejsOrgMirror": "https://mirror.example/node",
            "GitOverrideRepoHelpers": ["/tmp/repo"],
            "AutopkgMountDiskImagesForVersions": True,
        }
        merged, logged = self.load(values, {key: "user" for key in values})
        self.assertEqual(merged["splay_seconds"], 0)
        self.assertEqual(merged["autopkg"]["nvm_nodejs_org_mirror"], "")
        self.assertEqual(merged["git"]["override_repo_helpers"], ["/tmp/repo"], "YOLO was fixed")
        self.assertIs(merged["autopkg"]["mount_disk_images_for_versions"], True)
        said = [line for line in logged if line.startswith("essentials settings applied")]
        self.assertEqual(len(said), 1, logged)
        self.assertIn("60 keys", said[0])
        self.assertIn("NvmNodejsOrgMirror", said[0])

    def test_off_honors_every_key_and_says_nothing(self):
        values = {"EssentialsSettings": False, "SplaySeconds": 300}
        merged, logged = self.load(values, {key: "user" for key in values})
        self.assertEqual(merged["splay_seconds"], 300)
        self.assertFalse([line for line in logged if "essentials" in line], logged)

    def test_an_empty_table_changes_nothing_and_says_so(self):
        merged = copy.deepcopy(dtconfig.FALLBACK_DEFAULTS)
        merged["splay_seconds"] = 300
        logged: List[str] = []
        with mock.patch.object(dtcommon, "log", side_effect=logged.append):
            replaced = dtconfig.apply_essentials(merged, {}, {})
        self.assertEqual(replaced, [])
        self.assertEqual(merged["splay_seconds"], 300)
        self.assertEqual(len(logged), 1, logged)
        self.assertIn("defines no values yet, so no setting was changed", logged[0])

    def test_a_filled_table_replaces_by_name_and_keeps_a_forced_value(self):
        merged = copy.deepcopy(dtconfig.FALLBACK_DEFAULTS)
        merged["splay_seconds"] = 300
        merged["icon_orientation"] = "vertical"
        logged: List[str] = []
        with mock.patch.object(dtcommon, "log", side_effect=logged.append):
            replaced = dtconfig.apply_essentials(
                merged,
                {"IconOrientation": "managed", "SplaySeconds": "user"},
                {"SplaySeconds": 0, "IconOrientation": "horizontal"},
            )
        self.assertEqual(replaced, ["SplaySeconds"])
        self.assertEqual(merged["splay_seconds"], 0)
        self.assertEqual(merged["icon_orientation"], "vertical", "a profile's value was replaced")
        self.assertEqual(len(logged), 1, logged)
        self.assertIn("SplaySeconds", logged[0])
        self.assertIn("kept the managed value of IconOrientation", logged[0])

    def test_a_reader_editing_a_list_cannot_edit_the_table(self):
        merged, _ = self.load({}, {})
        merged["git"]["project_remotes"].append("fork")
        self.assertEqual(dtconfig.ESSENTIALS_SETTINGS["GitProjectRemotes"], ["upstream"])
        self.assertEqual(dtconfig.FALLBACK_DEFAULTS["git"]["project_remotes"], ["upstream"])

    def test_the_manifest_publishes_which_keys_the_table_fixes(self):
        verdicts = {entry["name"]: (True, "", "") for entry in dependencies.DEPENDENCIES}
        report = dependencies.manifest_report({}, verdicts)
        self.assertEqual(report["essentials_values"], 60)
        self.assertEqual(report["essentials_keys"], sorted(dtconfig.ESSENTIALS_SETTINGS))
        self.assertNotIn("GitOverrideRepoHelpers", report["essentials_keys"])
        self.assertIn("NvmNodejsOrgMirror", report["essentials_keys"])
        self.assertIn("SkipDownloadsOnLowData", report["essentials_keys"])
        self.assertIn("LowDataSkipThresholdMB", report["essentials_keys"])
        for key in (
            "FootprintMeasureChildren",
            "FootprintWatchdogCPUSeconds",
            "FootprintWatchdogMemoryMB",
            "FootprintWatchdogWallSeconds",
        ):
            self.assertIn(key, report["essentials_keys"])


if __name__ == "__main__":
    unittest.main()


class CoverageDocumentLocation(unittest.TestCase):
    """`CoverageReportPath` moves the one machine-specific document out of the tree.

    The default has to be expressible without knowing where the checkout is, because the daemon
    runs from an app bundle as often as from a clone — so it is empty and means "docs/ beside
    this checkout", resolved by the caller that knows its own root.
    """

    def test_an_empty_setting_falls_back_to_the_checkout(self):
        resolved = coverage_report.resolve_coverage_path({}, "/repo")
        self.assertEqual(resolved, "/repo/docs/coverage-gaps.md")

    def test_an_absolute_override_wins(self):
        resolved = coverage_report.resolve_coverage_path(
            {"coverage_report_path": "/Users/x/Documents/Downtimer/coverage-gaps.md"},
            "/repo",
        )
        self.assertEqual(resolved, "/Users/x/Documents/Downtimer/coverage-gaps.md")

    def test_a_tilde_is_expanded_rather_than_taken_literally(self):
        resolved = coverage_report.resolve_coverage_path(
            {"coverage_report_path": "~/Documents/Downtimer/coverage-gaps.md"}, "/repo"
        )
        self.assertTrue(resolved.startswith(os.path.expanduser("~")))
        self.assertNotIn("~", resolved)

    def test_the_preference_key_reaches_the_setting(self):
        merged = {"coverage_report_path": ""}
        applied = dtconfig.apply_preference_layer(
            merged, {"CoverageReportPath": "/elsewhere/coverage-gaps.md"}
        )
        self.assertIn("CoverageReportPath", applied)
        self.assertEqual(merged["coverage_report_path"], "/elsewhere/coverage-gaps.md")
