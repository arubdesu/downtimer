"""The command that removes a command-line tool, composed from how the tool was installed.

The window's *Copy Remove Command* button on a `cli-tools` item copies what this writes onto
the item as `remove_command`, with `remove_note` saying what it does or why there is none. The
command is handed over, never run, and every value in it is quoted per argument.

How a tool was installed decides the command, asked in this order, and the first that answers
ends the question:

  missing             the path is gone: no fields at all, and a re-check clears the row
  system volume       Apple's own directories: no command
  munki               munki enforces it and would put it back: no command
  a package receipt   `pkgutil --file-info` on the path and its real file, then the bills of
                      materials of receipts installed somewhere other than `/`, which
                      `--file-info` cannot see: the files the receipt lists, then `--forget`
  a package manager   Homebrew's Cellar or Caskroom, MacPorts, pkgsrc, an npm global prefix,
                      pipx, uv, cargo, or JetBrains Toolbox: that manager's own uninstall, or no
                      command. MacPorts' port and pkgsrc's package are named from their own
                      registries, read-only, and a name neither registry gives gets no command.
                      No command for a Homebrew formula Workbrew owns, or carafe installs through
                      munki, unless the operator marked it Mine; none while carafe is installed
                      and munki's catalogs were not read; none for Nix and gem binstubs; and none
                      for any other tree that looks managed and matches none of these
  a version manager   the inventory's `owner`: no command, because the manager chose the copy
  an app bundle       a link into one loses only the link; a file inside one gets no command
  a symlink           the link alone, its target named in the note
  a file              the file

A receipt's files are removed only where no other receipt lists them, and a directory only
when everything in it goes with the same command. When a bill of materials, or the other
receipts' lists it is checked against, cannot be read, the command removes the binary alone
and keeps the receipt, and the note says the rest is unknown: a partial list is never handed
over as a complete uninstall.

A command that deletes the file a dependency's path setting names (`GitPath` and the rest of
`dependencies.DEPENDENCIES`' preference keys, as `dtconfig` resolved them), or the file it
resolves to, ends with `defaults delete` of that key, so the dependency goes back to its default
rather than failing its light as missing on the next run.
"""

import json
import os
import pwd
import re
import sqlite3
import stat
from typing import (
    Any,
    Callable,
    Collection,
    Dict,
    FrozenSet,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
)

import artifacts
import binary_version
import cli_tools
import dependencies
import dtcommon
import munki_managed
import pkg_receipts
from resolution_model import (
    RemoveCheck,
    Resolution,
    ResolutionItem,
    shell_argument,
    shell_command,
)

# The categories whose items name a command-line tool's path.
CATEGORIES = ("cli-tools", "cli-tool-repos")
# Kept while the receipts token matches: owners per path, and per package what it lists and which
# of those another receipt lists too. A package installed or forgotten moves the token.
CACHE_FILENAME = "cli-removal-receipts.json"
# 2: the lists hold the receipt's symlinks, which schema 1's `--only-files` reads left out.
# 3: each listed line is kept as listed; schema 2 stripped a leading or trailing space.
CACHE_SCHEMA = 3
# The folder checks *Verify* ran, per receipt as installed (package id, version, install time),
# so a report rebuild never runs one and an update of the package asks again. Its own file,
# because a package installed elsewhere moves the receipts token without changing this one.
FOLDER_CHECKS_FILENAME = "cli-removal-folders.json"
FOLDER_CHECKS_SCHEMA = 1
# Where a folder a receipt lists may be deleted whole: directly inside its install location or
# one of these. A folder deeper in a shared tree (`share/zsh`, `lib/node_modules`) stays file by
# file, because other software keeps unrecorded files there.
COLLAPSE_PARENTS = frozenset(("/Applications", "/Library", "/opt", "/usr/local"))
CHECK_UNVERIFIED = "unverified"
CHECK_VERIFIED = "verified"
CHECK_FAILED = "failed"
UNVERIFIED_SYMBOL = "⚠️"
VERIFIED_SYMBOL = "✅"
UNVERIFIED_TEXT = "Not verified: files added under this folder are deleted too"
# Annotated as `str` because tests/host_guard.py points it nowhere; see `ReceiptLookup.ask`.
PKGUTIL: str = pkg_receipts.PKGUTIL
PKGUTIL_TIMEOUT = pkg_receipts.PKGUTIL_TIMEOUT
FILE_INFO_PKGID = re.compile(r"^pkgid: (\S+)\s*$", re.MULTILINE)
STEP_SEPARATOR = " && "
# Paths up to which `--file-info` per path is cheaper than reading every receipt's list.
SHARED_PER_PATH_LIMIT = 32
# Never handed to `rmdir`, however empty: a directory every Mac or every user has.
PROTECTED_DIRECTORIES = frozenset(
    (
        "/",
        "/Applications",
        "/Library",
        "/System",
        "/Users",
        "/bin",
        "/etc",
        "/opt",
        "/private",
        "/sbin",
        "/tmp",
        "/usr",
        "/usr/local",
        "/usr/local/bin",
        "/usr/local/share",
        "/usr/local/lib",
        "/var",
    )
)
# Files a package manager keeps its own record of. A tool whose real file is in one is removed
# with that manager's uninstall: `rm` leaves the manager believing it is installed. The name
# group is the package, read from the directory the manager named after it.
HOMEBREW_CELLAR = re.compile(r"^(?P<prefix>/.+?)/Cellar/(?P<name>[^/]+)/")
HOMEBREW_CASKROOM = re.compile(r"^(?P<prefix>/.+?)/Caskroom/(?P<name>[^/]+)/")
NPM_GLOBAL = re.compile(r"^(?P<prefix>/.+?)/lib/node_modules/(?P<name>@[^/]+/[^/]+|[^/]+)/")
PIPX_VENV = re.compile(r"/pipx/venvs/(?P<name>[^/]+)/")
UV_TOOL = re.compile(r"/uv/tools/(?P<name>[^/]+)/")
TOOLBOX_TREE = "/JetBrains/Toolbox/"
# npm and corepack ship inside Node: `npm uninstall --global npm` removes Node's package manager,
# not a tool somebody installed with it. Theirs is the version manager's or the file rules.
NODE_BUNDLED_PACKAGES = frozenset(("npm", "corepack"))
# MacPorts and pkgsrc, by their prefixes. Each keeps a registry of which package installed which
# file, read here without running anything; the command is the one each project documents
# (MacPorts Guide, `port(1)`; pkgin(1)). Neither is installed on the Mac this was written on, so
# the registry layouts are from the projects' sources and unmeasured here.
MACPORTS_PREFIX = "/opt/local"
# registry2.0's database: `ports` (id, name) and `files` (id, path, actual_path, active).
MACPORTS_REGISTRY = "var/macports/registry/registry.db"
MACPORTS_QUERY = (
    "SELECT ports.name FROM files JOIN ports ON files.id = ports.id "
    "WHERE files.active = 1 AND (files.actual_path = ? OR files.path = ?)"
)
PKGSRC_PREFIX = "/opt/pkg"
# pkg_install's database: one directory per installed package, `<name>-<version>/+CONTENTS`,
# listing files relative to its `@cwd`. The Joyent bootstrap keeps it in the prefix.
PKGSRC_DATABASES = ("pkgdb", ".pkgdb")
PKGSRC_CONTENTS = "+CONTENTS"
# Managers recognized by where they install, whose uninstall has not been measured on any Mac
# here, so they get a name and no command: Nix's store and profiles.
UNMEASURED_MANAGER_TREES = (("/nix/", "Nix"),)
# Trees that are some manager's even when none of the rules above names which: no `rm` there.
MANAGED_LOOKING_TREES = (
    "/node_modules/",
    "/site-packages/",
    "/dist-packages/",
    "/Cellar/",
    "/Caskroom/",
    "/.nix-profile/",
)
GEM_TREES = ("/lib/ruby/gems/", "/.gem/ruby/", "/.gem/bin/")
GEM_BANNER = b"This file was generated by RubyGems"
GEM_BANNER_BYTES = 512
# Workbrew runs Homebrew as this user and installs its own brew here.
WORKBREW_BREW = "/opt/workbrew/bin/brew"
WORKBREW_USER = "workbrew"
# macadmins/carafe, and the receipt its package leaves.
CARAFE = "/opt/macadmins/bin/carafe"
CARAFE_PACKAGE = "com.github.macadmins.carafe"
CARGO_HOME_NAME = ".cargo"
CARGO_INSTALLS = ".crates2.json"

# Who runs each dependency, by its `required_by`, in the words a removal's note uses.
DEPENDENCY_RUNNERS = {
    "the daemon itself": "the daemon",
    "apple": "light 1",
    "git": "light 2",
    "thirdparty": "light 3",
}

Runner = cli_tools.Runner


class ManagerFacts(TypedDict):
    """What `team_managed` read about who manages Homebrew formulae, for the formula rule.

    `carafe` is {formula: who puts it back} when munki's catalogs were read, None when not, so
    an unread list stays *possibly carafe's* rather than becoming *nobody's*. `brewfile` is the
    same for the Brewfiles read. `mine` is `ManagedPackagesMine`: `<manager>:<name>` entries.
    """

    carafe: Optional[Dict[str, str]]
    brewfile: Dict[str, str]
    mine: Set[str]


NO_FACTS: ManagerFacts = {"carafe": None, "brewfile": {}, "mine": set()}
# (dependency, the path its setting names, normalized) for each setting that names one.
Configured = List[Tuple[dependencies.Dependency, str]]
Catalog = Callable[[], Dict[str, Tuple[str, str, float]]]


def attach_removals(
    rows: Sequence[Resolution],
    tools: Sequence[Mapping[str, Any]],
    search_path: Sequence[str],
    support_dir: str,
    runner: Optional[Runner] = None,
    catalog: Optional[Catalog] = None,
    config: Optional[Mapping[str, Any]] = None,
    facts: Optional[ManagerFacts] = None,
) -> None:
    """Writes `remove_command` and `remove_note` onto every CLI-tool item naming a tool or a copy.

    Only an item whose path is a tool's path or one of its other copies in the inventory is
    answered: an orphaned launcher's row already hands over its `rm`, and a search-path entry is
    a directory, not a tool. `runner` and `catalog` default to `dtcommon.run` and the receipt
    plists, looked up at call time so a test's patch reaches them. `support_dir` empty turns the
    cache off. `config` is `dtconfig.load_config`'s: without one no dependency path is set.
    `facts` is `team_managed.removal_facts`: without it carafe's list counts as unread.
    """
    records = tool_records(tools)
    # A list comprehension over the CLI rows' items naming a tool still on disk.
    wanted: List[ResolutionItem] = [
        entry
        for row in rows
        if row["category"] in CATEGORIES
        for entry in row["items"]
        if entry["path"] in records and os.path.lexists(entry["path"])
    ]
    if not wanted:
        return
    lookup = ReceiptLookup(support_dir, runner or dtcommon.run, catalog)
    configured = configured_dependency_paths(config or {})
    # The other tools each item's row lists: a per-item command never deletes whole a folder
    # one of them is in, so one item's command never takes a folder out from under the next's.
    # A dict comprehension from each item's id to its row's other item paths.
    neighbors = {
        id(entry): frozenset(
            other["path"] for other in row["items"] if other["path"] != entry["path"]
        )
        for row in rows
        if row["category"] in CATEGORIES
        for entry in row["items"]
    }
    answers: Dict[Tuple[str, FrozenSet[str]], Tuple[str, str]] = {}
    for entry in wanted:
        path = entry["path"]
        others = neighbors.get(id(entry), frozenset())
        if (path, others) not in answers:
            answers[(path, others)] = removal_for(
                path, records[path], search_path, lookup, configured, facts or NO_FACTS, others
            )
        entry["remove_command"], entry["remove_note"] = answers[(path, others)]
        if path in lookup.checks:
            entry["remove_check"] = lookup.checks[path]
    lookup.save()


def check_folders(
    path: str,
    support_dir: str,
    search_path: Sequence[str],
    runner: Optional[Runner] = None,
    catalog: Optional[Catalog] = None,
) -> Tuple[bool, str]:
    """*Verify*: the folder check, run once for the receipt that installed `path`, and recorded.

    (passed, what it found). Passed when every file on disk in each folder the short form
    deletes is one the receipt lists, no other receipt lists any of them, and no folder is a
    search-path, protected or symlinked one. Recorded under the receipt as installed, so the
    next report reads the answer and an update of the package asks again. A check that cannot
    read a list records nothing and says so: unknown is not a pass.
    """
    lookup = ReceiptLookup(support_dir, runner or dtcommon.run, catalog)
    owners = lookup.owners_of(path)
    if not owners or len(owners) != 1:
        return False, "no single receipt lists {}, so there is no folder to check".format(path)
    package_id = owners[0]
    location = lookup.location_of(package_id)
    listed = lookup.listing(package_id, location) if location else None
    shared = lookup.shared(package_id, listed[0] + listed[1]) if listed else None
    if listed is None or shared is None:
        return False, "{}'s lists could not be read, so nothing was checked".format(package_id)
    files, directories = listed
    present = [listed_file for listed_file in files if os.path.lexists(listed_file)]
    folders = collapsible_folders(directories, shared, location, search_path, present, files)
    if not folders:
        return False, "{} has no folder of its own to delete whole".format(package_id)
    known = set(files) | set(directories)
    taken = set(shared)
    unlisted: List[str] = []
    reasons: List[str] = []
    for folder in folders:
        if folder in search_path or folder in PROTECTED_DIRECTORIES:
            reasons.append("{} is a search-path or protected folder".format(folder))
        if os.path.islink(folder) or os.path.realpath(folder) != folder:
            reasons.append("{} is a symlink or inside one".format(folder))
        for directory, subdirectories, names in os.walk(folder):
            for entry in subdirectories + names:
                found = os.path.join(directory, entry)
                if found not in known:
                    unlisted.append(found)
                elif found in taken:
                    reasons.append("another receipt lists {}".format(found))
    if unlisted:
        reasons.insert(
            0,
            "{} on disk {} not in {}'s list".format(
                dtcommon.counted(len(unlisted), "file"),
                dtcommon.plural_form(len(unlisted), "is", "are"),
                package_id,
            ),
        )
    passed = not reasons
    key = lookup.receipt_key(package_id)
    if key and support_dir:
        checks = read_folder_checks(support_dir)
        checks[key] = {
            "folders": folders,
            "passed": passed,
            # The first fifty: the note lists them, and a folder full of strangers needs no more.
            "unlisted": sorted(unlisted)[:50],
            "reasons": reasons[:5],
            "checked_utc": dtcommon.utc_stamp(),
        }
        write_error = artifacts.write_json_atomically(
            os.path.join(support_dir, FOLDER_CHECKS_FILENAME),
            {"schema": FOLDER_CHECKS_SCHEMA, "checks": checks},
        )
        if write_error:
            return False, "the folder check ran and could not be recorded: " + write_error
    lookup.save()
    if passed:
        return True, "only {}'s files are in {}".format(package_id, joined(folders))
    return False, "; ".join(reasons[:5])


def tool_records(tools: Sequence[Mapping[str, Any]]) -> Dict[str, Mapping[str, Any]]:
    """{path: the record that describes it}: each tool, then each copy under its own path."""
    records: Dict[str, Mapping[str, Any]] = {}
    for tool in tools:
        if tool.get("path"):
            records.setdefault(str(tool["path"]), tool)
        for copy in tool.get("other_copies") or []:
            if isinstance(copy, dict) and copy.get("path"):
                records.setdefault(str(copy["path"]), copy)
    return records


def configured_dependency_paths(config: Mapping[str, Any]) -> Configured:
    """Each dependency whose path setting is set, with that path; a default is not a setting."""
    tool_paths = config.get("tool_paths") or {}
    # A list comprehension over the dependencies whose `tool_paths` entry is set.
    return [
        (dependency, os.path.normpath(os.path.expanduser(str(tool_paths[dependency["name"]]))))
        for dependency in dependencies.DEPENDENCIES
        if tool_paths.get(dependency["name"])
    ]


class ReceiptLookup:
    """The receipt questions removal asks, answered once per receipts token.

    A class for the cache it holds across one report's items, and nothing else: three maps and
    the two callables every answer goes through.
    """

    def __init__(self, support_dir: str, runner: Runner, catalog: Optional[Catalog]) -> None:
        self.runner = runner
        self.catalog_reader = catalog or binary_version.receipt_catalog
        self.catalog_read: Optional[Dict[str, Tuple[str, str, float]]] = None
        self.cache_path = os.path.join(support_dir, CACHE_FILENAME) if support_dir else ""
        self.token = cli_tools.receipts_token() if self.cache_path else ""
        self.owners: Dict[str, Dict[str, Any]] = {}
        self.packages: Dict[str, Dict[str, Any]] = {}
        self.changed = False
        self.folder_checks = read_folder_checks(support_dir)
        # The folder check each collapsed removal carries, by the tool path it was composed for.
        self.checks: Dict[str, RemoveCheck] = {}
        if self.cache_path:
            try:
                with open(self.cache_path) as handle:
                    stored = json.load(handle)
                if (
                    isinstance(stored, dict)
                    and stored.get("schema") == CACHE_SCHEMA
                    and stored.get("receipts_token") == self.token
                ):
                    self.owners = dict(stored.get("owners") or {})
                    self.packages = dict(stored.get("packages") or {})
            except (OSError, ValueError):
                self.owners, self.packages = {}, {}

    def ask(self, argv: List[str], timeout: int) -> Tuple[int, str, str]:
        """`pkgutil` through the runner, or a failure when there is none at `PKGUTIL` to ask.

        A failure is unknown to every caller, so a Mac without `pkgutil` - or a test suite that
        points `PKGUTIL` nowhere, as `tests/host_guard.py` does - gets no command, never `rm`.
        """
        if not os.path.isfile(PKGUTIL):
            return 1, "", "no pkgutil at " + PKGUTIL
        # `PKGUTIL` as this module has it now, for `pkg_receipts.payload_files`' argv too.
        return self.runner([PKGUTIL] + list(argv[1:]), timeout)

    def catalog(self) -> Dict[str, Tuple[str, str, float]]:
        if self.catalog_read is None:
            self.catalog_read = self.catalog_reader()
        return self.catalog_read

    def owners_of(self, path: str) -> Optional[List[str]]:
        """Every package whose bill of materials lists `path` or its real file; None for unknown.

        `--file-info` answers only for receipts installed at `/`: on this Mac it names nobody for
        `/usr/local/aws-cli/aws`, which `com.amazon.aws.cli2` lists from `usr/local`. Those
        receipts' lists are read instead, and only the ones whose location contains the path.
        """
        real = os.path.realpath(path)
        held = self.owners.get(path)
        if isinstance(held, dict) and held.get("real") == real:
            # A list comprehension over the cached owners, as strings.
            return [str(owner) for owner in held.get("owners") or []]
        owners: Set[str] = set()
        for asked in sorted({path, real}):
            code, stdout, _ = self.ask([PKGUTIL, "--file-info", asked.lstrip("/")], PKGUTIL_TIMEOUT)
            if code != 0:
                return None
            owners.update(FILE_INFO_PKGID.findall(stdout))
        if not owners:
            for package_id, (prefix, _, _) in sorted(self.catalog().items()):
                location = "/" + prefix.strip("/")
                # A generator: whether the path or its real file is inside this location.
                if location == "/" or not any(within(asked, location) for asked in (path, real)):
                    continue
                listed = self.listing(package_id, location)
                if listed is None:
                    return None
                files, directories = listed
                if path in files or real in files or real in directories:
                    owners.add(package_id)
        answer = sorted(owners)
        self.owners[path] = {"real": real, "owners": answer}
        self.changed = True
        return answer

    def receipt_key(self, package_id: str) -> str:
        """The receipt as installed: package id, version and install time, "" when unknown."""
        entry = self.catalog().get(package_id)
        if not entry:
            return ""
        return "{}|{}|{}".format(package_id, entry[1], int(entry[2]))

    def location_of(self, package_id: str) -> str:
        entry = self.catalog().get(package_id)
        return "/" + entry[0].strip("/") if entry else ""

    def listing(self, package_id: str, location: str) -> Optional[Tuple[List[str], List[str]]]:
        """(files and symlinks, directories) the package lists, absolute; None when either would
        not read.

        The files through `pkg_receipts.payload_files`, the orphan check's reader, which takes
        the unfiltered list so symlinks are in it; a listed directory that is gone is dropped
        from them by `--only-dirs`, which names it whether or not it is on disk.
        """
        held = self.packages.get(package_id)
        if isinstance(held, dict) and "files" in held and "directories" in held:
            return list(held["files"]), list(held["directories"])
        files = pkg_receipts.payload_files(package_id, location, self.ask)
        if files is None:
            return None
        code, stdout, _ = self.ask([PKGUTIL, "--only-dirs", "--files", package_id], PKGUTIL_TIMEOUT)
        if code != 0:
            return None
        # A list comprehension anchoring each listed directory at the install location; `.` is
        # the location itself. Unstripped, as `payload_files` reads its lines.
        directories = [
            os.path.normpath(os.path.join(location, line))
            for line in pkg_receipts.listed_lines(stdout)
            if line
        ]
        listed_directories = set(directories)
        # A list comprehension: the files and symlinks, any gone directory taken out.
        files = [listed_file for listed_file in files if listed_file not in listed_directories]
        self.packages.setdefault(package_id, {}).update(
            {"files": files, "directories": directories}
        )
        self.changed = True
        return files, directories

    def shared(self, package_id: str, paths: Sequence[str]) -> Optional[List[str]]:
        """Which of the package's `paths` another receipt lists too; None when one would not read.

        Apple's receipts count, since a file macOS records is never this package's to remove.
        Asked the cheaper of two ways. Up to `SHARED_PER_PATH_LIMIT` paths, `--file-info` per
        path names every claimant installed at `/`, and only the receipts installed elsewhere
        whose location contains a path have their lists read. Past it, every receipt whose
        location contains a path has its list read once: measured here, that full sweep of 92
        receipts cost 9.2s and 180 MB at two reads a package, so it is one read and never for
        a binary-only package like `com.hashicorp.Packer`.
        """
        held = self.packages.get(package_id) or {}
        if isinstance(held.get("shared"), list):
            return list(held["shared"])
        mine = set(paths)
        shared: Set[str] = set()
        per_path = len(mine) <= SHARED_PER_PATH_LIMIT
        if per_path:
            for asked in sorted(mine):
                code, stdout, _ = self.ask(
                    [PKGUTIL, "--file-info", asked.lstrip("/")], PKGUTIL_TIMEOUT
                )
                if code != 0:
                    return None
                if set(FILE_INFO_PKGID.findall(stdout)) - {package_id}:
                    shared.add(asked)
        for other, (prefix, _, _) in sorted(self.catalog().items()):
            location = "/" + prefix.strip("/")
            if other == package_id or (per_path and location == "/"):
                continue
            # A generator: whether any of the package's paths is inside this location.
            if not any(within(path, location) for path in mine):
                continue
            code, stdout, _ = self.ask([PKGUTIL, "--files", other], PKGUTIL_TIMEOUT)
            if code != 0:
                return None
            # A set comprehension anchoring the other receipt's listed paths at its location.
            listed = {
                os.path.normpath(os.path.join(location, line))
                for line in pkg_receipts.listed_lines(stdout)
                if line
            }
            shared.update(mine & listed)
        answer = sorted(shared)
        self.packages.setdefault(package_id, {})["shared"] = answer
        self.changed = True
        return answer

    def save(self) -> None:
        if not self.cache_path or not self.changed:
            return
        # Only the packages something owns are kept with their lists: the others were read to
        # answer `shared` and `owners_of`, and keeping 7,737 lines of aws for that is waste.
        kept = {
            package_id
            for held in self.owners.values()
            if isinstance(held, dict)
            for package_id in held.get("owners") or []
        }
        write_error = artifacts.write_json_atomically(
            self.cache_path,
            {
                "schema": CACHE_SCHEMA,
                "receipts_token": self.token,
                "owners": self.owners,
                # A dict comprehension keeping the owning packages' entries only.
                "packages": {
                    package_id: entry
                    for package_id, entry in self.packages.items()
                    if package_id in kept
                },
            },
            compact=True,
        )
        if write_error:
            # The next report asks pkgutil again. Wasteful, never wrong.
            dtcommon.log("cli removal: receipt cache not written: " + write_error)


def read_folder_checks(support_dir: str) -> Dict[str, Dict[str, Any]]:
    """{receipt key: the last folder check}, {} when absent, unreadable or another schema."""
    if not support_dir:
        return {}
    try:
        with open(os.path.join(support_dir, FOLDER_CHECKS_FILENAME)) as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict) or stored.get("schema") != FOLDER_CHECKS_SCHEMA:
        return {}
    checks = stored.get("checks")
    # A dict comprehension keeping the entries shaped as `check_folders` writes them.
    return {
        str(key): entry
        for key, entry in (checks.items() if isinstance(checks, dict) else [])
        if isinstance(entry, dict) and isinstance(entry.get("folders"), list)
    }


def within(path: str, directory: str) -> bool:
    return directory == "/" or path == directory or path.startswith(directory.rstrip("/") + "/")


def removal_for(
    path: str,
    record: Mapping[str, Any],
    search_path: Sequence[str],
    lookup: ReceiptLookup,
    configured: Configured,
    facts: Optional[ManagerFacts] = None,
    others: Collection[str] = (),
) -> Tuple[str, str]:
    """(command, note) for one tool path, in the order the module docstring lists. `others` are
    the paths of the other items on the same row."""
    real = os.path.realpath(path)
    if os.path.dirname(path) in cli_tools.SYSTEM_BINARY_DIRS or (
        record.get("signing") == cli_tools.SIGNING_APPLE_OS
    ):
        return "", "macOS ships it on the sealed system volume, which nothing can remove it from."
    if record.get("owner") == cli_tools.OWNER_MUNKI:
        return "", (
            "munki enforces it and would install it again; remove it from munki's manifest."
        )
    # munki's catalog or report did not read, so it may enforce this tool: the record withheld
    # its recipe, and a removal munki would undo is withheld the same way.
    if munki_managed.withheld_for_munki(str(record.get("recipe_note", ""))):
        return "", str(record["recipe_note"])
    owners = lookup.owners_of(path)
    if owners is None:
        return "", (
            "pkgutil could not say whether a package installed it, so no command is offered: "
            "removing a packaged file by hand leaves its receipt claiming it."
        )
    if len(owners) > 1:
        return "", "{} all list it, so removing it would break the others' records.".format(
            " and ".join(owners)
        )
    if owners:
        return receipt_removal(
            path, real, owners[0], record, search_path, lookup, configured, others
        )
    manager = package_manager_removal(path, real, lookup, facts or NO_FACTS)
    if manager is not None:
        return manager
    if record.get("owner") in cli_tools.VERSION_MANAGERS:
        return "", (
            "{} keeps this copy and decides which version runs; remove it through {}.".format(
                record.get("owner"), record.get("owner")
            )
        )
    link_note = (
        "It links to {}; only the link is removed and the target stays.".format(real)
        if os.path.islink(path)
        else ""
    )
    bundle = cli_tools.enclosing_bundle_path(path)
    if bundle and not os.path.islink(path):
        return "", "It is part of {}; removing it alone would damage the app.".format(bundle)
    return handed_over([[path]], link_note or "No package or manager installed it.", configured)


def receipt_removal(
    path: str,
    real: str,
    package_id: str,
    record: Mapping[str, Any],
    search_path: Sequence[str],
    lookup: ReceiptLookup,
    configured: Configured,
    others: Collection[str] = (),
) -> Tuple[str, str]:
    """The files `package_id` lists that are on disk and no other receipt lists, its emptied
    directories, then `pkgutil --forget`; the binary alone when a list would not read.

    A folder holding another item of the same row (`others`) is never deleted whole: that row's
    per-item commands go file by file, and the folder goes by `rmdir` only once it is empty."""
    refused = str(record.get("receipt_refused", ""))
    if package_id in refused:
        return "", (
            "{} installed it, and that package is not this tool's: {}. Removing the package "
            "would remove other software.".format(package_id, refused)
        )
    # The link on the search path, when the receipt lists only what it points at: an installer
    # script made it, and removing the payload would leave it dangling.
    link = [path] if os.path.islink(path) else []
    location = lookup.location_of(package_id)
    listed = lookup.listing(package_id, location) if location else None
    if listed is None:
        return handed_over(
            [link, [real]] if link else [[path]],
            "{}'s bill of materials could not be read, so any other files it installed are "
            "unknown and are not in this command, and its receipt is kept.".format(package_id),
            configured,
        )
    files, directories = listed
    # Imported here: `app_removal` imports this module. A package that also installed an app,
    # plug-in or other bundle still on disk would lose it to its file list, and that bundle the
    # record of what installed it to `--forget`.
    import app_removal

    bundles = app_removal.other_bundles("", files, directories)
    # A list comprehension: the bundles the tool itself is in, by its real path.
    own = [bundle for bundle in bundles if app_removal.same_or_within(real, bundle)]
    if own:
        return "", "It is part of {}, which {} installed, so none of its files is removed.".format(
            " and ".join(own), package_id
        )
    if bundles:
        return "", "{} also installed {}, so none of its files is removed.".format(
            package_id, " and ".join(bundles)
        )
    # A tool is no app, so a listed launchd job naming any app's bundle id in
    # `AssociatedBundleIdentifiers` is that app's too, and one that does not read may be: its
    # plist, its helper and the receipt's record of them stay.
    shared_job = app_removal.job_shared_with_another_app(files, "")
    if shared_job:
        return "", "{} lists {}, so none of its files is removed.".format(package_id, shared_job)
    shared = lookup.shared(package_id, files + directories)
    if shared is None:
        return handed_over(
            [link, [real]] if link else [[path]],
            "The other receipts' lists could not be read, so which of {}'s files they share is "
            "unknown: this removes the binary alone and keeps the receipt.".format(package_id),
            configured,
        )
    if real in shared or path in shared:
        return "", "Another receipt lists it too, so it is not {}'s alone to remove.".format(
            package_id
        )
    # A list comprehension: the listed files on disk that no other receipt lists.
    present = [
        listed_file
        for listed_file in files
        if listed_file not in shared and os.path.lexists(listed_file)
    ]
    emptied = removable_directories(directories, present, shared, location, search_path)
    if link and path in present:
        link = []
    notes = []
    if link:
        notes.append("{} links into the package and is removed with it.".format(path))
    if present == [real] and not emptied:
        notes.append("{} lists only this file; its receipt is forgotten after.".format(package_id))
    else:
        notes.append(
            "Removes the {} {} lists that {} on disk{}, then forgets its receipt.".format(
                dtcommon.counted(len(present), "file"),
                package_id,
                dtcommon.plural_form(len(present), "is", "are"),
                (
                    " and {} left empty".format(
                        dtcommon.counted(len(emptied), "directory", "directories")
                    )
                    if emptied
                    else ""
                ),
            )
        )
    # Files only: every package shares `/usr/local` with somebody, which nobody needs told.
    # A list comprehension keeping the shared paths that are files.
    kept = [shared_path for shared_path in shared if shared_path in files]
    if kept:
        notes.append(
            "{} another receipt also lists {}.".format(
                dtcommon.counted(len(kept), "file"),
                dtcommon.plural_form(len(kept), "stays", "stay"),
            )
        )
    # Every tool the command takes off the search path, by path: a package installing several
    # is removed whole, so the line leads with all of them, the tool's own included.
    tools = sorted(
        {listed_file for listed_file in present if os.path.dirname(listed_file) in search_path}
        | set(link)
    )
    if len(tools) > 1:
        notes.insert(0, "Removes {}.".format(joined(tools)))
    # A list comprehension: the collapsible folders that hold no other item of the row.
    folders = [
        folder
        for folder in collapsible_folders(
            directories, shared, location, search_path, present, files
        )
        if not any(within(other, folder) for other in others)
    ]
    if not folders:
        return handed_over([link, present], " ".join(notes), configured, emptied, package_id)
    return collapsed_removal(
        path, package_id, link, present, emptied, folders, notes, lookup, configured
    )


def collapsible_folders(
    directories: Sequence[str],
    shared: Sequence[str],
    location: str,
    search_path: Sequence[str],
    present: Sequence[str],
    files: Sequence[str] = (),
) -> List[str]:
    """The receipt's own top folders `rm -rf` may take whole: listed by this receipt and no
    other, directly inside the install location or a `COLLAPSE_PARENTS` directory, not a
    search-path, protected or symlinked folder, holding a file this command removes, and with
    nothing directly inside it the receipt does not list. That last look is one `listdir`, not
    the folder check: what lies deeper is *Verify*'s to read."""
    taken = set(shared)
    known = set(files) | set(directories) | set(present)

    def listed_at_top(directory: str) -> bool:
        try:
            entries = os.listdir(directory)
        except OSError:
            return False
        # A generator: whether every entry directly inside is one the receipt lists.
        return all(os.path.join(directory, entry) in known for entry in entries)

    # A list comprehension over the listed directories that qualify, outermost kept below.
    candidates = sorted(
        directory
        for directory in set(directories)
        if directory != location
        and directory not in taken
        and not any(within(other, directory) for other in taken)
        and directory not in search_path
        and directory not in PROTECTED_DIRECTORIES
        and os.path.dirname(directory) in ({location} | COLLAPSE_PARENTS)
        and os.path.isdir(directory)
        and not os.path.islink(directory)
        and os.path.realpath(directory) == directory
        and any(within(listed_file, directory) for listed_file in present)
        and listed_at_top(directory)
    )
    # Outermost only: a folder inside another candidate goes with it.
    return [
        directory
        for directory in candidates
        if not any(other != directory and within(directory, other) for other in candidates)
    ]


def collapsed_removal(
    path: str,
    package_id: str,
    link: Sequence[str],
    present: Sequence[str],
    emptied: Sequence[str],
    folders: Sequence[str],
    notes: List[str],
    lookup: ReceiptLookup,
    configured: Configured,
) -> Tuple[str, str]:
    """The short form, `rm -rf` of each folder and the rest file by file, marked by the last
    folder check; the long, file-by-file form when that check failed."""
    key = lookup.receipt_key(package_id)
    held = lookup.folder_checks.get(key) if key else None
    name = os.path.basename(path)
    check: RemoveCheck = {
        "state": CHECK_UNVERIFIED,
        "symbol": UNVERIFIED_SYMBOL,
        "text": UNVERIFIED_TEXT + ". Verify checks it once.",
        "accessible": "Caution. " + UNVERIFIED_TEXT + ". Verify checks it once.",
        "checked_utc": "",
        "folders": list(folders),
        "unlisted": [],
    }
    if held and sorted(held.get("folders") or []) == sorted(folders):
        stamp = str(held.get("checked_utc", ""))
        day = stamp[:10]
        if held.get("passed"):
            text = "Verified {}: only {}'s files are in {}".format(day, name, joined(list(folders)))
            check.update(
                {
                    "state": CHECK_VERIFIED,
                    "symbol": VERIFIED_SYMBOL,
                    "text": text + "; files added since are not seen until it is verified again.",
                    "accessible": text + ".",
                    "checked_utc": stamp,
                }
            )
        else:
            unlisted = [str(entry) for entry in held.get("unlisted") or []]
            reasons = [str(entry) for entry in held.get("reasons") or []]
            text = "Folder check failed {}: {}. The command removes the files one by one".format(
                day, "; ".join(reasons) or "see the files listed"
            )
            check.update(
                {
                    "state": CHECK_FAILED,
                    "symbol": "",
                    "text": text + ".",
                    "accessible": text + ".",
                    "checked_utc": stamp,
                    "unlisted": unlisted,
                }
            )
            lookup.checks[path] = check
            command, note = handed_over(
                [link, present], " ".join(notes), configured, emptied, package_id
            )
            return command, check_note(check, note)
    lookup.checks[path] = check
    # List comprehensions splitting the files and emptied directories on whether a folder
    # deleted whole takes them.
    inside = [
        listed_file
        for listed_file in present
        if any(within(listed_file, folder) for folder in folders)
    ]
    outside = [listed_file for listed_file in present if listed_file not in inside]
    rest = [
        directory
        for directory in emptied
        if not any(within(directory, folder) for folder in folders)
    ]
    short_notes = [
        "Deletes {} whole ({} it lists) and the rest file by file.".format(
            joined(list(folders)), dtcommon.counted(len(inside), "file")
        )
    ] + [note for note in notes if not note.startswith("Removes the ")]
    command, note = handed_over(
        [link, outside], " ".join(short_notes), configured, rest, package_id, folders
    )
    return command, check_note(check, note)


def joined(names: Sequence[str]) -> str:
    """`a`, `a and b`, `a, b and c`."""
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def check_note(check: RemoveCheck, note: str) -> str:
    """The folder check's mark and words first, so the window's line leads with them."""
    mark = (check["symbol"] + " ") if check["symbol"] else ""
    return "{}{} {}".format(mark, check["text"], note).strip()


def removable_directories(
    directories: Sequence[str],
    removed: Sequence[str],
    shared: Sequence[str],
    location: str,
    search_path: Sequence[str],
) -> List[str]:
    """The package's directories `rmdir` would empty, deepest first.

    One qualifies when it is below the install location, is no search-path entry and no
    protected directory, no other receipt lists it, and everything in it is a file or directory
    the same command removes - so `rmdir` cannot fail on it and stop the `&&` chain before the
    receipt is forgotten.
    """
    gone = set(removed)
    emptied: List[str] = []
    # A generator over the listed directories that may go, sorted deepest first by a lambda
    # counting separators, so a child is decided before its parent.
    candidates = sorted(
        (
            directory
            for directory in set(directories)
            if directory != location
            and within(directory, location)
            and directory not in shared
            and directory not in search_path
            and directory not in PROTECTED_DIRECTORIES
            and os.path.isdir(directory)
            and not os.path.islink(directory)
        ),
        key=lambda directory: (-directory.count("/"), directory),
    )
    for directory in candidates:
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        # A generator: whether everything in the directory goes with this command.
        if all(os.path.join(directory, entry) in gone for entry in entries):
            emptied.append(directory)
            gone.add(directory)
    return emptied


def package_manager_removal(
    path: str, real: str, lookup: ReceiptLookup, facts: Optional[ManagerFacts] = None
) -> Optional[Tuple[str, str]]:
    """(command, note) when a package manager's tree contains the file, else None.

    A manager recognized here but whose uninstall nobody has measured, a package its registry
    does not name, or a tree that looks managed and matches nothing, answers no command: `rm`
    would leave its registry claiming a deleted file, and "no package or manager installed it"
    would be false.
    """
    if TOOLBOX_TREE in real:
        return "", "JetBrains Toolbox installed it; remove it from Toolbox."
    ported = registry_removal(path, real)
    if ported is not None:
        return ported
    for candidate in (path, real):
        for prefix, manager in UNMEASURED_MANAGER_TREES:
            if candidate.startswith(prefix):
                return (
                    "",
                    "{} installed it; remove it with {}, whose uninstall is not handed "
                    "over here yet.".format(manager, manager),
                )
    if is_gem_binstub(real):
        return "", "RubyGems generated it as a gem's binstub; remove it with `gem uninstall`."
    for pattern, cask in ((HOMEBREW_CELLAR, False), (HOMEBREW_CASKROOM, True)):
        found = pattern.match(real)
        if not found:
            continue
        name = found.group("name")
        managed, said = homebrew_manager(found.group("prefix"), lookup, name, facts or NO_FACTS)
        if managed:
            return "", managed
        # This prefix's own brew: with Homebrew in both /usr/local and /opt/homebrew, a bare
        # `brew` on the search path uninstalls from whichever comes first.
        brew = os.path.join(found.group("prefix"), "bin", "brew")
        if not os.path.isfile(brew):
            return "", "It is in Homebrew's tree at {}, which has no bin/brew to remove it.".format(
                found.group("prefix")
            )
        return (
            shell_command(
                shell_argument(brew),
                "uninstall",
                "--cask" if cask else "",
                shell_argument(name),
            ),
            " ".join(["Homebrew installed it, so Homebrew removes it."] + said),
        )
    npm = NPM_GLOBAL.match(real)
    if npm and npm.group("name") not in NODE_BUNDLED_PACKAGES:
        # The prefix named, so the uninstall reaches this tree whatever npm's own prefix is.
        return (
            shell_command(
                "npm uninstall --global --prefix",
                shell_argument(npm.group("prefix")),
                shell_argument(npm.group("name")),
            ),
            "npm installed it globally under {}.".format(npm.group("prefix")),
        )
    pipx = PIPX_VENV.search(real)
    if pipx:
        return (
            shell_command("pipx uninstall", shell_argument(pipx.group("name"))),
            "pipx installed it.",
        )
    uv = UV_TOOL.search(real)
    if uv:
        return (
            shell_command("uv tool uninstall", shell_argument(uv.group("name"))),
            "uv installed it as a tool.",
        )
    cargo_home = os.path.dirname(os.path.dirname(real))
    if os.path.basename(cargo_home) == CARGO_HOME_NAME and (
        os.path.basename(os.path.dirname(real)) == "bin"
    ):
        crate = cargo_crate(os.path.join(cargo_home, CARGO_INSTALLS), os.path.basename(real))
        if not crate:
            return "", "It is in cargo's bin, and {} names no crate that installs it.".format(
                os.path.join(cargo_home, CARGO_INSTALLS)
            )
        return (
            shell_command("cargo uninstall", shell_argument(crate)),
            "cargo installed it from the crate {}.".format(crate),
        )
    for marker in MANAGED_LOOKING_TREES:
        if marker in real:
            return "", (
                "It is under a {} tree that no recognized manager accounts for, so how to "
                "remove it is unknown.".format(marker.strip("/"))
            )
    return None


def homebrew_manager(
    prefix: str, lookup: ReceiptLookup, name: str = "", facts: Optional[ManagerFacts] = None
) -> Tuple[str, List[str]]:
    """(why the formula is not `brew uninstall`'s to remove or "", notes for the command).

    Workbrew runs Homebrew as its own `workbrew` user and reinstalls what its policy names.
    carafe keeps no list of its own: munki pkginfo scripts call `carafe install <formula>`, which
    `team_managed` reads from munki's catalogs; while those were not read, any formula may be
    carafe's. A formula the operator marked Mine in Settings → Managed Packages is theirs, so it
    gets the uninstall with a note that its manager may still put it back.
    """
    known = facts or NO_FACTS
    notes: List[str] = []
    if os.path.isfile(WORKBREW_BREW):
        repository = os.path.join(prefix, "Homebrew")
        if not os.path.isdir(repository):
            repository = prefix
        owner = owner_name(repository)
        if owner is None:
            return (
                "Workbrew is installed and who owns {} could not be read, so whether Workbrew "
                "manages this formula is unknown.".format(repository)
            ), []
        if owner == WORKBREW_USER:
            if "workbrew:" + name not in known["mine"]:
                return "Managed by Workbrew, which owns {}; remove it through Workbrew.".format(
                    repository
                ), []
            notes.append("You marked it Mine; Workbrew may install it again.")
    if os.path.isfile(CARAFE) or CARAFE_PACKAGE in lookup.catalog():
        carafe = known["carafe"]
        if carafe is None:
            return (
                "Possibly managed by carafe, which munki pkginfo scripts drive and which keeps no "
                "list of what it installed; check munki before removing it with brew."
            ), []
        if name in carafe and "carafe:" + name not in known["mine"]:
            return "Managed by {}, which installs it again; remove it from munki.".format(
                carafe[name]
            ), []
        if name in carafe:
            notes.append("You marked it Mine; {} installs it again.".format(carafe[name]))
    if name in known["brewfile"]:
        notes.append(
            "It is declared for {}: remove its line too, or the next `brew bundle` installs it "
            "again.".format(known["brewfile"][name])
        )
    return "", notes


def registry_removal(path: str, real: str) -> Optional[Tuple[str, str]]:
    """MacPorts' or pkgsrc's uninstall for a file in its prefix, or no command and the manager.

    None for a file in neither prefix. The port or package is the one the manager's own registry
    lists the file under; a registry that does not read, or names nothing, gives no command.
    """
    for candidate in (path, real):
        if within(candidate, MACPORTS_PREFIX) and candidate != MACPORTS_PREFIX:
            port = macports_port(real)
            if not port:
                return "", (
                    "MacPorts (`port`) installed it, and its registry at {} names no port for it, "
                    "so no command is offered.".format(
                        os.path.join(MACPORTS_PREFIX, MACPORTS_REGISTRY)
                    )
                )
            return macports_command(port), (
                "MacPorts installed it as the port {}; this removes the port and every port that "
                "depends on it.".format(port)
            )
        if within(candidate, PKGSRC_PREFIX) and candidate != PKGSRC_PREFIX:
            package = pkgsrc_package(real)
            if not package:
                return "", (
                    "pkgsrc (`pkgin`) installed it, and no +CONTENTS under {} lists it, so no "
                    "command is offered.".format(PKGSRC_PREFIX)
                )
            return pkgsrc_command(package), "pkgsrc installed it as the package {}.".format(package)
    return None


def macports_command(port: str) -> str:
    """`sudo port uninstall --follow-dependents <port>`: MacPorts' prefix is root's."""
    return shell_command("sudo port uninstall --follow-dependents", shell_argument(port))


def pkgsrc_command(package: str) -> str:
    """`sudo pkgin remove <package>`: pkgsrc's prefix is root's."""
    return shell_command("sudo pkgin remove", shell_argument(package))


def macports_port(real: str) -> str:
    """The active port whose registry entry lists `real`, "" when none does or it does not read.

    Opened read-only and immutable, so nothing is locked or written.
    """
    database = os.path.join(MACPORTS_PREFIX, MACPORTS_REGISTRY)
    if not os.path.isfile(database):
        return ""
    try:
        connection = sqlite3.connect("file:{}?mode=ro&immutable=1".format(database), uri=True)
        try:
            rows = connection.execute(MACPORTS_QUERY, (real, real)).fetchall()
        finally:
            connection.close()
    except sqlite3.Error as registry_error:
        dtcommon.log("cli removal: MacPorts registry unread: {}".format(registry_error))
        return ""
    # A set comprehension of the port names; two ports listing one file is no answer.
    names = {str(row[0]) for row in rows if row and row[0]}
    return names.pop() if len(names) == 1 else ""


def pkgsrc_package(real: str) -> str:
    """The package whose +CONTENTS lists `real`, by name without its version; "" for none."""
    owners: Set[str] = set()
    for database in PKGSRC_DATABASES:
        root = os.path.join(PKGSRC_PREFIX, database)
        try:
            installed = sorted(os.listdir(root))
        except OSError:
            continue
        for directory in installed:
            listed, name = pkgsrc_contents(os.path.join(root, directory, PKGSRC_CONTENTS))
            if real in listed:
                owners.add(name or directory.rsplit("-", 1)[0])
    return owners.pop() if len(owners) == 1 else ""


def pkgsrc_contents(path: str) -> Tuple[Set[str], str]:
    """(absolute files a +CONTENTS lists, its package name without the version)."""
    files: Set[str] = set()
    name = ""
    cwd = PKGSRC_PREFIX
    try:
        with open(path) as handle:
            lines = handle.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return files, name
    for line in lines:
        if line.startswith("@cwd "):
            cwd = line[len("@cwd ") :].strip()
        elif line.startswith("@name "):
            name = line[len("@name ") :].strip().rsplit("-", 1)[0]
        elif line and not line.startswith("@"):
            files.add(os.path.normpath(os.path.join(cwd, line.strip())))
    return files, name


def owner_name(path: str) -> Optional[str]:
    """The user name owning `path`, None when it cannot be read."""
    try:
        return pwd.getpwuid(os.stat(path).st_uid).pw_name
    except (OSError, KeyError):
        return None


def is_gem_binstub(real: str) -> bool:
    """Whether the file is a RubyGems binstub: a gem's tree, or the banner RubyGems writes."""
    # A generator: whether the real path is inside a gem tree.
    if any(marker in real for marker in GEM_TREES):
        return True
    try:
        with open(real, "rb") as handle:
            head = handle.read(GEM_BANNER_BYTES)
    except OSError:
        return False
    return head.startswith(b"#!") and GEM_BANNER in head


def cargo_crate(installs_path: str, binary: str) -> str:
    """The crate whose `bins` lists `binary` in cargo's install record, "" for none or unread."""
    try:
        with open(installs_path) as handle:
            installs = json.load(handle).get("installs") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    # A generator over the record's keys, `<crate> <version> (<source>)`, whose bins list it.
    return next(
        (
            str(key).split(" ")[0]
            for key, entry in sorted(installs.items())
            if isinstance(entry, dict) and binary in (entry.get("bins") or [])
        ),
        "",
    )


def needs_root(path: str) -> bool:
    """Whether removing or moving `path` needs root: its directory is not writable by this user,
    or it is a directory itself (not a symlink to one) this user cannot write.

    The second half because moving a directory to another parent rewrites its `..` entry, and
    `rm -rf` empties it first, so both need write access on the directory itself:
    `mv /Applications/Zenmap.app ~/.Trash/` fails on a `root:wheel 755` bundle in a folder the
    user can write. `rmdir` of an empty one needs only the parent; `sudo` there is harmless.

    The directory's own half reads its owner, group and mode, not `os.access`: on macOS 27.4
    `access(2)` refuses write on `/Applications/MovemberCam.app`, which this user owns with mode
    755, while a copy of the same bundle elsewhere is writable, so the refusal is a policy on
    `/Applications` bundles (App Management, inferred), which `sudo` is not known to lift.
    """
    if not os.access(os.path.dirname(path) or "/", os.W_OK):
        return True
    try:
        status = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(status.st_mode) and not mode_writable(status)


def mode_writable(status: os.stat_result) -> bool:
    """Whether this user may write the file by its owner, group and mode bits alone."""
    uid = os.geteuid()
    if uid == 0:
        return True
    if status.st_uid == uid:
        return bool(status.st_mode & stat.S_IWUSR)
    if status.st_gid in os.getgroups() or status.st_gid == os.getegid():
        return bool(status.st_mode & stat.S_IWGRP)
    return bool(status.st_mode & stat.S_IWOTH)


def handed_over(
    groups: Sequence[Sequence[str]],
    note: str,
    configured: Configured,
    directories: Sequence[str] = (),
    package_id: str = "",
    folders: Sequence[str] = (),
) -> Tuple[str, str]:
    """(command, note): `rm -rf` of each of `folders`, `removal_steps`, then `defaults delete` of
    each dependency path setting naming a removed file or resolving to one, each said why.

    The setting is deleted rather than left naming a missing file, which fails its light as a
    missing dependency on the next run: deleted, the dependency is looked for at its default.
    """
    # A path inside a folder `rm -rf` takes first is gone by its own `rm`, which then fails and
    # stops the `&&` chain before the forget: `rm -rf /opt/apple-git && rm
    # /opt/apple-git/bin/git-receive-pack` did. List comprehensions dropping each such path.
    groups = [
        [path for path in group if not any(within(path, folder) for folder in folders)]
        for group in groups
    ]
    directories = [
        directory
        for directory in directories
        if not any(within(directory, folder) for folder in folders)
    ]
    # A set comprehension over every path an `rm` in the command takes.
    removed = {path for group in groups for path in group}
    # `rm -rf` per folder, split by whether its parent needs root, each folder quoted.
    steps = [
        shell_command(program, *[shell_argument(folder) for folder in paths])
        for program, paths in removal_groups("rm -rf", folders)
    ]
    command = removal_steps(groups, directories, package_id)
    steps += [command] if command else []
    notes = [note] if note else []
    for dependency, setting in configured:
        # A generator: whether the setting's file, or what it resolves to, is in a folder.
        in_folder = any(
            within(candidate, folder)
            for folder in folders
            for candidate in (setting, os.path.realpath(setting))
        )
        if setting not in removed and os.path.realpath(setting) not in removed and not in_folder:
            continue
        key = dependency["preference_key"]
        steps.append(
            shell_command(
                "defaults delete",
                shell_argument(dtcommon.PREFERENCES_DOMAIN),
                shell_argument(key),
            )
        )
        notes.append(
            "{} names {}, which this removes, and {} runs this {}: the command ends by deleting "
            "{}, so the setting goes back to the default, {}.".format(
                key,
                setting,
                DEPENDENCY_RUNNERS.get(dependency["required_by"], "downtimer"),
                dependency["name"],
                key,
                dependencies.default_path(dependency["name"]),
            )
        )
    return STEP_SEPARATOR.join(steps), " ".join(notes)


def removal_steps(
    groups: Sequence[Sequence[str]], directories: Sequence[str] = (), package_id: str = ""
) -> str:
    """`rm` per group, split by whether each path needs root, then `rmdir`, then `--forget`.

    Joined by `&&`, so the receipt is forgotten only once its files are gone.
    """
    steps: List[str] = []
    # Each step's paths go through `shell_argument` one by one, in list comprehensions.
    for group in groups:
        for program, paths in removal_groups("rm", group):
            steps.append(shell_command(program, *[shell_argument(path) for path in paths]))
    for program, paths in removal_groups("rmdir", directories):
        steps.append(shell_command(program, *[shell_argument(path) for path in paths]))
    if package_id:
        forget = "pkgutil --forget"
        if not os.access(binary_version.RECEIPTS_DIRECTORY, os.W_OK):
            forget = "sudo " + forget
        steps.append(shell_command(forget, shell_argument(package_id)))
    return STEP_SEPARATOR.join(steps)


def removal_groups(program: str, paths: Sequence[str]) -> List[Tuple[str, List[str]]]:
    """[(program, paths)]: the paths this user can remove, then those needing `sudo`, in order."""
    # List comprehensions splitting the paths on whether their directory is writable, and one
    # dropping whichever group came out empty.
    plain = [path for path in paths if not needs_root(path)]
    rooted = [path for path in paths if needs_root(path)]
    return [
        (name, group) for name, group in ((program, plain), ("sudo " + program, rooted)) if group
    ]
