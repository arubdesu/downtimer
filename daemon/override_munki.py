"""Overrides of a product munki manages on this Mac, set aside from light 3's override work.

An operator can keep an override for work elsewhere: a `santa.munki` override written while
configuring another organization's munki repository, on a Mac where IT installs and updates
Santa through munki. The override trust survey reads every override autopkg resolves, so without
this it asked the operator to re-trust an override that updates nothing here, for software that
is munki's job.
`cli_tools` already exempts `santactl` for the same reason; this is the same rule for overrides.

**Which munki item an override is, exactly or not at all (rule 2).** The names tried are the
override's `NAME` input, else its parent recipe's as the trust info recorded that file, then the
`pkginfo` `name` input a munki recipe sets, each with its `%VAR%` references filled from the same
inputs, then each name's `cli_tools.RECIPE_ALIASES` product. A name matches a munki item only
when it is the item's name exactly, case included, as munki compares item names. A YAML
override, an unreadable one, and one whose names match no item are not skipped: unmapped is
treated as it always was.

**Which items munki manages** is light 3's `team-managed.json` munki list: the items in the
report `munki_managed.load_managed` settled on, minus the ones marked Mine in Settings → Managed
Packages (`munki_managed.mine_items`), which leave munki's exemption everywhere. Light 3 passes
the list it just surveyed; a report build and a re-check read the artifact it published. No
second reader of munki's report.

**Unread is not empty.** When that list was not read, or the artifact is missing, nothing is
skipped and the note says so. A skipped override is named in a note and in no count: it is
neither compared, nor refused, nor passing.
"""

import os
import plistlib
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple, TypedDict

import artifacts
import cli_tools
import dtcommon
import munki_managed
import override_trust
import recipe_index
import resolution_model
import team_managed

# The inputs whose values name the product, in the order they are tried.
NAME_INPUT = "NAME"
PKGINFO_INPUT = "pkginfo"


class MunkiList(TypedDict):
    """The munki item names an override may be set aside for, and whether they were read."""

    read: bool
    items: Set[str]
    # Why the list was not read; "" when it was.
    detail: str


class Skipped(TypedDict):
    """One override set aside, and the munki item it matched."""

    stem: str
    path: str
    item: str


def from_survey(
    packages: Iterable[Mapping[str, Any]],
    readings: Mapping[str, Mapping[str, Any]],
    mine: Set[str],
) -> MunkiList:
    """The list from `team_managed.survey`'s packages and readings, Mine items removed."""
    reading = readings.get(team_managed.MUNKI)
    if reading is None or not reading.get("read"):
        return {
            "read": False,
            "items": set(),
            "detail": str((reading or {}).get("detail") or "munki's list was not surveyed"),
        }
    # A set comprehension: each munki package's item name, the operator's Mine ones left out.
    items = {
        str(package.get("name") or "")
        for package in packages
        if package.get("manager") == team_managed.MUNKI
    }
    return {"read": True, "items": items - mine - {""}, "detail": ""}


def from_records(status_path: str, config: Mapping[str, Any]) -> MunkiList:
    """The list light 3 published in `team-managed.json`, for a report build or a re-check."""
    path = os.path.join(os.path.dirname(status_path), team_managed.RECORDS_NAME)
    document, error = artifacts.load(path, team_managed.RECORDS_SCHEMA)
    if error:
        return {"read": False, "items": set(), "detail": error}
    packages = document.get("packages")
    readings = document.get("readings")
    if not isinstance(packages, list) or not isinstance(readings, dict):
        return {
            "read": False,
            "items": set(),
            "detail": "{} has no packages and readings".format(team_managed.RECORDS_NAME),
        }
    # A list comprehension keeping the package records that are dictionaries.
    return from_survey(
        [entry for entry in packages if isinstance(entry, dict)],
        readings,
        munki_managed.mine_items(dict(config)),
    )


def product_names(path: str) -> List[str]:
    """The exact names an override's product may have in munki, in the order they are tried."""
    recipe = read_plist(path)
    if recipe is None:
        return []
    inputs = dict(recipe_index.mapping(recipe.get("Input")))
    if NAME_INPUT not in inputs:
        inputs = dict(recorded_parent_inputs(recipe), **inputs)
    raw = [inputs.get(NAME_INPUT), recipe_index.mapping(inputs.get(PKGINFO_INPUT)).get("name")]
    names: List[str] = []
    for value in raw:
        if not isinstance(value, str) or not value:
            continue
        text, missing = recipe_index.substitute(value, inputs)
        # A reference nothing fills is not a name: `%NAME%` left as written matches no item.
        if text and not missing and text not in names:
            names.append(text)
    for name in list(names):
        alias = cli_tools.RECIPE_ALIASES.get(name, "")
        if alias and alias not in names:
            names.append(alias)
    return names


def read_plist(path: str) -> Optional[Dict[str, Any]]:
    """A plist recipe as a dictionary, or None for YAML and for anything that does not read."""
    if not path or path.endswith(resolution_model.YAML_SUFFIX):
        return None
    try:
        with open(path, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return None
    return recipe if isinstance(recipe, dict) else None


def recorded_parent_inputs(recipe: Mapping[str, Any]) -> Dict[str, Any]:
    """The immediate parent's inputs, read from the file the override's trust info recorded.

    The recorded path rather than a search: it is the file `make-override` copied from, and the
    override names it, so nothing about which repo wins a lookup is guessed.
    """
    parent = str(recipe.get("ParentRecipe") or "")
    trust = recipe_index.mapping(recipe.get("ParentRecipeTrustInfo"))
    entry = recipe_index.mapping(recipe_index.mapping(trust.get("parent_recipes")).get(parent))
    parent_recipe = read_plist(os.path.expanduser(str(entry.get("path") or "")))
    return dict(recipe_index.mapping((parent_recipe or {}).get("Input")))


def split(
    verdicts: Sequence[override_trust.Verdict], munki: MunkiList
) -> Tuple[List[override_trust.Verdict], List[Skipped]]:
    """(the verdicts light 3 reports on, the overrides set aside because munki manages them)."""
    if not munki["read"] or not munki["items"]:
        return list(verdicts), []
    kept: List[override_trust.Verdict] = []
    skipped: List[Skipped] = []
    for verdict in verdicts:
        # A generator over the override's names: the first that is a munki item, else "".
        matched = next(
            (name for name in product_names(verdict["path"]) if name in munki["items"]), ""
        )
        if matched:
            skipped.append({"stem": verdict["stem"], "path": verdict["path"], "item": matched})
        else:
            kept.append(verdict)
    return kept, skipped


def note(skipped: Sequence[Skipped], munki: MunkiList) -> str:
    """The one sentence that says what was set aside, or that nothing could be; "" otherwise."""
    if not munki["read"]:
        return (
            "munki's managed list could not be read ({}), so no override was skipped for it"
        ).format(munki["detail"])
    if not skipped:
        return ""
    return "{} skipped: {} {} managed by munki on this Mac".format(
        dtcommon.counted(len(skipped), "override"),
        # A generator of "item (stem)" per override, sorted case-blind by the stem.
        ", ".join(
            "{} ({})".format(entry["item"], entry["stem"])
            for entry in sorted(skipped, key=lambda entry: entry["stem"].lower())
        ),
        dtcommon.plural_form(len(skipped), "is", "are"),
    )
