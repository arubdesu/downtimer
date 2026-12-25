"""A CLI tool a package munki enforces laid down is munki's, wherever it lives.

`turbo` is the case: `/opt/example/bin/turbo` links into `/opt/example/lib/Turbo.app`, in no app
directory light 3 scans, and `example_turbo` is a payload pkg that declares no `installs` path,
only its receipt `com.example.turbo`. Matched by name it reached the org's `Turbo` recipe and an
`autopkg make-override Turbo.install` row offered to fight munki for it. Every file here is a
fixture under a temporary directory: the receipts, the bill of materials `pkgutil` would list,
and munki's index. `pkgutil` is answered by a runner that refuses anything it was not told about.
"""

import contextlib
import copy
import os
import plistlib
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, ContextManager, Dict, List, Optional, Set, Tuple

import binary_version
import checks_autopkg
import cli_tools
import dtcommon
import munki_managed
import recheck_scenes
import resolutions
import typed_fixtures

TURBO_PACKAGE = "com.example.turbo"
OTHER_PACKAGE = "com.example.other"
TURBO_RELATIVE = os.path.join("lib", "Turbo.app", "Contents", "MacOS", "turboctl")


def option(shortname: str) -> Dict[str, Any]:
    return {"shortname": shortname, "repo_configured": True, "repo": "fixture-recipes"}


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="dt-munki-packages-"))
        self.addCleanup(shutil.rmtree, self.root)
        self.prefix = os.path.join(self.root, "opt")
        self.bin = os.path.join(self.prefix, "bin")
        self.receipts = os.path.join(self.root, "receipts")
        os.makedirs(self.bin)
        os.makedirs(self.receipts)
        real = os.path.join(self.prefix, TURBO_RELATIVE)
        os.makedirs(os.path.dirname(real))
        with open(real, "w") as handle:
            handle.write("binary")
        os.chmod(real, os.stat(real).st_mode | stat.S_IXUSR)
        os.symlink(real, os.path.join(self.bin, "turbo"))
        self.receipt(TURBO_PACKAGE, self.prefix)
        self.listed: Dict[str, str] = {TURBO_PACKAGE: TURBO_RELATIVE + "\n"}
        self.spawned: List[List[str]] = []
        patcher = unittest.mock.patch.object(binary_version, "RECEIPTS_DIRECTORY", self.receipts)
        patcher.start()
        self.addCleanup(patcher.stop)

    def receipt(self, package_id: str, prefix: str) -> None:
        with open(os.path.join(self.receipts, package_id + ".plist"), "wb") as handle:
            plistlib.dump(
                {"InstallPrefixPath": prefix.lstrip("/"), "PackageVersion": "0.31.2"}, handle
            )

    def pkgutil(self, argv: List[str], *arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
        """`pkgutil --files` for the fixture's packages; anything else fails the test."""
        del arguments, keywords
        if argv[:2] != [binary_version.PKGUTIL, "--files"] or argv[2] not in self.listed:
            raise AssertionError("unexpected spawn: {}".format(argv))
        self.spawned.append(list(argv))
        return 0, self.listed[argv[2]], ""

    def index(
        self, receipt_ids: Set[str], available: bool = True, receipt_ids_read: bool = True
    ) -> munki_managed.ManagedIndex:
        return typed_fixtures.managed_index(
            available=available,
            item_count=1,
            # The item's own name and display name, which no tool name reaches.
            mapped_names={"exampleturbo"},
            receipt_ids=receipt_ids,
            receipt_ids_read=receipt_ids_read,
        )

    def inventory(
        self, managed: Optional[munki_managed.ManagedIndex], support_dir: str = ""
    ) -> List[cli_tools.CliTool]:
        """`cli_tools.inventory` with turbo's recipe in reach and every other host read stubbed."""

        def without_executing(path: str, reader: Any = None) -> Any:
            del path, reader
            return "0.31.2", binary_version.SOURCE_BUNDLE, ""

        def cached_reader(support: str) -> Any:
            del support
            return (lambda path: "", lambda: None, lambda path: "")

        config: Dict[str, Any] = {
            "autopkg": {
                "cli_tools": ["turbo"],
                "cli_discovery": False,
                "cli_search_path": [self.bin],
            }
        }
        if support_dir:
            config["status_path"] = os.path.join(support_dir, "status.json")
        turbo = option("Turbo")
        lookup = {"turbo": {"download": [turbo], "install": [turbo], "pkg": [turbo]}}
        stubs: List[ContextManager[Any]] = [
            unittest.mock.patch.object(cli_tools, "buildinfo_only", without_executing),
            unittest.mock.patch.object(cli_tools, "read_version", without_executing),
            unittest.mock.patch.object(cli_tools, "cached_receipt_reader", cached_reader),
            unittest.mock.patch.object(cli_tools, "signing_for", return_value=({}, {})),
            unittest.mock.patch.object(cli_tools, "resolve_unknown_versions"),
            unittest.mock.patch.object(cli_tools, "os_bundled_copy", return_value=""),
            unittest.mock.patch.object(dtcommon, "run", self.pkgutil),
        ]
        with contextlib.ExitStack() as stack:
            for stub in stubs:
                stack.enter_context(stub)
            return cli_tools.inventory(config, lookup, managed, {}, {})

    def rows(self, tools: List[cli_tools.CliTool]) -> List[Any]:
        """resolve_cli_tools over a published inventory, with the install directory first."""
        support = os.path.join(self.root, "support")
        os.makedirs(support, exist_ok=True)
        cli_tools.publish(support, tools, [resolutions.CLI_INSTALL_DIR_DEFAULT, self.bin])
        with recheck_scenes.Scene(os.path.join(self.root, "scene")).isolated():
            return resolutions.resolve_cli_tools(os.path.join(support, "status.json"))


class AToolMunkisPackageInstalledIsMunkis(Fixture):
    def test_turbo_is_owned_by_munki_and_offered_no_autopkg_command(self) -> None:
        (tool,) = self.inventory(self.index({TURBO_PACKAGE}))
        self.assertEqual(tool["owner"], cli_tools.OWNER_MUNKI)
        self.assertEqual(
            (tool["recipe"], tool["install_recipe"], tool["installable_types"]), ("", "", [])
        )
        self.assertIn(TURBO_PACKAGE, tool["recipe_note"])
        self.assertEqual(cli_tools.download_check_argv(tool, "/x/autopkg", ""), [])
        self.assertEqual(self.spawned, [[binary_version.PKGUTIL, "--files", TURBO_PACKAGE]])
        rows = self.rows([tool])
        self.assertNotIn("autopkg", repr(rows), "no row may hand over an autopkg command")

    def test_a_package_munki_does_not_enforce_leaves_the_recipe(self) -> None:
        # munki enforces another package, installed elsewhere; turbo's own is not listed.
        elsewhere = os.path.join(self.root, "elsewhere")
        self.receipt(OTHER_PACKAGE, elsewhere)
        self.listed[OTHER_PACKAGE] = "tool\n"
        (tool,) = self.inventory(self.index({OTHER_PACKAGE}))
        self.assertEqual(tool["owner"], "")
        self.assertEqual((tool["recipe"], tool["installable_types"]), ("Turbo", ["install"]))
        # Its prefix contains no asked path, so its files are never listed.
        self.assertEqual(self.spawned, [])
        commands = [entry.get("command", "") for row in self.rows([tool]) for entry in row["items"]]
        self.assertIn("autopkg make-override Turbo.install", commands)

    def test_an_owner_from_a_catalog_that_read_survives_one_that_did_not(self) -> None:
        # `production` lists turbo's package and `testing` did not read: what production says
        # is still known, so turbo stays munki's rather than going down the recipe path.
        (tool,) = self.inventory(self.index({TURBO_PACKAGE}, receipt_ids_read=False))
        self.assertEqual(tool["owner"], cli_tools.OWNER_MUNKI)
        self.assertEqual(tool["recipe"], "")

    def test_an_unreadable_munki_source_changes_nothing(self) -> None:
        for managed in (self.index({TURBO_PACKAGE}, available=False), None):
            (tool,) = self.inventory(managed)
            self.assertEqual((tool["owner"], tool["recipe"]), ("", "Turbo"))
        self.assertEqual(self.spawned, [], "nothing is listed when munki's packages are unknown")

    def test_an_unread_catalog_offers_no_recipe(self) -> None:
        # munki manages items here and a catalog did not read: turbo may be one it enforces,
        # and a recipe would hand over `autopkg make-override` and fail light 3 over it.
        (tool,) = self.inventory(self.index(set(), receipt_ids_read=False))
        self.assertEqual((tool["owner"], tool["recipe"], tool["installable_types"]), ("", "", []))
        self.assertEqual(tool["recipe_note"], munki_managed.UNREAD_CATALOG_NOTE)
        self.assertEqual(self.spawned, [], "nothing is listed when munki's packages are unknown")
        rows = self.rows([tool])
        self.assertNotIn("autopkg make-override", repr(rows))
        self.assertFalse(any(row.get("blocks_light") for row in rows), rows)

    def test_a_report_that_did_not_read_offers_no_recipe(self) -> None:
        # osqueryi unusable or the report query failed: munki's index is unavailable and which
        # packages it enforces unknown, so turbo may be munki's as much as with a catalog unread.
        (tool,) = self.inventory(self.index(set(), available=False, receipt_ids_read=False))
        self.assertEqual((tool["owner"], tool["recipe"]), ("", ""))
        self.assertTrue(tool["recipe_note"].startswith("munki's report was not read ("))
        self.assertTrue(munki_managed.withheld_for_munki(tool["recipe_note"]))

    def test_a_receipt_family_does_not_restore_a_withheld_recipe(self) -> None:
        # The receipt's package is exactly what the unread catalog would have named.
        (tool,) = self.inventory(self.index(set(), receipt_ids_read=False))
        tool["receipt_package"] = TURBO_PACKAGE
        turbo = option("Turbo")
        family: cli_tools.ReceiptFamily = {
            "types": {"download": [turbo], "install": [turbo], "pkg": [turbo]},
            "key": "turbo",
            "evidence": "Turbo.download.recipe",
        }
        cli_tools.prefer_receipt_families([tool], {TURBO_PACKAGE: family})
        self.assertEqual((tool["recipe"], tool["installable_types"]), ("", []))
        self.assertEqual(tool["recipe_note"], munki_managed.UNREAD_CATALOG_NOTE)

    def test_an_unread_report_is_named_by_its_reason(self) -> None:
        managed = self.index(set(), available=False, receipt_ids_read=False)
        managed["reason"] = "osqueryi is unusable"
        (tool,) = self.inventory(managed)
        self.assertIn("munki's report was not read (osqueryi is unusable)", tool["recipe_note"])
        self.assertNotIn("catalog", tool["recipe_note"])
        # The receipt family step recognizes this note as it does the catalog's.
        tool["receipt_package"] = TURBO_PACKAGE
        turbo = option("Turbo")
        family: cli_tools.ReceiptFamily = {
            "types": {"download": [turbo], "install": [turbo], "pkg": [turbo]},
            "key": "turbo",
            "evidence": "Turbo.download.recipe",
        }
        cli_tools.prefer_receipt_families([tool], {TURBO_PACKAGE: family})
        self.assertEqual(tool["recipe"], "", "a receipt family restored a withheld recipe")

    def test_an_alias_does_not_carry_a_recipe_onto_a_withheld_tool(self) -> None:
        (tool,) = self.inventory(self.index(set(), receipt_ids_read=False))
        tool["path_precedence"] = 0
        alias = copy.deepcopy(tool)
        alias["name"], alias["path"], alias["path_precedence"] = "turbo-two", "/x/turbo-two", 1
        alias["recipe"], alias["recipe_note"] = "Turbo", ""
        real = os.path.realpath(tool["path"])
        with unittest.mock.patch.object(
            cli_tools.os.path, "realpath", lambda path: real if "turbo" in path else path
        ):
            (survivor,) = cli_tools.collapse_aliases([tool, alias])
        self.assertEqual(survivor["name"], "turbo")
        self.assertEqual(survivor["recipe"], "", "an alias restored a withheld recipe")

    def test_a_tool_inside_a_bundle_munkis_catalog_declares_is_munkis(self) -> None:
        # swiftDialog's shape: the catalog declares the bundle, the tool's link is elsewhere.
        managed = self.index(set())
        managed["mapped_paths"] = {os.path.join(self.prefix, "lib", "Turbo.app")}
        (tool,) = self.inventory(managed)
        self.assertEqual((tool["owner"], tool["recipe"]), (cli_tools.OWNER_MUNKI, ""))
        self.assertEqual(self.spawned, [])

    def test_the_answer_is_kept_until_a_package_changes(self) -> None:
        support = os.path.join(self.root, "cache")
        os.makedirs(support)
        managed = self.index({TURBO_PACKAGE})
        real = os.path.realpath(os.path.join(self.bin, "turbo"))
        with unittest.mock.patch.object(dtcommon, "run", self.pkgutil):
            first = cli_tools.munki_package_owners({real}, managed, support)
            second = cli_tools.munki_package_owners({real}, managed, support)
        self.assertEqual(first, second)
        self.assertEqual(first, {real: TURBO_PACKAGE})
        self.assertEqual(len(self.spawned), 1, "the second answer came from the cache")
        # A receipt added moves the token, and the question is asked again.
        self.receipt(OTHER_PACKAGE, os.path.join(self.root, "elsewhere"))
        with unittest.mock.patch.object(dtcommon, "run", self.pkgutil):
            cli_tools.munki_package_owners({real}, managed, support)
        self.assertEqual(len(self.spawned), 2)


if __name__ == "__main__":
    unittest.main()


class EnforcedPackageApps(unittest.TestCase):
    """Turbo 0.32.0 moved `Turbo.app` into `/Applications`, still only under the receipt."""

    def installed(self) -> Dict[str, Any]:
        # A dict comprehension building three scanned bundles; only Mapped is in munki's index.
        return {
            name: {"version": "1", "bundle_id": "com.example." + name, "path": path}
            for name, path in (
                ("Turbo", "/Applications/Turbo.app"),
                ("Mapped", "/Applications/Mapped.app"),
                ("Mine", "/Applications/Mine.app"),
            )
        }

    def test_an_app_an_enforced_package_installed_is_munkis(self) -> None:
        managed = typed_fixtures.managed_index(mapped_paths={"/Applications/Mapped.app"})
        asked: List[Set[str]] = []

        def owners(paths: Set[str], index: Any, support_dir: str) -> Dict[str, str]:
            asked.append(paths)
            return {"/Applications/Turbo.app": TURBO_PACKAGE}

        with (
            unittest.mock.patch.object(os.path, "realpath", lambda path: path),
            unittest.mock.patch.object(cli_tools, "munki_package_owners", owners),
        ):
            named = checks_autopkg.map_enforced_package_apps(managed, self.installed(), "")
        self.assertEqual(named, ["Turbo"])
        self.assertEqual(asked, [{"/Applications/Turbo.app", "/Applications/Mine.app"}])
        self.assertTrue(munki_managed.is_managed(managed, "Turbo", "/Applications/Turbo.app"))
        self.assertFalse(munki_managed.is_managed(managed, "Mine", "/Applications/Mine.app"))

    def test_unknown_owners_exempt_nothing(self) -> None:
        managed = typed_fixtures.managed_index()
        with unittest.mock.patch.object(cli_tools, "munki_package_owners", return_value={}):
            named = checks_autopkg.map_enforced_package_apps(managed, self.installed(), "")
        self.assertEqual((named, managed["mapped_paths"]), ([], set()))
