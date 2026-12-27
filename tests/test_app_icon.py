"""build.sh compiles the app icon into both bundles, names it in both Info.plists, and stops on
every failure of that step with an exit code on its ascending ladder.

actool decides the icon's Info.plist keys and writes them to a partial Info.plist, and an
`--app-icon` naming nothing in the source exits 0 having compiled nothing, so build.sh reads the
keys back from that file and checks both files exist. These tests read build.sh as text: running
it needs Xcode, a signing step and minutes, and the suite needs none of those.
"""

import json
import os
import re
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "tools"))

import source_fingerprint  # noqa: E402

ICON_KEYS = (("CFBundleIconFile", "ICON_FILE"), ("CFBundleIconName", "ICON_BUNDLE_NAME"))
# A build fatal: `exit N`, not inside a comment. 64 is the usage error outside the ladder.
EXIT_CODE = re.compile(r"^[^#\n]*\bexit (\d+)\b", re.M)
USAGE_EXIT = 64


def read(relative: str) -> str:
    with open(os.path.join(REPO_ROOT, relative)) as handle:
        return handle.read()


def assigned(script: str) -> dict[str, str]:
    """build.sh's top-level NAME="value" assignments, as test_help_book reads them."""
    # A dict comprehension over every whole-line assignment.
    return {
        found.group(1): found.group(2)
        for found in re.finditer(r'^([A-Z_]+)="([^"]*)"$', script, re.M)
    }


def info_plists(script: str) -> list[str]:
    """The two Info.plist heredocs: the main app's, then the checks app's."""
    return re.findall(r"<<PLIST\n(.*?)\nPLIST\n", script, re.S)


class TheIconIsCompiledAndNamed(unittest.TestCase):
    def setUp(self) -> None:
        self.build = read("build.sh")

    def test_the_icon_source_exists_with_every_layer_image_it_names(self) -> None:
        name = assigned(self.build).get("ICON_NAME", "")
        self.assertTrue(name, "build.sh no longer names ICON_NAME")
        source = os.path.join(REPO_ROOT, "app", "Icon", name + ".icon")
        document = json.loads(read(os.path.join("app", "Icon", name + ".icon", "icon.json")))
        # Every layer's image-name across every group.
        images = [
            layer["image-name"]
            for group in document.get("groups", [])
            for layer in group.get("layers", [])
            if "image-name" in layer
        ]
        self.assertTrue(images, "the icon names no layer image")
        for image in images:
            self.assertTrue(
                os.path.isfile(os.path.join(source, "Assets", image)), "missing layer " + image
            )

    def test_actool_compiles_it_into_resources_with_a_partial_plist(self) -> None:
        self.assertRegex(self.build, r"xcrun --find actool")
        for argument in (
            r'--compile "\$\{APP_BUNDLE\}/Contents/Resources"',
            r'--app-icon "\$\{ICON_NAME\}"',
            r'--output-partial-info-plist "\$\{ICON_PARTIAL_PLIST\}"',
            r"--platform macosx",
        ):
            self.assertRegex(self.build, argument, "build.sh's actool lacks " + argument)
        for key, variable in ICON_KEYS:
            reads = r'{}="\$\(plutil -extract {} raw "\$\{{ICON_PARTIAL_PLIST\}}"'
            self.assertRegex(
                self.build,
                reads.format(variable, key),
                "{} is not read from actool's partial Info.plist".format(key),
            )

    def test_the_deployment_target_is_the_minimum_system_version(self) -> None:
        target = re.search(r"--minimum-deployment-target (\S+)", self.build)
        self.assertIsNotNone(target, "actool has no deployment target")
        assert target is not None
        for plist in info_plists(self.build):
            minimum = re.search(r"<key>LSMinimumSystemVersion</key>\s*<string>([^<]+)<", plist)
            assert minimum is not None
            self.assertEqual(target.group(1), minimum.group(1))

    def test_both_info_plists_name_the_icon(self) -> None:
        plists = info_plists(self.build)
        self.assertEqual(len(plists), 2, "build.sh no longer writes two Info.plists")
        for plist in plists:
            for key, variable in ICON_KEYS:
                pattern = r"<key>{}</key>\s*<string>\$\{{{}\}}</string>".format(key, variable)
                self.assertRegex(plist, pattern, "an Info.plist lacks " + key)

    def test_the_checks_app_gets_both_compiled_files(self) -> None:
        self.assertRegex(
            self.build,
            r'cp "\$\{APP_BUNDLE\}/Contents/Resources/Assets\.car" '
            r'"\$\{APP_BUNDLE\}/Contents/Resources/\$\{ICON_FILE\}\.icns" \\\n'
            r'\s*"\$\{CHECKS_APP\}/Contents/Resources/"',
        )

    def test_the_icon_is_compiled_before_the_second_fingerprint_and_the_signature(self) -> None:
        compiled = self.build.index("--output-partial-info-plist")
        self.assertLess(compiled, self.build.index('FINGERPRINT_AFTER="'))
        self.assertLess(compiled, self.build.index("codesign --force"))

    def test_the_fingerprint_covers_the_icon_source(self) -> None:
        name = assigned(self.build).get("ICON_NAME", "")
        listed = source_fingerprint.bundled_files(REPO_ROOT)
        for relative in ("icon.json", "Assets"):
            prefix = "app/Icon/{}.icon/{}".format(name, relative)
            self.assertTrue(
                any(path.startswith(prefix) for path in listed),
                prefix + " is not in the source fingerprint",
            )


class TheExitCodesClimb(unittest.TestCase):
    def test_build_sh_exits_first_appear_in_ascending_order(self) -> None:
        codes = [int(code) for code in EXIT_CODE.findall(read("build.sh"))]
        # The first appearance of each code, in file order.
        first_seen = [code for index, code in enumerate(codes) if code not in codes[:index]]
        ladder = [code for code in first_seen if code not in (0, USAGE_EXIT)]
        self.assertEqual(ladder, sorted(ladder), "build.sh's fatal exits are out of order")
        self.assertEqual(ladder, list(range(1, len(ladder) + 1)), "build.sh's ladder has a gap")

    def test_the_exit_map_lists_exactly_build_sh_exits(self) -> None:
        codes = {int(code) for code in EXIT_CODE.findall(read("build.sh"))} - {0, USAGE_EXIT}
        readme = read("docs/build-and-delivery.md")
        table = re.search(
            r"`build\.sh` exits:\n\n\| Code \| Meaning \|\n\| --- \| --- \|\n((?:\|.*\n)+)", readme
        )
        self.assertIsNotNone(table, "docs/build-and-delivery.md's build.sh exit table moved")
        assert table is not None
        documented = {int(row) for row in re.findall(r"^\| (\d+) \|", table.group(1), re.M)}
        self.assertEqual(documented, codes)
        self.assertRegex(table.group(1), r"\| \d+ \| [^\n]*actool", "the map has no icon fatal")


if __name__ == "__main__":
    unittest.main()
