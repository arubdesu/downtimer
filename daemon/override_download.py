"""The `.download` recipe in the operator's own override chain, per product they override.

A check that asks a product's newest release through a `.download` recipe chose that recipe by
name: `Go.download` is whichever repo autopkg searches first, and the index's first option for an
app. When the operator installs through an override, its chain names a `.download` of its own,
and a check through another family's downloads the product a second time and can disagree with
what the operator's run installs. Measured on 2026-12-17: Go was checked through
`com.github.dataJAR-recipes.autopkg.download.Go` while `Go.install` parents onto
`com.github.timsutton.download.Go`, and Zed through dataJAR's while `Zed.install` is smithjw's.

So, for every override autopkg can reach, its parent chain is walked to the first recipe whose
type is `download` (decision *A product is cached once*, its paragraph *A product's check runs
its override's own `.download`*). A type is
the index's (`shortnames`), else the recipe file's own name: an identifier's segments are not a
type, as recipe_index says. A YAML recipe's `Identifier` and `ParentRecipe` are read by line,
because the daemon parses no YAML. A chain that cannot be walked to a download pins nothing and
says why: the check then runs what it ran before, and the log names the product (rule 2).
"""

import os
import plistlib
from typing import Any, Dict, Iterable, List, NotRequired, Optional, Set, Tuple, TypedDict

import dtcommon
import recipe_index
import resolution_model

DOWNLOAD_TYPE = "download"
# When one product has overrides of several types, the one that installs on this Mac decides.
TYPE_ORDER = ("install", "pkg", "munki", "jamf", "jss", "intune", "download")
YAML_SUFFIX = ".yaml"


class Pin(TypedDict):
    """One override and the `.download` its chain reaches."""

    override_path: str
    override_identifier: str
    # The `.download` recipe's identifier, "" when the walk did not reach one.
    download: str
    # Why `download` is "", else "".
    unknown: str
    # The identifiers walked, the override's own first, so a cache folder named by any of them
    # is known to belong to this product.
    chain: List[str]
    # The override's own string `Input` values (ARCH, DOWNLOAD_URL...), which a CLI tool's check
    # passes with `-k` when the override is an `.install`, so it downloads what that installs
    # (decision *CLI tools go through `.download`, not `.install`*, amended 2026-12-18). Empty
    # for a YAML override, whose inputs the daemon does not parse.
    inputs: NotRequired[Dict[str, str]]


def pins(override_dirs: List[str], index: Dict[str, Any], repo_root: str) -> Dict[str, Pin]:
    """normalized override base -> its Pin, the first directory winning as autopkg's search does."""
    labels = type_labels(index)
    found: Dict[str, Pin] = {}
    chosen: Dict[str, Tuple[int, str]] = {}
    for override_dir in override_dirs:
        try:
            names = sorted(os.listdir(override_dir))
        except OSError:
            continue
        for name in names:
            stem = resolution_model.override_stem(name)
            if "." not in stem:
                continue
            base, recipe_type = stem.rsplit(".", 1)
            if recipe_type.lower() not in TYPE_ORDER:
                continue
            key = resolution_model.normalize_shortname(base)
            rank = TYPE_ORDER.index(recipe_type.lower())
            # Earlier directories win outright; within one, the type that installs first.
            if key in chosen and (chosen[key][1] != override_dir or chosen[key][0] <= rank):
                continue
            chosen[key] = (rank, override_dir)
            chosen_path = os.path.join(override_dir, name)
            found[key] = download_in_chain(chosen_path, index, repo_root, labels)
    return found


def type_labels(index: Dict[str, Any]) -> Dict[str, str]:
    """identifier -> recipe type, from the index's `<Base>.<type>` shortname keys."""
    labels: Dict[str, str] = {}
    for shortname, identifiers in (index.get("shortnames") or {}).items():
        if "." not in str(shortname) or not isinstance(identifiers, list):
            continue
        recipe_type = str(shortname).rsplit(".", 1)[1].lower()
        for identifier in identifiers:
            labels.setdefault(str(identifier), recipe_type)
    return labels


def download_in_chain(
    override_path: str, index: Dict[str, Any], repo_root: str, labels: Dict[str, str]
) -> Pin:
    """Walk `override_path`'s parents to the first `.download`; the Pin says where it stopped."""
    identifier, parent, unread = read_identity(override_path)
    pin: Pin = {
        "override_path": override_path,
        "override_identifier": identifier,
        "download": "",
        "unknown": "",
        "chain": [identifier] if identifier else [],
        "inputs": read_inputs(override_path),
    }
    if unread:
        pin["unknown"] = "{} was not read ({})".format(os.path.basename(override_path), unread)
        return pin
    repo_dir = ""
    while parent:
        if parent in pin["chain"] or len(pin["chain"]) > recipe_index.MAX_PARENT_DEPTH:
            pin["unknown"] = "its chain loops or is deeper than {} recipes".format(
                recipe_index.MAX_PARENT_DEPTH
            )
            return pin
        pin["chain"].append(parent)
        local = locate(parent, index, repo_root, repo_dir)
        if recipe_type(parent, local, labels) == DOWNLOAD_TYPE:
            pin["download"] = parent
            return pin
        if not local:
            pin["unknown"] = "{} is in neither the index nor the recipes beside its child".format(
                parent
            )
            return pin
        _, parent, unread = read_identity(local)
        if unread:
            pin["unknown"] = "{} was not read ({})".format(os.path.basename(local), unread)
            return pin
        repo_dir = os.path.dirname(local)
    pin["unknown"] = "no recipe in its chain is a .download"
    return pin


# Never passed on: each would point a check at a cache, or a file, other than its own.
UNPASSED_INPUTS = (
    "CACHE_DIR",
    "RECIPE_CACHE_DIR",
    "PKG",
    "RECIPE_OVERRIDE_DIRS",
    "RECIPE_SEARCH_DIRS",
)


def read_inputs(path: str) -> Dict[str, str]:
    """A plist override's `Input` values that `-k KEY=VALUE` can carry: strings on one line."""
    if path.endswith(YAML_SUFFIX):
        return {}
    try:
        with open(path, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return {}
    found = recipe.get("Input") if isinstance(recipe, dict) else None
    if not isinstance(found, dict):
        return {}
    # A dict comprehension: the one-line string inputs, minus the ones that name a cache or file.
    return {
        str(key): value
        for key, value in found.items()
        if isinstance(value, str) and "\n" not in value and str(key) not in UNPASSED_INPUTS
    }


def read_identity(path: str) -> Tuple[str, str, str]:
    """(Identifier, ParentRecipe, why unread or ""), plist or YAML."""
    if path.endswith(YAML_SUFFIX):
        identifier = resolution_model.read_yaml_identifier(path)
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except (OSError, UnicodeDecodeError) as read_error:
            return "", "", type(read_error).__name__
        parent = recipe_index.YAML_PARENT.search(text)
        return identifier, parent.group(1) if parent else "", ""
    try:
        with open(path, "rb") as handle:
            recipe = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as read_error:
        return "", "", type(read_error).__name__
    if not isinstance(recipe, dict):
        return "", "", "not a dictionary"
    return str(recipe.get("Identifier") or ""), str(recipe.get("ParentRecipe") or ""), ""


def locate(identifier: str, index: Dict[str, Any], repo_root: str, repo_dir: str) -> str:
    """The recipe file for `identifier`: the index's path, else a recipe beside its child."""
    indexed = recipe_index.index_path(identifier, index, repo_root)
    if indexed or not repo_dir or not os.path.isdir(repo_dir):
        return indexed
    for name in sorted(os.listdir(repo_dir)):
        if not resolution_model.override_stem(name):
            continue
        candidate = os.path.join(repo_dir, name)
        if read_identity(candidate)[0] == identifier:
            return candidate
    return ""


def recipe_type(identifier: str, local: str, labels: Dict[str, str]) -> str:
    """The index's type for `identifier`, else the one its file name states, else ""."""
    if identifier in labels:
        return labels[identifier]
    stem = resolution_model.override_stem(os.path.basename(local)) if local else ""
    return stem.rsplit(".", 1)[1].lower() if "." in stem else ""


def pinned(found_pins: Dict[str, Pin], names: Iterable[str]) -> Optional[Pin]:
    """The Pin for the first of `names` (recipe shortnames) an override exists for, or None."""
    for name in names:
        if name:
            pin = found_pins.get(resolution_model.normalize_shortname(name))
            if pin is not None:
                return pin
    return None


def describe(found_pins: Dict[str, Pin]) -> str:
    """One details line: how many overrides pin a `.download`, and those that could not."""
    reached = sorted(pin["download"] for pin in found_pins.values() if pin["download"])
    missed = sorted(
        "{} ({})".format(os.path.basename(pin["override_path"]), pin["unknown"])
        for pin in found_pins.values()
        if not pin["download"]
    )
    line = "  override downloads: {} of {} reach a .download".format(
        len(reached), dtcommon.counted(len(found_pins), "override")
    )
    return line + ("; not reached, so checked as before: " + "; ".join(missed) if missed else "")


# Read from autopkg 3.0.0's autopkglib: the core processors whose `input_variables` name
# `version`, so they take the info provider's figure from the environment without a recipe
# naming it, and those whose `output_variables` set `version` from the file they were given.
READS_VERSION = ("AppPkgCreator", "MunkiInfoCreator", "PkgInfoCreator")
REDERIVES_VERSION = ("AppDmgVersioner", "Versioner")
DOWNLOADERS = ("URLDownloader", "URLDownloaderPython")
VERSION_REFERENCE = "%version%"


def chain_steps(
    override_path: str, index: Dict[str, Any], repo_root: str
) -> Tuple[List[Dict[str, Any]], str]:
    """(every Process step of the override's chain in run order, why it was not read).

    autopkg runs the root parent's steps first and each child's after them. Plist recipes only:
    the daemon parses no YAML, and an unread chain is unchecked, never safe.
    """
    per_recipe: List[List[Dict[str, Any]]] = []
    path, seen = override_path, 0
    while path:
        seen += 1
        if seen > recipe_index.MAX_PARENT_DEPTH + 1:
            return [], "its chain loops or is deeper than {} recipes".format(
                recipe_index.MAX_PARENT_DEPTH
            )
        if path.endswith(YAML_SUFFIX):
            return [], "{} is YAML, which downtimer does not parse".format(os.path.basename(path))
        try:
            with open(path, "rb") as handle:
                recipe = plistlib.load(handle)
        except dtcommon.PLIST_READ_ERRORS as read_error:
            return [], "{} was not read ({})".format(
                os.path.basename(path), type(read_error).__name__
            )
        if not isinstance(recipe, dict):
            return [], "{} is not a dictionary".format(os.path.basename(path))
        process = recipe.get("Process") or []
        # A list comprehension: the steps that are dictionaries.
        per_recipe.append([step for step in process if isinstance(step, dict)])
        parent = str(recipe.get("ParentRecipe") or "")
        if not parent:
            break
        path = locate(parent, index, repo_root, os.path.dirname(path))
        if not path:
            return [], "{} is in neither the index nor the recipes beside its child".format(parent)
    # A list comprehension flattening the recipes' steps, root first.
    return [step for steps in reversed(per_recipe) for step in steps], ""


def kept_copy_refusal(steps: List[Dict[str, Any]], core: Set[str]) -> str:
    """Why `autopkg run --pkg <kept copy>` could label an install with the wrong version; "" if not.

    With `--pkg`, URLDownloader stages the given file and an info provider still sets `version`
    to the newest release (`GitHubReleasesInfoProvider` ignores `PKG`). So any step after the
    download that uses `version` before a step re-reads it from the file would build a package,
    and leave a receipt, labeled with a release that was not installed; the receipt sweep would
    then read the tool as current. A processor autopkg does not ship may read `version` without
    naming it, so it refuses too.
    """
    downloaded = False
    for step in steps:
        processor = str(step.get("Processor", "")).rsplit("/", 1)[-1]
        found = step.get("Arguments")
        arguments: Dict[str, Any] = found if isinstance(found, dict) else {}
        if processor in DOWNLOADERS:
            downloaded = True
            continue
        if not downloaded:
            continue
        if (
            processor in REDERIVES_VERSION
            and arguments.get("output_var_name", "version") == "version"
        ):
            return ""
        if processor not in core:
            return "{} is not a processor autopkg ships, and may read the version".format(processor)
        if processor in READS_VERSION:
            return "{} labels what it builds with the version the info provider set".format(
                processor
            )
        if VERSION_REFERENCE in repr(arguments):
            return "{} uses %version%, which the info provider set to the newest release".format(
                processor
            )
    return "" if downloaded else "no download step in its chain"
