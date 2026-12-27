"""A pkg receipt stands for a tool only when nothing says the package is somebody else's.

`/usr/local/bin/desktoppr` here belongs to an internal bootstrap package, version 7.4.1, while
desktoppr itself is 0.5: the binary is signed `com.scriptingosx.desktoppr` and the receipt is
the bootstrap package's, `com.example.pkg.bootstrap` here. Taking the receipt at its word
compared 7.4.1 with upstream 0.5 and listed the tool as current. Every file, receipt and
signature here is a fixture or a stub.
"""

import contextlib
import os
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, Callable, ContextManager, Dict, List, Optional, Tuple

import binary_version
import cli_tools
import resolutions
import typed_fixtures

WRAPPER_PACKAGE = "com.example.pkg.bootstrap"
TOOL_IDENTIFIER = "com.scriptingosx.desktoppr"


class TheReceiptTest(unittest.TestCase):
    """`receipt_refusal` refuses on a contradiction, never on an absence of evidence."""

    def test_a_package_naming_neither_the_publisher_nor_the_product_is_refused(self) -> None:
        refusal = cli_tools.receipt_refusal("7.4.1", WRAPPER_PACKAGE, TOOL_IDENTIFIER)
        self.assertIn(WRAPPER_PACKAGE, refusal)
        self.assertIn(TOOL_IDENTIFIER, refusal)

    def test_a_package_from_the_same_publisher_stands(self) -> None:
        # gofmt is signed `org.golang.gofmt` and installed by `org.golang.go`.
        self.assertEqual(
            cli_tools.receipt_refusal("go1.27.0", "org.golang.go", "org.golang.gofmt"), ""
        )

    def test_a_repackaging_that_names_the_product_stands(self) -> None:
        self.assertEqual(
            cli_tools.receipt_refusal("1.0", "com.github.autopkg.pkg.desktoppr", TOOL_IDENTIFIER),
            "",
        )

    def test_a_shared_code_host_is_not_a_shared_publisher(self) -> None:
        # `github` names thousands of authors; sharing it alone vouches for nothing.
        self.assertNotEqual(
            cli_tools.receipt_refusal("2.0", "com.github.someone.bundle", "com.github.other.tool"),
            "",
        )

    def test_an_identifier_that_names_no_publisher_refuses_nothing(self) -> None:
        # munki's tools are signed by bare name, a linker leaves `a.out`, PyInstaller a hash:
        # none of those says the package is not the tool's, and all three are true here.
        for identifier in ("iconimporter", "a.out", "dff708-aws", ""):
            with self.subTest(identifier=identifier):
                self.assertEqual(
                    cli_tools.receipt_refusal("7.4.2", "com.googlecode.munki.admin", identifier),
                    "",
                )

    def test_no_package_id_refuses_nothing(self) -> None:
        self.assertEqual(cli_tools.receipt_refusal("7.4.1", "", TOOL_IDENTIFIER), "")


class TheInventoryReadsPastAForeignReceipt(unittest.TestCase):
    """Through `inventory`, with the receipt, the signature and the recipe match stubbed."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-receipt-owner-")
        self.addCleanup(shutil.rmtree, self.root)
        self.bin = os.path.join(self.root, "bin")
        os.makedirs(self.bin)
        self.tool_path = os.path.join(self.bin, "desktoppr")
        with open(self.tool_path, "w") as handle:
            handle.write("not a Mach-O")
        os.chmod(self.tool_path, os.stat(self.tool_path).st_mode | stat.S_IXUSR)
        self.receipt_readers: List[Optional[Callable[[str], str]]] = []
        self.swept: Dict[str, Tuple[str, str]] = {}
        # Where the OS ships a copy, and each (path, runner) its version was asked with.
        self.bundled_at = ""
        self.flag_asked: List[Tuple[str, Any]] = []

    def version_from_flag(self, path: str, runner: Any = None) -> str:
        """`version_from_flag` answering 0.5, recording which runner each path was asked with."""
        self.flag_asked.append((path, runner))
        return "0.5"

    def without_executing(
        self, path: str, runner: Any = None, receipt_reader: Any = None
    ) -> Tuple[str, str, str]:
        """`read_version_without_executing` reduced to its receipt source, recording the reader."""
        del runner
        self.receipt_readers.append(receipt_reader)
        found = receipt_reader(path) if receipt_reader else ""
        return (found, binary_version.SOURCE_RECEIPT, "") if found else ("", "", "")

    def inventory(self, named: List[str], identifier: str) -> cli_tools.CliTool:
        config = {
            "status_path": os.path.join(self.root, "support", "status.json"),
            "autopkg": {"cli_tools": named, "cli_discovery": True, "cli_search_path": [self.bin]},
        }
        os.makedirs(os.path.join(self.root, "support"), exist_ok=True)
        stubs: List[ContextManager[Any]] = [
            unittest.mock.patch.object(cli_tools, "receipts_token", return_value="t"),
            unittest.mock.patch.object(
                binary_version, "receipt_for", return_value=("7.4.1", WRAPPER_PACKAGE)
            ),
            unittest.mock.patch.object(
                binary_version, "read_version_without_executing", self.without_executing
            ),
            # A named tool may reach its flag; a fake that answers proves which path ran.
            unittest.mock.patch.object(binary_version, "version_from_flag", self.version_from_flag),
            unittest.mock.patch.object(
                cli_tools,
                "signing_for",
                return_value=({self.tool_path: "JME5BW3F3R"}, {self.tool_path: identifier}),
            ),
            unittest.mock.patch.object(
                cli_tools, "receipt_versions", lambda paths, support: dict.fromkeys(paths, ("", ""))
            ),
            unittest.mock.patch.object(cli_tools, "annotate_recipe"),
            unittest.mock.patch.object(cli_tools, "other_copies_on_path", return_value=[]),
            unittest.mock.patch.object(cli_tools, "os_bundled_copy", return_value=self.bundled_at),
        ]
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for stub in stubs:
            stack.enter_context(stub)
        (tool,) = cli_tools.inventory(config)
        return tool

    def test_a_discovered_tool_drops_the_wrappers_version_and_says_why(self) -> None:
        tool = self.inventory([], TOOL_IDENTIFIER)
        self.assertEqual(tool["version"], "", "unknown, not the bootstrap package's 7.4.1")
        self.assertEqual(tool["version_source"], "")
        self.assertIn(WRAPPER_PACKAGE, tool["receipt_refused"])
        self.assertIs(self.receipt_readers[-1], cli_tools.no_receipt, "re-read without receipts")

    def test_a_named_tool_reads_on_to_its_version_flag(self) -> None:
        tool = self.inventory(["desktoppr"], TOOL_IDENTIFIER)
        self.assertEqual((tool["version"], tool["version_source"]), ("0.5", cli_tools.SOURCE_FLAG))
        self.assertIn(WRAPPER_PACKAGE, tool["receipt_refused"])

    def test_the_tools_own_package_still_answers(self) -> None:
        tool = self.inventory([], "com.example.bootstrap")
        self.assertEqual((tool["version"], tool["receipt_refused"]), ("7.4.1", ""))

    def test_the_os_copy_is_asked_its_version_through_the_daemons_runner(self) -> None:
        # `dtcommon.run`, so the flag runs in a session of its own, recorded and stopped by group,
        # not through binary_version's pid-only `subprocess.run`. Named, so it may be run.
        self.bundled_at = "/usr/bin/desktoppr"
        with self.signed_as("com.apple.desktoppr"):
            tool = self.inventory(["desktoppr"], TOOL_IDENTIFIER)
        self.assertEqual(tool["os_bundled_version"], "0.5")
        asked = [runner for path, runner in self.flag_asked if path == self.bundled_at]
        self.assertEqual(asked, [cli_tools.dtcommon.run])

    def signed_as(self, identifier: str) -> ContextManager[Any]:
        """Every `codesign -dv` answering Apple's platform signature with `identifier`."""
        return unittest.mock.patch.object(
            cli_tools,
            "read_signing_identity",
            return_value=(cli_tools.SIGNING_APPLE_OS, identifier),
        )

    def test_a_discovered_tools_os_copy_is_never_run(self) -> None:
        # Homebrew's openssh first on the PATH: running Apple's /usr/bin/ssh with `version`
        # connects to a host named `version` and runs the operator's ssh config.
        self.tool_path = self.rename_tool("ssh")
        self.bundled_at = "/usr/bin/ssh"
        with self.signed_as("com.apple.ssh"):
            tool = self.inventory([], TOOL_IDENTIFIER)
        self.assertEqual(tool["os_bundled_at"], "/usr/bin/ssh", "still reported as shadowed")
        self.assertEqual(tool["os_bundled_version"], "")
        self.assertEqual([path for path, _ in self.flag_asked if path == self.bundled_at], [])

    def test_a_named_tools_os_copy_is_not_run_when_it_is_the_developer_shim(self) -> None:
        # Homebrew's python3 first on the PATH and named: Apple's /usr/bin/python3 is the shim,
        # which opens the Command Line Tools installer on a Mac without them.
        self.tool_path = self.rename_tool("python3")
        self.bundled_at = "/usr/bin/python3"
        with self.signed_as(cli_tools.XCODE_TOOL_SHIM_IDENTIFIER):
            tool = self.inventory(["python3"], TOOL_IDENTIFIER)
        self.assertEqual(tool["os_bundled_version"], "")
        self.assertEqual([path for path, _ in self.flag_asked if path == self.bundled_at], [])

    def rename_tool(self, name: str) -> str:
        """The fixture executable under another name; the new path."""
        renamed = os.path.join(self.bin, name)
        os.rename(self.tool_path, renamed)
        return renamed


class TheDeveloperShimIsNeverRun(unittest.TestCase):
    """`cli_tools.read_version`, which every version flag in the inventory goes through."""

    def test_a_named_tool_resolving_to_the_shim_is_read_without_running_it(self) -> None:
        def refuse(*_: Any) -> Tuple[str, str, str]:
            raise AssertionError("the shim was executed")

        with (
            unittest.mock.patch.object(
                cli_tools,
                "read_signing_identity",
                return_value=(cli_tools.SIGNING_APPLE_OS, cli_tools.XCODE_TOOL_SHIM_IDENTIFIER),
            ),
            unittest.mock.patch.object(binary_version, "read_version", refuse),
            (
                unittest.mock.patch.object(
                    binary_version, "read_version_without_executing", return_value=("", "", "")
                )
            ),
        ):
            self.assertEqual(cli_tools.read_version("/usr/bin/python3"), ("", "", ""))

    def test_a_file_outside_the_system_directories_costs_no_codesign(self) -> None:
        def refuse(*_: Any) -> Tuple[str, str]:
            raise AssertionError("codesign was asked")

        with unittest.mock.patch.object(cli_tools, "read_signing_identity", refuse):
            self.assertFalse(cli_tools.developer_shim("/opt/homebrew/bin/python3"))


class TheSweptReceiptIsHeldToTheSameTest(unittest.TestCase):
    def test_a_bill_of_materials_naming_a_wrapper_is_refused_too(self) -> None:
        tool = typed_fixtures.cli_tool(
            name="desktoppr", path="/usr/local/bin/desktoppr", signing="JME5BW3F3R"
        )
        support = tempfile.mkdtemp(prefix="dt-receipt-bom-")
        self.addCleanup(shutil.rmtree, support)
        with unittest.mock.patch.object(
            cli_tools,
            "receipt_versions",
            lambda paths, directory: {paths[0]: ("7.4.1", WRAPPER_PACKAGE)},
        ):
            cli_tools.resolve_unknown_versions(
                [tool],
                {"status_path": os.path.join(support, "status.json")},
                {tool["path"]: TOOL_IDENTIFIER},
            )
        self.assertEqual(tool["version"], "")
        self.assertIn(WRAPPER_PACKAGE, tool["receipt_refused"])


class TheRecheckKeepsTheRefusal(unittest.TestCase):
    def test_a_refused_receipt_is_not_read_back_on_a_recheck(self) -> None:
        asked: List[Any] = []

        def read_version(path: str, receipt_reader: Any = None) -> Tuple[str, str, str]:
            asked.append(receipt_reader)
            return ("7.4.1", "pkg-receipt", "") if receipt_reader is None else ("0.4", "flag", "")

        tool = dict(
            typed_fixtures.cli_tool(
                name="desktoppr",
                path=__file__,
                version="0.4",
                upstream_version="0.5",
                currency=cli_tools.CURRENCY_BEHIND,
                receipt_refused="pkg receipt {} 7.4.1 is not this tool's package".format(
                    WRAPPER_PACKAGE
                ),
            )
        )
        # Discovered, so read without executing; refused, so the receipt sweep is not asked.
        with (
            unittest.mock.patch.object(resolutions.cli_tools, "buildinfo_only", read_version),
            unittest.mock.patch.object(
                resolutions.binary_version, "receipts_from_boms", side_effect=AssertionError
            ),
        ):
            (refreshed,) = resolutions.refresh_installed_versions([tool])
        self.assertEqual(asked, [cli_tools.no_receipt])
        self.assertEqual(refreshed["currency"], cli_tools.CURRENCY_BEHIND)


if __name__ == "__main__":
    unittest.main()
