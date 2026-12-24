"""Who a CLI tool belongs to, which recipe it reaches, and the launchers that reach nothing.

Four rules, each from a tool on one Mac: `falconctl` lives in a munki-managed app and is munki's;
`git` was installed by a package a recipe names, and that recipe wins over the name; the
`tailscale` wrapper runs an app that was deleted and is no tool at all; and a recipe check curl
refused on an untrusted chain says so. A fifth reports the PATH entries a shell profile repeats.
Every file is a fixture under a temporary directory and every host read is stubbed.
"""

import contextlib
import json
import os
import plistlib
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, ContextManager, Dict, List, Optional

import checks_autopkg
import cli_tools
import download_versions
import pkg_receipts
import recheck_scenes
import resolutions
import typed_fixtures

# Captured from the TailScale.download check's receipt on 2026-12-03: curl's line sits below a
# progress meter, so the first line names nothing.
TLS_RECIPE_ERROR = (
    "Error in com.github.apizz.download.TailScale: Processor: URLTextSearcher: Error:   % Total"
    "    % Received % Xferd  Average Speed   Time    Time     Time  Current\n"
    "                                 Dload  Upload   Total   Spent    Left  Speed\n\n"
    "  0     0    0     0    0     0      0      0 --:--:-- --:--:-- --:--:--     0\n"
    "curl: (60) SSL certificate problem: self signed certificate in certificate chain\n"
    "More details here: https://curl.se/docs/sslcerts.html\n"
)
APPLE_GIT_PACKAGE = "com.github.arubdesu.apple-git"


def executable(path: str, content: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path


def option(shortname: str) -> Dict[str, Any]:
    return {"shortname": shortname, "repo_configured": True, "repo": "fixture-recipes"}


def publish_inventory(root: str, orphans: List[Dict[str, str]], duplicates: List[Any]) -> str:
    """A cli-tools.json with no tools, only the two listings; returns the status path."""
    support = os.path.join(root, "support")
    os.makedirs(support, exist_ok=True)
    with open(os.path.join(support, cli_tools.INVENTORY_FILENAME), "w") as handle:
        json.dump(
            {
                "schema": cli_tools.INVENTORY_SCHEMA,
                "tools": [],
                "orphans": orphans,
                "search_path_duplicates": duplicates,
            },
            handle,
        )
    return os.path.join(support, "status.json")


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-launchers-owner-")
        self.addCleanup(shutil.rmtree, self.root)
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)

    def inventory(
        self,
        named: List[str],
        lookup: Optional[Dict[str, Any]] = None,
        app_owners: Optional[Dict[str, str]] = None,
        families: Optional[Dict[str, cli_tools.ReceiptFamily]] = None,
        search_path: Optional[List[str]] = None,
        receipt: Optional[Dict[str, str]] = None,
        shell_entries: Optional[List[str]] = None,
    ) -> List[cli_tools.CliTool]:
        """`cli_tools.inventory` with the reads that touch the host stubbed.

        `receipt` is {path: package id}; a path named there reads as a pkg receipt's version.
        `shell_entries` is what the login shell answers, in place of a configured search path.
        """
        receipts = receipt or {}

        def without_executing(path: str, reader: Any = None) -> Any:
            if path in receipts:
                reader(path)
                return "1.0", cli_tools.binary_version.SOURCE_RECEIPT, ""
            return "1.0", cli_tools.binary_version.SOURCE_BUNDLE, ""

        def cached_reader(support_dir: str) -> Any:
            del support_dir
            return (lambda path: "1.0", lambda: None, lambda path: receipts.get(path, ""))

        config: Dict[str, Any] = {"autopkg": {"cli_tools": named, "cli_discovery": False}}
        if shell_entries is None:
            config["autopkg"]["cli_search_path"] = search_path or [self.bin]
        stubs: List[ContextManager[Any]] = [
            unittest.mock.patch.object(cli_tools, "buildinfo_only", without_executing),
            unittest.mock.patch.object(cli_tools, "read_version", without_executing),
            unittest.mock.patch.object(cli_tools, "cached_receipt_reader", cached_reader),
            unittest.mock.patch.object(cli_tools, "signing_for", return_value=({}, {})),
            unittest.mock.patch.object(cli_tools, "resolve_unknown_versions"),
            unittest.mock.patch.object(cli_tools, "os_bundled_copy", return_value=""),
            unittest.mock.patch.object(
                cli_tools, "shell_path_entries", return_value=(shell_entries or [], "")
            ),
        ]
        with contextlib.ExitStack() as stack:
            for stub in stubs:
                stack.enter_context(stub)
            return cli_tools.inventory(config, lookup or {}, None, app_owners, families)


class AToolTakesItsAppsOwner(Fixture):
    def falconctl(self) -> str:
        script = executable(
            os.path.join(self.root, "Falcon.app", "Contents", "Resources", "falconctl"),
            '#!/bin/bash\ncd "$(dirname "$0")"\n../MacOS/Falcon --ctl "$@"\n',
        )
        link = os.path.join(self.bin, "falconctl")
        os.symlink(script, link)
        return link

    def test_a_tool_inside_a_munki_managed_app_is_munkis_and_asks_nothing(self) -> None:
        self.falconctl()
        bundle = os.path.realpath(os.path.join(self.root, "Falcon.app"))
        (tool,) = self.inventory(
            ["falconctl"],
            lookup={"crowdstrikefalcon": {"download": [option("CrowdStrike Falcon")]}},
            app_owners={bundle: "munki_managed"},
        )
        self.assertEqual(tool["owner"], "munki_managed")
        self.assertEqual((tool["recipe"], tool["installable_types"]), ("", []))
        self.assertIn("Falcon.app", tool["recipe_note"])
        self.assertIn("munki", tool["recipe_note"])
        self.assertEqual(cli_tools.download_check_argv(tool, "/x/autopkg", ""), [])

    def test_without_an_owner_the_same_tool_reaches_its_recipe(self) -> None:
        self.falconctl()
        (tool,) = self.inventory(
            ["falconctl"],
            lookup={"crowdstrikefalcon": {"download": [option("CrowdStrike Falcon")]}},
        )
        self.assertEqual((tool["owner"], tool["recipe_match"]), ("", cli_tools.MATCH_ALIAS))

    def test_a_tool_inside_a_recipe_judged_app_keeps_that_apps_recipe(self) -> None:
        ksdiff = executable(
            os.path.join(self.root, "Kaleidoscope.app", "Contents", "Resources", "bin", "ksdiff"),
            "binary",
        )
        os.symlink(ksdiff, os.path.join(self.bin, "ksdiff"))
        bundle = os.path.realpath(os.path.join(self.root, "Kaleidoscope.app"))
        option_entry = option("Kaleidoscope")
        (tool,) = self.inventory(
            ["ksdiff"],
            lookup={"kaleidoscope": {"download": [option_entry], "install": [option_entry]}},
            # `ready` is autopkg's own state, so it names no other owner.
            app_owners={bundle: checks_autopkg.STATE_READY},
        )
        self.assertEqual(tool["owner"], "")
        self.assertEqual((tool["recipe"], tool["installable_types"]), ("Kaleidoscope", ["install"]))

    def test_every_state_light_3_calls_covered_elsewhere_has_an_owner_note(self) -> None:
        self.assertEqual(set(cli_tools.OWNER_NOTES), set(checks_autopkg.COVERED_ELSEWHERE_STATES))


class TheReceiptsRecipeOutranksTheName(Fixture):
    def family(self, with_download: bool = True) -> cli_tools.ReceiptFamily:
        types: Dict[str, List[Any]] = {"install": [option("AppleGit")], "pkg": [option("AppleGit")]}
        if with_download:
            types["download"] = [option("AppleCLTools")]
        return {"types": types, "key": "applecltools", "evidence": "/r/AppleGit.pkg.recipe"}

    def git(self) -> cli_tools.CliTool:
        tool = typed_fixtures.cli_tool(name="git", path="/usr/local/bin/git", version="27.2")
        git_option = option("Git")
        cli_tools.annotate_recipe(
            tool, {"git": {"download": [git_option], "install": [git_option]}}
        )
        self.assertEqual((tool["recipe"], tool["recipe_match"]), ("Git", cli_tools.MATCH_NAME))
        tool["receipt_package"] = APPLE_GIT_PACKAGE
        return tool

    def test_a_recipe_naming_the_receipts_package_wins(self) -> None:
        tool = self.git()
        cli_tools.prefer_receipt_families([tool], {APPLE_GIT_PACKAGE: self.family()})
        self.assertEqual(
            (tool["recipe"], tool["install_recipe"], tool["recipe_match"]),
            ("AppleCLTools", "AppleGit", cli_tools.MATCH_RECEIPT_PACKAGE),
        )
        self.assertEqual(tool["recipe_note"], "")

    def test_a_family_with_no_download_is_unknown_rather_than_the_names_recipe(self) -> None:
        tool = self.git()
        cli_tools.prefer_receipt_families([tool], {APPLE_GIT_PACKAGE: self.family(False)})
        self.assertEqual(tool["recipe"], "")
        self.assertEqual(tool["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertEqual(
            tool["upstream_unread"], "its recipe family has no download that states a version"
        )
        self.assertEqual(cli_tools.download_check_argv(tool, "/x/autopkg", ""), [])

    def test_an_owned_tool_keeps_its_owner(self) -> None:
        tool = self.git()
        tool["owner"] = "munki_managed"
        cli_tools.prefer_receipt_families([tool], {APPLE_GIT_PACKAGE: self.family()})
        self.assertEqual(tool["recipe"], "Git")

    def test_the_inventory_records_the_receipt_package_and_applies_the_family(self) -> None:
        path = executable(os.path.join(self.bin, "git"), "binary")
        git_option = option("Git")
        (tool,) = self.inventory(
            ["git"],
            lookup={"git": {"download": [git_option], "install": [git_option]}},
            families={APPLE_GIT_PACKAGE: self.family()},
            receipt={path: APPLE_GIT_PACKAGE},
        )
        self.assertEqual(tool["receipt_package"], APPLE_GIT_PACKAGE)
        self.assertEqual(tool["recipe"], "AppleCLTools")

    def test_the_family_is_reached_through_the_naming_recipes_parent(self) -> None:
        recipe = os.path.join(self.root, "AppleGit.pkg.recipe")
        with open(recipe, "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": "com.github.example.pkg.AppleGit",
                    "ParentRecipe": "com.github.example.download.AppleCLTools",
                },
                handle,
            )
        index = {
            "identifiers": {"com.github.example.download.AppleCLTools": {"name": "AppleCLTools"}}
        }
        lookup: Dict[str, Any] = {
            "applegit": {"pkg": [option("AppleGit")]},
            "applecltools": {
                "download": [option("AppleCLTools")],
                "install": [option("AppleGit")],
            },
        }
        families = pkg_receipts.receipt_families({APPLE_GIT_PACKAGE: [recipe]}, lookup, index)
        self.assertEqual(families[APPLE_GIT_PACKAGE]["key"], "applecltools")
        self.assertEqual(families[APPLE_GIT_PACKAGE]["evidence"], recipe)


class OrphanedLaunchers(Fixture):
    def test_a_link_to_a_link_to_nothing_is_dangling_through_the_chain(self) -> None:
        second = os.path.join(self.root, "second")
        os.symlink(os.path.join(self.root, "Gone.app", "tool"), second)
        first = os.path.join(self.bin, "tool")
        os.symlink(second, first)
        # One hop reaches `second`, which exists as a link: only following the chain says no.
        self.assertTrue(os.path.lexists(os.readlink(first)))
        self.assertEqual(cli_tools.orphan_verdict(first)[0], cli_tools.ORPHAN_DANGLING_LINK)

    def test_a_link_chain_that_resolves_is_not_an_orphan(self) -> None:
        target = executable(os.path.join(self.root, "real"), "binary")
        second = os.path.join(self.root, "second")
        os.symlink(target, second)
        os.symlink(second, os.path.join(self.bin, "tool"))
        self.assertEqual(cli_tools.orphan_verdict(os.path.join(self.bin, "tool")), ("", ""))

    def test_a_wrapper_running_a_deleted_app_is_an_orphan(self) -> None:
        missing = os.path.join(self.root, "Tailscale.app", "Contents", "MacOS", "tailscale")
        wrapper = executable(
            os.path.join(self.bin, "tailscale"), '#!/bin/sh\n{} "$@"\n'.format(missing)
        )
        self.assertEqual(
            cli_tools.orphan_verdict(wrapper), (cli_tools.ORPHAN_MISSING_TARGET, missing)
        )

    def test_a_wrapper_whose_target_exists_is_not_an_orphan(self) -> None:
        target = executable(os.path.join(self.root, "apple-git", "bin", "git"), "binary")
        wrapper = executable(
            os.path.join(self.bin, "git"), '#!/bin/sh\nexec {} "$@"\n'.format(target)
        )
        self.assertEqual(cli_tools.wrapper_target(wrapper), (target, True))
        self.assertEqual(cli_tools.orphan_verdict(wrapper), ("", ""))

    def test_an_env_shebang_still_reads_as_a_wrapper(self) -> None:
        missing = os.path.join(self.root, "gone")
        wrapper = executable(
            os.path.join(self.bin, "tool"),
            "#!/usr/bin/env bash\n# launcher\nexec {}\n".format(missing),
        )
        self.assertEqual(cli_tools.orphan_verdict(wrapper)[0], cli_tools.ORPHAN_MISSING_TARGET)

    def test_a_script_that_does_more_than_one_thing_is_no_wrapper(self) -> None:
        missing = os.path.join(self.root, "gone")
        for body in (
            "cd /tmp\nexec {}\n",
            "{} && echo done\n",
            "{} 2>/dev/null\n",
            "$(dirname $0)/{}\n",
        ):
            wrapper = executable(
                os.path.join(self.bin, "tool"), "#!/bin/sh\n" + body.format(missing)
            )
            self.assertEqual(cli_tools.orphan_verdict(wrapper), ("", ""), body)

    def test_a_large_file_or_another_interpreter_is_no_wrapper(self) -> None:
        missing = os.path.join(self.root, "gone")
        large = executable(
            os.path.join(self.bin, "large"),
            "#!/bin/sh\n{}\n".format(missing) + "#" * cli_tools.WRAPPER_READ_LIMIT,
        )
        python = executable(
            os.path.join(self.bin, "python"), "#!/usr/bin/python3\n{}\n".format(missing)
        )
        self.assertEqual(cli_tools.orphan_verdict(large), ("", ""))
        self.assertEqual(cli_tools.orphan_verdict(python), ("", ""))

    def test_a_script_that_will_not_read_is_unread_not_an_orphan(self) -> None:
        wrapper = executable(os.path.join(self.bin, "tool"), "#!/bin/sh\n/gone\n")
        os.chmod(wrapper, stat.S_IXUSR)
        self.addCleanup(os.chmod, wrapper, stat.S_IRWXU)
        self.assertEqual(cli_tools.orphan_verdict(wrapper)[0], cli_tools.ORPHAN_UNREAD)
        orphans, unread = cli_tools.orphans_on([self.bin])
        self.assertEqual((orphans, unread), ([], [wrapper]))

    def test_an_orphan_is_never_a_tool_or_another_tools_copy(self) -> None:
        missing = os.path.join(self.root, "Tailscale.app", "Contents", "MacOS", "tailscale")
        later = os.path.join(self.root, "later")
        wrapper = executable(
            os.path.join(later, "tailscale"), '#!/bin/sh\n{} "$@"\n'.format(missing)
        )
        working = executable(os.path.join(self.bin, "tailscale"), "binary")
        tailscale = option("TailScale")
        lookup = {"tailscale": {"download": [tailscale]}}
        (tool,) = self.inventory(["tailscale"], lookup=lookup, search_path=[self.bin, later])
        self.assertEqual((tool["path"], tool["other_copies"]), (working, []))
        self.assertEqual([orphan["path"] for orphan in cli_tools.found_orphans()], [wrapper])
        # First on the path, the wrapper is what the shell runs: no tool, no recipe, no ask.
        self.assertEqual(self.inventory(["tailscale"], lookup=lookup, search_path=[later]), [])


class TheOrphanRow(Fixture):
    def publish(self, orphans: List[Dict[str, str]]) -> str:
        return publish_inventory(self.root, orphans, [])

    def orphan(self, directory: str) -> Dict[str, str]:
        path = executable(os.path.join(directory, "tailscale"), "#!/bin/sh\n/gone/tailscale\n")
        return {"path": path, "kind": cli_tools.ORPHAN_MISSING_TARGET, "target": "/gone/tailscale"}

    def rows(self, status_path: str, **keywords: Any) -> List[Any]:
        with recheck_scenes.Scene(os.path.join(self.root, "scene")).isolated():
            return resolutions.resolve_cli_tools(status_path, **keywords)

    def test_an_orphan_is_a_non_blocking_row_handing_over_its_rm(self) -> None:
        orphan = self.orphan(self.bin)
        (row,) = self.rows(self.publish([orphan]))
        self.assertEqual((row["category"], row["blocks_light"]), ("cli-tools", False))
        self.assertEqual(row["walkthrough"], "remove-orphaned-launchers")
        self.assertEqual(
            row["items"][0]["command"], "rm " + resolutions.shell_argument(orphan["path"])
        )
        self.assertFalse(row["privileged"])

    def test_a_launcher_in_a_directory_you_cannot_write_needs_sudo(self) -> None:
        locked = os.path.join(self.root, "locked")
        os.makedirs(locked)
        orphan = self.orphan(locked)
        os.chmod(locked, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(os.chmod, locked, stat.S_IRWXU)
        (row,) = self.rows(self.publish([orphan]))
        self.assertEqual(
            row["items"][0]["command"], "sudo rm " + resolutions.shell_argument(orphan["path"])
        )
        self.assertTrue(row["privileged"])

    def test_a_path_with_a_space_is_quoted(self) -> None:
        orphan = self.orphan(os.path.join(self.root, "Some Dir"))
        (row,) = self.rows(self.publish([orphan]))
        self.assertEqual(row["items"][0]["command"], "rm '{}'".format(orphan["path"]))

    def test_a_recheck_clears_a_launcher_that_is_gone(self) -> None:
        orphan = self.orphan(self.bin)
        status_path = self.publish([orphan])
        os.unlink(orphan["path"])
        unmeasured: Dict[str, str] = {}
        self.assertEqual(self.rows(status_path, refresh_versions=True, unmeasured=unmeasured), [])
        self.assertEqual(unmeasured, {})

    def test_a_recheck_clears_a_launcher_whose_target_came_back(self) -> None:
        target = executable(os.path.join(self.root, "back"), "binary")
        orphan = self.orphan(self.bin)
        executable(orphan["path"], "#!/bin/sh\n{}\n".format(target))
        self.assertEqual(self.rows(self.publish([orphan]), refresh_versions=True), [])

    def test_a_recheck_that_cannot_read_the_launcher_does_not_clear_it(self) -> None:
        orphan = self.orphan(self.bin)
        status_path = self.publish([orphan])
        os.chmod(orphan["path"], stat.S_IXUSR)
        self.addCleanup(os.chmod, orphan["path"], stat.S_IRWXU)
        with recheck_scenes.Scene(os.path.join(self.root, "scene")).isolated():
            rows, unmeasured = resolutions.rechecked_from_disk("cli-tools", {}, status_path, "")
        self.assertEqual(len(rows), 1)
        self.assertEqual(unmeasured, {orphan["path"]: "launcher unreadable"})


class ARecipeCheckCurlRefused(unittest.TestCase):
    def test_the_untrusted_chain_is_named_below_the_progress_meter(self) -> None:
        reason = download_versions.untrusted_chain(TLS_RECIPE_ERROR)
        self.assertTrue(reason.startswith(download_versions.UNTRUSTED_CHAIN_REASON), reason)
        self.assertIn("self signed certificate in certificate chain", reason)

    def test_another_failure_is_not_called_tls(self) -> None:
        self.assertEqual(download_versions.untrusted_chain("curl: (22) 404 Not Found"), "")

    def test_a_cli_check_that_failed_before_downloading_says_why(self) -> None:
        directory = tempfile.mkdtemp(prefix="dt-tls-receipt-")
        self.addCleanup(shutil.rmtree, directory)
        receipt = os.path.join(directory, "TailScale-receipt.plist")
        with open(receipt, "wb") as handle:
            plistlib.dump([{"Recipe input": {}}, {"RecipeError": TLS_RECIPE_ERROR}], handle)
        _, download, unread = download_versions.offer_in_receipt(receipt)
        self.assertEqual(download, "")
        self.assertIn(download_versions.UNTRUSTED_CHAIN_REASON, unread)

    def test_an_app_check_failure_keeps_the_reason_past_the_clip(self) -> None:
        self.assertGreater(
            TLS_RECIPE_ERROR.index("curl: (60)"), checks_autopkg.FAILURE_CLIP, "the trap"
        )
        self.assertIn(
            download_versions.UNTRUSTED_CHAIN_REASON, checks_autopkg.clip_failure(TLS_RECIPE_ERROR)
        )


class ToolsOnePackageInstallsShareOneAsk(unittest.TestCase):
    def test_one_invocation_and_package_is_asked_once_and_answers_every_tool(self) -> None:
        asked: List[List[str]] = []

        def runner(argv: List[str], timeout: int) -> Any:
            del timeout
            asked.append(argv)
            return 0, "{'version': '27.2'}", ""

        tools = [
            typed_fixtures.cli_tool(
                name=name,
                version="27.2",
                recipe="AppleCLTools",
                recipe_types=["download"],
                receipt_package=package,
            )
            for name, package in (
                ("git", APPLE_GIT_PACKAGE),
                ("git-shell", APPLE_GIT_PACKAGE),
                ("other", "com.example.other"),
            )
        ]
        cli_tools.check_upstream(tools, "/x/autopkg", "", runner)
        self.assertEqual(len(asked), 2, "one ask per package, not per tool")
        self.assertEqual([tool["upstream_version"] for tool in tools], ["27.2"] * 3)
        self.assertEqual([tool["currency"] for tool in tools], [cli_tools.CURRENCY_CURRENT] * 3)


class RepeatedPathEntries(Fixture):
    def test_each_repeat_is_named_with_its_count_and_positions(self) -> None:
        self.assertEqual(
            cli_tools.duplicated_entries(["/a", "/b", "/a", "/c", "/b", "/a"]),
            [
                {"entry": "/a", "count": 3, "positions": [1, 3, 6]},
                {"entry": "/b", "count": 2, "positions": [2, 5]},
            ],
        )
        self.assertEqual(cli_tools.duplicated_entries(["/a", "/b"]), [])

    def test_the_inventory_records_the_shells_repeats_and_resolves_the_first(self) -> None:
        self.inventory([], shell_entries=[self.bin, "/nowhere", self.bin])
        self.assertEqual(cli_tools.resolved_search_path(), [self.bin, "/nowhere"])
        self.assertEqual(
            cli_tools.search_path_duplicates(),
            [{"entry": self.bin, "count": 2, "positions": [1, 3]}],
        )

    def test_a_configured_search_path_reports_no_repeats(self) -> None:
        self.inventory([], search_path=[self.bin, self.bin])
        self.assertEqual(cli_tools.search_path_duplicates(), [])

    def test_the_row_offers_no_command_and_a_recheck_does_not_clear_it(self) -> None:
        duplicates = [{"entry": "/opt/local/bin", "count": 2, "positions": [1, 19]}]
        status_path = publish_inventory(self.root, [], duplicates)
        with recheck_scenes.Scene(os.path.join(self.root, "scene")).isolated():
            (row,) = resolutions.resolve_cli_tools(status_path)
            rechecked = resolutions.prune_vanished_items(
                resolutions.resolve_cli_tools(status_path, refresh_versions=True)
            )
        self.assertEqual((row["command"], row["blocks_light"]), ("", False))
        self.assertEqual([entry["command"] for entry in row["items"]], [""])
        self.assertIn("/opt/local/bin listed 2 times (positions 1, 19)", row["items"][0]["name"])
        # /opt/local/bin is absent here and on the Mac this was measured on; an item path would
        # have let the prune read it as removed.
        self.assertEqual(len(rechecked), 1)


if __name__ == "__main__":
    unittest.main()
