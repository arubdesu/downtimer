"""An app that is one part of a suite: the receipts that installed it together, and their recipe.

GPG Keychain is `org.gpgtools.gpgkeychain`, and no recipe is named for it, because nobody installs
it alone: GPG Suite's installer lays down twelve `org.gpgtools.*` packages in one event, the app's
among them, and the org's recipes are for the suite, `GPGSuite`, filed under `GPGTools/`. Asking
for a GPG Keychain recipe asks for one that should never be written.

The walk, each step on data light 3 has already read:

  owning receipt  the package id is the bundle id, or the bundle id plus `.pkg`
  siblings        receipts sharing its vendor prefix (the first two id components) and its
                  install time to the second
  suite recipe    the prefix's last component is the directory the suite's recipes are filed
                  under in the index: `gpgtools` is `GPGTools/`, and every recipe there has to
                  name one product, which has to be a lookup key

The install time is what tells a suite from a vendor with separate products. Measured on this Mac
on 2026-12-15 over 75 third-party receipts: GPG Suite's 12, munkitools' 6 and nmap's 4 each share
one install time, and every other prefix with more than one receipt (`com.github` 9, `com.example`
11, `com.<vendor>` 3, `io.macadmins` 3, `com.twocanoes` 2, `au.csiro` 2) has a different time on
every one. The directory has to name one product because a vendor directory can hold many:
`GitHub/` holds ten. Any step that answers nothing leaves the app where it was.
"""

import datetime
from typing import Any, Dict, List, Mapping, Sequence, TypedDict

import recipe_index

# The owning receipt and at least two siblings. Two receipts in one second could be one vendor's
# two packages installed back to back; three of one prefix in one event is a suite installer.
SUITE_MIN_RECEIPTS = 3
# How many leading id components name the vendor: `org.gpgtools` of `org.gpgtools.macgpg2.1.pkg`.
VENDOR_PREFIX_PARTS = 2
OWNING_RECEIPT_SUFFIXES = ("", ".pkg")


class Suite(TypedDict):
    """The suite a bundle was installed as part of, and the recipe family the org files it under."""

    owning_receipt: str
    prefix: str
    installed_utc: str
    package_ids: List[str]
    # The product as the index names it (`GPGSuite`), and its lookup key (`gpgsuite`).
    recipe: str
    recipe_key: str


def suites_by_bundle(
    bundle_ids: Sequence[str],
    receipts: Sequence[Mapping[str, Any]],
    index: Mapping[str, Any],
    lookup: Mapping[str, Any],
) -> Dict[str, Suite]:
    """{bundle id: its suite} for every bundle the walk reaches a suite recipe for."""
    # A dict comprehension from each receipt's id, lowercased, to the receipt.
    by_id = {str(receipt["package_id"]).lower(): receipt for receipt in receipts}
    found: Dict[str, Suite] = {}
    for bundle_id in bundle_ids:
        owner = next(
            (
                by_id[candidate]
                for candidate in (bundle_id.lower() + suffix for suffix in OWNING_RECEIPT_SUFFIXES)
                if bundle_id and candidate in by_id
            ),
            None,
        )
        if owner is None:
            continue
        parts = str(owner["package_id"]).split(".")
        if len(parts) <= VENDOR_PREFIX_PARTS:
            continue
        prefix = ".".join(parts[:VENDOR_PREFIX_PARTS])
        installed = int(float(owner["install_epoch"]))
        # A list comprehension: every receipt of the prefix installed in the owner's second.
        members = sorted(
            str(receipt["package_id"])
            for receipt in receipts
            if str(receipt["package_id"]).startswith(prefix + ".")
            and int(float(receipt["install_epoch"])) == installed
        )
        if len(members) < SUITE_MIN_RECEIPTS:
            continue
        recipe = directory_product(parts[VENDOR_PREFIX_PARTS - 1], index)
        if not recipe or recipe_index.normalize(recipe) not in lookup:
            continue
        found[bundle_id] = {
            "owning_receipt": str(owner["package_id"]),
            "prefix": prefix,
            "installed_utc": datetime.datetime.fromtimestamp(
                installed, datetime.timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "package_ids": members,
            "recipe": recipe,
            "recipe_key": recipe_index.normalize(recipe),
        }
    return found


def directory_product(label: str, index: Mapping[str, Any]) -> str:
    """The one product the index files under a directory called `label`, "" for none or several.

    Matched normalized, so `gpgtools` is `GPGTools/` and `GPG Tools/` alike. Names are compared
    with an architecture qualifier removed, so `GPGSuiteUniversal` beside `GPGSuite` is one product.
    """
    wanted = recipe_index.normalize(label)
    names: Dict[str, str] = {}
    for entry in index.get("identifiers", {}).values():
        if not isinstance(entry, dict):
            continue
        directory = str(entry.get("path", "")).split("/")[0]
        name = str(entry.get("name") or "")
        if not name or "/" not in str(entry.get("path", "")):
            continue
        if recipe_index.normalize(directory) != wanted:
            continue
        normalized = recipe_index.normalize(name)
        key = recipe_index.without_architecture(normalized) or normalized
        # The shortest spelling of each product, so `GPGSuite` names it rather than a variant.
        if key not in names or len(name) < len(names[key]):
            names[key] = name
    return next(iter(names.values())) if len(names) == 1 else ""


def describe(suite: Suite) -> str:
    """The map entry's `recipe_note` for a suite component, which every reader shows as written."""
    return "one part of {}: {} is one of {} {} receipts installed together at {}".format(
        suite["recipe"],
        suite["owning_receipt"],
        len(suite["package_ids"]),
        suite["prefix"],
        suite["installed_utc"],
    )
