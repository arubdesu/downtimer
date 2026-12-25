"""Packages a team manages, and the ones the user's Brewfile declares: who puts each back, and
whether a newer version waits for it.

Light 3 surveys four managers and publishes one record per package in `team-managed.json`:

  munki      the report's `ManagedInstalls`, with munki's own `ItemsToInstall` saying which have
             a newer version waiting; an item whose pkginfo scripts call carafe is carafe's
  carafe     formulae named by `carafe install|update|check|uninstall <formula>` in the pkginfo
             scripts of the items munki enforces (macadmins/carafe keeps no list of its own)
  Workbrew   every formula and cask in a Homebrew prefix whose repository `workbrew` owns, when
             `/opt/workbrew/bin/brew` is present (Workbrew lists its Default Packages nowhere
             on disk)
  Brewfile   formulae and casks `$HOMEBREW_BUNDLE_FILE`, `~/.Brewfile` or `~/.dotfiles/Brewfile`
             declares that are installed: the user's, put back by the next `brew bundle`

Jamf is never listed: nothing on disk says which package it manages, so the reading says so.

A formula's newer version is read from Homebrew's API cache, the JSON `brew` last downloaded;
without one the newer version is unknown and the row says so (rule 2). munki's is its own report.

The resolver files each package under its manager's category and applies the three choices
Settings → Managed Packages stores (`ManagedPackagesUnchecked`, `ManagedPackagesMine`,
`ManagedPackagesSnoozed`). A team's package with a newer version is reported and fails nothing,
because downtimer has no command for it (rule 1): the team's updater installs it. Marked Mine, a
formula's row hands over `brew upgrade` and `brew uninstall` and blocks while behind; a munki
item marked Mine leaves munki's exemption altogether (`munki_managed.mine_items`), so the
categories that check what anybody installed check it. A snoozed newer version blocks nothing
until upstream publishes another.
"""

import json
import os
import plistlib
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, TypedDict

import artifacts
import binary_version
import cli_removal
import dtcommon
import munki_managed
from resolution_model import (
    TIER_ONE_COMMAND,
    TIER_PER_ITEM,
    Resolution,
    ResolutionItem,
    Verification,
    make_resolution,
    shell_argument,
    shell_command,
)

MUNKI = "munki"
CARAFE = "carafe"
WORKBREW = "workbrew"
BREWFILE = "brewfile"
JAMF = "jamf"
# The managers whose packages a team manages; a Brewfile's are the user's own.
TEAM_MANAGERS = (MUNKI, CARAFE, WORKBREW)
CATEGORY_BY_MANAGER = {
    MUNKI: "munki-managed",
    CARAFE: "carafe",
    WORKBREW: "workbrew",
    BREWFILE: "brewfile",
}
# Who that is, in the words a row uses.
MANAGER_NAMES = {MUNKI: "munki", CARAFE: "carafe", WORKBREW: "Workbrew", BREWFILE: "your Brewfile"}
# What installs a newer version for each, the updater a team-managed row says needs running.
UPDATERS = {
    MUNKI: "Managed Software Center",
    CARAFE: "Managed Software Center",
    WORKBREW: "Workbrew",
    BREWFILE: "brew bundle",
}
RECORDS_NAME = "team-managed.json"
RECORDS_SCHEMA = 1
HOMEBREW_PREFIXES = ("/opt/homebrew", "/usr/local")
# Where `brew` keeps the JSON API it last downloaded; `$HOMEBREW_CACHE` moves it.
HOMEBREW_CACHE = "~/Library/Caches/Homebrew"
HOMEBREW_CACHE_VARIABLE = "HOMEBREW_CACHE"
API_FILES = (("formula", "formula.jws.json"), ("cask", "cask.jws.json"))
# The Brewfiles the T15 research names: the variable, `brew bundle --global`'s file, and strap's
# dotfiles checkout. Nothing else is guessed at.
BREWFILE_VARIABLE = "HOMEBREW_BUNDLE_FILE"
BREWFILE_CANDIDATES = ("~/.Brewfile", "~/.dotfiles/Brewfile")
# The environment variables a survey reads, and the home folder it reads them under.
HOMEBREW_VARIABLES = (BREWFILE_VARIABLE, HOMEBREW_CACHE_VARIABLE)
HOME = "~"
BREWFILE_LINE = re.compile(r"""^\s*(brew|cask)\s+["']([^"']+)["']""")
# A call carafe's own munki examples make (`examples/munki/install_wget.plist`).
CARAFE_CALL = re.compile(r"""\bcarafe\s+(?:install|update|check|uninstall)\s+["']?([\w@+./-]+)""")
PKGINFO_SCRIPTS = (
    "installcheck_script",
    "preinstall_script",
    "postinstall_script",
    "uninstall_script",
    "preuninstall_script",
    "postuninstall_script",
)
# Where Jamf's agent installs; present means Jamf may manage packages nothing here can name.
JAMF_BINARIES = ("/usr/local/bin/jamf", "/usr/local/jamf/bin/jamf")
# A package id and a snoozed version are joined by the last `@`: formula names contain one
# (`python@3.13`), and no version does.
SNOOZE_SEPARATOR = "@"
ID_SEPARATOR = ":"
SETTINGS_TAB = "Settings → Managed Packages"


class Package(TypedDict):
    """One package a manager puts back, as `team-managed.json` records it."""

    # `<manager>:<name>`: the key the three Managed Packages preferences name.
    package: str
    manager: str
    name: str
    display_name: str
    # True for a team (munki, carafe, Workbrew); False for the user's Brewfile.
    team: bool
    # Which manager puts it back, in a sentence's words: "munki", "carafe, through munki's wget".
    puts_back: str
    installed_version: str
    newer_version: str
    # What said so: munki's report, or the Homebrew API cache's path.
    newer_source: str
    # Why the newer version could not be read; "" when it was, newer or not.
    newer_unknown: str
    # The prefix's own brew, for a formula or cask; "" for a munki item.
    brew: str
    cask: bool
    # Where it is on disk, "" when the record does not say.
    path: str


class Reading(TypedDict):
    """Whether a manager's list was read, and what was found or why it was not."""

    read: bool
    detail: str


class Choices(TypedDict):
    unchecked: Set[str]
    mine: Set[str]
    # package id -> the newer version snoozed.
    snoozed: Dict[str, str]


def survey(
    config: Mapping[str, Any],
    managed: munki_managed.ManagedIndex,
    home: str = "",
    environment: Optional[Mapping[str, str]] = None,
    prefixes: Optional[Sequence[str]] = None,
) -> Tuple[List[Package], Dict[str, Reading]]:
    """Every package munki, carafe, Workbrew and a Brewfile put back, and each manager's reading.

    `home`, `environment` and `prefixes` are where to look, so a test points them at fixtures;
    unset, `HOME`, `HOMEBREW_VARIABLES` from the environment and `HOMEBREW_PREFIXES`, read at
    call time so `recheck_scenes.Scene.isolated` can point them away from the host.
    """
    # A dict comprehension of the Homebrew variables this survey reads, from the environment.
    variables = (
        {name: os.environ.get(name, "") for name in HOMEBREW_VARIABLES}
        if environment is None
        else dict(environment)
    )
    home_dir = os.path.expanduser(home or HOME)
    prefixes = HOMEBREW_PREFIXES if prefixes is None else prefixes
    readings: Dict[str, Reading] = {}
    packages: List[Package] = []
    api = HomebrewApi(variables, home_dir)
    report_items, report_error = munki_report(managed)
    # An unread report lists no item, which `carafe_scripts` would answer as none calling carafe;
    # so does one never opened because the munki exemption is off, which is no reading of
    # munki's list for the exemption's sake but leaves carafe's formulae unknown.
    if report_error:
        carafe_formulae, catalog_error = None, report_error
    elif managed.get("reason") == munki_managed.EXEMPTION_OFF_REASON:
        carafe_formulae, catalog_error = None, EXEMPTION_OFF_CARAFE
    else:
        carafe_formulae, catalog_error = carafe_scripts(config, set(report_items))
    carafe_present = carafe_installed()
    taken: Set[str] = set()
    # munki first: an item that drives carafe is carafe's row, never a second one under munki.
    if report_error:
        readings[MUNKI] = {"read": False, "detail": report_error}
    else:
        carafe_items = set((carafe_formulae or {}).values())
        for name, entry in sorted(report_items.items()):
            if name in carafe_items:
                continue
            packages.append(munki_package(name, entry, managed))
        readings[MUNKI] = {
            "read": True,
            "detail": "{} in munki's report".format(dtcommon.counted(len(report_items), "item")),
        }
    if carafe_formulae is None and carafe_present:
        readings[CARAFE] = {
            "read": False,
            "detail": "carafe is installed and {}, so which formulae it installs is unknown".format(
                catalog_error
            ),
        }
    else:
        for formula, item in sorted((carafe_formulae or {}).items()):
            where = installed_formula(formula, prefixes)
            puts_back = "carafe, through munki's {}".format(item)
            packages.append(formula_package(CARAFE, formula, where, puts_back, api))
            taken.add(formula)
        readings[CARAFE] = {
            "read": True,
            "detail": (
                "{} munki drives with carafe".format(
                    dtcommon.counted(len(carafe_formulae), "formula", "formulae")
                )
                if carafe_formulae
                else "no munki item calls carafe"
            ),
        }
    workbrew = workbrew_packages(prefixes, api, taken)
    readings[WORKBREW] = workbrew[1]
    packages.extend(workbrew[0])
    taken.update(package["name"] for package in workbrew[0])
    brewfile = brewfile_packages(variables, home_dir, prefixes, api, taken)
    readings[BREWFILE] = brewfile[1]
    packages.extend(brewfile[0])
    readings[JAMF] = jamf_reading()
    return packages, readings


# Why carafe's formulae are unknown when `AutopkgExemptMunkiManaged` is off: munki's report,
# which names the items whose scripts call carafe, is then never opened.
EXEMPTION_OFF_CARAFE = (
    "munki's report was not read, because the munki exemption is switched off "
    "(AutopkgExemptMunkiManaged)"
)


def munki_report(managed: munki_managed.ManagedIndex) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """{item: its ManagedInstalls entry, `version_to_install` from ItemsToInstall}, and an error.

    The report `munki_managed` read, so the exemption and this list come from one file. A Mac
    munki does not manage answers no items and no error: that is a reading, not a gap.
    """
    report_path = managed.get("report_path", "")
    if not managed["available"]:
        # `report_read` is how munki_managed says "no munki here" or "munki enforces nothing"
        # apart from "could not look"; `receipt_ids_read` stands in for an index built before it.
        if managed.get("report_read", managed["receipt_ids_read"]):
            return {}, ""
        return {}, "munki's report was not read ({})".format(managed["reason"] or "no reason")
    if not report_path:
        return {}, "munki's report path was not recorded"
    try:
        with open(report_path, "rb") as handle:
            report = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as read_error:
        return {}, "munki's report {} did not read: {}".format(report_path, read_error)
    if not isinstance(report, dict):
        return {}, "munki's report {} is not a dictionary".format(report_path)
    items: Dict[str, Dict[str, Any]] = {}
    for entry in report.get("ManagedInstalls") or []:
        if isinstance(entry, dict) and entry.get("name"):
            items[str(entry["name"])] = dict(entry)
    for pending in report.get("ItemsToInstall") or []:
        if not isinstance(pending, dict) or not pending.get("name"):
            continue
        entry = items.setdefault(str(pending["name"]), dict(pending))
        entry["version_to_install"] = str(pending.get("version_to_install") or "")
    return items, ""


def munki_package(
    name: str, entry: Mapping[str, Any], managed: munki_managed.ManagedIndex
) -> Package:
    installed = str(entry.get("installed_version") or "") if entry.get("installed") else ""
    pending = str(entry.get("version_to_install") or "")
    source = "munki's ItemsToInstall in {}".format(managed.get("report_path", ""))
    return {
        "package": MUNKI + ID_SEPARATOR + name,
        "manager": MUNKI,
        "name": name,
        "display_name": str(entry.get("display_name") or name),
        "team": True,
        "puts_back": "munki",
        "installed_version": installed,
        # munki's own catalog decides what is newer; its report records the decision.
        "newer_version": pending,
        "newer_source": source,
        "newer_unknown": "",
        "brew": "",
        "cask": False,
        "path": "",
    }


def carafe_scripts(
    config: Mapping[str, Any], items: Set[str]
) -> Tuple[Optional[Dict[str, str]], str]:
    """{formula: the munki item whose pkginfo scripts call carafe on it}, None when unread.

    Read with plistlib from munki's catalogs, for the items its report lists. `munki_managed`
    maps by `installs` paths and receipts, which these items lack.
    """
    usage = config.get("autopkg", {}).get("usage", {})
    catalog_dir = os.path.expanduser(
        str(usage.get("munki_catalog_dir", "") or munki_managed.MUNKI_CATALOG_DIR)
    )
    if not items:
        return {}, ""
    # The same read `load_managed` makes, so both skip and name the same entries: names starting
    # with `.` and anything that is not a file are skipped, and one that does not read makes the
    # whole list unknown, since a formula carafe installs through it would be offered removal.
    catalogs, unread = munki_managed.load_catalogs(catalog_dir)
    if unread is None:
        return None, "munki's catalogs at {} could not be listed".format(catalog_dir)
    if unread:
        return None, "munki's {} at {} did not read".format(
            "catalog " + unread[0] if len(unread) == 1 else "catalogs " + ", ".join(unread),
            catalog_dir,
        )
    if not catalogs:
        return None, "none of munki's catalogs at {} read".format(catalog_dir)
    formulae: Dict[str, str] = {}
    for entries in catalogs:
        for entry in entries:
            if str(entry.get("name", "")) not in items:
                continue
            for key in PKGINFO_SCRIPTS:
                for formula in CARAFE_CALL.findall(str(entry.get(key) or "")):
                    formulae.setdefault(formula, str(entry["name"]))
    return formulae, ""


def carafe_installed() -> bool:
    """carafe's binary, or its package's receipt, is on this Mac."""
    if os.path.isfile(cli_removal.CARAFE):
        return True
    return cli_removal.CARAFE_PACKAGE in binary_version.receipt_catalog()


def installed_formula(name: str, prefixes: Sequence[str]) -> Tuple[str, str, bool]:
    """(prefix, installed version, cask) for a formula or cask installed in a prefix, else blanks.

    The newest version directory in `Cellar/<name>` or `Caskroom/<name>` is the installed one.
    """
    for prefix in prefixes:
        for tree, cask in (("Cellar", False), ("Caskroom", True)):
            versions = version_directories(os.path.join(prefix, tree, name))
            if versions:
                return prefix, max(versions, key=dtcommon.version_key), cask
    return "", "", False


def version_directories(directory: str) -> List[str]:
    try:
        # A list comprehension over the version directories, skipping `.metadata` and the like.
        return [
            entry
            for entry in os.listdir(directory)
            if not entry.startswith(".") and os.path.isdir(os.path.join(directory, entry))
        ]
    except OSError:
        return []


def formula_package(
    manager: str, name: str, where: Tuple[str, str, bool], puts_back: str, api: "HomebrewApi"
) -> Package:
    prefix, installed, cask = where
    newer, source, unknown = ("", "", "")
    if not prefix:
        unknown = "it is not installed in {}".format(" or ".join(HOMEBREW_PREFIXES))
    else:
        newer, source, unknown = api.newer(name, installed, cask)
    return {
        "package": manager + ID_SEPARATOR + name,
        "manager": manager,
        "name": name,
        "display_name": name,
        "team": manager in TEAM_MANAGERS,
        "puts_back": puts_back,
        "installed_version": installed,
        "newer_version": newer,
        "newer_source": source,
        "newer_unknown": unknown,
        "brew": os.path.join(prefix, "bin", "brew") if prefix else "",
        "cask": cask,
        "path": os.path.join(prefix, "Caskroom" if cask else "Cellar", name) if prefix else "",
    }


class HomebrewApi:
    """The newest versions in Homebrew's API cache, read on the first formula that asks.

    A class for the one read it holds across a survey; nothing else.
    """

    def __init__(self, variables: Mapping[str, str], home_dir: str) -> None:
        cache = variables.get(HOMEBREW_CACHE_VARIABLE) or HOMEBREW_CACHE.replace("~", home_dir, 1)
        self.directory = os.path.join(cache, "api")
        self.versions: Optional[Dict[Tuple[str, bool], str]] = None
        self.error = ""

    def newer(self, name: str, installed: str, cask: bool) -> Tuple[str, str, str]:
        """(newer version or "", its source, why it is unknown or "")."""
        if self.versions is None:
            self.versions, self.error = read_api(self.directory)
        if self.error:
            return "", "", self.error
        newest = self.versions.get((name, cask), "")
        if not newest:
            return "", "", "Homebrew's API cache at {} does not list it".format(self.directory)
        if not installed:
            return "", "", "its installed version could not be read"
        if dtcommon.version_key(newest) > dtcommon.version_key(installed):
            return newest, "Homebrew's API cache at {}".format(self.directory), ""
        return "", "Homebrew's API cache at {}".format(self.directory), ""


def read_api(directory: str) -> Tuple[Dict[Tuple[str, bool], str], str]:
    """{(name, cask): newest version} from `formula.jws.json` and `cask.jws.json`, and an error.

    A JWS document carries the API as a JSON string under `payload`; a bare list is read too.
    Unmeasured on any Mac here: no Homebrew is installed on the one this was written on.
    """
    versions: Dict[Tuple[str, bool], str] = {}
    read_any = False
    for kind, filename in API_FILES:
        try:
            with open(os.path.join(directory, filename)) as handle:
                document = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(document, dict) and isinstance(document.get("payload"), str):
            try:
                document = json.loads(document["payload"])
            except ValueError:
                continue
        if not isinstance(document, list):
            continue
        read_any = True
        for entry in document:
            if not isinstance(entry, dict):
                continue
            if kind == "cask" and entry.get("token") and entry.get("version"):
                versions[(str(entry["token"]), True)] = str(entry["version"])
            stable = (entry.get("versions") or {}).get("stable") if kind == "formula" else None
            if stable and entry.get("name"):
                versions[(str(entry["name"]), False)] = str(stable)
    if not read_any:
        return (
            {},
            "Homebrew's API cache at {} is not on disk, so the newest version is unknown".format(
                directory
            ),
        )
    return versions, ""


def workbrew_packages(
    prefixes: Sequence[str], api: HomebrewApi, taken: Set[str]
) -> Tuple[List[Package], Reading]:
    """Every formula and cask in a prefix Workbrew owns, by the rule `cli_removal` uses."""
    if not os.path.isfile(cli_removal.WORKBREW_BREW):
        return [], {"read": True, "detail": "Workbrew is not installed"}
    found: List[Package] = []
    unknown: List[str] = []
    for prefix in prefixes:
        if not os.path.isdir(prefix):
            continue
        repository = os.path.join(prefix, "Homebrew")
        if not os.path.isdir(repository):
            repository = prefix
        owner = cli_removal.owner_name(repository)
        if owner is None:
            unknown.append(repository)
            continue
        if owner != cli_removal.WORKBREW_USER:
            continue
        for tree, cask in (("Cellar", False), ("Caskroom", True)):
            for name in sorted(version_directories(os.path.join(prefix, tree))):
                if name in taken:
                    continue
                versions = version_directories(os.path.join(prefix, tree, name))
                installed = max(versions, key=dtcommon.version_key) if versions else ""
                found.append(
                    formula_package(WORKBREW, name, (prefix, installed, cask), "Workbrew", api)
                )
    if unknown:
        return found, {
            "read": False,
            "detail": "Workbrew is installed and who owns {} could not be read".format(
                ", ".join(unknown)
            ),
        }
    return found, {
        "read": True,
        "detail": "{} in prefixes Workbrew owns".format(dtcommon.counted(len(found), "package")),
    }


def brewfiles(variables: Mapping[str, str], home_dir: str) -> List[str]:
    """The Brewfiles on disk among the ones the research names, in that order."""
    candidates = [variables.get(BREWFILE_VARIABLE, "")] + [
        candidate.replace("~", home_dir, 1) for candidate in BREWFILE_CANDIDATES
    ]
    found: List[str] = []
    for path in candidates:
        if path and path not in found and os.path.isfile(path):
            found.append(path)
    return found


def brewfile_entries(path: str) -> List[Tuple[str, bool]]:
    """(name, cask) for each `brew "..."` and `cask "..."` line; [] when it does not read."""
    try:
        with open(path) as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    found: List[Tuple[str, bool]] = []
    for line in lines:
        matched = BREWFILE_LINE.match(line)
        if matched:
            # A tap-qualified formula installs under its last component.
            found.append((matched.group(2).rsplit("/", 1)[-1], matched.group(1) == "cask"))
    return found


def brewfile_packages(
    variables: Mapping[str, str],
    home_dir: str,
    prefixes: Sequence[str],
    api: HomebrewApi,
    taken: Set[str],
) -> Tuple[List[Package], Reading]:
    files = brewfiles(variables, home_dir)
    if not files:
        looked = [
            "$" + BREWFILE_VARIABLE + " (unset)"
            if not variables.get(BREWFILE_VARIABLE)
            else variables[BREWFILE_VARIABLE]
        ]
        looked += list(BREWFILE_CANDIDATES)
        return [], {
            "read": False,
            "detail": "no Brewfile to read at {}, so nothing is known about one kept "
            "elsewhere".format(", ".join(looked)),
        }
    found: List[Package] = []
    for path in files:
        for name, _ in brewfile_entries(path):
            if name in taken:
                continue
            where = installed_formula(name, prefixes)
            if not where[0]:
                continue
            taken.add(name)
            found.append(formula_package(BREWFILE, name, where, "brew bundle, from " + path, api))
    return found, {
        "read": True,
        "detail": "{} installed from {}".format(
            dtcommon.counted(len(found), "package"), ", ".join(files)
        ),
    }


def jamf_reading() -> Reading:
    """Jamf names no package it manages anywhere on disk, so its list is never read."""
    # A generator: whether any of Jamf's binaries is on this Mac.
    if any(os.path.exists(path) for path in JAMF_BINARIES):
        return {
            "read": False,
            "detail": "Jamf is installed and nothing on disk says which packages it manages, so "
            "none is listed as Jamf's",
        }
    return {"read": True, "detail": "Jamf is not installed"}


def publish(support_dir: str, packages: List[Package], readings: Dict[str, Reading]) -> None:
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"packages": packages, "readings": readings},
        "team-managed packages not published",
    )


def describe(readings: Mapping[str, Reading]) -> List[str]:
    """One detail line per manager, saying what was read or why it was not."""
    lines: List[str] = []
    for manager in TEAM_MANAGERS + (BREWFILE, JAMF):
        reading = readings.get(manager)
        if reading is None:
            continue
        lines.append(
            "  {}: {}{}".format(
                MANAGER_NAMES.get(manager, "Jamf"),
                reading["detail"],
                "" if reading["read"] else " (unknown)",
            )
        )
    return lines


def choices(config: Mapping[str, Any]) -> Choices:
    """The three Managed Packages preferences, as `dtconfig.load_config` resolved them."""
    autopkg = config.get("autopkg") or {}
    snoozed: Dict[str, str] = {}
    for entry in entries_of(autopkg.get("managed_packages_snoozed")):
        package, separator, version = entry.rpartition(SNOOZE_SEPARATOR)
        if separator and package and version:
            snoozed[package] = version
    return {
        "unchecked": set(entries_of(autopkg.get("managed_packages_unchecked"))),
        "mine": set(entries_of(autopkg.get("managed_packages_mine"))),
        "snoozed": snoozed,
    }


def entries_of(value: Any) -> List[str]:
    """A list preference read as the app reads it: a bare string is one entry, blanks nothing."""
    raw = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    # A list comprehension keeping the strings with something in them.
    return [str(entry).strip() for entry in raw if isinstance(entry, str) and entry.strip()]


# How the resolver files one package: the state names below, each one kind of row.
STATE_NOT_CHECKED = "not-checked"
STATE_MINE_ELSEWHERE = "mine-elsewhere"
STATE_UNKNOWN = "unknown"
STATE_SNOOZED = "snoozed"
STATE_MINE_BEHIND = "mine-behind"
STATE_TEAM_BEHIND = "team-behind"
STATE_MINE_CURRENT = "mine-current"
STATE_CURRENT = "current"


def state_of(package: Mapping[str, Any], chosen: Choices) -> str:
    """Which row a package goes on, from its record and the operator's three choices."""
    identity = str(package.get("package", ""))
    team = bool(package.get("team"))
    mine = not team or identity in chosen["mine"]
    if team and identity in chosen["unchecked"]:
        return STATE_NOT_CHECKED
    if team and mine and package.get("manager") == MUNKI:
        return STATE_MINE_ELSEWHERE
    if package.get("newer_unknown"):
        return STATE_UNKNOWN
    newer = str(package.get("newer_version") or "")
    if newer and chosen["snoozed"].get(identity) == newer:
        return STATE_SNOOZED
    if newer:
        return STATE_MINE_BEHIND if mine else STATE_TEAM_BEHIND
    return STATE_MINE_CURRENT if mine else STATE_CURRENT


def read_records(status_path: str) -> Tuple[List[Dict[str, Any]], bool]:
    """The published packages, and whether the artifact was there to read."""
    return artifacts.rows_if_written(
        os.path.join(os.path.dirname(status_path), RECORDS_NAME), RECORDS_SCHEMA, "packages"
    )


def examined(status_path: str) -> bool:
    return read_records(status_path)[1]


def brew_command(brew: str, verb: str, name: str, cask: bool) -> str:
    """`<prefix>/bin/brew <verb> [--cask] <name>`, the prefix's own brew, every value quoted."""
    return shell_command(shell_argument(brew), verb, "--cask" if cask else "", shell_argument(name))


def package_item(package: Mapping[str, Any], with_commands: bool) -> ResolutionItem:
    """One package's item: its versions, and the commands only when the user manages it."""
    newer = str(package.get("newer_version") or "")
    installed = str(package.get("installed_version") or "") or "not installed"
    name = "{} {}{}".format(
        package.get("display_name") or package.get("name"),
        installed,
        " -> " + newer if newer else "",
    )
    brew = str(package.get("brew") or "")
    entry: ResolutionItem = {"name": name, "path": str(package.get("path") or ""), "command": ""}
    if with_commands and brew:
        cask = bool(package.get("cask"))
        if newer:
            entry["command"] = brew_command(brew, "upgrade", str(package["name"]), cask)
        entry["remove_command"] = brew_command(brew, "uninstall", str(package["name"]), cask)
        entry["remove_note"] = "{} puts it back{}.".format(
            package.get("puts_back"),
            "" if package.get("team") else " unless its line is removed too",
        )
    else:
        entry["remove_note"] = "{} puts it back; run {} for its newer version.".format(
            package.get("puts_back"), UPDATERS.get(str(package.get("manager")), "its updater")
        )
    return entry


def resolve(status_path: str, config: Mapping[str, Any]) -> List[Resolution]:
    """Each manager's rows from `team-managed.json` and the three Managed Packages choices."""
    records, written = read_records(status_path)
    if not written:
        return []
    chosen = choices(config)
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for record in records:
        manager = str(record.get("manager", ""))
        if manager in CATEGORY_BY_MANAGER:
            grouped.setdefault((manager, state_of(record, chosen)), []).append(record)
    found: List[Resolution] = []
    for (manager, state), members in sorted(grouped.items()):
        row = state_row(manager, state, sorted(members, key=lambda record: str(record.get("name"))))
        if row is not None:
            found.append(row)
    return found


def state_row(manager: str, state: str, members: List[Dict[str, Any]]) -> Optional[Resolution]:
    """The row for one manager's packages in one state; None for the states confirmed instead."""
    category = CATEGORY_BY_MANAGER[manager]
    who = MANAGER_NAMES[manager]
    updater = UPDATERS[manager]
    count = len(members)
    if state == STATE_TEAM_BEHIND:
        return make_resolution(
            category=category,
            walkthrough="managed-package",
            key="team-managed.newer-version",
            title_args={"updater": updater},
            detail=(
                "{} manages these, and a newer version of each is waiting: {} installs it. "
                "Nothing here fails a light, because downtimer has no command for a package a "
                "team puts back. To take one over, tick Mine in {}; to hide this version until "
                "the next, snooze it there.".format(who, updater, SETTINGS_TAB)
            ),
            count=count,
            command_note="No command: run {}.".format(updater),
            tier=TIER_ONE_COMMAND,
            blocks_light=False,
            items=[package_item(member, False) for member in members],
        )
    if state == STATE_MINE_BEHIND:
        # Never munki's: an item marked Mine leaves munki's exemption (STATE_MINE_ELSEWHERE), so
        # munki-managed stays a category no row of which blocks.
        owned_category = CATEGORY_BY_MANAGER[manager] if manager != MUNKI else ""
        return make_resolution(
            category=owned_category,
            walkthrough="managed-package",
            key="team-managed.yours-newer",
            detail=(
                "You manage these ({}), and a newer version of each is out. Each item hands "
                "over its prefix's own brew upgrade, and its remove command. Snooze one in "
                "{} to set this version aside.".format(
                    "declared in your Brewfile" if manager == BREWFILE else "Mine is ticked",
                    SETTINGS_TAB,
                )
            ),
            count=count,
            command_note="Each item's own command; brew may ask to update itself first.",
            tier=TIER_ONE_COMMAND,
            blocks_light=True,
            items=[package_item(member, True) for member in members],
        )
    waiting = {
        STATE_SNOOZED: (
            "team-managed.snoozed",
            "Snoozed in {}: each newer version shown is set aside, and the row returns when "
            "upstream publishes another.".format(SETTINGS_TAB),
        ),
        STATE_NOT_CHECKED: (
            "team-managed.not-checked",
            "Check is unticked for these in {}, so no newer version is looked for; {} still "
            "puts each back.".format(SETTINGS_TAB, who),
        ),
        STATE_UNKNOWN: (
            "team-managed.newer-unreadable",
            "Whether a newer version is out is unknown, which is not the same as none: {}.".format(
                "; ".join(sorted({str(member.get("newer_unknown")) for member in members}))
            ),
        ),
        STATE_MINE_ELSEWHERE: (
            "team-managed.mine-elsewhere",
            "Mine is ticked for these in {}, so munki's exemption no longer covers them: each "
            "app, tool or package is checked under the category that checks anything you "
            "installed, with that category's commands. munki still puts them back while its "
            "manifest lists them.".format(SETTINGS_TAB),
        ),
    }
    if state not in waiting:
        return None
    key, detail = waiting[state]
    return make_resolution(
        category=category,
        walkthrough="managed-package",
        key=key,
        detail=detail,
        count=count,
        tier=TIER_PER_ITEM,
        blocks_light=False,
        actionable=False,
        items=[package_item(member, state == STATE_MINE_ELSEWHERE) for member in members],
    )


def verifications(status_path: str, config: Mapping[str, Any]) -> List[Verification]:
    """The packages with no newer version, per manager: the confirmed half of the same records."""
    records, written = read_records(status_path)
    if not written:
        return []
    chosen = choices(config)
    found: List[Verification] = []
    for manager, category in CATEGORY_BY_MANAGER.items():
        current = sorted(
            (
                record
                for record in records
                if record.get("manager") == manager
                and state_of(record, chosen) in (STATE_CURRENT, STATE_MINE_CURRENT)
            ),
            key=lambda record: str(record.get("name")),
        )
        if not current:
            continue
        found.append(
            {
                "category": category,
                "title": "{} with no newer version".format(
                    dtcommon.counted(len(current), "package")
                ),
                "count": len(current),
                "detail": "{} puts each back; none has a newer version by {}.".format(
                    MANAGER_NAMES[manager],
                    "munki's report" if manager == MUNKI else "Homebrew's API cache",
                ),
                "items": [
                    package_item(record, state_of(record, chosen) == STATE_MINE_CURRENT)
                    for record in current
                ],
            }
        )
    return found


def behind_by_category(
    records: Sequence[Mapping[str, Any]], config: Mapping[str, Any]
) -> Dict[str, List[str]]:
    """{category: package names} that block: the user's own packages, behind and not snoozed."""
    chosen = choices(config)
    blocking: Dict[str, List[str]] = {}
    for record in records:
        if state_of(record, chosen) == STATE_MINE_BEHIND:
            category = CATEGORY_BY_MANAGER[str(record["manager"])]
            blocking.setdefault(category, []).append(str(record.get("name")))
    return blocking


def removal_facts(status_path: str, config: Mapping[str, Any]) -> cli_removal.ManagerFacts:
    """What `cli_removal` needs to answer a Homebrew formula: carafe's list, Brewfiles, Mine.

    carafe's list is None unless the last survey read it, so an unread list stays unknown.
    """
    document, error = artifacts.load(
        os.path.join(os.path.dirname(status_path), RECORDS_NAME), RECORDS_SCHEMA
    )
    rows = document.get("packages") if not error else None
    records = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    readings = document.get("readings") if not error else None
    carafe_reading = readings.get(CARAFE) if isinstance(readings, dict) else None
    carafe_read = isinstance(carafe_reading, dict) and bool(carafe_reading.get("read"))
    # Dict comprehensions over the records of each kind, keyed by formula name.
    carafe = (
        {
            str(record["name"]): str(record.get("puts_back", ""))
            for record in records
            if record.get("manager") == CARAFE
        }
        if carafe_read
        else None
    )
    brewfile = {
        str(record["name"]): str(record.get("puts_back", ""))
        for record in records
        if record.get("manager") == BREWFILE
    }
    return {"carafe": carafe, "brewfile": brewfile, "mine": set(choices(config)["mine"])}
