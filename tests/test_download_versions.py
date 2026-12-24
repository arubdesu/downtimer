"""An upstream version read from the artifact a `--check` run left, when its output stated none.

Measured 2026-12-03 in downtimer's private cache: `AWSCLI.download` prints no version and leaves
`AWSCLIV2.pkg`, whose Distribution states `com.amazon.aws.cli2` at 2.43.2 against an installed
2.33.20. The fixtures below copy the shapes of that Distribution, Go's (a ref id that is not the
package id), the node installer's (two packages) and the Session Manager plugin's component
PackageInfo.

xar is scripted per argv rather than run: `tests/host_guard.py` refuses programs its SPAWNABLE
does not name, and a test answers the program it needs with a runner instead of adding it there.
The scripted xar extracts exactly the named members that exist and exits 0, as `/usr/bin/xar
-xf <pkg> -C <dir> <member>...` does, and exits 1 for an archive that does not open. Anything
else it is asked raises, so a read that should not have happened fails the test.
"""

import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Dict, List, Tuple, cast

import checks_autopkg
import cli_tools
import download_versions
import dtcommon
import pkg_receipts
import recipe_feeds
import typed_fixtures

AWS_ID = "com.amazon.aws.cli2"
AWS_DISTRIBUTION = b"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="1">
    <pkg-ref id="com.amazon.aws.cli2">
        <bundle-version/>
    </pkg-ref>
    <pkg-ref id="com.example.aws.helper" version="9.9.9">#helper.pkg</pkg-ref>
    <title>AWS Command Line Interface</title>
    <choices-outline>
        <line choice="default"><line choice="com.amazon.aws.cli2"/></line>
    </choices-outline>
    <choice id="com.amazon.aws.cli2" visible="false">
        <pkg-ref id="com.amazon.aws.cli2"/>
    </choice>
    <pkg-ref id="com.amazon.aws.cli2" version="2.43.2" installKBytes="238131">#aws-cli.pkg</pkg-ref>
</installer-gui-script>
"""
NODE_DISTRIBUTION = b"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="1">
    <pkg-ref id="org.nodejs.node.pkg" version="v20.20.2">#node-v20.20.2.pkg</pkg-ref>
    <pkg-ref id="org.nodejs.npm.pkg" version="v10.8.2">#npm-v10.8.2.pkg</pkg-ref>
</installer-gui-script>
"""
GO_DISTRIBUTION = b"""<?xml version="1.0" encoding="utf-8" standalone="yes"?>
<installer-gui-script minSpecVersion="1">
    <pkg-ref id="org.golang.go.pkg" auth="Root" packageIdentifier="org.golang.go"
        version="go1.27.4" installKBytes="245611">#org.golang.go.pkg</pkg-ref>
</installer-gui-script>
"""
UNVERSIONED_DISTRIBUTION = b"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="1">
    <pkg-ref id="com.amazon.aws.cli2">#aws-cli.pkg</pkg-ref>
    <pkg-ref id="com.example.other">#../escape.pkg</pkg-ref>
</installer-gui-script>
"""
PIQUE_DISTRIBUTION = b"""<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
    <pkg-ref id="io.macadmins.Pique">
        <bundle-version>
            <bundle CFBundleShortVersionString="1.0.0" CFBundleVersion="183"
                id="io.macadmins.pique" path="Pique.app"/>
        </bundle-version>
    </pkg-ref>
    <pkg-ref id="io.macadmins.Pique" version="1.0.0">#Pique-1.0.0.pkg</pkg-ref>
</installer-gui-script>
"""


def package_info(identifier: str, version: str) -> bytes:
    return (
        (
            '<?xml version="1.0" encoding="utf-8"?>\n<pkg-info format-version="2" '
            'identifier="{}" version="{}" auth="root">\n'
            '    <payload numberOfFiles="15" installKBytes="10524"/>\n</pkg-info>\n'
        )
        .format(identifier, version)
        .encode()
    )


class ScriptedXar:
    """`/usr/bin/xar -xf` over fixture archives: {pkg path: {member: bytes}}."""

    def __init__(self) -> None:
        self.archives: Dict[str, Dict[str, bytes]] = {}
        self.calls: List[List[str]] = []

    def __call__(self, argv: List[str], timeout: int = 0) -> Tuple[int, str, str]:
        del timeout
        self.calls.append(list(argv))
        if argv[:2] != [download_versions.XAR, "-xf"] or argv[3] != "-C":
            raise AssertionError("not a xar extraction: {}".format(argv))
        path, destination, members = argv[2], argv[4], argv[5:]
        if path not in self.archives:
            return 1, "", "Error opening xar archive: " + path
        for member in members:
            if ".." in member.split("/"):
                raise AssertionError("asked to extract outside the archive: " + member)
            content = self.archives[path].get(member)
            if content is None:
                continue
            target = os.path.join(destination, member)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as handle:
                handle.write(content)
        return 0, "", ""


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-download-versions-")
        self.addCleanup(shutil.rmtree, self.root)
        self.xar = ScriptedXar()

    def package(self, name: str, members: Dict[str, bytes]) -> str:
        """A file that starts like a flat package, whose members the scripted xar serves."""
        path = os.path.join(self.root, name)
        with open(path, "wb") as handle:
            handle.write(b"xar!\x00\x1c\x00\x01 fixture")
        self.xar.archives[path] = members
        return path

    def read(self, path: str, package_id: str = "", bundle_id: str = "") -> Tuple[str, ...]:
        return download_versions.version_in_download(path, package_id, bundle_id, self.xar)


class AProductArchive(Fixture):
    def test_the_aws_cli_is_read_from_the_ref_for_its_receipts_package(self) -> None:
        path = self.package("AWSCLIV2.pkg", {"Distribution": AWS_DISTRIBUTION})
        version, _, source, why = self.read(path, AWS_ID)
        self.assertEqual((version, source, why), ("2.43.2", "download-distribution", ""))
        self.assertEqual(len(self.xar.calls), 1, "the Distribution answered; nothing more read")

    def test_several_packages_and_no_package_id_is_unknown_never_the_first(self) -> None:
        path = self.package("node-v20.20.2.pkg", {"Distribution": NODE_DISTRIBUTION})
        version, _, source, why = self.read(path)
        self.assertEqual((version, source), ("", ""))
        self.assertIn("names 2 packages", why)

    def test_a_package_id_none_of_the_refs_name_is_unknown(self) -> None:
        path = self.package("node-v20.20.2.pkg", {"Distribution": NODE_DISTRIBUTION})
        version, _, _, why = self.read(path, "com.example.nvm.npm")
        self.assertEqual(version, "")
        self.assertIn("none of the 2 packages", why)

    def test_a_ref_named_by_its_package_identifier_matches_go(self) -> None:
        path = self.package("Go.pkg", {"Distribution": GO_DISTRIBUTION})
        version, _, source, _ = self.read(path, "org.golang.go")
        self.assertEqual((version, source), ("go1.27.4", "download-distribution"))

    def test_a_ref_with_no_version_is_read_from_its_components_packageinfo(self) -> None:
        path = self.package(
            "AWSCLIV2.pkg",
            {
                "Distribution": UNVERSIONED_DISTRIBUTION,
                "aws-cli.pkg/PackageInfo": package_info(AWS_ID, "2.43.2"),
            },
        )
        version, _, source, _ = self.read(path, AWS_ID)
        self.assertEqual((version, source), ("2.43.2", "download-packageinfo"))
        # The ScriptedXar raises on a `..` member, so reaching here proves it was never named.
        self.assertNotIn("../escape.pkg/PackageInfo", self.xar.calls[-1])

    def test_a_component_named_outside_the_archive_is_never_extracted(self) -> None:
        path = self.package("odd.pkg", {"Distribution": UNVERSIONED_DISTRIBUTION})
        # No ref names this package, so every component's PackageInfo is asked for: but one.
        version, _, _, why = self.read(path, "com.example.unnamed")
        self.assertEqual(version, "")
        self.assertIn("none of the 2 packages", why)
        self.assertEqual(self.xar.calls[-1][5:], ["aws-cli.pkg/PackageInfo"])

    def test_an_app_is_read_from_the_bundle_its_distribution_states(self) -> None:
        path = self.package("Pique.pkg", {"Distribution": PIQUE_DISTRIBUTION})
        short, build, source, _ = self.read(path, bundle_id="io.macadmins.pique")
        self.assertEqual((short, build, source), ("1.0.0", "183", "download-distribution"))


class AComponentPackage(Fixture):
    def test_the_session_manager_plugin_is_read_from_its_packageinfo(self) -> None:
        path = self.package(
            "session-manager-plugin.pkg",
            {"PackageInfo": package_info("session-manager-plugin", "1.2.896.0")},
        )
        version, _, source, _ = self.read(path, "session-manager-plugin")
        self.assertEqual((version, source), ("1.2.896.0", "download-packageinfo"))

    def test_another_packages_component_is_not_the_tools(self) -> None:
        path = self.package("git.pkg", {"PackageInfo": package_info("com.git-scm.git", "2.52.0")})
        version, _, _, why = self.read(path, "com.github.arubdesu.apple-git")
        self.assertEqual(version, "")
        self.assertIn("state no single version", why)


class WhatCannotBeRead(Fixture):
    def test_a_corrupt_package_is_unknown_and_raises_nothing(self) -> None:
        path = os.path.join(self.root, "broken.pkg")
        with open(path, "wb") as handle:
            handle.write(b"xar! truncated")
        with unittest.mock.patch.object(dtcommon, "log"):
            version, _, source, why = self.read(path, AWS_ID)
        self.assertEqual((version, source), ("", ""))
        self.assertIn("did not read as a package", why)

    def test_a_distribution_that_is_not_xml_is_unknown(self) -> None:
        path = self.package("odd.pkg", {"Distribution": b"<installer-gui-script><pkg-ref"})
        version, _, _, why = self.read(path, AWS_ID)
        self.assertEqual(version, "")
        self.assertIn("no Distribution or PackageInfo that parses", why)

    def test_a_disk_image_is_not_mounted(self) -> None:
        path = os.path.join(self.root, "Git.dmg")
        with open(path, "wb") as handle:
            handle.write(b"koly fixture")
        version, _, _, why = self.read(path, "com.github.arubdesu.apple-git")
        self.assertEqual(version, "")
        self.assertIn("disk image", why)
        self.assertEqual(self.xar.calls, [])

    def test_a_bare_binary_is_not_guessed_at(self) -> None:
        path = os.path.join(self.root, "jq-arm64")
        with open(path, "wb") as handle:
            handle.write(b"\xcf\xfa\xed\xfe jq-1.8.2")
        version, _, _, why = self.read(path)
        self.assertEqual(version, "")
        self.assertIn("neither a zip nor a flat package", why)


class TheCurrencyCheck(Fixture):
    """`check_upstream` over a scripted autopkg that prints no version and leaves a package."""

    def setUp(self) -> None:
        super().setUp()
        self.cache = os.path.join(self.root, "cache")
        self.recipe_cache = os.path.join(self.cache, "com.github.homebysix.download.AWSCLI")
        os.makedirs(os.path.join(self.recipe_cache, "receipts"))
        os.makedirs(os.path.join(self.recipe_cache, "downloads"))
        self.support = os.path.join(self.root, "support")
        os.makedirs(self.support)
        self.download = self.package(
            os.path.join(self.recipe_cache, "downloads", "AWSCLIV2.pkg"),
            {"Distribution": AWS_DISTRIBUTION},
        )

    def receipt(self, steps: List[Dict[str, object]], age: float = 0) -> None:
        name = "AWSCLI-receipt-{}.plist".format(time.strftime("%Y%m%d-%H%M%S"))
        path = os.path.join(self.recipe_cache, "receipts", name)
        with open(path, "wb") as handle:
            plistlib.dump(steps, handle)
        if age:
            os.utime(path, (time.time() - age, time.time() - age))

    def downloaded(self) -> List[Dict[str, object]]:
        return [
            {"Recipe input": {"CACHE_DIR": self.cache}},
            {"Processor": "URLDownloader", "Output": {"pathname": self.download}},
            {"Processor": "EndOfCheckPhase", "Output": {}},
        ]

    def check(self, writes: List[Dict[str, object]]) -> cli_tools.CliTool:
        tool = typed_fixtures.cli_tool(
            name="aws",
            path="/usr/local/bin/aws",
            version="2.33.20",
            recipe="AWSCLI",
            recipe_types=["download", "install"],
            receipt_package=AWS_ID,
        )

        def runner(argv: List[str], timeout: int) -> Tuple[int, str, str]:
            if argv[0] == download_versions.XAR:
                return self.xar(argv, timeout)
            if argv[:2] != ["/usr/local/bin/autopkg", "run"]:
                raise AssertionError("unexpected program: {}".format(argv))
            if writes:
                self.receipt(writes)
            return 0, "URLDownloader\nEndOfCheckPhase\nNothing downloaded.\n", ""

        with unittest.mock.patch.object(dtcommon, "log"):
            cli_tools.check_upstream(
                [tool], "/usr/local/bin/autopkg", self.cache, runner, support_dir=self.support
            )
        return tool

    def test_aws_is_behind_the_package_its_check_downloaded(self) -> None:
        tool = self.check(self.downloaded())
        self.assertEqual(
            (tool["upstream_version"], tool["upstream_source"], tool["currency"]),
            ("2.43.2", "download-distribution", cli_tools.CURRENCY_BEHIND),
        )
        cached = cli_tools.load_upstream_cache(self.support)["aws"]
        self.assertEqual(cached["upstream_source"], "download-distribution")
        again = self.check([])
        self.assertEqual(again["upstream_source"], "download-distribution", "kept with its figure")
        self.assertEqual(again["upstream_version"], "2.43.2")

    def test_an_earlier_runs_receipt_is_not_this_runs(self) -> None:
        self.receipt(self.downloaded(), age=3600)
        self.xar.archives.clear()  # reading the package at all would now fail the extraction
        tool = self.check([])
        self.assertEqual((tool["upstream_version"], tool["currency"]), ("", "unknown"))
        self.assertIn("no receipt", tool["upstream_unread"])
        self.assertEqual(self.xar.calls, [])

    def test_a_check_that_failed_before_downloading_says_so(self) -> None:
        tool = self.check(
            [
                {"Recipe input": {"CACHE_DIR": self.cache}},
                {"RecipeError": "Processor: CrowdStrikeURLProvider: Error: no bearer token"},
            ]
        )
        self.assertEqual(tool["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertIn("failed before downloading", tool["upstream_unread"])


class InstalledFiguresWithANamePrefix(unittest.TestCase):
    def test_go_is_compared_on_its_digits_on_both_sides(self) -> None:
        upstream = cli_tools.version_shaped("go1.27.4")
        self.assertEqual(upstream, "1.27.4")
        self.assertEqual(cli_tools.compare_currency("go1.27.0", upstream), "behind")
        self.assertEqual(cli_tools.compare_currency("go1.27.4", upstream), "current")
        # (0, 27, 0) against (1, 26, 9) read behind before the installed side was shaped too.
        self.assertEqual(cli_tools.compare_currency("go1.27.0", "1.26.9"), "current")


class PackageReceiptsAndApps(Fixture):
    def test_a_receipt_record_is_matched_by_its_own_package_id(self) -> None:
        # Only the fields as_tool reads; the rest of a record is about the receipt's verdict.
        record = {
            "package_id": AWS_ID,
            "receipt_path": "/var/db/receipts/com.amazon.aws.cli2.plist",
            "version": "2.33.20",
            "recipe": "AWSCLI",
            "install_recipe": "AWSCLI",
            "recipe_types": ["download"],
            "recipe_available": True,
        }
        tool = pkg_receipts.as_tool(cast(pkg_receipts.ReceiptRecord, record))
        self.assertEqual(tool["receipt_package"], AWS_ID)

    def test_an_app_check_reads_its_offer_from_a_package(self) -> None:
        path = self.package("Pique.pkg", {"Distribution": PIQUE_DISTRIBUTION})
        receipt = os.path.join(self.root, "Pique-receipt.plist")
        with open(receipt, "wb") as handle:
            plistlib.dump(
                [
                    {"Recipe input": {}},
                    {"Processor": "URLDownloader", "Output": {"pathname": path}},
                    {"Processor": "EndOfCheckPhase", "Output": {}},
                ],
                handle,
            )
        with unittest.mock.patch.object(dtcommon, "run", self.xar):
            figures, unread = checks_autopkg.read_offer(receipt, "io.macadmins.pique")
        self.assertEqual(unread, "")
        self.assertEqual(
            (figures["offered_version"], figures["offered_build"], figures["offered_source"]),
            ("1.0.0", "183", recipe_feeds.OFFER_FROM_DOWNLOAD),
        )


if __name__ == "__main__":
    unittest.main()
