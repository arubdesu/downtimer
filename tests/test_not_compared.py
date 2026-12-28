"""The CLI tools roll-up behind the Resolutions window's dimmed "N CLI tools not compared" heading.

Every tool is a dict shaped as `cli-tools.json` publishes it, and every file it names is a fixture
under a temp directory resolved through its symlinks: a compiled binary is four bytes of Mach-O
magic, a script starts with `#!`, and a git work tree is a directory holding `.git`.
"""

import os
import re
import tempfile
import unittest
from typing import Any, Dict, List

import artifacts
import cli_tools
import coverage_report
import not_compared
import pkg_receipts
import resolutions
from resolution_model import Verification

MACHO = bytes.fromhex("cffaedfe") + b"\x00" * 12
SCRIPT = b"#!/bin/sh\necho hi\n"


def tool(name: str, path: str, **fields: Any) -> Dict[str, Any]:
    """An inventory entry with nothing known, then `fields`."""
    entry: Dict[str, Any] = {
        "name": name,
        "path": path,
        "version": "",
        "currency": "",
        "owner": "",
        "signing": "unsigned",
        "recipe": "",
        "recipe_available": False,
        "recipe_note": "",
        "upstream_version": "",
        "upstream_unread": "",
        "upstream_refused": "",
    }
    entry.update(fields)
    return entry


class RollupFromFixtures(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="not-compared-")
        self.addCleanup(scratch.cleanup)
        self.root = os.path.realpath(scratch.name)

    def write(self, relative: str, content: bytes) -> str:
        path = os.path.join(self.root, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(content)
        return path

    def machine(self) -> List[Dict[str, Any]]:
        """One tool for every place a tool can go, plus a compared one."""
        binary = self.write("home/.local/bin/ruff", MACHO)
        os.makedirs(os.path.join(self.root, "home/src/tools/.git"))
        return [
            tool("gh", self.write("bin/gh", MACHO), currency="current", version="2.1"),
            tool("ruff", binary),
            tool("loose", self.write("home/bin/loose", SCRIPT)),
            tool("kept", self.write("home/src/tools/kept", SCRIPT)),
            tool("bundled", self.write("Applications/Thing.app/Contents/bundled", SCRIPT)),
            tool("jq", "/usr/bin/jq", signing=cli_tools.SIGNING_APPLE_OS),
            tool("claude", self.write("bin/claude", MACHO), owner=cli_tools.OWNER_MUNKI),
            tool("gpg", self.write("bin/gpg", MACHO), upstream_version="2.5", recipe="gpg"),
            tool(
                "aws",
                self.write("bin/aws", MACHO),
                recipe="AWSCLI",
                recipe_available=True,
                upstream_unread="the package states no version",
            ),
            tool(
                "ffmpeg",
                self.write("bin/ffmpeg", MACHO),
                recipe="ffmpeg",
                recipe_note="repo not added: someone-recipes",
            ),
            tool("odd", self.write("bin/odd", MACHO), version="r12", upstream_version="2024-01"),
        ]

    def test_every_tool_lands_in_exactly_one_place(self) -> None:
        # The roll-up rule: compared, a group (excluded included) and out of scope add up to the
        # inventory, so no member is ever dropped by being rolled up.
        tools = self.machine()
        rolled = not_compared.rollup(tools, {})
        assert rolled is not None
        grouped = sum(group["count"] for group in rolled["groups"])
        self.assertEqual(rolled["compared"] + grouped + rolled["out_of_scope"], len(tools))
        # A list comprehension of every listed path; each tool is listed once at most.
        listed = [entry["path"] for group in rolled["groups"] for entry in group["items"]]
        self.assertEqual(len(listed), len(set(listed)))
        self.assertEqual(len(listed), grouped)

    def test_each_tool_is_grouped_by_why_it_was_not_compared(self) -> None:
        rolled = not_compared.rollup(self.machine(), {})
        assert rolled is not None
        # A dict comprehension of each group's reason and its tool names.
        names = {
            group["reason"]: sorted(entry["name"].split(" ")[0] for entry in group["items"])
            for group in rolled["groups"]
        }
        self.assertEqual(
            names,
            {
                not_compared.REASON_NO_RECIPE: ["bundled", "kept", "ruff"],
                not_compared.REASON_REPO_NOT_ADDED: ["ffmpeg"],
                not_compared.REASON_VERSION_UNREADABLE: ["gpg"],
                not_compared.REASON_RECIPE_NO_VERSION: ["aws"],
                not_compared.REASON_VERSIONS_UNMATCHED: ["odd"],
                not_compared.REASON_KEPT_ELSEWHERE: ["claude"],
                not_compared.REASON_APPLE: ["jq"],
            },
        )
        self.assertEqual(rolled["compared"], 1)
        self.assertEqual(rolled["out_of_scope"], 1)

    def test_an_unsigned_compiled_binary_in_home_stays_counted(self) -> None:
        ruff = tool("ruff", self.write("home/.local/bin/ruff", MACHO))
        self.assertFalse(not_compared.is_untracked_script(ruff))
        self.assertEqual(not_compared.classify(ruff), not_compared.REASON_NO_RECIPE)

    def test_a_script_outside_git_and_any_app_is_out_of_scope(self) -> None:
        loose = tool("loose", self.write("home/bin/loose", SCRIPT))
        self.assertTrue(not_compared.is_untracked_script(loose))
        self.assertEqual(not_compared.classify(loose), "out_of_scope")

    def test_a_link_to_a_script_in_a_git_work_tree_stays_counted(self) -> None:
        os.makedirs(os.path.join(self.root, "src/tools/.git"))
        target = self.write("src/tools/kept", SCRIPT)
        os.makedirs(os.path.join(self.root, "bin"))
        link = os.path.join(self.root, "bin/kept")
        os.symlink(target, link)
        self.assertFalse(not_compared.is_untracked_script(tool("kept", link)))

    def test_a_worktree_marker_file_counts_as_a_git_work_tree(self) -> None:
        self.write("worktree/.git", b"gitdir: /elsewhere\n")
        script = tool("kept", self.write("worktree/bin/kept", SCRIPT))
        self.assertFalse(not_compared.is_untracked_script(script))

    def test_a_script_inside_an_app_or_matched_to_a_recipe_stays_counted(self) -> None:
        inside = tool("zenmap", self.write("Applications/zenmap.app/Contents/bin/zenmap", SCRIPT))
        matched = tool("munkipkg", self.write("bin/munkipkg", SCRIPT), recipe="munkipkg")
        self.assertFalse(not_compared.is_untracked_script(inside))
        self.assertFalse(not_compared.is_untracked_script(matched))

    def test_an_unreadable_file_stays_counted(self) -> None:
        # Unknown is not out of scope: a file that could not be read is never dropped.
        missing = tool("gone", os.path.join(self.root, "bin/gone"))
        self.assertFalse(not_compared.is_untracked_script(missing))
        self.assertEqual(not_compared.classify(missing), not_compared.REASON_NO_RECIPE)

    def test_apple_copies_are_one_excluded_group_and_not_counted(self) -> None:
        tools = [
            tool("jq", "/usr/bin/jq", signing=cli_tools.SIGNING_APPLE_OS),
            tool("ggrep", "/usr/local/bin/ggrep", currency=cli_tools.CURRENCY_OS_OWNED),
            tool("ruff", self.write("bin/ruff", MACHO)),
        ]
        rolled = not_compared.rollup(tools, {})
        assert rolled is not None
        apple = [group for group in rolled["groups"] if group["excluded"]]
        self.assertEqual([group["reason"] for group in apple], [not_compared.REASON_APPLE])
        self.assertEqual(apple[0]["count"], 2)
        self.assertEqual(rolled["count"], 1)
        self.assertEqual(rolled["title"], "1 CLI tool not compared")
        self.assertIn("2 of Apple's own are excluded, not a gap", rolled["detail"])

    def test_nothing_to_roll_up_when_every_tool_in_scope_was_compared(self) -> None:
        tools = [
            tool("gh", self.write("bin/gh", MACHO), currency="current"),
            tool("jq", "/usr/bin/jq", signing=cli_tools.SIGNING_APPLE_OS),
            tool("loose", self.write("home/bin/loose", SCRIPT)),
        ]
        self.assertIsNone(not_compared.rollup(tools, {}))

    def test_the_unreadable_version_remedy_names_the_setting_and_what_it_runs(self) -> None:
        tools = [tool("gpg", self.write("bin/gpg", MACHO), upstream_version="2.5", recipe="gpg")]
        for config, phrase in (
            ({}, "Turn on the AutopkgCliExecuteVersionFlag setting"),
            ({"autopkg": {"cli_execute_version_flag": True}}, "AutopkgCliExecuteVersionFlag is on"),
        ):
            rolled = not_compared.rollup(tools, config)
            assert rolled is not None
            self.assertIn(phrase, rolled["groups"][0]["remedy"])

    def test_the_detail_points_at_the_follow_up_list_and_its_command(self) -> None:
        rolled = not_compared.rollup([tool("ruff", self.write("bin/ruff", MACHO))], {})
        assert rolled is not None
        self.assertIn(not_compared.FOLLOW_UP_DOCUMENT, rolled["detail"])
        self.assertIn(not_compared.FOLLOW_UP_COMMAND, rolled["detail"])
        # The command and the document are the ones coverage_report itself names.
        self.assertEqual(not_compared.FOLLOW_UP_DOCUMENT, coverage_report.COVERAGE_DOC_DEFAULT)
        self.assertIn(not_compared.FOLLOW_UP_COMMAND, coverage_report.wrap_generated("next", "x"))
        self.assertTrue(rolled["detail"].startswith("0 of 1 CLI tool on the search path"))


class RollupInTheReport(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="not-compared-report-")
        self.addCleanup(scratch.cleanup)
        self.support = os.path.realpath(scratch.name)
        self.status_path = os.path.join(self.support, "status.json")

    def test_the_report_has_the_heading_only_when_the_inventory_was_written(self) -> None:
        self.assertEqual(resolutions.build_not_compared(self.status_path, {}), [])
        binary = os.path.join(self.support, "ruff")
        with open(binary, "wb") as handle:
            handle.write(MACHO)
        inventory = os.path.join(self.support, resolutions.CLI_TOOLS_FILENAME)
        error = artifacts.publish(
            inventory, cli_tools.INVENTORY_SCHEMA, {"tools": [tool("ruff", binary)]}
        )
        self.assertEqual(error, "")
        built = resolutions.build_not_compared(self.status_path, {})
        self.assertEqual([entry["category"] for entry in built], ["cli-tools"])
        self.assertEqual(built[0]["light"], "thirdparty")

    def publish_osquery(self, disposition: str, currency: str) -> str:
        """The clean-Mac case of 2026-12-28: `osqueryi` has no recipe, and the package that
        installed it is the one the receipt check compared. Returns the tool's path."""
        osqueryi = os.path.join(self.support, "osqueryi")
        ruff = os.path.join(self.support, "ruff")
        for path in (osqueryi, ruff):
            with open(path, "wb") as handle:
                handle.write(MACHO)
        tools = [tool("osqueryi", osqueryi, version="5.24.1"), tool("ruff", ruff)]
        inventory = os.path.join(self.support, resolutions.CLI_TOOLS_FILENAME)
        self.assertEqual(
            artifacts.publish(inventory, cli_tools.INVENTORY_SCHEMA, {"tools": tools}), ""
        )
        record = pkg_receipts.new_record(
            {
                "package_id": "io.osquery.agent",
                "version": "5.24.1",
                "location": "/",
                "install_epoch": 0,
                "receipt_path": "/private/var/db/receipts/io.osquery.agent.plist",
                "installer": "installer",
            }
        )
        record["disposition"] = disposition
        record["currency"] = currency
        record["tools"] = [osqueryi]
        pkg_receipts.publish(self.support, [record], pkg_receipts.SOURCE_PLISTS, "")
        return osqueryi

    def cli_confirmations(self) -> List[Verification]:
        return [
            entry
            for entry in resolutions.build_verifications(self.status_path)
            if entry["category"] == not_compared.CATEGORY
        ]

    def test_a_tool_a_current_package_installed_is_compared_and_named_with_it(self) -> None:
        osqueryi = self.publish_osquery(
            pkg_receipts.DISPOSITION_COMPARED, cli_tools.CURRENCY_CURRENT
        )
        built = resolutions.build_not_compared(self.status_path, {})
        self.assertEqual(built[0]["count"], 1, "ruff alone is not compared")
        self.assertEqual(built[0]["compared"], 1)
        self.assertIn(
            "1 of those compared was compared through the package that installed it",
            built[0]["detail"],
        )
        self.assertNotIn(
            osqueryi, [entry["path"] for group in built[0]["groups"] for entry in group["items"]]
        )
        confirmed = self.cli_confirmations()
        self.assertEqual(confirmed[0]["title"], "1 command-line tool at the newest release")
        self.assertEqual(
            confirmed[0]["items"][0]["name"],
            "osqueryi 5.24.1 — compared through its package, io.osquery.agent",
        )

    def test_a_behind_package_compares_its_tool_without_confirming_it(self) -> None:
        # The package's own finding under Packages is the comparison, so the tool is on no row.
        self.publish_osquery(pkg_receipts.DISPOSITION_COMPARED, cli_tools.CURRENCY_BEHIND)
        built = resolutions.build_not_compared(self.status_path, {})
        self.assertEqual((built[0]["count"], built[0]["compared"]), (1, 1))
        self.assertEqual(self.cli_confirmations(), [])

    def test_a_package_matched_by_name_alone_compares_nothing(self) -> None:
        # No verdict on the package, so the tool stays in its reason group.
        self.publish_osquery(pkg_receipts.DISPOSITION_NAME_ONLY, pkg_receipts.CURRENCY_NOT_COMPARED)
        built = resolutions.build_not_compared(self.status_path, {})
        self.assertEqual((built[0]["count"], built[0]["compared"]), (2, 0))
        self.assertEqual(self.cli_confirmations(), [])

    def test_a_light_switched_off_drops_its_headings(self) -> None:
        report: Dict[str, Any] = {
            not_compared.REPORT_KEY: [{"category": "git-repos"}, {"category": "cli-tools"}]
        }
        self.assertTrue(resolutions.drop_switched_off(report, {"git": {"enabled": False}}))
        self.assertEqual(report[not_compared.REPORT_KEY], [{"category": "cli-tools"}])


class SwiftDecodesTheRollup(unittest.TestCase):
    def test_every_field_the_app_decodes_is_one_the_daemon_writes(self) -> None:
        # Read from ResolutionModel.swift, so a field renamed on one side fails here rather than
        # making the whole report undecodable, which the window shows as unreadable.
        swift_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "app/Sources/Downtimer/ResolutionModel.swift",
        )
        with open(swift_path) as handle:
            text = handle.read()
        for struct, typed in (
            ("struct NotCompared:", not_compared.Rollup),
            ("struct NotComparedGroup:", not_compared.Group),
        ):
            block = text[text.index(struct) :]
            block = block[: block.index("\n}\n")]
            # A set comprehension of the struct's stored `let` names.
            fields = set(re.findall(r"^    let (\w+):", block, re.M))
            self.assertTrue(fields, struct)
            self.assertLessEqual(fields, set(typed.__annotations__), struct)


if __name__ == "__main__":
    unittest.main()
