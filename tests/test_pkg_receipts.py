"""Installer packages on record: read through the shared session, exempted, matched, compared.

Every receipt, recipe repo, munki catalog and autopkg answer here is a fixture. The runner raises
on anything it was not scripted for, so "never asked" is an assertion rather than an absence.
"""

import contextlib
import datetime
import io
import json
import os
import plistlib
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import app_provenance
import app_usage
import artifacts
import categories
import checks_autopkg
import cli_removal
import cli_tools
import dependencies
import jetbrains_toolbox
import munki_managed
import osquery_client
import pkg_receipts
import recipe_index
import resolution_model
import resolutions
from test_executable_absence import managed_index, provenance_index, usage_index

OUTSET_ID = "io.macadmins.Outset"
WIDGET_ID = "com.example.widget"
PYTHON_ID = "io.macadmins.python.recommended"
INDEX: Dict[str, Any] = {
    "shortnames": {
        "Outset.download": ["com.github.dataJAR-recipes.download.Outset"],
        "outset.install": ["com.github.grahamgilbert.install.outset"],
        "Widget.download": ["com.github.example.download.Widget"],
        "Widget.install": ["com.github.example.install.Widget"],
        "MacadminsPython.download": ["com.github.jazzace.download.MacadminsPython"],
        "Gadget.download": ["com.github.elsewhere.download.Gadget"],
        "Gadget.install": ["com.github.elsewhere.install.Gadget"],
        "Sprocket.download": ["com.github.example.download.Sprocket"],
        "Sprocket.install": ["com.github.elsewhere.install.Sprocket"],
        "DFUBlaster.download": ["com.github.kevinmcox.download.DFUBlaster"],
    },
    "identifiers": {
        "com.github.dataJAR-recipes.download.Outset": {
            "name": "Outset",
            "path": "Outset/Outset.download.recipe",
            "repo": "autopkg/dataJAR-recipes",
        },
        "com.github.grahamgilbert.install.outset": {
            "name": "Outset",
            "path": "outset/outset.install.recipe",
            "repo": "autopkg/grahamgilbert-recipes",
        },
        "com.github.example.download.Widget": {
            "name": "Widget",
            "path": "Widget/Widget.download.recipe",
            "repo": "autopkg/example",
        },
        "com.github.example.install.Widget": {
            "name": "Widget",
            "path": "Widget/Widget.install.recipe",
            "repo": "autopkg/example",
        },
        "com.github.jazzace.download.MacadminsPython": {
            "name": "MacadminsPython",
            "path": "MacadminsPython.download.recipe",
            "repo": "autopkg/jazzace-recipes",
        },
        "com.github.elsewhere.download.Gadget": {
            "name": "Gadget",
            "path": "Gadget.download.recipe",
            "repo": "autopkg/elsewhere",
        },
        "com.github.elsewhere.install.Gadget": {
            "name": "Gadget",
            "path": "Gadget.install.recipe",
            "repo": "autopkg/elsewhere",
        },
        # Its .download is in a repo that is added and its .install in one that is not.
        "com.github.example.download.Sprocket": {
            "name": "Sprocket",
            "path": "Sprocket/Sprocket.download.recipe",
            "repo": "autopkg/example",
        },
        "com.github.elsewhere.install.Sprocket": {
            "name": "Sprocket",
            "path": "Sprocket.install.recipe",
            "repo": "autopkg/elsewhere",
        },
        "com.github.kevinmcox.download.DFUBlaster": {
            "name": "DFUBlaster",
            "path": "DFUBlaster/DFUBlaster.download.recipe",
            "repo": "autopkg/kevinmcox-recipes",
        },
    },
}
CONFIGURED_REPOS = ["dataJAR-recipes", "grahamgilbert-recipes", "example", "jazzace-recipes"]
INSTALLED = 1_700_000_000.0


def managed(
    receipt_ids: Optional[List[str]] = None,
    read: bool = True,
    catalog_ids: Optional[List[str]] = None,
    by_item: Optional[Dict[str, List[str]]] = None,
) -> munki_managed.ManagedIndex:
    """`by_item` adds enforced items and the ids each lists to `receipt_ids` as well."""
    # A dict comprehension copying each item's ids into a set.
    items = {name: set(ids) for name, ids in (by_item or {}).items()}
    enforced = set(receipt_ids or []).union(*items.values())
    return {
        "available": True,
        "reason": "",
        "item_count": len(receipt_ids or []) + len(items),
        "mapped_paths": set(),
        "mapped_names": set(),
        "unmapped_items": [],
        "catalog_source": "fixture",
        "fallback_report": "",
        "fallback_age_hours": 0.0,
        "receipt_ids": enforced,
        "receipt_ids_by_item": items,
        "receipt_ids_read": read,
        "catalog_receipt_ids": enforced | set(catalog_ids or []),
        "last_run": None,
    }


class ScriptedRunner:
    """Answers the download checks and the `pkgutil` reads it was given; raises on anything else.

    `files` answers `pkgutil --files` for the staleness guard and `payloads` for the orphan check;
    both ask the same unfiltered list, so a package `files` names is answered from it.
    """

    def __init__(
        self,
        versions: Dict[str, str],
        files: Optional[Dict[str, Optional[str]]] = None,
        payloads: Optional[Dict[str, Optional[str]]] = None,
    ) -> None:
        self.versions = versions
        self.files = files or {}
        self.payloads = payloads or {}
        self.asked: List[List[str]] = []

    def __call__(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        self.asked.append(list(argv))
        if argv[0] == pkg_receipts.PKGUTIL:
            # Both readers ask the unfiltered `--files` now, so one package has one list:
            # `files` when a test scripts it, else `payloads`.
            scripted = self.files if argv[-1] in self.files else self.payloads
            if argv[-1] not in scripted:
                raise AssertionError("pkgutil {} asked about {}".format(argv[1:-1], argv[-1]))
            listing = scripted[argv[-1]]
            # None scripts a failed read, which pkgutil reports with a nonzero exit.
            if listing is None:
                return 1, "", "No receipt for '{}' found at '/'.".format(argv[-1])
            return 0, listing, ""
        target = next(part for part in argv if part.endswith(".download"))
        if target not in self.versions:
            raise AssertionError("autopkg asked to check {}".format(target))
        return 0, "{{'version': '{}'}}".format(self.versions[target]), ""

    def checked(self) -> List[str]:
        return [
            argv[-1] if "-k" not in argv else argv[argv.index("-k") - 1]
            for argv in self.asked
            if argv[0] != pkg_receipts.PKGUTIL
        ]


class ReceiptCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-receipts-")
        self.addCleanup(shutil.rmtree, self.root)
        self.support = os.path.join(self.root, "support")
        self.repos = os.path.join(self.root, "RecipeRepos")
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        for directory in (self.support, self.repos, self.overrides):
            os.makedirs(directory)
        self.status_path = os.path.join(self.support, "status.json")
        self.config: Dict[str, Any] = {
            "status_path": self.status_path,
            "autopkg": {"override_dirs": [self.overrides], "receipt_currency_enabled": True},
        }
        patcher = unittest.mock.patch.object(pkg_receipts, "RECIPE_REPOS_ROOT", self.repos)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.lookup = recipe_index.build_lookup(INDEX, CONFIGURED_REPOS)

    def recipe_naming(self, package_id: str, filename: str = "Outset.munki.recipe") -> str:
        directory = os.path.join(self.repos, "com.example.recipes", "Outset")
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, filename)
        with open(path, "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": "com.example.munki.Outset",
                    "Input": {"pkginfo": {"receipts": [{"packageid": package_id}]}},
                },
                handle,
            )
        return path

    def receipt(
        self, package_id: str, version: str, location: str = "/", installer: str = "installer"
    ) -> pkg_receipts.Receipt:
        return {
            "package_id": package_id,
            "version": version,
            "location": location,
            "install_epoch": INSTALLED,
            "receipt_path": os.path.join(self.root, "receipts", package_id + ".plist"),
            "installer": installer,
        }

    def survey(
        self,
        receipts: List[pkg_receipts.Receipt],
        runner: ScriptedRunner,
        index: Optional[munki_managed.ManagedIndex] = None,
        covered: Optional[Dict[str, Tuple[str, str]]] = None,
        override_stems: Optional[Dict[str, Tuple[str, str]]] = None,
        repo_root: str = "",
        tool_paths: Tuple[str, ...] = (),
    ) -> Dict[str, pkg_receipts.ReceiptRecord]:
        records = pkg_receipts.survey(
            self.config,
            receipts,
            self.lookup,
            INDEX,
            index or managed(),
            covered or {},
            override_stems or {},
            "/usr/local/bin/autopkg",
            "",
            runner,
            repo_root=repo_root,
            tool_paths=tool_paths,
        )
        return {record["package_id"]: record for record in records}


class ReadingReceipts(ReceiptCase):
    def test_the_shared_session_answers_and_apple_and_duplicates_are_dropped(self) -> None:
        rows = [
            {
                "package_id": OUTSET_ID,
                "version": "4.3.0.1",
                "location": "usr/local/outset",
                "install_time": "100",
                "path": "/private/var/db/receipts/io.macadmins.Outset.plist",
            },
            {
                "package_id": OUTSET_ID,
                "version": "4.3.0.2",
                "location": "usr/local/outset",
                "install_time": "200",
                "path": "/Library/Receipts/io.macadmins.Outset.plist",
                "installer_name": "appstored",
            },
            {
                "package_id": "com.apple.pkg.CLTools_Executables",
                "version": "16",
                "location": "/",
                "install_time": "50",
                "path": "/x.plist",
            },
        ]
        session: Dict[str, Any] = {"manager": object()}
        refuse_plists = unittest.mock.patch.object(
            pkg_receipts.binary_version, "receipt_catalog", side_effect=AssertionError("plists")
        )
        with (
            unittest.mock.patch.object(osquery_client, "query", return_value=(rows, None)) as asked,
            refuse_plists,
        ):
            receipts, source, error = pkg_receipts.read_receipts(session)
        self.assertEqual(error, "")
        self.assertEqual(source, pkg_receipts.SOURCE_OSQUERY)
        self.assertEqual(asked.call_args.args[1], pkg_receipts.RECEIPTS_SQL)
        self.assertEqual([receipt["package_id"] for receipt in receipts], [OUTSET_ID])
        # The newer of the two rows, with its relative location anchored.
        self.assertEqual(receipts[0]["version"], "4.3.0.2")
        self.assertEqual(receipts[0]["location"], "/usr/local/outset")
        self.assertEqual(receipts[0]["installer"], "appstored")

    def test_the_query_excludes_apple_where_it_is_asked(self) -> None:
        self.assertIn("package_id NOT LIKE 'com.apple.%'", pkg_receipts.RECEIPTS_SQL)
        self.assertIn("FROM package_receipts", pkg_receipts.RECEIPTS_SQL)

    def write_receipt(self, directory: str, package_id: str, version: str) -> None:
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, package_id + ".plist"), "wb") as handle:
            plistlib.dump(
                {
                    "PackageIdentifier": package_id,
                    "PackageVersion": version,
                    "InstallPrefixPath": "usr/local/outset",
                    "InstallProcessName": "appstored",
                    "InstallDate": datetime.datetime(2026, 10, 1),
                },
                handle,
            )

    def test_no_session_reads_the_plists_and_spawns_nothing(self) -> None:
        directory = os.path.join(self.root, "receipts")
        self.write_receipt(directory, OUTSET_ID, "4.3.0.22014")
        self.write_receipt(directory, "com.apple.pkg.Thing", "1.0")
        with unittest.mock.patch.object(
            osquery_client, "query", side_effect=AssertionError("no session to query")
        ):
            receipts, source, error = pkg_receipts.read_receipts(None, directory)
        self.assertEqual((source, error), (pkg_receipts.SOURCE_PLISTS, ""))
        self.assertEqual(
            [(r["package_id"], r["version"], r["location"]) for r in receipts],
            [(OUTSET_ID, "4.3.0.22014", "/usr/local/outset")],
        )
        # receipt_catalog does not include the installing process, so the plist is read for it.
        self.assertEqual(receipts[0]["installer"], "appstored")

    def test_a_refused_query_falls_back_to_the_plists(self) -> None:
        directory = os.path.join(self.root, "receipts")
        self.write_receipt(directory, OUTSET_ID, "4.3.0.22014")
        with unittest.mock.patch.object(osquery_client, "query", return_value=([], "no table")):
            receipts, source, _ = pkg_receipts.read_receipts({"manager": object()}, directory)
        self.assertEqual(source, pkg_receipts.SOURCE_PLISTS)
        self.assertEqual(len(receipts), 1)

    def test_a_missing_receipts_directory_is_an_error_not_an_empty_machine(self) -> None:
        receipts, _, error = pkg_receipts.read_receipts(None, os.path.join(self.root, "absent"))
        self.assertEqual(receipts, [])
        self.assertIn("no receipts directory", error)


class Survey(ReceiptCase):
    def test_a_recipe_naming_the_id_is_compared_and_blocks_with_make_override(self) -> None:
        evidence = self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"}, {OUTSET_ID: ""}, {OUTSET_ID: ""}
        )
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014")], runner)[OUTSET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_COMPARED)
        self.assertEqual(record["match"], pkg_receipts.MATCH_RECIPE_NAMES_ID)
        self.assertEqual(record["evidence"], evidence)
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        # The install's own shortname, not the lookup key: grahamgilbert spells it `outset`.
        self.assertEqual(record["command"], "autopkg make-override outset.install")
        self.assertTrue(record["blocks"])
        self.assertEqual(runner.checked(), ["Outset.download"])

    def test_an_existing_override_is_run_by_its_identifier(self) -> None:
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"}, {OUTSET_ID: ""}, {OUTSET_ID: ""}
        )
        stems = {"outsetinstall": ("/x/Outset.install.recipe", "local.install.Outset")}
        record = self.survey(
            [self.receipt(OUTSET_ID, "4.3.0.22014")], runner, override_stems=stems
        )[OUTSET_ID]
        self.assertEqual(record["command"], "autopkg run local.install.Outset")
        self.assertTrue(record["blocks"])

    def test_current_does_not_block(self) -> None:
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner({"Outset.download": "4.3.0.22014"}, payloads={OUTSET_ID: ""})
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014")], runner)[OUTSET_ID]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_CURRENT)
        self.assertFalse(record["blocks"])

    def test_munki_enforced_packages_are_never_compared(self) -> None:
        runner = ScriptedRunner({})
        record = self.survey(
            [self.receipt(PYTHON_ID, "3.14.5")], runner, index=managed([PYTHON_ID])
        )[PYTHON_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_MUNKI)
        self.assertEqual(runner.asked, [])

    def test_the_curated_id_reaches_its_recipe_when_munki_does_not_enforce_it(self) -> None:
        runner = ScriptedRunner(
            {"MacadminsPython.download": "3.15.1"}, {PYTHON_ID: ""}, {PYTHON_ID: ""}
        )
        record = self.survey([self.receipt(PYTHON_ID, "3.14.5")], runner)[PYTHON_ID]
        self.assertEqual(record["match"], pkg_receipts.MATCH_KNOWN_ID)
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        # No `.install` anywhere, so nothing one command closes: reported, never blocking.
        self.assertEqual(record["command"], "")
        self.assertFalse(record["blocks"])

    def test_an_unread_munki_catalog_never_lets_a_package_block(self) -> None:
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"}, {OUTSET_ID: ""}, {OUTSET_ID: ""}
        )
        record = self.survey(
            [self.receipt(OUTSET_ID, "4.3.0.22014")], runner, index=managed(read=False)
        )[OUTSET_ID]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertFalse(record["blocks"])
        self.assertIn("munki's catalog was not read", record["note"])
        self.assertEqual(record["command"], "", "an update for a package munki may enforce")

    def test_an_app_the_bundle_scan_found_is_not_reported_twice(self) -> None:
        runner = ScriptedRunner({})
        covered = pkg_receipts.covered_products(
            {
                "Widget": {
                    "bundle_id": WIDGET_ID,
                    "path": "/Applications/Widget.app",
                    "version": "1",
                }
            },
            [],
            [],
        )
        record = self.survey([self.receipt(WIDGET_ID, "1.0")], runner, covered=covered)[WIDGET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_APP)
        self.assertEqual(record["covered_by"], "/Applications/Widget.app")
        self.assertEqual(runner.asked, [])

    def test_a_product_the_cli_survey_compared_is_not_reported_twice(self) -> None:
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner({})
        covered = pkg_receipts.covered_products(
            {},
            [],
            [
                {
                    "name": "outset",
                    "path": "/usr/local/bin/outset",
                    "recipe": "Outset",
                    "install_recipe": "outset",
                }
            ],
        )
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014")], runner, covered=covered)[
            OUTSET_ID
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_CLI)
        self.assertEqual(runner.asked, [])

    def test_a_name_match_is_shown_and_never_compared(self) -> None:
        runner = ScriptedRunner({}, payloads={"com.vendor.pkg.Widget": ""})
        record = self.survey([self.receipt("com.vendor.pkg.Widget", "1.0")], runner)[
            "com.vendor.pkg.Widget"
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NAME_ONLY)
        self.assertEqual(record["recipe"], "Widget")
        self.assertEqual(runner.checked(), [])
        self.assertFalse(record["blocks"])

    def test_no_recipe_is_its_own_disposition(self) -> None:
        runner = ScriptedRunner({}, payloads={"com.vendor.Unheard": ""})
        record = self.survey([self.receipt("com.vendor.Unheard", "1.0")], runner)[
            "com.vendor.Unheard"
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NO_RECIPE)

    def test_an_install_recipe_autopkg_cannot_reach_does_not_block(self) -> None:
        """Gadget's repo is not added and no override exists, so `make-override` would fail."""
        self.recipe_naming("com.vendor.gadget", "Gadget.munki.recipe")
        runner = ScriptedRunner({}, {}, {"com.vendor.gadget": ""})
        record = self.survey([self.receipt("com.vendor.gadget", "1.0")], runner)[
            "com.vendor.gadget"
        ]
        self.assertEqual(record["command"], "")
        self.assertFalse(record["blocks"])
        self.assertIn("repo not added", record["note"])
        self.assertEqual(runner.checked(), [])

    def test_a_reachable_download_does_not_make_the_install_reachable(self) -> None:
        """Sprocket.download's repo is added and Sprocket.install's is not."""
        self.recipe_naming("com.vendor.sprocket", "Sprocket.munki.recipe")
        runner = ScriptedRunner(
            {"Sprocket.download": "2.0"},
            {"com.vendor.sprocket": ""},
            {"com.vendor.sprocket": ""},
        )
        record = self.survey([self.receipt("com.vendor.sprocket", "1.0")], runner)[
            "com.vendor.sprocket"
        ]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        # `make-override Sprocket.install` names a recipe autopkg cannot resolve here.
        self.assertEqual(record["command"], "")
        self.assertFalse(record["blocks"])
        self.assertIn("elsewhere", record["note"])

    def test_a_file_rewritten_since_the_receipt_makes_it_unknown(self) -> None:
        """A self-updating package: its receipt says the old version, the files say otherwise."""
        location = os.path.join(self.root, "payload")
        os.makedirs(os.path.join(location, "bin"))
        payload = os.path.join(location, "bin", "outset")
        with open(payload, "w") as handle:
            handle.write("new")
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"},
            {OUTSET_ID: "bin\nbin/outset\n"},
            {OUTSET_ID: ""},
        )
        receipt = self.receipt(OUTSET_ID, "4.3.0.22014", location)
        record = self.survey([receipt], runner)[OUTSET_ID]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertFalse(record["blocks"])
        self.assertIn(payload, record["note"])

    def test_a_payload_list_that_will_not_read_is_unknown_not_empty(self) -> None:
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"}, {OUTSET_ID: None}, {OUTSET_ID: ""}
        )
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014")], runner)[OUTSET_ID]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertFalse(record["blocks"])
        self.assertIn("pkgutil --files", record["note"])

    def test_a_file_no_newer_than_the_receipt_keeps_it_behind(self) -> None:
        location = os.path.join(self.root, "payload")
        os.makedirs(location)
        payload = os.path.join(location, "outset")
        with open(payload, "w") as handle:
            handle.write("old")
        os.utime(payload, (INSTALLED, INSTALLED))
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"}, {OUTSET_ID: "outset\n"}, {OUTSET_ID: ""}
        )
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014", location)], runner)[OUTSET_ID]
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertTrue(record["blocks"])

    def test_a_package_munki_only_catalogs_is_it_delivered_and_never_compared(self) -> None:
        """Outset here: in the catalog, enforced by no manifest this Mac resolves."""
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner({})
        record = self.survey(
            [self.receipt(OUTSET_ID, "4.3.0.22014")], runner, managed(catalog_ids=[OUTSET_ID])
        )[OUTSET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_IT)
        self.assertFalse(record["blocks"])
        self.assertEqual(runner.asked, [])

    def test_a_package_mdm_installed_is_it_delivered(self) -> None:
        runner = ScriptedRunner({})
        record = self.survey(
            [self.receipt(OUTSET_ID, "4.3.0.22014", installer="appstored")], runner
        )[OUTSET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_IT)
        self.assertEqual(runner.asked, [])

    def bootstrap_case(
        self, bootstrap_lists_outset: bool, bootstrap_reads: bool = True, rewritten: bool = False
    ) -> pkg_receipts.ReceiptRecord:
        """A bootstrap pkg MDM installed, which contains Outset's files when told to."""
        location = os.path.join(self.root, "payload")
        os.makedirs(location)
        for name in ("outset", "depnotify"):
            path = os.path.join(location, name)
            with open(path, "w") as handle:
                handle.write(name)
            # Left at its write time when `rewritten`: newer than the receipt's install.
            if not (rewritten and name == "outset"):
                os.utime(path, (INSTALLED, INSTALLED))
        self.recipe_naming(OUTSET_ID)
        bootstrap_files = "depnotify\noutset\n" if bootstrap_lists_outset else "depnotify\n"
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"},
            {
                OUTSET_ID: "outset\n",
                "com.example.bootstrap": bootstrap_files if bootstrap_reads else None,
            },
            {OUTSET_ID: ""},
        )
        receipts = [
            self.receipt(OUTSET_ID, "4.3.0.22014", location),
            self.receipt("com.example.bootstrap", "8.0", location, "appstored"),
        ]
        return self.survey(receipts, runner)[OUTSET_ID]

    def test_a_package_the_bootstrap_also_laid_down_is_it_delivered(self) -> None:
        record = self.bootstrap_case(bootstrap_lists_outset=True)
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_IT)
        self.assertFalse(record["blocks"])
        self.assertIn("com.example.bootstrap", record["note"])

    def test_sharing_only_unrelated_files_with_the_bootstrap_still_blocks(self) -> None:
        # The other half of the test above: the exemption is the shared file, not the bootstrap's
        # mere presence.
        record = self.bootstrap_case(bootstrap_lists_outset=False)
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_COMPARED)
        self.assertTrue(record["blocks"])

    def test_a_bootstrap_whose_file_list_will_not_read_cannot_rule_out_it(self) -> None:
        # Unread is not "claims nothing": the bootstrap may contain this package's files.
        record = self.bootstrap_case(bootstrap_lists_outset=True, bootstrap_reads=False)
        self.assertFalse(record["blocks"])
        self.assertIn("com.example.bootstrap", record["note"])
        self.assertIn("could not be read", record["note"])

    def test_a_rewritten_file_is_unknown_even_when_the_bootstrap_will_not_read(self) -> None:
        # The receipt no longer describes the disk, which decides currency before who delivers.
        record = self.bootstrap_case(
            bootstrap_lists_outset=True, bootstrap_reads=False, rewritten=True
        )
        self.assertEqual(record["currency"], cli_tools.CURRENCY_UNKNOWN)
        self.assertFalse(record["blocks"])
        self.assertIn("written after the receipt", record["note"])

    def test_currency_off_asks_nothing_and_blocks_nothing(self) -> None:
        self.config["autopkg"]["receipt_currency_enabled"] = False
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner({}, payloads={OUTSET_ID: ""})
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014")], runner)[OUTSET_ID]
        self.assertEqual(record["currency"], pkg_receipts.CURRENCY_NOT_COMPARED)
        self.assertFalse(record["blocks"])
        # The orphan check's one local read; nothing upstream and no staleness guard.
        self.assertEqual(runner.asked, [[pkg_receipts.PKGUTIL, "--files", OUTSET_ID]])

    def test_no_receipts_walks_no_repo_and_writes_no_cache(self) -> None:
        with unittest.mock.patch.object(
            pkg_receipts, "scan_recipes", side_effect=AssertionError("walked")
        ):
            self.assertEqual(self.survey([], ScriptedRunner({})), {})
        self.assertEqual(os.listdir(self.support), [])

    def test_the_recipe_scan_is_cached_until_a_repo_moves(self) -> None:
        self.recipe_naming(OUTSET_ID)
        first = pkg_receipts.recipes_naming([OUTSET_ID], self.config, self.support)
        with unittest.mock.patch.object(
            pkg_receipts, "scan_recipes", side_effect=AssertionError("re-walked")
        ):
            self.assertEqual(
                pkg_receipts.recipes_naming([OUTSET_ID], self.config, self.support), first
            )
        # A new repo dates the token afresh, so the next ask walks again.
        os.makedirs(os.path.join(self.repos, "com.example.other"))
        with unittest.mock.patch.object(pkg_receipts, "scan_recipes", return_value={}) as walked:
            pkg_receipts.recipes_naming([OUTSET_ID], self.config, self.support)
        walked.assert_called_once()

    def test_an_id_never_matches_inside_a_longer_one(self) -> None:
        self.recipe_naming("com.googlecode.munki.core")
        found = pkg_receipts.scan_recipes(["com.googlecode.munki"], [self.repos])
        self.assertEqual(found, {})


MUNKI_PYTHON_ID = "com.googlecode.munki.python"
MUNKITOOLS_IDS = [
    "com.googlecode.munki." + part
    for part in ("admin", "app", "app_usage", "core", "launchd", "libs", "pythonlibs")
]
DFU_ID = "com.twocanoes.pkg.DFU-Blaster"
SHIPPED_STAGING_PREFIXES = pkg_receipts.STAGING_PREFIXES


class MunkiComponents(ReceiptCase):
    """A leftover component of a package munki enforces is munki's, not a name match's."""

    def test_an_id_whose_family_one_enforced_item_lists_is_munkis(self) -> None:
        # No payload scripted: a munki component is settled before the disk is asked anything.
        runner = ScriptedRunner({})
        record = self.survey(
            [self.receipt(MUNKI_PYTHON_ID, "3.12.2.4689")],
            runner,
            managed(by_item={"munkitools": MUNKITOOLS_IDS}),
        )[MUNKI_PYTHON_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_MUNKI)
        self.assertIn("munkitools", record["covered_by"])
        self.assertIn("7", record["covered_by"])
        self.assertEqual(record["match"], "")
        self.assertEqual(runner.asked, [])

    def test_a_vendor_prefix_spread_over_unrelated_items_is_not(self) -> None:
        # The trap: one organization's prefix on nine items, one package each.
        items = {
            "item{}".format(number): ["com.example.cpe.pkg.tool{}".format(number)]
            for number in range(9)
        }
        package_id = "com.example.cpe.pkg.Unlisted"
        runner = ScriptedRunner({}, payloads={package_id: ""})
        record = self.survey([self.receipt(package_id, "1.0")], runner, managed(by_item=items))[
            package_id
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NO_RECIPE)

    def test_two_siblings_in_one_item_are_under_the_bar(self) -> None:
        package_id = "com.vendor.suite.third"
        runner = ScriptedRunner({}, payloads={package_id: ""})
        record = self.survey(
            [self.receipt(package_id, "1.0")],
            runner,
            managed(by_item={"suite": ["com.vendor.suite.first", "com.vendor.suite.second"]}),
        )[package_id]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NO_RECIPE)

    def test_a_longer_or_shorter_family_is_not_the_same_family(self) -> None:
        # `com.googlecode.munki` itself and `com.googlecode.munki.app.extra` share no family with
        # munkitools' ids: the family is everything before the last dot, compared exactly.
        index = managed(by_item={"munkitools": MUNKITOOLS_IDS})
        self.assertEqual(pkg_receipts.munki_family_item("com.googlecode.munki", index), ("", 0))
        self.assertEqual(
            pkg_receipts.munki_family_item("com.googlecode.munki.app.extra", index), ("", 0)
        )
        self.assertEqual(pkg_receipts.munki_family_item("nodots", index), ("", 0))

    def test_the_verification_names_the_item(self) -> None:
        record = pkg_receipts.new_record(self.receipt(MUNKI_PYTHON_ID, "3.12.2.4689"))
        record["disposition"] = pkg_receipts.DISPOSITION_MUNKI
        record["covered_by"] = "munki item munkitools, which lists 7 of its family"
        artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            {"source": "fixture", "error": "", "packages": [record]},
        )
        rows = pkg_receipts.verifications(self.status_path)
        self.assertEqual(
            [entry["name"] for row in rows for entry in row["items"]],
            [MUNKI_PYTHON_ID + " 3.12.2.4689 (munki item munkitools, which lists 7 of its family)"],
        )


class AnOlderArtifactIsRefused(ReceiptCase):
    def test_a_schema_1_artifact_hands_over_no_command(self) -> None:
        # Written before an unread munki catalog withheld commands, it republished
        # `pkgutil --forget` for a package munki may enforce.
        record = pkg_receipts.new_record(self.receipt(MUNKI_PYTHON_ID, "1.0"))
        record["disposition"] = pkg_receipts.DISPOSITION_ORPHANED
        record["command"] = "sudo pkgutil --forget " + MUNKI_PYTHON_ID
        artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            1,
            {"source": "fixture", "error": "", "packages": [record]},
        )
        rows = pkg_receipts.resolve(self.status_path) + pkg_receipts.verifications(self.status_path)
        self.assertNotIn("--forget", json.dumps(rows))


class Orphans(ReceiptCase):
    """A receipt whose payload is gone is offered `pkgutil --forget` and never compared."""

    def setUp(self) -> None:
        super().setUp()
        # The fixtures live in a temp directory, which is itself under a staging prefix
        # (`/var/folders`), so staging is pointed at a directory of the fixture's own.
        self.staging = os.path.join(self.root, "staging") + "/"
        patcher = unittest.mock.patch.object(pkg_receipts, "STAGING_PREFIXES", (self.staging,))
        patcher.start()
        self.addCleanup(patcher.stop)
        # Every orphan's command is planned from its lists (`orphan_removal`), which asks
        # `pkgutil` only where one is on disk: a fixture file, answered by `ScriptedRunner`.
        pkgutil = os.path.join(self.root, "sbin", "pkgutil")
        os.makedirs(os.path.dirname(pkgutil))
        with open(pkgutil, "w") as handle:
            handle.write("")
        for module in (cli_removal, pkg_receipts):
            located = unittest.mock.patch.object(module, "PKGUTIL", pkgutil)
            located.start()
            self.addCleanup(located.stop)

    def make_app(self, name: str) -> str:
        path = os.path.join(self.root, "Applications", name)
        os.makedirs(os.path.join(path, "Contents"))
        return path

    def test_a_gone_app_is_an_orphan_never_compared(self) -> None:
        # Outset's recipe would compare it; the missing app settles it first.
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"},
            payloads={OUTSET_ID: "Applications/Gone.app/Contents/Info.plist\n"},
        )
        record = self.survey([self.receipt(OUTSET_ID, "4.3.0.22014", self.root)], runner)[OUTSET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_ORPHANED)
        self.assertEqual(
            record["command"], "sudo pkgutil --forget io.macadmins.Outset", record["note"]
        )
        self.assertIn(os.path.join(self.root, "Applications", "Gone.app"), record["note"])
        self.assertEqual(runner.checked(), [])
        self.assertFalse(record["blocks"])

    def test_an_unread_munki_catalog_withholds_a_forget(self) -> None:
        # The orphan's `--forget` is as much munki's business: it reinstalls a package whose
        # receipt is gone.
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"},
            payloads={OUTSET_ID: "Applications/Gone.app/Contents/Info.plist\n"},
        )
        with unittest.mock.patch.object(
            pkg_receipts, "orphan_command", side_effect=AssertionError("planned for nothing")
        ):
            record = self.survey(
                [self.receipt(OUTSET_ID, "4.3.0.22014", self.root)],
                runner,
                index=managed(read=False),
            )[OUTSET_ID]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_ORPHANED)
        self.assertEqual(record["command"], "")
        self.assertIn(pkg_receipts.MUNKI_UNREAD_NOTE, record["note"])
        self.assertIn("Gone.app", record["note"], "what was measured is still said")

    def test_an_unread_munki_report_is_named_by_its_reason(self) -> None:
        # osqueryi unusable: the report, not a catalog, is what did not read, and the row said
        # "munki's catalog was not read".
        self.recipe_naming(OUTSET_ID)
        runner = ScriptedRunner(
            {"Outset.download": "4.3.0.22031"},
            payloads={OUTSET_ID: "Applications/Gone.app/Contents/Info.plist\n"},
        )
        unread = managed(read=False)
        unread["available"], unread["reason"] = False, "osqueryi is unusable"
        record = self.survey(
            [self.receipt(OUTSET_ID, "4.3.0.22014", self.root)], runner, index=unread
        )[OUTSET_ID]
        self.assertEqual(record["command"], "")
        self.assertIn("munki's report was not read (osqueryi is unusable)", record["note"])
        self.assertNotIn("catalog", record["note"])

    def test_the_forget_command_quotes_the_id(self) -> None:
        package_id = "com.vendor.$(touch x)"
        runner = ScriptedRunner({}, payloads={package_id: "Applications/Gone.app/Contents/x\n"})
        record = self.survey([self.receipt(package_id, "1.0", self.root)], runner)[package_id]
        self.assertEqual(
            record["command"],
            "sudo pkgutil --forget " + resolution_model.shell_argument(package_id),
        )
        self.assertNotIn(" com.vendor.$(", record["command"])

    def test_an_app_on_disk_is_not_an_orphan_however_many_files_it_lost(self) -> None:
        self.make_app("Widget.app")
        listing = "".join("Applications/Widget.app/Contents/f{}\n".format(n) for n in range(5))
        runner = ScriptedRunner({}, payloads={"com.vendor.pkg.Widget": listing})
        record = self.survey([self.receipt("com.vendor.pkg.Widget", "1.0", self.root)], runner)[
            "com.vendor.pkg.Widget"
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NAME_ONLY)

    def test_the_install_location_can_be_the_app_itself(self) -> None:
        # Tailscale's receipt installs at `/Applications/Tailscale.app` and lists `Contents/...`;
        # the app inside it under PlugIns is not the payload's own.
        location = os.path.join(self.root, "Applications", "Tailscale.app")
        listing = "Contents/Info.plist\nContents/PlugIns/Share.app/Contents/Info.plist\n"
        self.assertEqual(
            pkg_receipts.orphaned_payload(
                [os.path.join(location, line) for line in listing.split()]
            ),
            location + " is",
        )

    def test_an_app_inside_a_framework_is_not_the_primary_bundle(self) -> None:
        framework = os.path.join(self.root, "munki", "Python.framework", "Versions", "3.12")
        os.makedirs(framework)
        present = os.path.join(framework, "Python")
        with open(present, "w") as handle:
            handle.write("x")
        nested = os.path.join(framework, "Resources", "Python.app", "Contents", "Info.plist")
        self.assertEqual(pkg_receipts.primary_app(nested), "")
        # With no app, the files decide: one of two present is not a majority missing.
        self.assertEqual(pkg_receipts.orphaned_payload([present, nested]), "")

    def test_with_no_app_a_majority_of_files_missing_is_an_orphan(self) -> None:
        present = os.path.join(self.root, "present")
        with open(present, "w") as handle:
            handle.write("x")
        gone = [os.path.join(self.root, "gone{}".format(n)) for n in range(2)]
        self.assertEqual(
            pkg_receipts.orphaned_payload([present] + gone), "2 of the 3 files it installed are"
        )
        self.assertEqual(pkg_receipts.orphaned_payload([present] + gone[:1]), "")

    def test_staged_and_appledouble_files_measure_nothing(self) -> None:
        # GPG Suite stages its payloads in /private/tmp; a sloppy build lists `._` forks.
        staged = self.staging + "org.example/install/Tool.app/Contents/Info.plist"
        fork = os.path.join(self.root, "Library", "Dialog", "._Dialog.app")
        self.assertEqual(pkg_receipts.orphaned_payload([staged, fork]), "")
        self.assertEqual(pkg_receipts.primary_app(fork), "")

    def test_a_payload_with_no_files_is_not_an_orphan(self) -> None:
        self.assertEqual(pkg_receipts.orphaned_payload([]), "")

    def test_the_shipped_staging_prefixes_cover_the_temp_directories(self) -> None:
        # The constant as shipped, captured at import before this class's patch.
        for prefix in ("/private/tmp/", "/tmp/", "/private/var/folders/", "/var/folders/"):
            self.assertIn(prefix, SHIPPED_STAGING_PREFIXES)

    def test_an_unreadable_bill_of_materials_is_unknown_not_orphaned(self) -> None:
        runner = ScriptedRunner({}, payloads={"com.vendor.Unheard": None})
        record = self.survey([self.receipt("com.vendor.Unheard", "1.0")], runner)[
            "com.vendor.Unheard"
        ]
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NO_RECIPE)

    def test_dfu_blaster_reaches_its_recipe_by_the_checked_table(self) -> None:
        self.config["autopkg"]["receipt_currency_enabled"] = False
        self.make_app("DFU Blaster Pro.app")
        runner = ScriptedRunner(
            {}, payloads={DFU_ID: "Applications/DFU Blaster Pro.app/Contents/Info.plist\n"}
        )
        record = self.survey([self.receipt(DFU_ID, "4.2.3282", self.root)], runner)[DFU_ID]
        self.assertEqual(record["match"], pkg_receipts.MATCH_KNOWN_ID)
        self.assertEqual(record["recipe"], "DFUBlaster")
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_COMPARED)

    def test_a_package_records_the_inventory_tools_its_payload_lists(self) -> None:
        # osquery's package lists `usr/local/bin/osqueryi` as the symlink it is, and a link
        # elsewhere on the search path reaches the listed file through its real path.
        self.config["autopkg"]["receipt_currency_enabled"] = False
        # Resolved, as `/` is on a Mac: the temp folder is under the `/var` link to `/private/var`.
        root = os.path.realpath(self.root)
        binary = os.path.join(root, "opt/osquery/lib/osquery.app/Contents/MacOS/osqueryd")
        os.makedirs(os.path.dirname(binary))
        with open(binary, "wb") as handle:
            handle.write(b"x")
        listed_link = os.path.join(root, "usr/local/bin/osqueryi")
        os.makedirs(os.path.dirname(listed_link))
        os.symlink(binary, listed_link)
        elsewhere = os.path.join(root, "home/bin/oq")
        os.makedirs(os.path.dirname(elsewhere))
        os.symlink(binary, elsewhere)
        unrelated = os.path.join(root, "home/bin/jq")
        with open(unrelated, "wb") as handle:
            handle.write(b"x")
        payload = "usr/local/bin/osqueryi\nopt/osquery/lib/osquery.app/Contents/MacOS/osqueryd\n"
        runner = ScriptedRunner({}, payloads={"io.osquery.agent": payload})
        record = self.survey(
            [self.receipt("io.osquery.agent", "5.24.1", root)],
            runner,
            tool_paths=(listed_link, elsewhere, unrelated),
        )["io.osquery.agent"]
        self.assertEqual(record["tools"], sorted([listed_link, elsewhere]))
        # A list that will not read names no tool: unread is not an empty payload either way.
        unread = self.survey(
            [self.receipt("io.osquery.agent", "5.24.1", root)],
            ScriptedRunner({}, payloads={"io.osquery.agent": None}),
            tool_paths=(listed_link,),
        )["io.osquery.agent"]
        self.assertEqual(unread["tools"], [])

    def orphan_record(self) -> Dict[str, Any]:
        record: Dict[str, Any] = dict(pkg_receipts.new_record(self.receipt(DFU_ID, "4.2.3282")))
        record.update(
            disposition=pkg_receipts.DISPOSITION_ORPHANED,
            command="sudo pkgutil --forget " + DFU_ID,
            note="/Applications/DFU Blaster Pro.app is no longer on disk",
        )
        return record

    def publish(self, records: List[Dict[str, Any]]) -> None:
        artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            {"source": "fixture", "error": "", "packages": records},
        )

    def test_the_row_is_optional_privileged_and_hands_over_the_forget(self) -> None:
        self.publish([self.orphan_record()])
        rows = pkg_receipts.resolve(self.status_path)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertFalse(row["blocks_light"])
        self.assertTrue(row["privileged"])
        self.assertEqual(row["walkthrough"], "forget-orphaned-receipt")
        self.assertEqual(row["items"][0]["command"], "sudo pkgutil --forget " + DFU_ID)
        self.assertIn("no file", row["command_note"])
        # The orphan is offered no update: no compared row names it.
        self.assertEqual(row["title"], "1 receipt for software no longer on disk")

    def test_a_recheck_after_the_forget_closes_the_row(self) -> None:
        record = self.orphan_record()
        self.publish([record])
        self.assertFalse(os.path.lexists(record["receipt_path"]))
        self.assertEqual(pkg_receipts.rechecked(self.status_path), ([], {}, ""))

    def test_a_recheck_before_the_forget_keeps_it(self) -> None:
        record = self.orphan_record()
        os.makedirs(os.path.dirname(record["receipt_path"]))
        with open(record["receipt_path"], "wb") as handle:
            plistlib.dump({"PackageVersion": "4.2.3282"}, handle)
        self.publish([record])
        rows, _, _ = pkg_receipts.rechecked(self.status_path)
        self.assertEqual([row["walkthrough"] for row in rows], ["forget-orphaned-receipt"])


class DowntimersOwnReceipt(ReceiptCase):
    """Downtimer's package receipt is never offered for forgetting, wherever the app runs from."""

    OWN = pkg_receipts.OWN_PACKAGE_ID
    LISTING = "Applications/Downtimer.app/Contents/Info.plist\n"

    def setUp(self) -> None:
        super().setUp()
        # As in Orphans: the temp directory is under `/var/folders`, a staging prefix.
        staging = (os.path.join(self.root, "staging") + "/",)
        patcher = unittest.mock.patch.object(pkg_receipts, "STAGING_PREFIXES", staging)
        patcher.start()
        self.addCleanup(patcher.stop)

    def publish(self, records: List[Dict[str, Any]]) -> None:
        artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            {"source": "fixture", "error": "", "packages": records},
        )

    def test_the_id_is_the_one_the_package_is_built_with(self) -> None:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(repo, "packaging", "build-info.plist"), "rb") as handle:
            self.assertEqual(plistlib.load(handle)["identifier"], self.OWN)

    def test_a_moved_app_leaves_it_off_the_orphans_and_their_forget_commands(self) -> None:
        # The receipt names /Applications/Downtimer.app; the copy runs from ~/Applications.
        runner = ScriptedRunner(
            {},
            payloads={self.OWN: self.LISTING, DFU_ID: "Applications/Gone.app/Contents/x\n"},
        )
        receipts = [
            self.receipt(self.OWN, "0.1.3", self.root),
            self.receipt(DFU_ID, "4.2", self.root),
        ]
        records = self.survey(receipts, runner)
        own = records[self.OWN]
        self.assertEqual(own["disposition"], pkg_receipts.DISPOSITION_OWN)
        self.assertEqual(own["command"], "")
        self.assertFalse(own["blocks"])
        self.assertEqual(records[DFU_ID]["disposition"], pkg_receipts.DISPOSITION_ORPHANED)
        details = pkg_receipts.describe(list(records.values()), "fixture", "")
        self.assertIn(" 1 orphaned,", details[0])
        self.assertFalse(any("forget " + self.OWN in line for line in details))
        self.publish([dict(record) for record in records.values()])
        rows = pkg_receipts.resolve(self.status_path)
        self.assertEqual([row["count"] for row in rows], [1])
        self.assertEqual(rows[0]["title"], "1 receipt for software no longer on disk")
        self.assertNotIn(self.OWN, " ".join(str(entry) for entry in rows[0]["items"]))

    def test_an_artifact_that_filed_it_orphaned_still_leaves_it_off_the_row(self) -> None:
        record: Dict[str, Any] = dict(pkg_receipts.new_record(self.receipt(self.OWN, "0.1.3")))
        record.update(
            disposition=pkg_receipts.DISPOSITION_ORPHANED,
            command="sudo pkgutil --forget " + self.OWN,
            note="/Applications/Downtimer.app is no longer on disk",
        )
        self.publish([record])
        self.assertEqual(pkg_receipts.resolve(self.status_path), [])

    def test_with_the_app_in_place_nothing_changes(self) -> None:
        os.makedirs(os.path.join(self.root, "Applications", "Downtimer.app", "Contents"))
        runner = ScriptedRunner({}, payloads={self.OWN: self.LISTING})
        record = self.survey([self.receipt(self.OWN, "0.1.3", self.root)], runner)[self.OWN]
        # What any other unclaimed receipt whose payload is present becomes with no recipe.
        self.assertEqual(record["disposition"], pkg_receipts.DISPOSITION_NO_RECIPE)


class InstallChain(ReceiptCase):
    """A package's `.install` is read for the package it builds, as an app's is for its bundle."""

    def widget_chain(self, pkg_request: Dict[str, Any]) -> None:
        """Widget.install over a Widget.pkg that builds `pkg_request`, where INDEX files them."""
        directory = os.path.join(self.repos, "com.github.autopkg.example", "Widget")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "Widget.install.recipe"), "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": "com.github.example.install.Widget",
                    "ParentRecipe": "com.github.example.pkg.Widget",
                    "Process": [
                        {"Processor": "Installer", "Arguments": {"pkg_path": "%pkg_path%"}}
                    ],
                },
                handle,
            )
        with open(os.path.join(directory, "Widget.pkg.recipe"), "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": "com.github.example.pkg.Widget",
                    "Input": {"NAME": "Widget"},
                    "Process": [
                        {"Processor": "PkgRootCreator"},
                        {"Processor": "PkgCreator", "Arguments": {"pkg_request": pkg_request}},
                    ],
                },
                handle,
            )

    def surveyed_widget(self) -> pkg_receipts.ReceiptRecord:
        self.recipe_naming(WIDGET_ID, "Widget.munki.recipe")
        # The orphan check reads the payload too; an empty listing is not an orphan.
        runner = ScriptedRunner(
            {"Widget.download": "2.0"}, {WIDGET_ID: ""}, payloads={WIDGET_ID: ""}
        )
        records = self.survey([self.receipt(WIDGET_ID, "1.0")], runner, repo_root=self.repos)
        return records[WIDGET_ID]

    def test_an_install_building_the_package_on_record_blocks_with_its_command(self) -> None:
        self.widget_chain({"id": WIDGET_ID})
        record = self.surveyed_widget()
        self.assertEqual(record["install_target"], recipe_index.INSTALL_TARGET_VERIFIED)
        self.assertEqual(record["command"], "autopkg make-override Widget.install")
        self.assertTrue(record["blocks"])

    def test_an_install_building_another_package_is_no_command_for_this_one(self) -> None:
        self.widget_chain({"id": "com.example.%NAME%.suite"})
        record = self.surveyed_widget()
        self.assertEqual(record["currency"], cli_tools.CURRENCY_BEHIND)
        self.assertEqual(record["install_target"], recipe_index.INSTALL_TARGET_MISMATCH)
        self.assertEqual(record["command"], "")
        self.assertFalse(record["blocks"])
        self.assertIn("builds com.example.Widget.suite, not com.example.widget", record["note"])

    def test_an_id_no_input_sets_is_unverified_and_still_a_command(self) -> None:
        self.widget_chain({"id": "%BUNDLE_ID%"})
        record = self.surveyed_widget()
        self.assertEqual(record["install_target"], recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertTrue(record["blocks"])

    def test_a_pkg_request_set_in_input_is_read_like_an_argument(self) -> None:
        directory = os.path.join(self.repos, "com.github.autopkg.example", "Widget")
        self.widget_chain({"id": WIDGET_ID})
        with open(os.path.join(directory, "Widget.pkg.recipe"), "wb") as handle:
            plistlib.dump(
                {
                    "Identifier": "com.github.example.pkg.Widget",
                    "Input": {"pkg_request": {"id": "com.example.other"}},
                    "Process": [{"Processor": "PkgCreator"}],
                },
                handle,
            )
        verdict, note = recipe_index.install_package(
            "com.github.example.install.Widget", INDEX, self.repos, WIDGET_ID
        )
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_MISMATCH)
        self.assertEqual(note, "builds com.example.other, not com.example.widget")

    def test_a_vendor_pkg_is_unverified_because_its_id_is_never_read(self) -> None:
        verdict, note = recipe_index.install_package(
            "com.github.example.install.Widget", INDEX, self.repos, WIDGET_ID
        )
        self.assertEqual(verdict, recipe_index.INSTALL_TARGET_UNVERIFIED)
        self.assertIn("not on disk", note)


class MunkiReceipts(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt-munki-receipts-")
        self.addCleanup(shutil.rmtree, self.root)

    def test_enforced_items_contribute_their_receipt_ids_and_others_do_not(self) -> None:
        catalog = [
            {"name": "python_recommended_signed", "receipts": [{"packageid": PYTHON_ID}]},
            {"name": "Outset", "receipts": [{"packageid": OUTSET_ID}]},
        ]
        with open(os.path.join(self.root, "all"), "wb") as handle:
            plistlib.dump(catalog, handle)
        self.assertEqual(
            munki_managed.read_catalog_receipts(self.root, {"python_recommended_signed"}),
            {PYTHON_ID},
        )
        # Every item's, enforced or not: the catalog listing Outset is what makes it IT's.
        self.assertEqual(
            munki_managed.read_catalog_receipts(self.root, None), {PYTHON_ID, OUTSET_ID}
        )

    def test_one_unreadable_catalog_makes_every_package_unknown(self) -> None:
        # Munki enforces Outset through `testing`, which did not read. The rest are not every
        # package munki enforces, so the answer is unknown rather than "only Python".
        with open(os.path.join(self.root, "production"), "wb") as handle:
            plistlib.dump(
                [{"name": "python_recommended_signed", "receipts": [{"packageid": PYTHON_ID}]}],
                handle,
            )
        with open(os.path.join(self.root, "testing"), "wb") as handle:
            handle.write(b"not a property list")
        for items in ({"python_recommended_signed", "Outset"}, None):
            with self.subTest(items=items):
                self.assertIsNone(munki_managed.read_catalog_receipts(self.root, items))
        # A catalog that reads but is not a list of pkginfo says nothing either.
        with open(os.path.join(self.root, "testing"), "wb") as handle:
            plistlib.dump({"name": "Outset"}, handle)
        self.assertIsNone(munki_managed.read_catalog_receipts(self.root, None))
        # Finder's dot files are not catalogs, and are not read as one.
        os.remove(os.path.join(self.root, "testing"))
        with open(os.path.join(self.root, ".DS_Store"), "wb") as handle:
            handle.write(b"\0Bud1")
        self.assertEqual(munki_managed.read_catalog_receipts(self.root, None), {PYTHON_ID})

    def test_a_helper_that_read_some_catalogs_is_not_trusted_for_the_rest(self) -> None:
        payload = json.dumps(
            {
                "catalog": [{"name": "python_recommended_signed", "receiptIDs": [PYTHON_ID]}],
                "errors": ["catalog unreadable: testing"],
            }
        )

        def partial(argv: Any, timeout: int = 0, **kwargs: Any) -> Tuple[int, str, str]:
            del argv, timeout, kwargs
            return 0, payload, ""

        with unittest.mock.patch.object(munki_managed.dtcommon, "run", partial):
            rows, error = munki_managed.catalog_via_helper("/helper", self.root)
        self.assertEqual(rows, [])
        self.assertIn("did not read every catalog", error)

    def test_an_unreadable_catalog_is_unknown_not_empty(self) -> None:
        self.assertIsNone(
            munki_managed.read_catalog_receipts(os.path.join(self.root, "absent"), {"x"})
        )

    def test_an_older_helper_without_the_field_is_unknown(self) -> None:
        rows = [{"name": "python_recommended_signed", "declaredPaths": []}]
        enforced = {"python_recommended_signed"}
        self.assertIsNone(munki_managed.receipts_from_helper_rows(rows, enforced))
        rows[0]["receiptIDs"] = [PYTHON_ID]
        self.assertEqual(
            munki_managed.receipts_from_helper_rows(rows, {"python_recommended_signed"}),
            {PYTHON_ID},
        )

    def test_receipts_are_kept_by_the_item_that_lists_them(self) -> None:
        catalog = [
            {"name": "munkitools", "receipts": [{"packageid": pid} for pid in MUNKITOOLS_IDS]},
            {"name": "Outset", "receipts": [{"packageid": OUTSET_ID}]},
        ]
        with open(os.path.join(self.root, "all"), "wb") as handle:
            plistlib.dump(catalog, handle)
        self.assertEqual(
            munki_managed.read_catalog_receipts_by_item(self.root, {"munkitools"}),
            {"munkitools": set(MUNKITOOLS_IDS)},
        )
        self.assertIsNone(
            munki_managed.read_catalog_receipts_by_item(os.path.join(self.root, "absent"), None)
        )
        rows = [
            {"name": "munkitools", "receiptIDs": MUNKITOOLS_IDS},
            {"name": "Outset", "receiptIDs": [OUTSET_ID]},
        ]
        self.assertEqual(
            munki_managed.receipts_by_item_from_helper_rows(rows, {"munkitools"}),
            {"munkitools": set(MUNKITOOLS_IDS)},
        )
        self.assertIsNone(munki_managed.receipts_by_item_from_helper_rows([{"name": "x"}], None))


class Resolver(ReceiptCase):
    def publish(self, records: List[Dict[str, Any]]) -> None:
        error = artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            {"source": "fixture", "error": "", "packages": records},
        )
        self.assertEqual(error, "")

    def record(self, **fields: Any) -> Dict[str, Any]:
        receipt = self.receipt(str(fields.get("package_id", OUTSET_ID)), "4.3.0.22014")
        base: Dict[str, Any] = dict(pkg_receipts.new_record(receipt))
        base.update(
            disposition=pkg_receipts.DISPOSITION_COMPARED,
            match="recipe-names-id",
            recipe="Outset",
            install_recipe="outset",
            upstream_version="4.3.0.22031",
            currency=cli_tools.CURRENCY_BEHIND,
            blocks=True,
            command="autopkg make-override outset.install",
        )
        base.update(fields)
        return base

    def write_receipt_plist(self, path: str, version: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as handle:
            plistlib.dump({"PackageVersion": version}, handle)

    def test_blocking_and_advisory_rows_are_separate(self) -> None:
        self.publish(
            [
                self.record(),
                self.record(package_id="com.vendor.a", blocks=False, command="", note="no install"),
                self.record(
                    package_id="com.vendor.b", currency=cli_tools.CURRENCY_UNKNOWN, blocks=False
                ),
                self.record(
                    package_id="com.vendor.c",
                    disposition=pkg_receipts.DISPOSITION_NAME_ONLY,
                    currency="",
                    blocks=False,
                ),
            ]
        )
        rows = pkg_receipts.resolve(self.status_path)
        blocking = [row for row in rows if row["blocks_light"]]
        self.assertEqual(len(blocking), 1)
        self.assertEqual(blocking[0]["items"][0]["command"], "autopkg make-override outset.install")
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["category"] == pkg_receipts.CATEGORY for row in rows))

    def test_the_category_is_registered_on_both_sides(self) -> None:
        keys = {category["key"] for category in categories.CATEGORIES}
        self.assertIn(pkg_receipts.CATEGORY, keys)
        self.assertIn(pkg_receipts.CATEGORY, resolutions.RECHECK_BACKING)

    def test_examined_needs_a_clean_read(self) -> None:
        self.assertFalse(pkg_receipts.examined(self.status_path))
        self.publish([])
        self.assertTrue(pkg_receipts.examined(self.status_path))
        artifacts.publish(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            {"source": "x", "error": "no receipts directory", "packages": []},
        )
        self.assertFalse(pkg_receipts.examined(self.status_path))

    def test_a_recheck_after_the_install_clears_the_row(self) -> None:
        record = self.record()
        self.write_receipt_plist(record["receipt_path"], "4.3.0.22031")
        self.publish([record])
        rows, unmeasured, not_looked = pkg_receipts.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured, not_looked), ([], {}, ""))

    def test_a_recheck_before_the_install_keeps_it_open(self) -> None:
        record = self.record()
        self.write_receipt_plist(record["receipt_path"], "4.3.0.22014")
        self.publish([record])
        runner = ScriptedRunner({}, {OUTSET_ID: ""})
        rows, _, _ = pkg_receipts.rechecked(self.status_path, runner)
        self.assertEqual([row["blocks_light"] for row in rows], [True])

    def test_a_command_withheld_for_munki_is_never_handed_over(self) -> None:
        # The light clears it (`withhold_unread_munki`), but `resolve` copied whatever a record
        # carried onto the item, so a record holding both handed `autopkg run` over.
        record = self.record()
        record.update(
            blocks=False,
            command="autopkg run 'local.Tool.install'",
            note=munki_managed.UNREAD_CATALOG_NOTE,
        )
        self.write_receipt_plist(record["receipt_path"], "4.3.0.22014")
        self.publish([record])
        runner = ScriptedRunner({}, {OUTSET_ID: ""})
        for rows in (
            pkg_receipts.resolve(self.status_path),
            pkg_receipts.rechecked(self.status_path, runner)[0],
        ):
            commands = [item["command"] for row in rows for item in row["items"]]
            self.assertTrue(commands)
            self.assertEqual(set(commands), {""}, rows)

    def test_a_recheck_reapplies_the_rewritten_since_install_guard(self) -> None:
        # settle() made this unknown because a file was rewritten after the receipt's install;
        # the receipt still reads behind, and re-reading it alone would call it behind again.
        payload = os.path.join(self.root, "payload")
        os.makedirs(payload)
        rewritten = os.path.join(payload, "outset")
        with open(rewritten, "w") as handle:
            handle.write("self-updated")
        record = self.record(
            location=self.root,
            currency=cli_tools.CURRENCY_UNKNOWN,
            blocks=False,
            note="payload/outset was written after the receipt's install",
        )
        self.write_receipt_plist(record["receipt_path"], "4.3.0.22014")
        self.publish([record])
        runner = ScriptedRunner({}, {OUTSET_ID: "payload/outset\n"})
        rows, _, _ = pkg_receipts.rechecked(self.status_path, runner)
        self.assertEqual(
            [row["title"] for row in rows],
            ["1 package whose currency could not be established"],
        )

    def test_a_forgotten_receipt_closes_whatever_disposition_it_had(self) -> None:
        record = self.record(
            disposition=pkg_receipts.DISPOSITION_NAME_ONLY, currency="", blocks=False
        )
        self.publish([record])
        self.assertFalse(os.path.lexists(record["receipt_path"]))
        rows, unmeasured, not_looked = pkg_receipts.rechecked(self.status_path)
        self.assertEqual((rows, unmeasured, not_looked), ([], {}, ""))

    def test_an_unreadable_receipt_is_unmeasured_not_cleared(self) -> None:
        record = self.record()
        os.makedirs(os.path.dirname(record["receipt_path"]), exist_ok=True)
        with open(record["receipt_path"], "w") as handle:
            handle.write("not a plist")
        self.publish([record])
        rows, unmeasured, _ = pkg_receipts.rechecked(self.status_path)
        self.assertEqual(list(unmeasured), [record["receipt_path"]])
        self.assertEqual([row["blocks_light"] for row in rows], [True])

    def test_a_missing_artifact_verifies_nothing(self) -> None:
        rows, _, not_looked = pkg_receipts.rechecked(self.status_path)
        self.assertEqual(rows, [])
        self.assertTrue(not_looked)

    def test_the_category_recheck_goes_through_the_disk_read(self) -> None:
        record = self.record()
        self.write_receipt_plist(record["receipt_path"], "4.3.0.22031")
        self.publish([record])
        rows, note, verified = resolutions.recheck_category(
            pkg_receipts.CATEGORY, {}, self.status_path
        )
        self.assertTrue(verified, note)
        self.assertEqual(rows, [])

    def test_verifications_list_current_and_munki_packages(self) -> None:
        self.publish(
            [
                self.record(currency=cli_tools.CURRENCY_CURRENT, blocks=False),
                self.record(
                    package_id=PYTHON_ID, disposition=pkg_receipts.DISPOSITION_MUNKI, currency=""
                ),
            ]
        )
        titles = [row["title"] for row in pkg_receipts.verifications(self.status_path)]
        self.assertEqual(titles, ["1 package at the newest release", "1 package munki enforces"])


class LightThree(ReceiptCase):
    """The light fails over exactly the records that block, under the category that closes it."""

    def run_light(self, records: List[pkg_receipts.ReceiptRecord]) -> Dict[str, Any]:
        receipt = self.receipt(OUTSET_ID, "4.3.0.22014")
        config = dict(
            self.config,
            retry={},
            autopkg={
                "scope_check": False,
                "recipe_map_path": "",
                "cache_dir": os.path.join(self.root, "cache"),
            },
        )
        patches = [
            unittest.mock.patch.object(dependencies, "verify_for_light", return_value=([], [])),
            unittest.mock.patch.object(
                resolution_model, "reachable_override_dirs", return_value=([], [])
            ),
            unittest.mock.patch.object(
                recipe_index, "load_index", return_value=(INDEX, "fixture", None)
            ),
            unittest.mock.patch.object(checks_autopkg, "configured_repos", return_value=[]),
            unittest.mock.patch.object(checks_autopkg, "scan_installed_apps", return_value={}),
            unittest.mock.patch.object(
                checks_autopkg, "open_shared_session", return_value=(None, "", "fixture session")
            ),
            unittest.mock.patch.object(
                pkg_receipts, "read_receipts", return_value=([receipt], "fixture receipts", "")
            ),
            unittest.mock.patch.object(pkg_receipts, "survey", return_value=records),
            unittest.mock.patch.object(app_usage, "load_usage", return_value=usage_index()),
            unittest.mock.patch.object(munki_managed, "load_managed", return_value=managed_index()),
            unittest.mock.patch.object(osquery_client, "close_session"),
            unittest.mock.patch.object(
                app_provenance, "load_provenance", return_value=provenance_index([])
            ),
            unittest.mock.patch.object(
                checks_autopkg, "survey_cli_tools", return_value=([], [], 0.0)
            ),
            unittest.mock.patch.object(cli_tools, "publish"),
            unittest.mock.patch.object(resolution_model, "index_override_stems", return_value={}),
            unittest.mock.patch.object(checks_autopkg, "refresh_map_entries", return_value=[]),
            unittest.mock.patch.object(
                jetbrains_toolbox,
                "load_state",
                return_value=jetbrains_toolbox.load_state(os.path.join(self.root, "no-toolbox")),
            ),
            # autopkg's own cache, which the light walks, at a fixture path rather than the Mac's.
            unittest.mock.patch.object(
                resolutions,
                "operator_autopkg_cache",
                return_value=os.path.join(self.root, "no-operator-cache"),
            ),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            return dict(checks_autopkg.check_autopkg(config, bootstrap=False))

    def blocking_record(self, blocks: bool) -> pkg_receipts.ReceiptRecord:
        record = pkg_receipts.new_record(self.receipt(OUTSET_ID, "4.3.0.22014"))
        record["disposition"] = pkg_receipts.DISPOSITION_COMPARED
        record["currency"] = cli_tools.CURRENCY_BEHIND
        record["blocks"] = blocks
        return record

    def test_a_blocking_package_fails_the_light_under_its_category(self) -> None:
        light = self.run_light([self.blocking_record(True)])
        reasons = {entry["reason"]: entry for entry in light["failures"]}
        self.assertIn("packages_behind", reasons)
        self.assertEqual(reasons["packages_behind"]["category"], pkg_receipts.CATEGORY)
        self.assertEqual(reasons["packages_behind"]["count"], 1)
        published = artifacts.rows(
            os.path.join(self.support, pkg_receipts.RECORDS_NAME),
            pkg_receipts.RECORDS_SCHEMA,
            "packages",
        )
        self.assertEqual([record["package_id"] for record in published], [OUTSET_ID])

    def test_an_advisory_package_does_not(self) -> None:
        light = self.run_light([self.blocking_record(False)])
        self.assertNotIn("packages_behind", [entry["reason"] for entry in light["failures"]])


if __name__ == "__main__":
    unittest.main()
