"""Installer packages on record: which ones an AutoPkg recipe patches, and whether each is behind.

Light 3 sees an app because it is a bundle in `app_dirs` and a tool because it is on the shell's
search path. A package that installs neither is invisible to both: MacAdmins Python lives under
`/Library/ManagedFrameworks`, Outset under `/usr/local/outset`, and neither is a bundle anybody
scans or a name anybody types. The receipt database is the one record every such install leaves,
so this reads it and asks the same question of each package that the CLI survey asks of a binary.

The questions, in the order they are asked, and each one can end a package's path:

  is it munki's      the catalog's `receipts` for every item munki enforces; IT's to patch
  is it IT's         any item munki's catalog lists, or files an MDM-installed package also laid
                     down - the bootstrap pkg, which is how Outset arrives here; also IT's
  munki's component  an id whose family one enforced item lists three or more of; munki's
  is it covered      an app the bundle scan found, or a recipe the CLI survey already compared
  which recipe       a local recipe naming the package id, a curated id, or a name match
  is it still there  the payload's app, or most of its files, on disk; gone is an orphan
  is it behind      the `.download` recipe's `--check`, through cli_tools.check_upstream

The receipts come from the light's shared osquery session - `package_receipts` is a stock table,
so it costs one query on an instance that is already open for the usage, munki and scope reads.
With no session, the receipt plists are read directly, which answers the same rows: osquery's
extra 73 here are all Apple's, under `/Library/Apple/System/Library/Receipts`, and the query
drops `com.apple.` before anything else sees them.

Only a package that is behind, matched by evidence rather than by name, and closable by one
`.install` recipe or override autopkg can resolve fails the light - the CLI survey's rule, for
the same reason. Everything else is reported: a name match can be another product, and "no
recipe" has no command to hand over. Unknown is never current, and never zero. An `.install`
whose chain builds a package with a different id is no command for this one, and one that installs
a vendor's pkg, whose id nothing reads, stays a command, as an unverified app install does.

A receipt is a record of an install, not of what is on disk now. Before a package is called
behind, the files it installed are checked against its install date, the guard
`versions_from_receipt_boms` applies to binaries: a file rewritten since says the software moved
past its receipt, and the package becomes unknown rather than behind.
"""

import datetime
import hashlib
import os
import plistlib
import re
import stat
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, TypedDict, cast

import artifacts
import binary_version
import cli_tools
import download_gate
import dtcommon
import dtconfig
import github_budget
import munki_managed
import osquery_client
import recipe_index
import resolution_model
import version_memo
from resolution_model import (
    TIER_PER_ITEM,
    TIER_READ_OUTPUT,
    Resolution,
    Verification,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

CATEGORY = "pkg-receipts"
# One query in the shape fleet osquery query packs commonly take: a CTE per question, the filter
# where the question is asked. `rtrim(path, replace(path, '/', ''))` is the directory part, which
# is the one place the Apple-only `/Library/Apple/System/Library/Receipts` rows could be told
# apart if one ever had a non-Apple id; none does on any Mac measured, so the id is the filter
# and the directory rides along for the record.
RECEIPTS_SQL = """
WITH receipts AS (
  SELECT package_id, version, location, CAST(install_time AS INTEGER) AS install_time,
         installer_name, path, rtrim(path, replace(path, '/', '')) AS receipt_dir
  FROM package_receipts
),
third_party AS (
  SELECT * FROM receipts WHERE package_id NOT LIKE 'com.apple.%'
)
SELECT package_id, version, location, install_time, installer_name, path, receipt_dir
FROM third_party;
""".strip()
APPLE_PACKAGE_PREFIX = "com.apple."
SOURCE_OSQUERY = "osquery package_receipts"
SOURCE_PLISTS = "receipt plists"
RECEIPTS_DIRECTORY = binary_version.RECEIPTS_DIRECTORY
# Which local recipes name which package id. Reading 11,670 recipe files for 66 ids measured
# 3.35s, so the answer is kept until a recipe repo, an override or the receipt set changes.
RECIPE_SCAN_FILENAME = "receipt-recipes.json"
RECIPE_SCAN_SCHEMA = 1
RECIPE_REPOS_ROOT = "~/Library/AutoPkg/RecipeRepos"
RECIPE_FILE_MARKER = ".recipe"
# Kept apart from the CLI survey's cache; see cli_tools.check_upstream on why the two cannot share.
UPSTREAM_CACHE_FILENAME = "receipt-upstream-versions.json"
UPSTREAM_STAGE = "receipt upstream versions"
# Package id -> the product key the AutoPkg index publishes it under, where no local recipe
# names the id. Each entry is evidence somebody checked, against the index and the vendor's pkg:
# the id says nothing about the recipe's name.
KNOWN_RECIPES = {
    "io.macadmins.python.recommended": "MacadminsPython",
    "io.osquery.agent": "osquery",
    "com.github.git-lfs": "git-lfs",
    "org.golang.go": "Go",
    "com.hashicorp.Packer": "Packer",
    "au.csiro.dialogcli": "swiftDialog",
    "com.github.macadmins.default-browser": "default-browser",
    "com.grahamgilbert.Crypt": "Crypt",
    "com.googlecode.munki.core": "munkitools",
    # The id appears only in the git-master `.pkg` recipes, which have no `.download`; the
    # release a person installs is AutoPkg-Release, indexed under the product name.
    "com.github.autopkg.autopkg": "AutoPkg",
    # kevinmcox's DFUBlaster recipes download `DFUBlaster.dmg`, whose `DFU Blaster Pro.pkg`
    # Distribution names `pkg-ref id="com.twocanoes.pkg.DFU-Blaster" version="5.0.3567"`
    # (read from the cached image on 2026-12-12), so the family installs this package.
    "com.twocanoes.pkg.DFU-Blaster": "DFUBlaster",
}
# Package id components that name a vendor, a packaging convention or a role, never a product,
# so the name match never offers a recipe called `pkg` or `macos`. Kept in cli_tools, whose
# receipt test reads the same labels as naming nobody in particular.
GENERIC_ID_PARTS = cli_tools.GENERIC_ID_PARTS
MATCH_RECIPE_NAMES_ID = "recipe-names-id"
MATCH_KNOWN_ID = "known-id"
MATCH_NAME = "name-only"
# What became of each package, in the order the questions are asked.
DISPOSITION_MUNKI = "munki-managed"
# Delivered by the IT team some other way: munki's catalog lists the package though no manifest
# here enforces it, or an MDM-installed package claims the same files. Outset is both on this
# Mac - in the catalog, and laid down by the bootstrap pkg `appstored` installed at enrollment.
DISPOSITION_IT = "it-delivered"
# The receipt's InstallProcessName when MDM installed the package: `appstored` runs an
# InstallEnterpriseApplication command, which is how the bootstrap pkg arrives. `mdmclient` is
# the other name the same delivery has used.
MDM_INSTALLERS = ("appstored", "mdmclient")
# A package whose id family - everything before its last dot-component - one enforced munki item
# lists at least this many of is that item's component, though the item's `receipts` do not name
# it: `com.googlecode.munki.python`, left by an older munkitools beside the seven
# `com.googlecode.munki.*` ids munkitools lists now, otherwise reached a recipe called `Python`.
# The trap is a vendor prefix shared by unrelated products: an organization's own prefix is the
# family of nine enforced items on this Mac, and `com.github.macadmins` of two, one package
# each. Counting within one item is the guard - an item listing three of a family is munki
# packaging that family as one product, and no item here lists two of any other family.
MUNKI_FAMILY_MIN_SIBLINGS = 3
DISPOSITION_APP = "covered-by-app"
DISPOSITION_CLI = "covered-by-cli"
# A receipt for software no longer on disk: the payload's app is gone, or most of its files are.
# Never compared - there is nothing installed to update - and offered `pkgutil --forget`, which
# removes the record and no file. `com.twocanoes.pkg.DFU-Blaster` is the measured example: its
# `/Applications/DFU Blaster Pro.app` is gone, and it read as a name match offering an update.
DISPOSITION_ORPHANED = "orphaned"
# Downtimer's own package, `identifier` in packaging/build-info.plist, when its payload reads as
# gone. The receipt names `/Applications/Downtimer.app`, and a copy run from `~/Applications` makes
# that read as an orphan while downtimer is the program reading it. It is left off the orphaned
# row, its count and light 3's details, and offered no `pkgutil --forget`: the installer's
# upgrade check reads that id. Matched by id, never by name, and only where the orphan verdict
# is reached, so with the app in /Applications nothing changes.
OWN_PACKAGE_ID = "com.github.arubdesu.pkg.downtimer"
DISPOSITION_OWN = "downtimer-own"
# Files in a package's bill of materials whose absence says nothing about whether it is installed.
# AppleDouble `._` entries are resource forks a careless build captured, never on disk; a staging
# directory is where a postinstall script picks the payload up to move it. GPG Suite stages four
# packages under `/private/tmp/org.gpgtools/` and every file listed there is gone while it works.
APPLE_DOUBLE_PREFIX = "._"
STAGING_PREFIXES = (
    "/private/tmp/",
    "/tmp/",
    "/private/var/tmp/",
    "/var/tmp/",
    "/private/var/folders/",
    "/var/folders/",
)
# Directory suffixes that make a path component a bundle. Only the first on a file's path decides
# its primary bundle: an app inside a framework (Python.framework's `Resources/Python.app`) or
# inside another app (`Contents/PlugIns/*.app`) is never the payload's own.
BUNDLE_SUFFIXES = (
    ".app",
    ".framework",
    ".bundle",
    ".plugin",
    ".kext",
    ".appex",
    ".xpc",
    ".prefPane",
    ".qlgenerator",
    ".mdimporter",
    ".saver",
)
APP_SUFFIX = ".app"
DISPOSITION_NO_RECIPE = "no-recipe"
# A recipe reached by name alone. Shown so somebody can confirm it, never compared: comparing a
# package with another product's release is the junk comparison the CLI survey learned to refuse
# (`gpg 2.4.7` against GPG Suite's `2023.3`). `com.googlecode.munki.python` reaches a recipe
# called `Python` this way, which is why the munki family question is asked before this one.
DISPOSITION_NAME_ONLY = "name-match"
DISPOSITION_COMPARED = "compared"
DISPOSITIONS = (
    DISPOSITION_MUNKI,
    DISPOSITION_IT,
    DISPOSITION_APP,
    DISPOSITION_CLI,
    DISPOSITION_ORPHANED,
    DISPOSITION_OWN,
    DISPOSITION_NO_RECIPE,
    DISPOSITION_NAME_ONLY,
    DISPOSITION_COMPARED,
)
# `currency` for a package nothing compared - not asked, by its disposition or the setting.
CURRENCY_NOT_COMPARED = ""
CURRENCY_REPORTED = (cli_tools.CURRENCY_BEHIND, cli_tools.CURRENCY_UNKNOWN)
CURRENCY_QUIET = (cli_tools.CURRENCY_CURRENT, CURRENCY_NOT_COMPARED)
PKGUTIL = "/usr/sbin/pkgutil"
PKGUTIL_TIMEOUT = 30
RECORDS_NAME = "pkg-receipts.json"
# 2 since an unread munki reading withholds every command (`withhold_unread_munki`): a schema 1
# artifact, written before, may hold `pkgutil --forget` for a package munki enforces, and is
# refused until the next light run writes one.
RECORDS_SCHEMA = 2


class Receipt(TypedDict):
    """One receipt, as either source reads it."""

    package_id: str
    version: str
    location: str
    install_epoch: float
    receipt_path: str
    # InstallProcessName: which process ran the install. Only MDM's names are acted on.
    installer: str


class ReceiptRecord(TypedDict):
    """One package's path through the questions, as pkg-receipts.json records it."""

    package_id: str
    version: str
    installed_utc: str
    location: str
    # The receipt plist, which is what the row points at and what a re-check re-reads.
    receipt_path: str
    disposition: str
    # What covered it, for `covered-*`: the app's path or the tool's name. For a `munki-managed`
    # package matched by its id family, the munki item and how many of the family it lists.
    covered_by: str
    match: str
    # The local recipe that names the package id, for `recipe-names-id`.
    evidence: str
    recipe: str
    install_recipe: str
    # The `.install` option `install_recipe` names, and whether its chain was read to build this
    # package: recipe_index.install_package's verdict, "" for a package never settled.
    install_identifier: str
    install_target: str
    recipe_types: List[str]
    # Whether the `.download` can run: its repo is added. Says nothing about the `.install`.
    recipe_available: bool
    # Whether the `.install` named by `install_recipe` can be resolved: its own repo is added.
    install_available: bool
    # What the row hands over, composed here once so the light and the window cannot disagree:
    # the override's identifier when one exists, `make-override` when one does not.
    command: str
    # Behind *and* closable by that command, matched on evidence, with munki ruled out by a
    # catalog that was read. The light fails over exactly these.
    blocks: bool
    note: str
    upstream_version: str
    currency: str
    upstream_refused: str
    upstream_carried_from_utc: str
    # Where `upstream_version` was read, as cli_tools.CliTool's field of the same name says.
    upstream_source: str
    # The search-path tools of the CLI inventory whose path or real file this package's payload
    # lists, by inventory path; [] when the list was not read. A tool no recipe compares is
    # compared through this package's row instead (`tools_compared_through_packages`).
    tools: List[str]


def read_receipts(
    session: Optional[Dict[str, Any]], receipts_dir: str = RECEIPTS_DIRECTORY
) -> Tuple[List[Receipt], str, str]:
    """(third-party receipts, which source answered, error). The session first, plists second.

    Called while the shared session is open, so the query rides an instance already paid for.
    Without one this does not spawn `osqueryi`: the plists answer the same rows in 14ms, where a
    spawn costs seconds to start an extension manager this read never needed.
    """
    if session is not None:
        rows, query_error = osquery_client.query(session, RECEIPTS_SQL)
        if not query_error:
            return dedupe([receipt_from_row(row) for row in rows]), SOURCE_OSQUERY, ""
        dtcommon.log("pkg receipts: osquery refused ({}); reading the plists".format(query_error))
    if not os.path.isdir(receipts_dir):
        return [], SOURCE_PLISTS, "no receipts directory at {}".format(receipts_dir)
    catalog = binary_version.receipt_catalog(receipts_dir)
    # A list comprehension over the plist catalog, Apple's own packages dropped.
    receipts: List[Receipt] = [
        {
            "package_id": package_id,
            "version": version,
            "location": prefix,
            "install_epoch": installed,
            "receipt_path": os.path.join(receipts_dir, package_id + ".plist"),
            "installer": "",
        }
        for package_id, (prefix, version, installed) in catalog.items()
        if not package_id.startswith(APPLE_PACKAGE_PREFIX)
    ]
    for receipt in receipts:
        receipt["installer"] = installer_from_plist(receipt["receipt_path"])
    return dedupe(receipts), SOURCE_PLISTS, ""


def installer_from_plist(receipt_path: str) -> str:
    """The receipt's InstallProcessName, "" when unreadable; receipt_catalog does not include it."""
    try:
        with open(receipt_path, "rb") as receipt_handle:
            document = plistlib.load(receipt_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    return str(document.get("InstallProcessName", "")) if isinstance(document, dict) else ""


def receipt_from_row(row: Mapping[str, Any]) -> Receipt:
    """One osquery row in the shape the plist reader produces; osquery renders every value as text.

    `location` is relative in the table and absolute from the plist reader, so it is anchored
    here: `usr/local` and `/usr/local` have to be the same prefix to everything downstream.
    """
    try:
        installed = float(str(row.get("install_time") or 0))
    except ValueError:
        installed = 0.0
    return {
        "package_id": str(row.get("package_id", "")),
        "version": str(row.get("version", "")),
        "location": "/" + str(row.get("location", "")).strip("/"),
        "install_epoch": installed,
        "receipt_path": str(row.get("path", "")),
        "installer": str(row.get("installer_name", "")),
    }


def dedupe(receipts: List[Receipt]) -> List[Receipt]:
    """One receipt per package id, the most recent install, sorted by id.

    No id repeats on any Mac measured, but the table reads three directories and nothing promises
    a package is recorded in only one, so two rows for one id would otherwise be two findings.
    """
    newest: Dict[str, Receipt] = {}
    for receipt in receipts:
        if not receipt["package_id"] or receipt["package_id"].startswith(APPLE_PACKAGE_PREFIX):
            continue
        held = newest.get(receipt["package_id"])
        if held is None or receipt["install_epoch"] > held["install_epoch"]:
            newest[receipt["package_id"]] = receipt
    return [newest[package_id] for package_id in sorted(newest)]


def survey(
    config: Dict[str, Any],
    receipts: List[Receipt],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
    managed: munki_managed.ManagedIndex,
    covered: Dict[str, Tuple[str, str]],
    override_stems: Mapping[str, Tuple[str, str]],
    autopkg: str,
    cache_dir: str,
    runner: cli_tools.Runner = dtcommon.run,
    ask_upstream: bool = True,
    repo_root: str = "",
    gate: Optional[github_budget.Gate] = None,
    downloads: Optional[download_gate.Gate] = None,
    tool_paths: Sequence[str] = (),
) -> List[ReceiptRecord]:
    """Every receipt through the questions; the network is asked only for the compared ones.

    `covered` maps a normalized recipe key, app bundle id or app path to the disposition and owner
    that already answer for it - see `covered_products`. `override_stems` is
    resolution_model.index_override_stems, and `autopkg` and `cache_dir` are the ones the CLI
    survey asks with. `ask_upstream` False is autopkg missing: every package is still matched to
    its recipe, locally, and none is compared, so none can block. `repo_root` is where the recipe
    repos are checked out, which is where an `.install`'s chain is read to see which package it
    builds; empty reads none, so every install is unverified. `gate` is light 3's GitHub gate and
    `downloads` its download gate, which `compare_upstream` hands on. `tool_paths` are the CLI
    inventory's paths: each package whose list is read records the ones it installed in `tools`.
    """
    if not receipts:
        # Nothing to look up, so no recipe repo is walked and no cache is written.
        return []
    # Empty with no status path, which turns both caches off rather than writing to the cwd.
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    named_by = recipes_naming([receipt["package_id"] for receipt in receipts], config, support_dir)
    records: List[ReceiptRecord] = []
    for receipt in receipts:
        record = new_record(receipt)
        records.append(record)
        if receipt["package_id"] in managed["receipt_ids"]:
            record["disposition"] = DISPOSITION_MUNKI
            record["note"] = "munki enforces this package; currency is munki's job"
            continue
        if receipt["package_id"] in managed["catalog_receipt_ids"]:
            record["disposition"] = DISPOSITION_IT
            record["note"] = "munki's catalog lists this package, so IT packages it"
            continue
        if receipt["installer"] in MDM_INSTALLERS:
            record["disposition"] = DISPOSITION_IT
            record["note"] = "installed by {}, which is MDM".format(receipt["installer"])
            continue
        munki_item, siblings = munki_family_item(receipt["package_id"], managed)
        if munki_item:
            record["disposition"] = DISPOSITION_MUNKI
            record["covered_by"] = "munki item {}, which lists {} of its family".format(
                munki_item, siblings
            )
            record["note"] = (
                "a component of {}, which munki enforces; its receipts no longer name this "
                "package, so munki does not update it, and nothing here compares it".format(
                    munki_item
                )
            )
            continue
        bundle = covered.get(receipt["package_id"]) or covered.get(receipt["location"])
        if bundle:
            record["disposition"], record["covered_by"] = bundle
            continue
        match_recipe(record, named_by.get(receipt["package_id"], []), lookup, index)
        keys = {
            recipe_index.normalize(record["recipe"]),
            recipe_index.normalize(record["install_recipe"]),
        } - {""}
        owner = next((covered[key] for key in sorted(keys) if key in covered), None)
        if owner:
            record["disposition"], record["covered_by"] = owner
            continue
        # Asked of every package nothing else claims, after the recipe match (which spawns
        # nothing) and before any comparison: one `pkgutil` each, 25 of them in 0.53s here.
        listed = payload_files(receipt["package_id"], receipt["location"], runner)
        record["tools"] = tools_listed(tool_paths, listed or [])
        gone = orphaned_payload(listed) if listed is not None else ""
        if gone and receipt["package_id"] == OWN_PACKAGE_ID:
            record["disposition"] = DISPOSITION_OWN
            record["note"] = "{} no longer on disk; it is downtimer's own receipt".format(gone)
            continue
        if gone and not managed["receipt_ids_read"]:
            # No `--forget` will be handed over, so the removal planner is not run for it.
            record["disposition"] = DISPOSITION_ORPHANED
            record["note"] = "{} no longer on disk; {}".format(
                gone, munki_managed.unread_note(managed)
            )
            continue
        if gone:
            record["disposition"] = DISPOSITION_ORPHANED
            record["command"], left = orphan_command(receipt, listed or [], runner)
            record["note"] = "{} no longer on disk{}".format(gone, "; " + left if left else "")
            continue
        if not record["match"]:
            record["disposition"] = DISPOSITION_NO_RECIPE
            continue
        record["disposition"] = (
            DISPOSITION_NAME_ONLY if record["match"] == MATCH_NAME else DISPOSITION_COMPARED
        )
    compared = [record for record in records if record["disposition"] == DISPOSITION_COMPARED]
    if ask_upstream and dtconfig.setting(config, "autopkg", "receipt_currency_enabled"):
        compare_upstream(
            compared,
            autopkg,
            cache_dir,
            support_dir,
            runner,
            version_memo.mode_of(config),
            gate,
            downloads,
        )
    # Only a package already behind is worth the `pkgutil --files` spawns this costs.
    behind = [record for record in compared if record["currency"] == cli_tools.CURRENCY_BEHIND]
    claims, mdm_unread = mdm_claimed_files(receipts, runner) if behind else ({}, [])
    for record in compared:
        settle(record, managed, override_stems, claims, runner, mdm_unread, index, repo_root)
    if not managed["receipt_ids_read"]:
        for record in records:
            withhold_unread_munki(record, munki_managed.unread_note(managed))
    return records


# Said on a package whose command was withheld because munki's catalog was not read in full;
# `munki_managed.unread_note` says instead when munki's report itself did not read.
MUNKI_UNREAD_NOTE = munki_managed.UNREAD_CATALOG_NOTE


def withhold_unread_munki(record: ReceiptRecord, unread: str) -> None:
    """No command for a package munki may enforce, when which ones it does was not read.

    Every package nothing else claimed is possibly munki's then, because the catalog that
    would rule it out is the one that did not read, and an update or `--forget` handed over for
    one munki enforces is exactly what the exemption exists to prevent. The record keeps its
    disposition and comparison, so the row still says what was measured.
    """
    if not record["command"]:
        return
    record["command"] = ""
    record["blocks"] = False
    note = record["note"]
    if unread not in note:
        record["note"] = "{}; {}".format(note, unread) if note else unread


def munki_family_item(package_id: str, managed: munki_managed.ManagedIndex) -> Tuple[str, int]:
    """(the enforced item listing the most of the id's family, how many), ("", 0) under the bar.

    Siblings only: the package's own id is not counted, and an id with no dot has no family.
    """
    family, _, product = package_id.rpartition(".")
    if not family or not product:
        return "", 0
    best_item, best_count = "", 0
    for item_name in sorted(managed["receipt_ids_by_item"]):
        # A generator counting the item's other ids that share the family exactly.
        count = sum(
            1
            for sibling in managed["receipt_ids_by_item"][item_name]
            if sibling != package_id and sibling.rpartition(".")[0] == family
        )
        if count > best_count:
            best_item, best_count = item_name, count
    return (best_item, best_count) if best_count >= MUNKI_FAMILY_MIN_SIBLINGS else ("", 0)


def payload_files(package_id: str, location: str, runner: cli_tools.Runner) -> Optional[List[str]]:
    """Every file and symlink the package's bill of materials lists, anchored at its location, on
    disk or not; a path on disk that `os.lstat` reads as a directory is left out.

    The unfiltered `pkgutil --files`, because `--only-files` and `--only-dirs` both omit symlinks:
    `io.osquery.agent`'s `/usr/local/bin/osqueryi` is in neither, so a removal built from them left
    the link dangling. A listed path that is gone cannot be told apart, so it stays: missing is
    what the orphan check counts. None when `pkgutil` fails: an unread list is unknown, and
    unknown is never an orphan.
    """
    code, stdout, _ = runner([PKGUTIL, "--files", package_id], PKGUTIL_TIMEOUT)
    if code != 0:
        return None
    # A list comprehension anchoring each listed line at the install location, the real
    # directories dropped. Each line as listed, never stripped: a path may start or end with a
    # space, and ` Sidekick.app` stripped is another, absent, bundle.
    return [
        path
        for line in listed_lines(stdout)
        if line
        for path in [os.path.normpath(os.path.join(location, line))]
        if not listed_directory(path)
    ]


def tools_listed(tool_paths: Sequence[str], listed: List[str]) -> List[str]:
    """The inventory paths whose own path or real file is in `listed`, a package's payload.

    Both, because `io.osquery.agent` lists `/usr/local/bin/osqueryi` as the symlink it is, and a
    package can as well list only the file a link on the search path points at.
    """
    if not tool_paths or not listed:
        return []
    files = set(listed)
    # A sorted set comprehension over the paths that either spelling of the file matches.
    return sorted({path for path in tool_paths if path in files or os.path.realpath(path) in files})


def tools_compared_through_packages(status_path: str) -> Dict[str, Dict[str, str]]:
    """{inventory path: the package's id, version and currency} for each tool a package this
    check compared installed.

    A tool that no recipe compares is compared through its package: `osqueryi` has no recipe of
    its own, and `io.osquery.agent`, which installed it, is compared through the `osquery`
    recipe. Only a package with a verdict counts, current or behind, so a package matched by
    name alone, or one whose ask failed, leaves its tools where they were.
    """
    records = sorted(
        artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "packages"), key=by_id
    )
    found: Dict[str, Dict[str, str]] = {}
    for record in records:
        currency = str(record.get("currency", ""))
        if record.get("disposition") != DISPOSITION_COMPARED or currency not in (
            cli_tools.CURRENCY_CURRENT,
            cli_tools.CURRENCY_BEHIND,
        ):
            continue
        for path in record.get("tools") or []:
            found.setdefault(
                str(path),
                {
                    "package_id": str(record.get("package_id", "")),
                    "version": str(record.get("version", "")),
                    "currency": currency,
                },
            )
    return found


def listed_lines(stdout: str) -> List[str]:
    """`pkgutil --files` output, one listed path per line: split at `\\n` alone, since
    `splitlines` also splits at `\\r`, U+2028 and the other separators a file name may hold, and
    `Side<U+2028>kick.app` read as two absent paths."""
    return stdout.split("\n")


def listed_directory(path: str) -> bool:
    """Whether `path` is a directory itself, not a symlink to one; False when it is gone."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def orphan_command(
    receipt: Receipt, listed: List[str], runner: cli_tools.Runner
) -> Tuple[str, str]:
    """(command, what it does beyond the forget) for an orphaned receipt.

    `--forget` alone while a file it lists is still installed deletes the only record that ties
    that file to its package: DFU Blaster's receipt lists its LaunchDaemon plist and privileged
    helper, both installed and the job loaded, after its app was gone. So when a listed file is
    still on disk, the command is `app_removal.orphan_removal`'s: each listed launchd job booted
    out, its plist and helper removed, the other listed files no other receipt lists removed,
    emptied directories, then `--forget` last, all joined by `&&`.

    Every orphan goes through it, nothing left on disk included, because `listed` is files
    only (`payload_files` drops directories that exist): a framework or plug-in the receipt
    installed can stand as a directory whose listed files are gone, and only the directory list
    `orphan_removal` reads shows it. `--forget` then would leave that bundle with no record of
    what installed it. `listed` is kept for the caller's signature and read by nothing here.
    """
    del listed
    package_id = receipt["package_id"]
    # Imported here: app_removal reaches this module through cli_removal.
    import app_removal
    import cli_removal

    lookup = cli_removal.ReceiptLookup("", runner, None)
    location = "/" + receipt["location"].strip("/")
    return app_removal.orphan_removal(package_id, location, lookup)


def orphaned_payload(files: List[str]) -> str:
    """What is gone, verb included, when the payload is - its app, or most of its files - else "".

    The app decides when the payload has one, because an app can lose files to its own updater
    and still be installed; with none, more than half the measurable files must be missing. A
    payload with nothing measurable - scripts only, or all staged - is never an orphan.
    """
    # A list comprehension dropping the files whose absence measures nothing; see STAGING_PREFIXES.
    measurable = [
        path
        for path in files
        if not os.path.basename(path).startswith(APPLE_DOUBLE_PREFIX)
        and not path.startswith(STAGING_PREFIXES)
    ]
    # A set comprehension of each file's primary app, the files in none dropped.
    apps = sorted({app for app in (primary_app(path) for path in measurable) if app})
    if apps:
        if any(os.path.isdir(app) for app in apps):
            return ""
        return "{} {}".format(", ".join(apps), "is" if len(apps) == 1 else "are")
    missing = sum(1 for path in measurable if not os.path.lexists(path))
    if not measurable or missing * 2 <= len(measurable):
        return ""
    return "{} of the {} files it installed are".format(missing, len(measurable))


def primary_app(path: str) -> str:
    """The app bundle a payload file is in, when the first bundle on its path is an app; else "".

    Directory components only: a bill of materials can list an AppleDouble `._Dialog.app`, a file.
    """
    components = path.split("/")
    for position, component in enumerate(components[:-1]):
        if component.endswith(BUNDLE_SUFFIXES):
            return "/".join(components[: position + 1]) if component.endswith(APP_SUFFIX) else ""
    return ""


def mdm_claimed_files(
    receipts: List[Receipt], runner: cli_tools.Runner
) -> Tuple[Dict[str, str], List[str]]:
    """({installed file: package id}, MDM packages whose file list would not read).

    The claims are every file a package MDM installed lays down - the bootstrap, in practice.

    A bootstrap pkg is one package containing several tools, and the tools it contains keep their
    own receipts too: the enrollment bootstrap measured here claims 36 of Outset's paths. Regular
    files only, because every package claims `usr/local` and that says nothing about who
    delivered what.
    """
    claims: Dict[str, str] = {}
    unread: List[str] = []
    for receipt in receipts:
        if receipt["installer"] not in MDM_INSTALLERS:
            continue
        files = installed_files(receipt["package_id"], receipt["location"], runner)
        if files is None:
            # Unread is not "claims nothing": the files it would claim are unknown.
            unread.append(receipt["package_id"])
            continue
        for path in files:
            claims.setdefault(path, receipt["package_id"])
    return claims, unread


def installed_files(
    package_id: str, location: str, runner: cli_tools.Runner
) -> Optional[List[str]]:
    """The regular files a package's bill of materials names that are on disk now.

    None when `pkgutil --files` fails: unread is not an empty payload, which would read as no file
    rewritten since the receipt and let the receipt's old version block.
    """
    code, stdout, _ = runner([PKGUTIL, "--files", package_id], PKGUTIL_TIMEOUT)
    if code != 0:
        return None
    # A list comprehension over the BOM lines, anchored at the install location; links and
    # directories dropped, since a directory's mtime moves whenever anything lands beside it.
    return [
        path
        for line in listed_lines(stdout)
        if line
        for path in [os.path.join(location, line)]
        if not os.path.islink(path) and os.path.isfile(path)
    ]


def new_record(receipt: Receipt) -> ReceiptRecord:
    installed = receipt["install_epoch"]
    return {
        "package_id": receipt["package_id"],
        "version": receipt["version"],
        "installed_utc": cli_tools.epoch_stamp(int(installed)) if installed > 0 else "",
        "location": receipt["location"],
        "receipt_path": receipt["receipt_path"],
        "disposition": "",
        "covered_by": "",
        "match": "",
        "evidence": "",
        "recipe": "",
        "install_recipe": "",
        "install_identifier": "",
        "install_target": "",
        "recipe_types": [],
        "recipe_available": False,
        "install_available": False,
        "command": "",
        "blocks": False,
        "note": "",
        "upstream_version": "",
        "currency": CURRENCY_NOT_COMPARED,
        "upstream_refused": "",
        "upstream_carried_from_utc": "",
        "upstream_source": "",
        "tools": [],
    }


def covered_products(
    installed_apps: Mapping[str, Mapping[str, Any]],
    map_entries: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    suite_receipts: Optional[Mapping[str, str]] = None,
) -> Dict[str, Tuple[str, str]]:
    """Normalized recipe key, bundle id or bundle path -> (disposition, owner) for that product.

    A package whose payload is an app the bundle scan found is that app's row already - Chrome,
    Slack and Zoom all leave a receipt whose id is the bundle's. One whose recipe the CLI survey
    compared is that tool's: `com.github.cli` is `gh`. Reporting either again would be one
    product in two rows with two verdicts that could disagree. `suite_receipts` maps each package
    of a suite a scanned app is one part of to that app's path (suite_components.py): GPG Suite's
    twelve `org.gpgtools.*` packages are GPG Keychain's row, which names the suite.
    """
    covered: Dict[str, Tuple[str, str]] = {}
    for package_id, app_path in (suite_receipts or {}).items():
        covered[package_id] = (DISPOSITION_APP, app_path)
    for app in installed_apps.values():
        if app.get("bundle_id"):
            covered[str(app["bundle_id"])] = (DISPOSITION_APP, str(app.get("path", "")))
        if app.get("path"):
            covered[str(app["path"])] = (DISPOSITION_APP, str(app["path"]))
    for entry in map_entries:
        for name in (entry.get("recipe"), entry.get("app")):
            key = recipe_index.normalize(str(name or ""))
            if key:
                covered.setdefault(key, (DISPOSITION_APP, str(entry.get("path", ""))))
    for tool in tools:
        for name in (tool.get("recipe"), tool.get("install_recipe")):
            key = recipe_index.normalize(str(name or ""))
            if key:
                covered.setdefault(
                    key, (DISPOSITION_CLI, "{} ({})".format(tool.get("name"), tool.get("path")))
                )
    return covered


def recipes_naming(
    package_ids: List[str], config: Dict[str, Any], support_dir: str
) -> Dict[str, List[str]]:
    """Package id -> the local recipe files whose text names it, cached until anything moves.

    Matched as a whole token, so `com.googlecode.munki` never matches inside
    `com.googlecode.munki.core`. Text rather than parsed plists, because the id sits in a
    different key in each recipe family - `pkg_request.id`, `BUNDLE_ID`, a munki `receipts` list,
    a YAML input - and the question is only whether the recipe knows the package at all.
    """
    roots = [os.path.expanduser(RECIPE_REPOS_ROOT)]
    roots += [
        os.path.expanduser(str(directory))
        for directory in dtconfig.setting(config, "autopkg", "override_dirs") or []
    ]
    token = scan_token(package_ids, roots)
    cache_path = os.path.join(support_dir, RECIPE_SCAN_FILENAME) if support_dir else ""
    cached, _ = artifacts.load(cache_path, RECIPE_SCAN_SCHEMA) if cache_path else ({}, "")
    if cached.get("token") == token and isinstance(cached.get("named_by"), dict):
        # A dict comprehension restoring the cached mapping with every value a list of strings.
        return {
            str(key): [str(path) for path in value] for key, value in cached["named_by"].items()
        }
    started = time.time()
    named_by = scan_recipes(package_ids, roots)
    dtcommon.log(
        "pkg receipts: recipe scan for {}, {} named, {:.2f}s".format(
            dtcommon.counted(len(package_ids), "id"), len(named_by), time.time() - started
        )
    )
    if cache_path:
        artifacts.publish_or_log(
            cache_path,
            RECIPE_SCAN_SCHEMA,
            {"token": token, "named_by": named_by},
            "pkg receipts recipe scan not cached",
        )
    return named_by


def scan_token(package_ids: List[str], roots: List[str]) -> str:
    """A digest of what the scan's answer depends on: the ids, and each repo's and override's mtime.

    A repo is dated by its checkout's index file, which `autopkg repo-update` rewrites on every
    pull that changes a file, and by its directory where it has none. Stat calls only.
    """
    parts = sorted(package_ids)
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError:
            parts.append(root + ":absent")
            continue
        for name in names:
            path = os.path.join(root, name)
            checkout_index = os.path.join(path, "." + "git", "index")
            dated = checkout_index if os.path.exists(checkout_index) else path
            try:
                parts.append("{}:{}".format(path, os.stat(dated).st_mtime_ns))
            except OSError:
                continue
    return hashlib.sha256("\n".join(parts).encode("utf-8", "replace")).hexdigest()


def scan_recipes(package_ids: List[str], roots: List[str]) -> Dict[str, List[str]]:
    """One pass over every recipe file under `roots`, every id searched at once."""
    if not package_ids:
        return {}
    # Longest first, so an alternation never stops at an id that prefixes a longer one.
    alternation = b"|".join(
        re.escape(package_id.encode("utf-8"))
        for package_id in sorted(package_ids, key=len, reverse=True)
    )
    pattern = re.compile(rb"(?<![A-Za-z0-9_.-])(" + alternation + rb")(?![A-Za-z0-9_.-])")
    named_by: Dict[str, List[str]] = {}
    for root in roots:
        for directory, subdirectories, filenames in os.walk(root):
            # Pruned in place, so hidden directories - a checkout's history - are never walked.
            subdirectories[:] = sorted(name for name in subdirectories if not name.startswith("."))
            for filename in sorted(filenames):
                if RECIPE_FILE_MARKER not in filename:
                    continue
                path = os.path.join(directory, filename)
                try:
                    with open(path, "rb") as handle:
                        found = set(pattern.findall(handle.read()))
                except OSError:
                    continue
                for package_id in sorted(found):
                    named_by.setdefault(package_id.decode("utf-8"), []).append(path)
    return named_by


def match_recipe(
    record: ReceiptRecord,
    evidence: List[str],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
) -> None:
    """Fill in the recipe the package resolves to, by the strongest evidence that reaches one.

    Recipes naming the id are tried twice: first for a key that has a `.download`, which is what
    a version can be compared through, then for any key at all. `com.github.autopkg.autopkg` is
    named only by `.pkg` recipes; the first pass reaches AutoPkg through their indexed name.
    """
    family = family_named_by(evidence, lookup, index)
    if family is not None:
        annotate(record, family["types"], MATCH_RECIPE_NAMES_ID)
        record["evidence"] = family["evidence"]
        return
    known = KNOWN_RECIPES.get(record["package_id"], "")
    if known and recipe_index.normalize(known) in lookup:
        annotate(record, lookup[recipe_index.normalize(known)], MATCH_KNOWN_ID)
        return
    product = product_part(record["package_id"])
    if product and product in lookup:
        annotate(record, lookup[product], MATCH_NAME)
        record["note"] = "matched by name only, so it may be another product; not compared"
        return
    if evidence:
        record["evidence"] = evidence[0]
        record["note"] = "{} names it, but no indexed recipe is called that".format(
            os.path.basename(evidence[0])
        )


def family_named_by(
    evidence: List[str],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
) -> Optional[cli_tools.ReceiptFamily]:
    """The family the recipes naming a package reach, one with a `.download` first; None for none.

    `evidence` is the paths `recipes_naming` found. The CLI survey asks the same question for
    the package a tool's receipt names, through `receipt_families`.
    """
    for needs_download in (True, False):
        for path in evidence:
            for key in recipe_keys(path, index):
                types = lookup.get(key)
                if not types or (needs_download and cli_tools.CHECK_RECIPE_TYPE not in types):
                    continue
                return {"types": dict(types), "key": key, "evidence": path}
    return None


def receipt_families(
    named_by: Dict[str, List[str]],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    index: Dict[str, Any],
) -> Dict[str, cli_tools.ReceiptFamily]:
    """{package id: the family its naming recipes reach}, for every package a recipe names."""
    families: Dict[str, cli_tools.ReceiptFamily] = {}
    for package_id, evidence in named_by.items():
        family = family_named_by(evidence, lookup, index)
        if family is not None:
            families[package_id] = family
    return families


def recipe_keys(path: str, index: Dict[str, Any]) -> List[str]:
    """Lookup keys a recipe file offers: its file's base name, then its indexed product name.

    `Outset.munki.recipe` offers `outset`; an override filed under a name of its own offers the
    product its parent is indexed under, when the file is a plist and its identifier is indexed.
    """
    base = os.path.basename(path).split(RECIPE_FILE_MARKER)[0]
    base = base.rsplit(".", 1)[0] if "." in base else base
    keys = [recipe_index.normalize(base)]
    recipe, _ = recipe_index.read_recipe(path)
    if recipe is not None:
        for identifier in (recipe.get("Identifier"), recipe.get("ParentRecipe")):
            entry = index.get("identifiers", {}).get(str(identifier or ""))
            if isinstance(entry, dict) and entry.get("name"):
                keys.append(recipe_index.normalize(str(entry["name"])))
    # A list comprehension keeping each key's first appearance and dropping blanks.
    return [key for position, key in enumerate(keys) if key and key not in keys[:position]]


def product_part(package_id: str) -> str:
    """The id's last component that could name a product, normalized; "" when none could."""
    for part in reversed(package_id.split(".")):
        key = recipe_index.normalize(part)
        if key and key not in GENERIC_ID_PARTS and not key.isdigit():
            return key
    return ""


def annotate(
    record: ReceiptRecord, types: Dict[str, List[recipe_index.RecipeOption]], match: str
) -> None:
    """The CLI survey's annotation, for a package; the shortnames come off the options."""
    download = types.get(cli_tools.CHECK_RECIPE_TYPE, [])
    record["match"] = match
    record["recipe"] = cli_tools.preferred_shortname(download)
    record["install_recipe"] = cli_tools.preferred_shortname(types.get("install", []))
    # The next() takes the identifier of the first option called what preferred_shortname chose.
    record["install_identifier"] = next(
        (
            str(option.get("identifier", ""))
            for option in sorted(
                types.get("install", []), key=lambda option: not option.get("repo_configured")
            )
            if option.get("shortname") == record["install_recipe"]
        ),
        "",
    )
    record["recipe_types"] = sorted(types)
    record["recipe_available"] = any(option.get("repo_configured") for option in download)
    if download and not record["recipe_available"]:
        repos = sorted({str(option.get("repo", "")) for option in download})
        record["note"] = "repo not added: {}".format(", ".join(repos[:2]))
    # Asked of the install's own options: the two recipes can live in different repos, and a
    # reachable `.download` would otherwise compose `make-override` for an unresolvable recipe.
    install = types.get("install", [])
    record["install_available"] = any(option.get("repo_configured") for option in install)
    if install and not record["install_available"] and not record["note"]:
        repos = sorted({str(option.get("repo", "")) for option in install})
        record["note"] = "install recipe's repo not added: {}".format(", ".join(repos[:2]))


def compare_upstream(
    records: List[ReceiptRecord],
    autopkg: str,
    cache_dir: str,
    support_dir: str,
    runner: cli_tools.Runner,
    memo_mode: str = version_memo.MODE_OFF,
    gate: Optional[github_budget.Gate] = None,
    downloads: Optional[download_gate.Gate] = None,
) -> None:
    """Newest upstream per package, asked exactly as the CLI survey asks, under its own cache.

    One difference: an ask that resolves nothing is remembered as unresolved for
    `github_budget.MIN_GITHUB_REASK_SECONDS` and served as `unknown` until then, with when it was
    asked as the record's note. A package whose `.download` never resolves would otherwise be
    asked on every run, and the CLI cache keeps successes only.
    """
    if not records:
        return
    tools = [as_tool(record) for record in records]
    cli_tools.check_upstream(
        tools,
        autopkg,
        cache_dir,
        runner,
        support_dir=support_dir,
        cache_filename=UPSTREAM_CACHE_FILENAME,
        stage=UPSTREAM_STAGE,
        memo_mode=memo_mode,
        gate=gate,
        unresolved_seconds=github_budget.MIN_GITHUB_REASK_SECONDS,
        downloads=downloads,
    )
    for record, tool in zip(records, tools):
        record["upstream_version"] = tool["upstream_version"]
        record["currency"] = tool["currency"]
        record["upstream_refused"] = tool["upstream_refused"]
        record["upstream_carried_from_utc"] = tool["upstream_carried_from_utc"]
        record["upstream_source"] = tool["upstream_source"]
        # Why nothing was compared, said beside the unknown it explains.
        if tool["currency"] == cli_tools.CURRENCY_UNKNOWN and not record["note"]:
            record["note"] = tool["upstream_unread"] or github_budget.carried_because(
                tool["upstream_refused"], ""
            )


def as_tool(record: ReceiptRecord) -> cli_tools.CliTool:
    """The fields check_upstream reads, keyed by package id so its cache is keyed the same way."""
    return {
        "name": record["package_id"],
        "path": record["receipt_path"],
        "version": record["version"],
        "version_source": binary_version.SOURCE_RECEIPT,
        "module": "",
        "recipe": record["recipe"],
        "install_recipe": record["install_recipe"],
        "recipe_types": list(record["recipe_types"]),
        "self_update": "",
        # A package is never Apple's here - `com.apple.` is dropped on read - so nothing skips it.
        "signing": "",
        "aliases": [],
        "other_copies": [],
        "os_bundled_at": "",
        "os_bundled_version": "",
        "path_precedence": -1,
        "installable_types": [],
        "buildable_types": [],
        "recipe_available": record["recipe_available"],
        "recipe_note": "",
        "upstream_version": "",
        "currency": "",
        "upstream_refused": "",
        "upstream_carried_from_utc": "",
        "receipt_refused": "",
        # The record is a receipt, so its package is the one a download is matched against.
        "receipt_package": record["package_id"],
        "download_identifier": "",
        "upstream_source": "",
        "upstream_unread": "",
        "upstream_memo_utc": "",
        "owner": "",
        "recipe_match": "",
        "manager": None,
        "architectures": [],
    }


def settle(
    record: ReceiptRecord,
    managed: munki_managed.ManagedIndex,
    override_stems: Mapping[str, Tuple[str, str]],
    claims: Mapping[str, str],
    runner: cli_tools.Runner,
    mdm_unread: Optional[List[str]] = None,
    index: Optional[Dict[str, Any]] = None,
    repo_root: str = "",
) -> None:
    """Decide the command, who delivered it, the receipt-staleness guard and whether this blocks.

    Compared packages only. `claims` is mdm_claimed_files: a package whose files MDM's own
    package also laid down came with the bootstrap, so it is IT's, behind or not.

    An `.install` whose chain builds a package with another id is no command for this one: it
    would write a second receipt and leave this one behind. Unverified stays a command, as it
    does for an app (*A recipe is accepted for what it installs, not for its name*).
    """
    record["command"] = install_command(record, override_stems)
    if record["command"] and record["install_identifier"]:
        stem = "{}.install".format(record["install_recipe"])
        override = override_stems.get(resolution_model.normalize_shortname(stem))
        verdict, target_note = recipe_index.install_package(
            record["install_identifier"],
            index or {},
            repo_root,
            record["package_id"],
            override[0] if override else "",
        )
        record["install_target"] = verdict
        if verdict == recipe_index.INSTALL_TARGET_MISMATCH:
            record["command"] = ""
            record["note"] = "{} {}".format(stem, target_note)
    if record["currency"] != cli_tools.CURRENCY_BEHIND:
        return
    files = installed_files(record["package_id"], record["location"], runner)
    if files is None:
        # Whether the receipt still describes the disk cannot be checked, so behind is unknown.
        record["currency"] = cli_tools.CURRENCY_UNKNOWN
        record["note"] = (
            "pkgutil --files {} failed, so whether the receipt's {} is what is installed is "
            "unknown".format(record["package_id"], record["version"])
        )
        return
    deliverer = next((claims[path] for path in files if path in claims), "")
    if deliverer and deliverer != record["package_id"]:
        record["disposition"] = DISPOSITION_IT
        record["blocks"] = False
        record["note"] = "{} installed by MDM lays down the same files, so IT delivers it".format(
            deliverer
        )
        return
    rewritten = rewritten_since_install(record, files)
    if rewritten:
        # Behind according to the receipt, and the receipt is no longer about what is on disk.
        # Asked before an unread MDM file list, which leaves currency standing: this does not.
        record["currency"] = cli_tools.CURRENCY_UNKNOWN
        record["note"] = (
            "{} was written after the receipt's install, so the receipt's {} may not be what "
            "is installed".format(rewritten, record["version"])
        )
        return
    if mdm_unread:
        # Like an unread munki catalog: whether IT delivers it cannot be ruled out, so it is
        # reported and does not block.
        record["note"] = (
            "the file list of {} installed by MDM could not be read, so whether IT delivers "
            "it is unknown".format(", ".join(sorted(mdm_unread)))
        )
        return
    if not managed["receipt_ids_read"]:
        record["note"] = munki_managed.unread_note(managed)
        return
    if record["match"] == MATCH_NAME or not record["command"]:
        return
    record["blocks"] = True


def install_command(record: ReceiptRecord, override_stems: Mapping[str, Tuple[str, str]]) -> str:
    """`autopkg run <override identifier>`, `autopkg make-override <Install>.install`, or "".

    "" unless an `.install` exists and autopkg can reach it: an override on disk, or the install
    recipe's repo added. The run names the override's identifier and never a stem composed from
    the lookup key - autopkg matches names case-sensitively, and a near miss runs the public
    recipe with its own inputs, which is how an Intel JetBrains Toolbox landed on this machine.
    """
    if not record["install_recipe"]:
        return ""
    stem = "{}.install".format(record["install_recipe"])
    override = override_stems.get(resolution_model.normalize_shortname(stem))
    if override:
        path, identifier = override
        target = identifier or os.path.basename(path).split(RECIPE_FILE_MARKER)[0]
        return shell_command("autopkg run", shell_argument(target))
    if not record["install_available"]:
        return ""
    return shell_command("autopkg make-override", shell_argument(stem))


def rewritten_since_install(record: ReceiptRecord, files: List[str]) -> str:
    """The first of `files` (installed_files) newer than the package's receipt, or "".

    Asked only of a package already judged behind, so `pkgutil` runs once per finding.
    """
    installed = parse_stamp(record["installed_utc"])
    if installed <= 0:
        return ""
    return next((path for path in files if binary_version.replaced_since(path, installed)), "")


def parse_stamp(stamp: str) -> float:
    if not stamp:
        return 0.0
    try:
        moment = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return 0.0
    return moment.replace(tzinfo=datetime.timezone.utc).timestamp()


def publish(support_dir: str, records: List[ReceiptRecord], source: str, error: str) -> None:
    """The per-package outcome, for the resolver, which reads artifacts and never prose."""
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"source": source, "error": error, "packages": records},
        "pkg receipts not published",
    )


def describe(records: List[ReceiptRecord], source: str, error: str) -> List[str]:
    """Detail lines: one summary, then each package that is behind or could not be compared."""
    if error:
        return ["  package receipts: not read ({})".format(error)]
    counts = {
        disposition: sum(1 for record in records if record["disposition"] == disposition)
        for disposition in DISPOSITIONS
    }
    lines = [
        "  package receipts ({}): {} third-party; {} munki enforces, {} IT delivers otherwise, "
        "{} an app covers, {} a CLI tool covers, {} orphaned, {} with no recipe, {} matched by "
        "name only, {} compared".format(
            source,
            len(records),
            counts[DISPOSITION_MUNKI],
            counts[DISPOSITION_IT],
            counts[DISPOSITION_APP],
            counts[DISPOSITION_CLI],
            counts[DISPOSITION_ORPHANED],
            counts[DISPOSITION_NO_RECIPE],
            counts[DISPOSITION_NAME_ONLY],
            counts[DISPOSITION_COMPARED],
        )
    ]
    for record in records:
        if record["disposition"] == DISPOSITION_ORPHANED:
            lines.append(
                "    {} {}: orphaned, {}".format(
                    record["package_id"], record["version"], record["note"]
                )
            )
        if record["disposition"] == DISPOSITION_OWN:
            lines.append(
                "    {} {}: not counted as orphaned, {}".format(
                    record["package_id"], record["version"], record["note"]
                )
            )
        if record["disposition"] == DISPOSITION_NAME_ONLY:
            lines.append(
                "    {} {}: name match to {}, not compared".format(
                    record["package_id"],
                    record["version"],
                    record["recipe"] or record["install_recipe"],
                )
            )
        if record["disposition"] != DISPOSITION_COMPARED:
            continue
        lines.append(
            "    {} {}:{}{}".format(
                record["package_id"],
                record["version"],
                cli_tools.CURRENCY_NOTES.get(record["currency"], " not compared").format(
                    record["upstream_version"]
                ),
                " - " + record["note"] if record["note"] else "",
            )
        )
    return lines


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def by_id(record: Mapping[str, Any]) -> str:
    return str(record.get("package_id", ""))


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """Packages behind with one command that closes them, which block, and the rest, which do not.

    `records` is a re-check's fresh reading; absent, the light's artifact is read.
    """
    if records is None:
        records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "packages")
    # A list comprehension: a record whose note says munki's reading withheld its command hands
    # none over, whatever it carries. The light clears it (`withhold_unread_munki`); this holds
    # for a Re-check's reading and any record that kept one.
    records = [
        dict(record, command="")
        if munki_managed.withheld_for_munki(str(record.get("note", "")))
        else record
        for record in records
    ]
    compared = sorted(
        (record for record in records if record.get("disposition") == DISPOSITION_COMPARED),
        key=by_id,
    )
    artifacts.unhandled(
        "pkg receipt currency",
        [str(record.get("currency", "")) for record in compared],
        CURRENCY_REPORTED + CURRENCY_QUIET,
    )
    behind = [record for record in compared if record.get("currency") == cli_tools.CURRENCY_BEHIND]
    closable = [record for record in behind if record.get("blocks")]
    open_ended = [record for record in behind if not record.get("blocks")]
    unknown = [
        record for record in compared if record.get("currency") == cli_tools.CURRENCY_UNKNOWN
    ]
    found: List[Resolution] = []
    if closable:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_READ_OUTPUT,
                blocks_light=True,
                key="pkg-receipts.behind-installable",
                detail=(
                    "Installed by a package nothing else here sees - not an app in a scanned "
                    "folder, not a tool on your search path - and recorded in the receipt database "
                    "at the version shown. A recipe that names the package, or one checked against "
                    "it, resolves a newer release. A row reading `autopkg run` is the whole fix; "
                    "one reading `autopkg make-override` is the first of two, then run the "
                    "override."
                ),
                count=len(closable),
                items=[
                    item(
                        describe_item(record),
                        str(record.get("receipt_path", "")),
                        str(record.get("command", "")),
                    )
                    for record in closable
                ],
                command="",
                command_note=(
                    "One command per package, because each lands where its own recipe puts it. "
                    "Re-check afterwards re-reads the receipt, which the install rewrites."
                ),
            )
        )
    if open_ended:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pkg-receipts.behind-no-command",
                detail=(
                    "Behind by its receipt, but each names why it is not one step away: a match by "
                    "name alone, no `.install` recipe, an `.install` that builds a different "
                    "package, a repo not added, or a munki catalog that could not be read."
                ),
                count=len(open_ended),
                items=[
                    item(
                        "{} ({})".format(
                            describe_item(record),
                            record.get("note") or "no install recipe autopkg can reach",
                        ),
                        str(record.get("receipt_path", "")),
                        str(record.get("command", "")),
                    )
                    for record in open_ended
                ],
                command="",
                command_note=(
                    "Nothing to run for most of these; a name match is worth a look before "
                    "trusting its recipe."
                ),
            )
        )
    if unknown:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pkg-receipts.currency-unknown",
                detail=(
                    "Unknown is not current. Each names what was missing: an upstream version the "
                    "recipe did not resolve, a version that is not release-shaped, or files "
                    "rewritten since the receipt."
                ),
                count=len(unknown),
                items=[
                    item(
                        "{} {} ({})".format(
                            record.get("package_id"),
                            record.get("version") or "?",
                            record.get("note") or "upstream version not resolved",
                        ),
                        str(record.get("receipt_path", "")),
                    )
                    for record in unknown
                ],
                command="",
                command_note="Nothing to run: a re-scan asks the recipe again.",
            )
        )
    named_only = sorted(
        (record for record in records if record.get("disposition") == DISPOSITION_NAME_ONLY),
        key=by_id,
    )
    if named_only:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pkg-receipts.name-match-only",
                detail=(
                    "No recipe names these package ids, and none is on the checked list; a recipe "
                    "is called what the id's last part says. That can be another product entirely, "
                    "so nothing was compared. If one is right, the id belongs in KNOWN_RECIPES."
                ),
                count=len(named_only),
                items=[
                    item(
                        "{} {} ~ {}".format(
                            record.get("package_id"),
                            record.get("version"),
                            record.get("recipe") or record.get("install_recipe"),
                        ),
                        str(record.get("receipt_path", "")),
                    )
                    for record in named_only
                ],
                command="",
                command_note="Nothing to run until somebody confirms the match.",
            )
        )
    orphaned = sorted(
        (
            record
            for record in records
            if record.get("disposition") == DISPOSITION_ORPHANED
            # A pkg-receipts.json an earlier build published files it orphaned until light 3
            # runs again; the id keeps it off the row and its forget command in the meantime.
            and record.get("package_id") != OWN_PACKAGE_ID
        ),
        key=by_id,
    )
    if orphaned:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                privileged=True,
                walkthrough="forget-orphaned-receipt",
                key="pkg-receipts.software-gone",
                detail=(
                    "The receipt database records an install of each, and the app it installed, "
                    "or most of its files, is gone: removed, moved, or replaced by a package with "
                    "another id. Nothing was compared, because nothing is installed to update. "
                    "Forgetting a receipt is optional tidying, so none of these blocks."
                ),
                count=len(orphaned),
                items=[
                    item(
                        "{} {} ({})".format(
                            record.get("package_id"), record.get("version"), record.get("note")
                        ),
                        str(record.get("receipt_path", "")),
                        str(record.get("command", "")),
                    )
                    for record in orphaned
                ],
                command="",
                command_note=(
                    "`pkgutil --forget` deletes the receipt database's record of the install and "
                    "no file. It needs an administrator password; Re-check afterwards finds the "
                    "receipt gone and closes the row."
                ),
            )
        )
    return found


def describe_item(record: Mapping[str, Any]) -> str:
    upstream = str(record.get("upstream_version", ""))
    if record.get("upstream_carried_from_utc"):
        upstream += " (as fetched {}; {})".format(
            record.get("upstream_carried_from_utc"),
            github_budget.carried_because(
                str(record.get("upstream_refused") or ""), "GitHub refused this run's ask"
            ),
        )
    return "{} {} -> {}".format(record.get("package_id"), record.get("version"), upstream)


def verifications(status_path: str) -> List[Verification]:
    """Packages at the newest release, and the ones munki or IT delivers, as confirmations."""
    records = sorted(
        artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "packages"), key=by_id
    )
    # (field, value it must have, title, detail) per confirmation group.
    groups = (
        (
            "currency",
            cli_tools.CURRENCY_CURRENT,
            "{} at the newest release",
            "Read from the receipt database and compared against what each recipe resolves.",
        ),
        (
            "disposition",
            DISPOSITION_MUNKI,
            "{} munki enforces",
            "Listed in the receipts of an item munki's resolved manifest enforces, or a component "
            "of one by its package id, the item listing three or more of that id's family. Your "
            "IT team patches them and nothing here compares a version.",
        ),
        (
            "disposition",
            DISPOSITION_IT,
            "{} your IT team delivers",
            "Listed in munki's catalog though nothing here enforces it, or laid down by a package "
            "MDM installed - the bootstrap. Their currency is IT's, so none of them blocks.",
        ),
    )
    found: List[Verification] = []
    for field, value, title, detail in groups:
        matching = [record for record in records if record.get(field) == value]
        if not matching:
            continue
        found.append(
            {
                "category": CATEGORY,
                "title": title.format(dtcommon.counted(len(matching), "package")),
                "count": len(matching),
                "detail": detail,
                "items": [
                    item(
                        "{} {}{}".format(
                            record.get("package_id"),
                            record.get("version"),
                            # Set for a munki component, which names the item it belongs to.
                            " ({})".format(record["covered_by"])
                            if record.get("covered_by")
                            else "",
                        ),
                        str(record.get("receipt_path", "")),
                    )
                    for record in matching
                ],
            }
        )
    return found


def examined(status_path: str) -> bool:
    """Whether the last light run read the receipts at all."""
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and not document.get("error") and isinstance(document.get("packages"), list)


def rechecked(
    status_path: str, runner: Optional[cli_tools.Runner] = None
) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each receipt, behind paths kept unread, why nothing was verified).

    Offline: an install rewrites the receipt, and the upstream figure is the one the light
    measured. A receipt that is gone was forgotten or uninstalled, which closes its row whatever
    its disposition. One that is there and will not read is not measured, so a behind package
    stays behind and is named. A receipt still behind is put through settle's staleness guard
    again - `pkgutil --files`, once per behind package - because the receipt alone is what
    settle refused to trust: re-reading only PackageVersion turned a package settle had made
    unknown, its files rewritten since the install, back into behind.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    if document.get("error"):
        return (
            [],
            {},
            "the last light run could not read the receipts: {}".format(document.get("error")),
        )
    refreshed: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in [entry for entry in document.get("packages") or [] if isinstance(entry, dict)]:
        path = str(record.get("receipt_path", ""))
        if not path or not os.path.lexists(path):
            continue
        if record.get("disposition") != DISPOSITION_COMPARED:
            refreshed.append(record)
            continue
        version, installed_utc = read_receipt_version(path)
        if not version:
            if record.get("currency") == cli_tools.CURRENCY_BEHIND:
                unmeasured[path] = "receipt unreadable"
            refreshed.append(record)
            continue
        fresh = dict(record, version=version)
        if installed_utc:
            fresh["installed_utc"] = installed_utc
        if record.get("upstream_version"):
            fresh["currency"] = cli_tools.compare_currency(
                version, str(record.get("upstream_version"))
            )
            if fresh["currency"] != cli_tools.CURRENCY_BEHIND:
                fresh["blocks"] = False
            else:
                recheck_staleness(fresh, record, runner or dtcommon.run)
        refreshed.append(fresh)
    return resolve(status_path, refreshed), unmeasured, ""


def recheck_staleness(
    fresh: Dict[str, Any], recorded: Mapping[str, Any], runner: cli_tools.Runner
) -> None:
    """settle's receipt-staleness guard, on a receipt a re-check still reads as behind."""
    package_id = str(fresh.get("package_id", ""))
    location = str(fresh.get("location", ""))
    files = installed_files(package_id, location, runner)
    rewritten = rewritten_since_install(cast(ReceiptRecord, fresh), files) if files else ""
    if files is None or rewritten:
        fresh["currency"] = cli_tools.CURRENCY_UNKNOWN
        fresh["blocks"] = False
        fresh["note"] = (
            "{} was written after the receipt's install, so the receipt's {} may not be what is "
            "installed".format(rewritten, fresh["version"])
            if rewritten
            else "pkgutil --files {} failed, so whether the receipt's {} is what is installed is "
            "unknown".format(package_id, fresh["version"])
        )
    elif recorded.get("currency") != cli_tools.CURRENCY_BEHIND:
        # Behind now, but settle's other guards - munki, MDM, one closing command - were never
        # run on it, so it does not block until a light run decides them.
        fresh["blocks"] = False
        fresh["note"] = "behind by its receipt; the next light run decides whether it blocks"


def read_receipt_version(path: str) -> Tuple[str, str]:
    """(PackageVersion, InstallDate as a UTC stamp), "" for what the receipt does not say."""
    plist = dtcommon.read_plist_file(path)
    if not plist:
        return "", ""
    installed = plist.get("InstallDate")
    installed_utc = ""
    if isinstance(installed, datetime.datetime):
        moment = installed.replace(tzinfo=installed.tzinfo or datetime.timezone.utc)
        installed_utc = cli_tools.epoch_stamp(int(moment.timestamp()))
    return str(plist.get("PackageVersion", "")), installed_utc
