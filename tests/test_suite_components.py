"""An app that is one part of a suite points at the suite's recipe, and is never `no_recipe`.

GPG Keychain is one of the twelve `org.gpgtools.*` packages GPG Suite installs in one event, and
the org files GPG Suite's recipes under `GPGTools/`. Every receipt, index entry and bundle here is
a fixture; nothing reads the host.
"""

import os
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import checks_autopkg
import dtcommon
import pkg_receipts
import recipe_index
import resolutions
import suite_components
from test_executable_absence import make_bundle, managed_index, provenance_index, usage_index

SUITE_EPOCH = 1769757201.0
# The ids GPG Suite 2024.1 leaves, as measured; one install time for all of them.
GPG_IDS = (
    "org.gpgtools.checkprivatekey.pkg",
    "org.gpgtools.gpgkeychain.pkg",
    "org.gpgtools.gpgpreferences.pkg",
    "org.gpgtools.gpgservices.pkg",
    "org.gpgtools.key",
    "org.gpgtools.libmacgpg.xpc.pkg",
    "org.gpgtools.macgpg2.1.pkg",
    "org.gpgtools.pinentry.pkg",
    "org.gpgtools.updater.pkg",
)
INDEX: Dict[str, Any] = {
    "shortnames": {
        "GPGSuite.download": ["com.example.n8.GPGSuite.download"],
        "GPGSuite.install": ["com.example.cl.install.GPGSuite"],
        "GPGSuiteUniversal.munki": ["com.example.n8.GPGSuiteUniversal.munki"],
        "GitHubDesktop.download": ["com.example.gh.download.GitHubDesktop"],
        "GitHubCLI.download": ["com.example.gh.download.GitHubCLI"],
    },
    "identifiers": {
        "com.example.n8.GPGSuite.download": {
            "name": "GPGSuite",
            "path": "GPGTools/GPGSuite.download.recipe",
            "repo": "autopkg/n8-recipes",
        },
        "com.example.cl.install.GPGSuite": {
            "name": "GPGSuite",
            "parent": "com.example.n8.GPGSuite.download",
            "path": "GPGTools/GPGSuite.install.recipe",
            "repo": "autopkg/cl-recipes",
        },
        "com.example.n8.GPGSuiteUniversal.munki": {
            "name": "GPGSuiteUniversal",
            "parent": "com.example.n8.GPGSuite.download",
            "path": "GPGTools/GPGSuiteUniversal.munki.recipe",
            "repo": "autopkg/n8-recipes",
        },
        # One vendor directory holding two products, as `GitHub/` holds ten in the real index.
        "com.example.gh.download.GitHubDesktop": {
            "name": "GitHub Desktop",
            "path": "GitHub/GitHubDesktop.download.recipe",
            "repo": "autopkg/gh-recipes",
        },
        "com.example.gh.download.GitHubCLI": {
            "name": "GitHub CLI",
            "path": "GitHub/GitHubCLI.download.recipe",
            "repo": "autopkg/gh-recipes",
        },
    },
}


def receipt(package_id: str, epoch: float = SUITE_EPOCH) -> Dict[str, Any]:
    return {
        "package_id": package_id,
        "version": "1",
        "location": "/",
        "install_epoch": epoch,
        "receipt_path": "",
        "installer": "",
    }


def gpg_receipts() -> List[Dict[str, Any]]:
    return [receipt(package_id) for package_id in GPG_IDS]


def lookup(configured: List[str]) -> Dict[str, Dict[str, List[recipe_index.RecipeOption]]]:
    return recipe_index.build_lookup(INDEX, configured)


class TheWalkFromReceiptToRecipe(unittest.TestCase):
    def suites(self, receipts: List[Dict[str, Any]], bundle_id: str) -> Dict[str, Any]:
        return dict(suite_components.suites_by_bundle([bundle_id], receipts, INDEX, lookup([])))

    def test_gpg_keychain_reaches_the_suite_its_installer_belongs_to(self) -> None:
        suite = self.suites(gpg_receipts(), "org.gpgtools.gpgkeychain")["org.gpgtools.gpgkeychain"]
        self.assertEqual(suite["recipe"], "GPGSuite")
        self.assertEqual(suite["owning_receipt"], "org.gpgtools.gpgkeychain.pkg")
        self.assertEqual(suite["package_ids"], sorted(GPG_IDS))
        self.assertEqual(suite["installed_utc"], "2026-01-30T07:13:21Z")

    def test_a_vendor_whose_packages_arrived_separately_is_not_a_suite(self) -> None:
        # The same ids, each installed a day apart: one vendor's separate products.
        apart = [
            receipt(package_id, SUITE_EPOCH + 86400 * position)
            for position, package_id in enumerate(GPG_IDS)
        ]
        self.assertEqual(self.suites(apart, "org.gpgtools.gpgkeychain"), {})

    def test_two_packages_in_one_second_are_not_enough(self) -> None:
        pair = [receipt("org.gpgtools.gpgkeychain.pkg"), receipt("org.gpgtools.key")]
        self.assertEqual(self.suites(pair, "org.gpgtools.gpgkeychain"), {})

    def test_a_vendor_directory_naming_several_products_names_no_suite(self) -> None:
        github = [
            receipt("com.github.desktop.pkg"),
            receipt("com.github.cli"),
            receipt("com.github.lfs"),
        ]
        self.assertEqual(self.suites(github, "com.github.desktop"), {})

    def test_an_app_with_no_receipt_of_its_own_is_not_asked(self) -> None:
        self.assertEqual(self.suites(gpg_receipts(), "org.gpgtools.gpgmail"), {})


class ClassifiedAsTheSuitesComponent(unittest.TestCase):
    def setUp(self) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        make_bundle(
            self.root,
            "GPG Keychain",
            {"CFBundleExecutable": "keychain", "CFBundleIdentifier": "org.gpgtools.gpgkeychain"},
            "keychain",
        )
        make_bundle(
            self.root,
            "Lonely",
            {"CFBundleExecutable": "lonely", "CFBundleIdentifier": "com.example.lonely"},
            "lonely",
        )
        self.installed = checks_autopkg.scan_installed_apps([self.root])

    def classify(self, configured: List[str]) -> Dict[str, checks_autopkg.MapEntry]:
        found = lookup(configured)
        bundle_ids = [bundle["bundle_id"] for bundle in self.installed.values()]
        suites = suite_components.suites_by_bundle(bundle_ids, gpg_receipts(), INDEX, found)
        entries = checks_autopkg.refresh_map_entries(
            self.installed,
            found,
            {},
            {},
            usage_index(),
            managed_index(),
            provenance_index([]),
            set(),
            INDEX,
            "",
            suites=suites,
        )
        return {entry["app"]: entry for entry in entries}

    def test_it_names_the_suite_and_what_its_install_needs(self) -> None:
        by_app = self.classify(["cl-recipes"])
        keychain = by_app["GPG Keychain"]
        self.assertEqual(keychain["state"], checks_autopkg.STATE_SUITE_COMPONENT)
        self.assertIn("one part of GPGSuite", keychain["recipe_note"])
        self.assertIn("GPGSuite.install is in cl-recipes, which is added", keychain["recipe_note"])
        # No recipe is named on the entry, so nothing composes a command or a check from it.
        self.assertEqual(keychain["recipe"], "")
        self.assertEqual(by_app["Lonely"]["state"], checks_autopkg.STATE_NO_RECIPE)

    def test_an_unadded_repo_is_said(self) -> None:
        keychain = self.classify([])["GPG Keychain"]
        self.assertIn("GPGSuite.install is in cl-recipes, not added", keychain["recipe_note"])

    def test_the_window_confirms_it_and_the_no_recipe_row_does_not_name_it(self) -> None:
        by_app = self.classify([])
        support = os.path.join(self.root, "support")
        map_path = os.path.join(support, "autopkg-recipe-map.json")
        checks_autopkg.write_recipe_map(map_path, list(by_app.values()), self.installed)
        with unittest.mock.patch.object(dtcommon, "log") as logged:
            findings = resolutions.resolve_autopkg_overrides(
                {"autopkg": {"recipe_map_path": map_path}}
            )
        verified = resolutions.build_verifications(os.path.join(support, "status.json"))
        blocking_names = [item["name"] for row in findings for item in row["items"]]
        self.assertFalse([name for name in blocking_names if "GPG Keychain" in name])
        self.assertTrue([name for name in blocking_names if "Lonely" in name], "the control")
        suite_rows = [row for row in verified if "one part of a suite" in str(row["title"])]
        self.assertEqual(len(suite_rows), 1)
        self.assertEqual(suite_rows[0]["category"], "autopkg-recipes")
        self.assertIn("one part of GPGSuite", suite_rows[0]["items"][0]["name"])
        self.assertFalse([call for call in logged.call_args_list if "nothing handles" in str(call)])

    def test_the_details_name_it(self) -> None:
        by_state = checks_autopkg.group_by_state(list(self.classify([]).values()))
        lines = checks_autopkg.describe_map(self.installed, by_state, "", "fixture")
        self.assertIn("  one part of a suite the org has recipes for: 1", lines)
        self.assertTrue([line for line in lines if line.startswith("    suite component: GPG")])


class TheSuitesReceiptsAreTheComponentsRow(unittest.TestCase):
    def test_every_package_of_the_suite_is_covered_by_the_app(self) -> None:
        path = "/Applications/GPG Keychain.app"
        covered = pkg_receipts.covered_products({}, [], [], {"org.gpgtools.pinentry.pkg": path})
        self.assertEqual(covered["org.gpgtools.pinentry.pkg"], (pkg_receipts.DISPOSITION_APP, path))


if __name__ == "__main__":
    unittest.main()
