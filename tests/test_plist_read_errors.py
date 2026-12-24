"""Every plist read in the daemon survives a file plistlib cannot parse.

A truncated XML plist makes plistlib raise expat's error, which is not a ValueError, so an
`except (InvalidFileException, ValueError)` lets it through. In light 3 that escaped the bundle
scan and failed the whole light with a parser message naming no bundle. Twelve of the fourteen
reads had the same gap. Each test below feeds one read a torn file and asserts the answer it
already gave for any other unreadable file, beside a well-formed control so an empty answer
cannot pass by being the only answer. Six reads also called `.get` on whatever parsed, so a
plist whose root is an array raised AttributeError outside the try; those are pinned too.

Every file is written to a temp directory, and `defaults` is never run.
"""

import ast
import datetime
import glob
import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple, cast

import app_usage
import binary_version
import checks_apple
import checks_autopkg
import dtcommon
import munki_managed
import recipe_index
import resolution_model

DAEMON_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
# Cut mid-element, the way a write interrupted partway leaves a file.
TRUNCATED_XML = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n<plist version="1.0">\n<dict>\n'
    b"<key>CFBundleExecutable</key>\n<str"
)
# Parses cleanly and is still no use to a reader that expects a dictionary.
ARRAY_ROOT = plistlib.dumps(["not", "a", "dict"])
BINARY = plistlib.dumps({"a": "b"}, fmt=plistlib.FMT_BINARY)  # pylint: disable=no-member
# Naive, as plistlib hands a <date> back under both interpreters.
INSTALL_DATE = datetime.datetime(2026, 1, 2, 3, 4, 5)
# Every shape measured to make plistlib raise, keyed by what it is. Three raise something that is
# not a ValueError, which is the whole reason PLIST_READ_ERRORS exists.
MALFORMED = {
    "truncated XML (ExpatError)": TRUNCATED_XML,
    "a -- inside an XML comment (ExpatError)": (
        b'<?xml version="1.0"?>\n<!-- run --only apple -->\n<plist><dict/></plist>'
    ),
    "invalid UTF-8 (ExpatError)": b"<plist><string>\xff\xfe</string></plist>",
    "unknown encoding declaration (LookupError)": (
        b'<?xml version="1.0" encoding="bogus"?><plist><string>a</string></plist>'
    ),
    "malformed date (AttributeError)": b"<plist><date>soon</date></plist>",
    "non-numeric integer (ValueError)": b"<plist><integer>x</integer></plist>",
    "not a plist (InvalidFileException)": b"not a plist at all",
    "empty (InvalidFileException)": b"",
    "truncated binary (InvalidFileException)": BINARY[:20],
}


def write(path: str, contents: bytes) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(contents)
    return path


def info_plist(app_path: str, contents: bytes) -> str:
    return write(os.path.join(app_path, "Contents", "Info.plist"), contents)


class TempRoot(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root)

    def path(self, *parts: str) -> str:
        return os.path.join(self.root, *parts)


class OneTupleForEveryRead(unittest.TestCase):
    def test_every_measured_malformed_shape_raises_inside_the_tuple(self) -> None:
        for shape, contents in MALFORMED.items():
            with self.subTest(shape=shape):
                with self.assertRaises(dtcommon.PLIST_READ_ERRORS):
                    plistlib.loads(contents)

    def test_binary_versions_copy_is_dtcommons_tuple(self) -> None:
        # Restated because binary_version is stdlib-only; this is what keeps the two one list.
        self.assertEqual(set(binary_version.PLIST_READ_ERRORS), set(dtcommon.PLIST_READ_ERRORS))

    def test_every_plist_read_in_the_daemon_catches_the_tuple_around_the_read_alone(self) -> None:
        # The next site is the one this exists for. The try must also contain nothing but the read,
        # because the tuple catches AttributeError and would hide one raised by anything else.
        problems: List[str] = []
        found = 0
        for path in sorted(glob.glob(os.path.join(DAEMON_DIR, "*.py"))):
            with open(path) as handle:
                tree = ast.parse(handle.read())
            # child -> parent, which ast does not record, so a read can be walked out to its try.
            parents = {
                child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
            }
            for read in [node for node in ast.walk(tree) if is_plist_read(node)]:
                found += 1
                where = "{}:{}".format(os.path.basename(path), getattr(read, "lineno", 0))
                guard = enclosing_try(read, parents)
                if guard is None:
                    problems.append(where + " is inside no try")
                    continue
                caught = [ast.unparse(handler.type) for handler in guard.handlers if handler.type]
                if not any(name.endswith("PLIST_READ_ERRORS") for name in caught):
                    problems.append("{} catches {}".format(where, caught))
                # Every call in the try body other than the read and the open it reads from.
                others = [
                    ast.unparse(node.func)
                    for statement in guard.body
                    for node in ast.walk(statement)
                    if isinstance(node, ast.Call)
                    and not is_plist_read(node)
                    and ast.unparse(node.func) not in ("open", "stdout.encode")
                ]
                if others:
                    problems.append("{} also calls {} inside the try".format(where, others))
        self.assertGreaterEqual(found, 14, "the walk found fewer reads than were audited")
        self.assertEqual(problems, [])


def is_plist_read(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("load", "loads")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "plistlib"
    )


def enclosing_try(node: ast.AST, parents: Dict[ast.AST, ast.AST]) -> Optional[ast.Try]:
    """The innermost try whose body - not a handler or a finally - contains `node`."""
    child = node
    while child in parents:
        parent = parents[child]
        if isinstance(parent, ast.Try) and child in parent.body:
            return parent
        child = parent
    return None


class BundleReads(TempRoot):
    def test_app_usage_primary_executable_name(self) -> None:
        good = self.path("Good.app")
        info_plist(good, plistlib.dumps({"CFBundleExecutable": "good"}))
        torn = self.path("Torn.app")
        info_plist(torn, TRUNCATED_XML)
        self.assertEqual(app_usage.primary_executable_name(good), "good")
        self.assertEqual(app_usage.primary_executable_name(torn), "")

    def bundle_executable(self, name: str, contents: bytes) -> str:
        app_path = self.path(name + ".app")
        info_plist(app_path, contents)
        return write(os.path.join(app_path, "Contents", "MacOS", name.lower()), b"")

    def test_binary_version_version_from_bundle(self) -> None:
        good = self.bundle_executable("Good", plistlib.dumps({"CFBundleShortVersionString": "2.0"}))
        self.assertEqual(binary_version.version_from_bundle(good), "2.0")
        torn = self.bundle_executable("Torn", TRUNCATED_XML)
        self.assertEqual(binary_version.version_from_bundle(torn), "")

    def test_binary_version_version_from_bundle_with_an_array_root(self) -> None:
        listed = self.bundle_executable("Listed", ARRAY_ROOT)
        self.assertEqual(binary_version.version_from_bundle(listed), "")

    def test_checks_apple_read_bundle_version(self) -> None:
        version = plistlib.dumps({"CFBundleShortVersionString": "3"})
        good = info_plist(self.path("Good.app"), version)
        self.assertEqual(checks_apple.read_bundle_version(good), "3")
        torn = info_plist(self.path("Torn.app"), TRUNCATED_XML)
        self.assertEqual(checks_apple.read_bundle_version(torn), "")

    def test_checks_apple_read_bundle_version_with_an_array_root(self) -> None:
        listed = info_plist(self.path("Listed.app"), ARRAY_ROOT)
        self.assertEqual(checks_apple.read_bundle_version(listed), "")

    def test_checks_apple_read_bundle_identifier(self) -> None:
        good = info_plist(self.path("Good.app"), plistlib.dumps({"CFBundleIdentifier": "x.good"}))
        self.assertEqual(checks_apple.read_bundle_identifier(good), "x.good")
        torn = info_plist(self.path("Torn.app"), TRUNCATED_XML)
        self.assertEqual(checks_apple.read_bundle_identifier(torn), "")

    def test_checks_apple_read_bundle_identifier_with_an_array_root(self) -> None:
        listed = info_plist(self.path("Listed.app"), ARRAY_ROOT)
        self.assertEqual(checks_apple.read_bundle_identifier(listed), "")


class ReceiptReads(TempRoot):
    def catalog(self, torn: bytes) -> Dict[str, Tuple[str, str, float]]:
        write(
            self.path("receipts", "com.example.good.plist"),
            plistlib.dumps(
                {
                    "InstallPrefixPath": "usr/local",
                    "PackageVersion": "1.2",
                    "InstallDate": INSTALL_DATE,
                }
            ),
        )
        write(self.path("receipts", "com.example.torn.plist"), torn)
        directory = unittest.mock.patch.object(
            binary_version, "RECEIPTS_DIRECTORY", self.path("receipts")
        )
        with directory:
            return binary_version.receipt_catalog()

    def test_binary_version_receipt_catalog(self) -> None:
        catalog = self.catalog(TRUNCATED_XML)
        self.assertEqual(list(catalog), ["com.example.good"])
        # A plist date is UTC, which plistlib returns naive; see ReceiptInstallDate.
        installed = INSTALL_DATE.replace(tzinfo=datetime.timezone.utc).timestamp()
        self.assertEqual(catalog["com.example.good"], ("/usr/local", "1.2", installed))

    def test_binary_version_receipt_catalog_with_an_array_root(self) -> None:
        self.assertEqual(list(self.catalog(ARRAY_ROOT)), ["com.example.good"])


class AutopkgReportReads(TempRoot):
    ENTRY: Dict[str, Any] = {
        "override_identifier": "local.install.Example",
        "recipe": "Example.install",
        "override_path": "",
    }

    def verdict(self, report: Any) -> Tuple[str, str]:
        """check_one_recipe's answer when autopkg exits 0 having left `report` (None: nothing)."""

        def autopkg_exits_cleanly(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            del timeout
            report_path = next(
                arg.split("=", 1)[1] for arg in argv if arg.startswith("--report-plist=")
            )
            if report is not None:
                write(report_path, report)
            return 0, "", ""

        single_attempt = {"attempts_per_set": 1, "sets": 1}
        runner = unittest.mock.patch.object(dtcommon, "run", side_effect=autopkg_exits_cleanly)
        quiet = unittest.mock.patch.object(dtcommon, "log")
        with runner, quiet:
            verdict, note, _ = checks_autopkg.check_one_recipe(
                cast(checks_autopkg.MapEntry, self.ENTRY),
                "/nonexistent/autopkg",
                [],
                single_attempt,
                self.path("cache"),
            )
        return verdict, note

    def test_checks_autopkg_load_report(self) -> None:
        good = write(self.path("good.plist"), plistlib.dumps({"failures": []}))
        self.assertEqual(checks_autopkg.load_report(good), ({"failures": []}, ""))
        report, reason = checks_autopkg.load_report(write(self.path("torn.plist"), TRUNCATED_XML))
        self.assertEqual(report, {})
        self.assertIn("ExpatError", reason)

    def test_a_torn_report_is_a_check_error_rather_than_current(self) -> None:
        # Unreadable and empty were one answer, and an empty report is how "nothing new" is
        # spelled: `unchanged` here, with no receipt to say what the recipe offered.
        self.assertEqual(self.verdict(plistlib.dumps({"summary_results": {}}))[0], "unchanged")
        verdict, note = self.verdict(TRUNCATED_XML)
        self.assertEqual(verdict, "error")
        self.assertIn("report was unreadable", note)

    def test_a_report_never_written_is_a_check_error_rather_than_current(self) -> None:
        # mkstemp leaves an empty file, and a clean exit that wrote nothing verified nothing.
        verdict, note = self.verdict(None)
        self.assertEqual(verdict, "error")
        self.assertIn("InvalidFileException", note)


class PreferenceReads(TempRoot):
    def test_dtcommon_read_plist_file(self) -> None:
        good = write(self.path("good.plist"), plistlib.dumps({"Key": "value"}))
        self.assertEqual(dtcommon.read_plist_file(good), {"Key": "value"})
        torn = write(self.path("torn.plist"), TRUNCATED_XML)
        self.assertEqual(dtcommon.read_plist_file(torn), {})

    def test_dtcommon_read_user_domain(self) -> None:
        # The export branch, /usr/bin/python3's. A key nobody asked for - a token, here - is
        # dropped before the function returns, and a torn export is empty rather than raised.
        def exported(output: bytes, keys: List[str]) -> Dict[str, Any]:
            answer = (0, output.decode("utf-8"), "")
            with (
                unittest.mock.patch.object(dtcommon, "PYOBJC_AVAILABLE", False),
                unittest.mock.patch.object(dtcommon, "run", return_value=answer),
            ):
                return dtcommon.read_user_domain("com.example.fixture", keys)

        domain = plistlib.dumps({"Key": "value", "GITHUB_TOKEN": "not-a-token"})
        self.assertEqual(exported(domain, ["Key"]), {"Key": "value"})
        self.assertEqual(exported(domain, ["Absent"]), {})
        self.assertEqual(exported(TRUNCATED_XML, ["Key"]), {})

    def test_dtcommon_read_user_domain_asks_the_user_layer_a_key_at_a_time(self) -> None:
        # The pyobjc branch, managed_python3's: one CFPreferencesCopyValue per key asked, for the
        # current user and any host - the layer `defaults export` prints, managed values excluded.
        stored = {"Key": "value", "GITHUB_TOKEN": "not-a-token"}
        asked: List[Tuple[str, str, str, str]] = []

        def copy_value(key: str, domain: str, user: str, host: str) -> Optional[str]:
            asked.append((key, domain, user, host))
            return stored.get(key)

        with (
            unittest.mock.patch.object(dtcommon, "PYOBJC_AVAILABLE", True),
            unittest.mock.patch.object(dtcommon, "CFPreferencesCopyValue", copy_value, create=True),
            unittest.mock.patch.object(dtcommon, "kCFPreferencesCurrentUser", "user", create=True),
            unittest.mock.patch.object(dtcommon, "kCFPreferencesAnyHost", "any-host", create=True),
        ):
            values = dtcommon.read_user_domain("com.example.fixture", ["Key", "Absent"])
        self.assertEqual(values, {"Key": "value"})
        self.assertEqual(
            asked,
            [
                ("Key", "com.example.fixture", "user", "any-host"),
                ("Absent", "com.example.fixture", "user", "any-host"),
            ],
        )


class MunkiCatalogReads(TempRoot):
    def test_munki_managed_read_catalog_paths(self) -> None:
        # Sorted, so the torn catalog is read first and the good one is only reached past it.
        pkginfo = {"name": "Example", "installs": [{"path": "/Applications/Example.app"}]}
        write(self.path("catalogs", "a-torn"), TRUNCATED_XML)
        write(self.path("catalogs", "b-good"), plistlib.dumps([pkginfo]))
        paths, _, mapped = munki_managed.read_catalog_paths(self.path("catalogs"), {"Example"})
        self.assertEqual((paths, mapped), ({"/Applications/Example.app"}, {"Example"}))


class RecipeReads(TempRoot):
    IDENTIFIER = "com.example.install.Example"

    def deprecated_reason(self, contents: bytes) -> str:
        write(self.path("repos", "com.github.autopkg.example-recipes", "Example.recipe"), contents)
        index = {
            "identifiers": {
                self.IDENTIFIER: {"repo": "autopkg/example-recipes", "path": "Example.recipe"}
            }
        }
        return recipe_index.deprecated_reason(self.IDENTIFIER, index, self.path("repos"))

    def test_recipe_index_deprecated_reason(self) -> None:
        deprecated = {
            "Identifier": self.IDENTIFIER,
            "Process": [
                {
                    "Processor": recipe_index.DEPRECATION_PROCESSOR,
                    "Arguments": {"warning_message": "use the other one"},
                }
            ],
        }
        self.assertEqual(self.deprecated_reason(plistlib.dumps(deprecated)), "use the other one")
        self.assertEqual(self.deprecated_reason(TRUNCATED_XML), "")

    def test_recipe_index_deprecated_reason_with_an_array_root(self) -> None:
        self.assertEqual(self.deprecated_reason(ARRAY_ROOT), "")

    def scan(self, torn: bytes) -> str:
        # The torn recipe sorts first, so the scan has to survive it to reach the match.
        write(self.path("repo", "A.recipe"), torn)
        good = write(self.path("repo", "B.recipe"), plistlib.dumps({"Identifier": self.IDENTIFIER}))
        self.assertEqual(recipe_index.repo_scan_path(self.IDENTIFIER, self.path("repo")), good)
        return good

    def test_recipe_index_repo_scan_path(self) -> None:
        self.scan(TRUNCATED_XML)

    def test_recipe_index_repo_scan_path_with_an_array_root(self) -> None:
        self.scan(ARRAY_ROOT)

    def test_resolution_model_read_override_identifier(self) -> None:
        good = write(self.path("good.recipe"), plistlib.dumps({"Identifier": "local.x"}))
        self.assertEqual(resolution_model.read_override_identifier(good), "local.x")
        torn = write(self.path("torn.recipe"), TRUNCATED_XML)
        self.assertEqual(resolution_model.read_override_identifier(torn), "")


if __name__ == "__main__":
    unittest.main()
