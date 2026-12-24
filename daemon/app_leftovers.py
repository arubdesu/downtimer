"""What a removed app left behind: data named for no installed bundle id, and code still registered.

Light 3 surveys the account's Library and the launchd folders once per run into
`app-leftovers.json`; the resolver reads that and the disk, never prose (decision *A removed app's
leftover is listed only when a container or a Homebrew cask names its owner exactly*).

  data      a folder or preference file in Containers, Group Containers, Preferences, Application
            Support or Caches, named exactly for a bundle id that nothing installed has. Listed,
            never failing (rule 1: a leftover costs disk, it is not out of date), each with its
            size and a command: `defaults delete` for a preference file, a move to the Trash
            for a folder. A container's or Application Support folder's size is *not read*,
            because reading inside another app's data can raise macOS's app-data prompt; a
            folder that will not list is *unknown*.
  job       a launchd plist whose program is gone. Its removal is known (`launchctl bootout`,
            then the plist), so it fails light 3 (decision *A launchd job whose program is gone,
            or a privileged helper whose app is gone, blocks light 3*).
  helper    a launchd plist running a program in `/Library/PrivilegedHelperTools` whose app is
            exactly gone: every id in `AssociatedBundleIdentifiers`, or else its label named by
            a Homebrew cask whose app is not installed. Fails light 3 like a job.
  extension a system extension `/Library/SystemExtensions/db.plist` records as activated whose
            app (its container, or the `.app` in its origin path) is gone and whose id belongs
            to nothing installed. Listed with the data, never failing: the one command that
            removes it, `systemextensionsctl uninstall`, refuses to run while SIP is enabled, so
            it is handed over only when `csrutil status` says SIP is disabled (decision *A
            system extension is named in its app's removal, and one whose app is gone is a
            leftover*).

**Installed** is every bundle id in an app under `AutopkgAppDirs`, every bundle inside one, each
file in an app's `Contents/Library/LaunchServices` (an SMJobBless helper's name is its label),
every app Spotlight indexes up to three levels under either Application Support and the bundles
inside it, and each live launchd job's label and associated ids. Neither Application Support root
is listed below its top level: walking `~/Library/Application Support` listed `Google/Chrome` and
raised macOS 26's app-data prompt for Chrome. When Spotlight cannot answer, the helper apps are
unknown, so Preferences, Application Support and Caches are not read and no privileged helper's
app is judged gone (rule 2). An id equal to one of those, a dotted prefix of one,
or one of them followed by more components, belongs to something installed. Apple's ids
(`com.apple.` anywhere in the name) are the system's and are never listed.

**The owner is exact** only when a record names it: a folder in Containers, which
containermanagerd names for the bundle it made it for; or, for the other four locations, a name
(or a group container's name without `group.` or its team id) equal to such a leftover container's
id, or one every Homebrew cask naming it installs an app for and none of those apps is installed.
Anything else named for no installed id is counted as *not attributed* and given no command:
frameworks and command-line tools write preference domains no bundle declares, so a name alone is
a guess (rule 2).
"""

import os
import plistlib
import re
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import app_removal
import artifacts
import cli_removal
import dtcommon
import staged_updates
import system_extensions
from resolution_model import (
    TIER_ONE_COMMAND,
    TIER_PER_ITEM,
    Resolution,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

Runner = Callable[[List[str], int], Tuple[int, str, str]]
CATEGORY = "app-leftovers"
RECORDS_NAME = "app-leftovers.json"
RECORDS_SCHEMA = 1
# Where helper apps live outside `AutopkgAppDirs`, `{home}` the account's home. Typed as a tuple
# of str: tests/host_guard.py points it somewhere that cannot exist.
EXTRA_BUNDLE_ROOTS: Tuple[str, ...] = (
    "/Library/Application Support",
    "{home}/Library/Application Support",
)
EXTRA_ROOT_DEPTH = 3
# Spotlight answers which apps are under those roots, so neither is listed below its top level.
MDFIND = "/usr/bin/mdfind"
MDUTIL = "/usr/bin/mdutil"
APP_BUNDLE_QUERY = 'kMDItemContentType == "com.apple.application-bundle"'
INDEXING_ENABLED = "Indexing enabled."
SPOTLIGHT_TIMEOUT = 30
# (label, folder relative to the home), in the order the survey reads them: Containers first,
# because a leftover container's id is what names an owner in the other four.
CONTAINERS = "Containers"
GROUP_CONTAINERS = "Group Containers"
PREFERENCES = "Preferences"
APPLICATION_SUPPORT = "Application Support"
CACHES = "Caches"
LOCATIONS: Tuple[Tuple[str, str], ...] = (
    (CONTAINERS, "Library/Containers"),
    (GROUP_CONTAINERS, "Library/Group Containers"),
    (PREFERENCES, "Library/Preferences"),
    (APPLICATION_SUPPORT, "Library/Application Support"),
    (CACHES, "Library/Caches"),
)
# Not read while the helper apps in Application Support are unknown: a helper app keeps its
# preference domain, data and caches under its own id, so with its id unknown each would read as
# a removed app's. Containers exist only for sandboxed bundles, which seldom live there.
HELPER_DEPENDENT = (PREFERENCES, APPLICATION_SUPPORT, CACHES)
HELPERS_UNKNOWN = "not read: the helper apps in Application Support are unknown ({})"
NOT_READ_CONTAINER = "not read: reading inside one can ask for access"
NOT_READ_APPLICATION_SUPPORT = "not read: reading inside an app's data folder can ask for access"
KIND_DATA = "data"
KIND_JOB = "job"
KIND_HELPER = "helper"
KIND_EXTENSION = "extension"
KINDS = (KIND_DATA, KIND_JOB, KIND_HELPER, KIND_EXTENSION)
SYSTEM_EXTENSIONS = "System extensions"
RUNNING_KINDS = (KIND_JOB, KIND_HELPER)
# Bundle folders whose Info.plist names an id something installed may write under.
NESTED_EXTENSIONS = (
    ".app",
    ".appex",
    ".xpc",
    ".systemextension",
    ".bundle",
    ".framework",
    ".plugin",
    ".prefPane",
    ".saver",
    ".qlgenerator",
    ".mdimporter",
    ".kext",
    ".driver",
)
# A reverse-DNS id with at least three components: `com.vendor.product`.
REVERSE_DNS = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]*(\.[A-Za-z0-9_-]+){2,}$")
TEAM_ID_LENGTH = 10
GROUP_PREFIXES = ("group", "groups")
# Programs on a volume that may simply not be mounted now.
VOLUMES = "/Volumes"
DOMAINS = ("user", "agent", "daemon")


def survey(
    app_paths: Sequence[str], hints: Mapping[str, Any], runner: Runner = dtcommon.run
) -> Dict[str, Any]:
    """The document `app-leftovers.json` holds: `leftovers`, `locations` (each read or why not),
    `not_attributed` per location, and `notes` on what was not judged. `runner` asks Spotlight."""
    home = app_removal.home()
    ids, names, unknown = installed_ids(app_paths, home, runner)
    owners = cask_owners(hints)
    notes: List[str] = []
    running, live = running_leftovers(ids, owners, names, notes, home, unknown)
    ids |= live
    prefixes = dotted_prefixes(ids)
    leftovers: List[Dict[str, Any]] = list(running)
    extensions, unread_extensions = extension_leftovers(ids, runner)
    leftovers.extend(extensions)
    if unread_extensions:
        notes.append("system extensions unknown: " + unread_extensions)
    locations: List[Dict[str, Any]] = []
    not_attributed: Dict[str, int] = {}
    container_owners: Set[str] = set()
    for label, relative in LOCATIONS:
        folder = os.path.join(home, relative)
        if unknown and label in HELPER_DEPENDENT:
            error = HELPERS_UNKNOWN.format(unknown)
            locations.append({"location": label, "path": folder, "read": False, "error": error})
            continue
        try:
            entries = sorted(os.listdir(folder))
        except FileNotFoundError:
            entries = []  # no such folder holds nothing: measured, not unknown
        except OSError as list_error:
            error = describe_error(list_error)
            locations.append({"location": label, "path": folder, "read": False, "error": error})
            continue
        locations.append({"location": label, "path": folder, "read": True, "error": ""})
        # Containers is read first, so a later location can be named by a leftover container.
        unowned = 0
        for name in entries:
            candidates = candidate_ids(label, name)
            if not candidates or any(apple_owned(each) for each in candidates):
                continue
            if any(related(each, ids, prefixes) for each in candidates):
                continue
            verdicts = [cask_verdict(each, owners, names) for each in candidates]
            if any(verdict == "installed" for verdict, _ in verdicts):
                continue
            owner, source = "", ""
            if label == CONTAINERS:
                owner, source = name, "its container"
                container_owners.add(name.lower())
            else:
                # The first candidate a leftover container or a cask names exactly.
                for each, (verdict, tokens) in zip(candidates, verdicts):
                    if each.lower() in container_owners:
                        owner, source = each, "its container"
                        break
                    if verdict == "exact":
                        owner, source = each, "Homebrew cask " + tokens
                        break
            if not owner:
                unowned += 1
                continue
            leftovers.append(data_record(label, os.path.join(folder, name), owner, source))
        not_attributed[label] = unowned
    return {
        "leftovers": leftovers,
        "locations": locations,
        "not_attributed": not_attributed,
        "notes": notes,
    }


def installed_ids(
    app_paths: Sequence[str], home: str, runner: Runner
) -> Tuple[Set[str], Set[str], str]:
    """(every id something installed has, lowercased; every installed app's bundle name; why the
    helper apps in Application Support are unknown, "" when Spotlight answered for each root)."""
    bundles = list(app_paths)
    unknown: List[str] = []
    indexing: Dict[str, str] = {}
    for template in EXTRA_BUNDLE_ROOTS:
        root = template.format(home=home)
        found, reason = helper_apps(root, EXTRA_ROOT_DEPTH, runner, indexing)
        bundles.extend(found)
        if reason:
            unknown.append("{}: {}".format(root, reason))
    ids: Set[str] = set()
    names: Set[str] = set()
    for bundle in bundles:
        names.add(os.path.basename(bundle.rstrip("/")))
        identifier = bundle_id(bundle)
        if identifier:
            ids.add(identifier.lower())
        ids |= nested_ids(bundle)
    return ids, names, "; ".join(unknown)


def helper_apps(
    root: str, max_depth: int, runner: Runner, indexing: Dict[str, str]
) -> Tuple[List[str], str]:
    """(every .app Spotlight indexes under `root` to `max_depth`, never one inside another; why
    that is unknown, "" when it is known).

    Spotlight, never a walk: listing a folder below an Application Support root raised macOS
    26's app-data prompt for Chrome's `Google/Chrome` (decision *A removed app's leftover is
    listed only when a container or a Homebrew cask names its owner exactly*). `indexing` holds
    each volume's answer for the run, so both roots ask `mdutil` once.
    """
    try:
        os.stat(root)  # the root itself, never a listing of it
    except FileNotFoundError:
        return [], ""  # no such folder holds no app: measured, not unknown
    except OSError as stat_error:
        return [], describe_error(stat_error)
    volume = volume_of(root)
    if volume not in indexing:
        indexing[volume] = indexing_problem(volume, runner)
    if indexing[volume]:
        return [], indexing[volume]
    code, stdout, stderr = runner([MDFIND, "-onlyin", root, APP_BUNDLE_QUERY], SPOTLIGHT_TIMEOUT)
    if code != 0:
        return [], "mdfind exited {}: {}".format(code, first_line(stderr))
    prefix = root.rstrip("/") + "/"
    found: List[str] = []
    for line in stdout.splitlines():
        if not line.startswith(prefix):
            continue
        parts = line[len(prefix) :].split("/")
        # Depth counts the app's own folder, as the walk this replaced did.
        if len(parts) > max_depth or not parts[-1].endswith(".app"):
            continue
        if any(part.endswith(".app") for part in parts[:-1]):
            continue  # inside another app: its nested ids are read from that app
        found.append(line)
    return sorted(found), ""


def volume_of(path: str) -> str:
    """The volume `mdutil -s` reports for: `/Volumes/<name>`, else `/`, whose answer covers the
    Data volume it is firmlinked to (a folder on it answers "unknown indexing state")."""
    parts = path.split("/")
    if len(parts) > 2 and parts[1] == "Volumes" and parts[2]:
        return "/".join(parts[:3])
    return "/"


def indexing_problem(volume: str, runner: Runner) -> str:
    """Why Spotlight cannot answer for `volume`, "" when `mdutil -s` says it indexes it. mdfind on a
    volume Spotlight does not index finds nothing and exits 0, which would read as no helper app."""
    code, stdout, stderr = runner([MDUTIL, "-s", volume], SPOTLIGHT_TIMEOUT)
    if code != 0:
        return "mdutil -s {} exited {}: {}".format(volume, code, first_line(stderr))
    if INDEXING_ENABLED in stdout:
        return ""
    return "Spotlight does not index {} ({})".format(volume, first_line(stdout.split(":", 1)[-1]))


def first_line(text: str) -> str:
    # A list comprehension: the non-blank lines, stripped.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else "no output"


def bundle_id(bundle: str) -> str:
    """CFBundleIdentifier from a bundle's Info.plist, where a macOS, iOS or framework bundle keeps
    it; "" when none reads."""
    for relative in ("Contents/Info.plist", "Resources/Info.plist", "Info.plist"):
        info_path = os.path.join(bundle, relative)
        try:
            with open(info_path, "rb") as handle:
                info = plistlib.load(handle)
        except dtcommon.PLIST_READ_ERRORS:
            continue
        if isinstance(info, dict) and info.get("CFBundleIdentifier"):
            return str(info["CFBundleIdentifier"])
    return ""


def nested_ids(bundle: str) -> Set[str]:
    """Each bundle id inside an app, and each SMJobBless helper's name in its LaunchServices."""
    found: Set[str] = set()
    contents = os.path.join(bundle, "Contents")
    for directory, folders, files in os.walk(contents):
        # In place, so the walk never enters a localization folder: thousands, and no bundles.
        folders[:] = [name for name in folders if not name.endswith(".lproj")]
        if os.path.basename(directory) == "LaunchServices":
            found.update(name.lower() for name in files)
        for name in folders:
            if name.endswith(NESTED_EXTENSIONS):
                identifier = bundle_id(os.path.join(directory, name))
                if identifier:
                    found.add(identifier.lower())
    return found


def cask_owners(hints: Mapping[str, Any]) -> Dict[str, List[Tuple[str, List[str]]]]:
    """{id, lowercased: [(cask token, the app names it installs)]} from the cask index."""
    owners: Dict[str, List[Tuple[str, List[str]]]] = {}
    index = hints.get("index") or {}
    for token, entry in sorted(index.items()) if isinstance(index, dict) else []:
        if not isinstance(entry, dict):
            continue
        apps = [str(name) for name in entry.get("apps") or []]
        for identifier in entry.get("ids") or []:
            owners.setdefault(str(identifier).lower(), []).append((str(token), apps))
    return owners


def running_leftovers(
    ids: Set[str],
    owners: Mapping[str, List[Tuple[str, List[str]]]],
    names: Set[str],
    notes: List[str],
    home: str,
    unknown: str = "",
) -> Tuple[List[Dict[str, Any]], Set[str]]:
    """(a record per job whose program is gone or helper whose app is gone, the label and
    associated ids of every other job with a program on disk). With `unknown` set, the helper
    apps in Application Support were not read, so no helper's app is judged gone."""
    prefixes = dotted_prefixes(ids)
    found: List[Dict[str, Any]] = []
    live: Set[str] = set()
    no_program = 0
    for template, domain in zip(app_removal.LAUNCHD_DIRECTORIES, DOMAINS):
        directory = template.format(home=home)
        try:
            entries = sorted(name for name in os.listdir(directory) if name.endswith(".plist"))
        except FileNotFoundError:
            continue
        except OSError as list_error:
            notes.append("{} did not list ({})".format(directory, describe_error(list_error)))
            continue
        for name in entries:
            plist_path = os.path.join(directory, name)
            try:
                with open(plist_path, "rb") as handle:
                    job = plistlib.load(handle)
            except dtcommon.PLIST_READ_ERRORS as read_error:
                notes.append("{} did not read ({})".format(plist_path, type(read_error).__name__))
                continue
            if not isinstance(job, dict):
                continue
            arguments = job.get("ProgramArguments") or []
            program = str(job.get("Program") or (arguments[0] if arguments else ""))
            label = str(job.get("Label") or name[: -len(".plist")])
            associated = job.get("AssociatedBundleIdentifiers") or []
            associated = [associated] if isinstance(associated, str) else list(associated)
            if not program:
                # An empty plist, as an admin leaves to stop a vendor reinstalling a job.
                no_program += 1
                continue
            if not os.path.isabs(program):
                continue  # found on launchd's search path, which this does not judge
            presence = staged_updates.presence(program)
            if presence == staged_updates.UNREADABLE:
                notes.append("{}: {} could not be looked at".format(plist_path, program))
                continue
            if presence == staged_updates.ABSENT and cli_removal.within(program, VOLUMES):
                notes.append("{}: {} may be on a volume not mounted".format(plist_path, program))
                continue
            record = running_record(plist_path, domain, label, program)
            if presence == staged_updates.ABSENT:
                record["kind"], record["source"] = KIND_JOB, "its launchd plist"
                found.append(record)
                continue
            gone = helper_app_gone(program, label, associated, ids, prefixes, owners, names)
            if gone and unknown:
                # Its app may be one of the helper apps not read: unknown, never gone (rule 2).
                notes.append(
                    "{}: whether {}'s app is installed is unknown, because the helper apps in "
                    "Application Support were not read".format(plist_path, gone[0])
                )
            elif gone:
                record["kind"], record["owner"], record["source"] = KIND_HELPER, gone[0], gone[1]
                found.append(record)
                continue
            live.add(label.lower())
            live.update(str(each).lower() for each in associated)
    if no_program:
        notes.append("{} name no program".format(dtcommon.counted(no_program, "launchd plist")))
    return found, live


def extension_leftovers(ids: Set[str], runner: Runner) -> Tuple[List[Dict[str, Any]], str]:
    """(a record per activated system extension whose app is gone, why the database did not
    read). An extension whose id, or a prefix of it, belongs to something installed is not gone:
    its app may have moved. One whose record names no app is not judged."""
    extensions, unread = system_extensions.read()
    if unread:
        return [], unread
    prefixes = dotted_prefixes(ids)
    # A list comprehension over the extensions whose app is gone.
    gone = [
        extension
        for extension in extensions
        if extension["app"]
        and staged_updates.presence(extension["app"]) == staged_updates.ABSENT
        and not related(extension["identifier"], ids, prefixes)
    ]
    # Asked only when something is gone, since it decides only those commands.
    sip = system_extensions.sip_state(runner) if gone else ""
    return [
        {
            "kind": KIND_EXTENSION,
            "location": SYSTEM_EXTENSIONS,
            "path": extension["staged"] or extension["origin"],
            "owner": extension["identifier"],
            "source": system_extensions.DB_PATH,
            "domain": extension["team"],
            "program": extension["app"],
            "state": extension["state"],
            "categories": extension["categories"],
            "sip": sip,
            "size_bytes": None,
            "size_complete": False,
            "size_note": "",
        }
        for extension in gone
    ], ""


def running_record(plist_path: str, domain: str, label: str, program: str) -> Dict[str, Any]:
    return {
        "kind": KIND_JOB,
        "location": "launchd",
        "path": plist_path,
        "owner": label,
        "source": "",
        "domain": domain,
        "program": program,
        "size_bytes": None,
        "size_complete": False,
        "size_note": "",
    }


def helper_app_gone(
    program: str,
    label: str,
    associated: Sequence[Any],
    ids: Set[str],
    prefixes: Set[str],
    owners: Mapping[str, List[Tuple[str, List[str]]]],
    names: Set[str],
) -> Optional[Tuple[str, str]]:
    """(owner, how it is known) when a privileged helper's app is exactly gone, else None."""
    if not cli_removal.within(program, app_removal.PRIVILEGED_HELPERS):
        return None
    if associated:
        if any(related(str(each), ids, prefixes) for each in associated):
            return None
        return str(associated[0]), "its job's AssociatedBundleIdentifiers"
    if related(label, ids, prefixes):
        return None
    verdict, tokens = cask_verdict(label, owners, names)
    return (label, "Homebrew cask " + tokens) if verdict == "exact" else None


def dotted_prefixes(ids: Set[str]) -> Set[str]:
    """Every id and each of its dotted prefixes of two components or more."""
    found: Set[str] = set()
    for identifier in ids:
        parts = identifier.split(".")
        found.update(".".join(parts[:count]) for count in range(2, len(parts) + 1))
    return found


def related(identifier: str, ids: Set[str], prefixes: Set[str]) -> bool:
    """Whether an installed id equals this one, extends it, or is a dotted prefix of it."""
    lowered = identifier.lower()
    if lowered in prefixes:
        return True
    parts = lowered.split(".")
    return any(".".join(parts[:count]) in ids for count in range(2, len(parts)))


def candidate_ids(location: str, name: str) -> List[str]:
    """The ids a name could be named for: itself, and without `group.` or a team id."""
    stem = name
    if location == PREFERENCES:
        if not name.endswith(".plist"):
            return []
        stem = name[: -len(".plist")]
    candidates = [stem]
    prefix, _, rest = stem.partition(".")
    team = len(prefix) == TEAM_ID_LENGTH and prefix.isalnum() and prefix.upper() == prefix
    if rest and (prefix in GROUP_PREFIXES or team):
        candidates.append(rest)
    # A list comprehension: the candidates shaped like a reverse-DNS id.
    return [each for each in candidates if REVERSE_DNS.match(each)]


def apple_owned(identifier: str) -> bool:
    return ".com.apple." in "." + identifier.lower() + "."


def cask_verdict(
    identifier: str, owners: Mapping[str, List[Tuple[str, List[str]]]], names: Set[str]
) -> Tuple[str, str]:
    """("exact", tokens) when every cask naming the id installs an app and none is installed;
    ("installed", tokens) when one is; ("", "") when no cask names it or one installs no app,
    whose installed state an app name cannot settle."""
    casks = owners.get(identifier.lower(), [])
    tokens = ", ".join(token for token, _ in casks)
    if not casks or any(not apps for _, apps in casks):
        return "", ""
    if any(app in names for _, apps in casks for app in apps):
        return "installed", tokens
    return "exact", tokens


def data_record(location: str, path: str, owner: str, source: str) -> Dict[str, Any]:
    """One leftover folder or file, sized where reading it raises no prompt: a preference file
    or a Caches folder."""
    size: Optional[int] = None
    complete = False
    note = ""
    if location in (CONTAINERS, GROUP_CONTAINERS):
        note = NOT_READ_CONTAINER
    elif location == APPLICATION_SUPPORT:
        note = NOT_READ_APPLICATION_SUPPORT
    else:
        size, complete = app_removal.measured_size([path])
        if size is None:
            note = "unknown: it could not be read"
    return {
        "kind": KIND_DATA,
        "location": location,
        "path": path,
        "owner": owner,
        "source": source,
        "domain": "",
        "program": "",
        "size_bytes": size,
        "size_complete": complete,
        "size_note": note,
    }


def describe_error(error: OSError) -> str:
    return "{}: {}".format(type(error).__name__, error.strerror or error)


def publish(support_dir: str, document: Dict[str, Any]) -> None:
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        document,
        "app leftover records not published",
    )


def blocking(document: Mapping[str, Any]) -> List[Mapping[str, Any]]:
    """A job whose program is gone or a helper whose app is gone: these fail light 3."""
    # A list comprehension: the running leftovers.
    return [
        record
        for record in document.get("leftovers") or []
        if isinstance(record, dict) and record.get("kind") in RUNNING_KINDS
    ]


def describe(document: Mapping[str, Any]) -> List[str]:
    """One summary line, the count per location, each running leftover, then what was not read."""
    leftovers = [record for record in document.get("leftovers") or [] if isinstance(record, dict)]
    running = blocking(document)
    unattributed = document.get("not_attributed") or {}
    parts = []
    for location in document.get("locations") or []:
        label = str(location.get("location", ""))
        if not location.get("read"):
            parts.append("{} unknown ({})".format(label, location.get("error", "")))
            continue
        listed = sum(1 for record in leftovers if record.get("location") == label)
        parts.append("{} {} (+{} not attributed)".format(label, listed, unattributed.get(label, 0)))
    lines = [
        "  app leftovers: {} whose program or app is gone; {}".format(
            dtcommon.counted(
                len(running), "background job or helper", "background jobs or helpers"
            ),
            ", ".join(parts) or "no location read",
        )
    ]
    lines.extend(
        "    {}: {}".format(record["owner"], describe_record(record)) for record in running
    )
    lines.extend("    " + str(note) for note in document.get("notes") or [])
    return lines


def describe_record(record: Mapping[str, Any]) -> str:
    kind = record.get("kind")
    if kind == KIND_JOB:
        return "{} runs {}, which is gone".format(record.get("path"), record.get("program"))
    if kind == KIND_HELPER:
        return "{} runs {}; its app is gone ({})".format(
            record.get("path"), record.get("program"), record.get("source")
        )
    if kind == KIND_EXTENSION:
        return "{}; its app {} is gone; {}".format(
            system_extensions.describe(
                {
                    "identifier": record.get("owner"),
                    "team": record.get("domain"),
                    "state": record.get("state"),
                    "categories": record.get("categories"),
                }
            ),
            record.get("program"),
            system_extensions.removal_words(str(record.get("sip", ""))),
        )
    return "{}, {} ({})".format(record.get("location"), size_words(record), record.get("source"))


def size_words(record: Mapping[str, Any]) -> str:
    """`4.0 KB`, `at least 1.2 GB`, or why the size is not known; never 0 for unread."""
    size = record.get("size_bytes")
    if not isinstance(size, int):
        return "size " + str(record.get("size_note") or "unknown")
    prefix = "" if record.get("size_complete") else "at least "
    return prefix + app_removal.human(size)


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def removal_command(record: Mapping[str, Any]) -> str:
    """What the item hands over: the job booted out and its plist (and helper) removed; a
    preference domain deleted with `defaults`; any other folder moved to the Trash."""
    path = str(record.get("path", ""))
    kind = record.get("kind")
    if kind == KIND_EXTENSION:
        if record.get("sip") != system_extensions.SIP_DISABLED:
            return ""  # the uninstall refuses to run while SIP is enabled; the name says so
        return system_extensions.uninstall_command(
            {"team": record.get("domain"), "identifier": record.get("owner")}
        )
    if kind in RUNNING_KINDS:
        helper = str(record.get("program", "")) if kind == KIND_HELPER else ""
        steps = app_removal.job_steps([(path, str(record.get("domain", "")), helper)])
        return cli_removal.STEP_SEPARATOR.join(steps)
    if record.get("location") == PREFERENCES:
        # `defaults`, not `rm`: cfprefsd may hold the domain and write it back.
        domain = os.path.basename(path)[: -len(".plist")]
        return shell_command("defaults delete", shell_argument(domain))
    trash = os.path.join(app_removal.home(), ".Trash")
    name = "{} ({})".format(os.path.basename(path), record.get("location"))
    return app_removal.mover(path, os.path.join(trash, name))


def resolve(status_path: str, document: Optional[Dict[str, Any]] = None) -> List[Resolution]:
    """The running leftovers, which block; the data, which does not; locations not read.

    `document` is a re-check's reading, already refreshed; absent, the light's artifact is read
    and refreshed here, so a leftover removed since closes without waiting for light 3.
    """
    if document is None:
        loaded, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
        if error:
            return []
        document, _ = refreshed(loaded)
    leftovers = [record for record in document.get("leftovers") or [] if isinstance(record, dict)]
    artifacts.unhandled(
        "app leftover kind", [str(record.get("kind", "")) for record in leftovers], KINDS
    )
    found: List[Resolution] = []
    running = sorted(
        (record for record in leftovers if record.get("kind") in RUNNING_KINDS),
        key=lambda record: str(record.get("path", "")),  # a lambda: sorted by plist path
    )
    if running:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_ONE_COMMAND,
                blocks_light=True,
                key="app-leftovers.running",
                detail=(
                    "Each launchd job here is still registered after the app it came with was "
                    "removed: either its program is gone, so launchd tries and fails to start it, "
                    "or it runs a privileged helper as root for an app that is no longer "
                    "installed. Removing the job and its helper is the known removal, so light 3 "
                    "fails until it is done."
                ),
                count=len(running),
                items=[
                    item(
                        "{}: {}".format(record.get("owner"), describe_record(record)),
                        str(record.get("path", "")),
                        removal_command(record),
                    )
                    for record in running
                ],
                command="",
                command_note=(
                    "Each command boots the job out (a job that is not loaded fails that step, "
                    "which is ignored), then removes its plist and any helper, with sudo only "
                    "where the folder is not yours to write. Re-check This reads each plist and "
                    "program again."
                ),
            )
        )
    data = sorted(
        (record for record in leftovers if record.get("kind") in (KIND_DATA, KIND_EXTENSION)),
        # A lambda: sorted by location in survey order, then by path.
        key=lambda record: (location_order(str(record.get("location", ""))), str(record["path"])),
    )
    unattributed = sum(int(count) for count in (document.get("not_attributed") or {}).values())
    if data:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="app-leftovers.data",
                detail=(
                    "Each folder or preference file is named exactly for a bundle id that no "
                    "installed app has, and its owner is known: a container macOS made for that "
                    "app, or a Homebrew cask whose app is not installed. Removing an app from the "
                    "Finder leaves these behind. Nothing fails for them: they cost disk, and the "
                    "data is gone for good if you reinstall the app. A system extension listed "
                    "here is still activated though the app that installed it is gone; it does "
                    "not fail a light either, because removing it needs System Integrity "
                    "Protection disabled or the app put back to uninstall it."
                ),
                count=len(data),
                items=[
                    item(
                        "{}: {}".format(record.get("owner"), describe_record(record)),
                        str(record.get("path", "")),
                        removal_command(record),
                    )
                    for record in data
                ],
                command="",
                command_note=(
                    "A folder's command moves it to the Trash, and a preference file's deletes "
                    "the domain with defaults. A system extension's is `systemextensionsctl "
                    "uninstall` where SIP is disabled, and none where it is not: reinstall its "
                    "app and remove the extension through it. A container can need Full Disk "
                    "Access for the "
                    "terminal. The size of a container or an Application Support folder is not "
                    "read, since reading inside one can ask for access. Installed means found in "
                    "AutopkgAppDirs, or by Spotlight in Application Support, so an app kept "
                    "anywhere else reads as removed: check before you run one. "
                    "{} more named for no installed app {} not listed, because nothing names "
                    "{} owner exactly.".format(
                        unattributed,
                        dtcommon.plural_form(unattributed, "is", "are"),
                        dtcommon.plural_form(unattributed, "its", "their"),
                    )
                ),
            )
        )
    unread = [location for location in document.get("locations") or [] if not location.get("read")]
    if unread:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="app-leftovers.not-read",
                detail=(
                    "Light 3 could not list these folders, or did not read them because the "
                    "helper apps that would tell installed from removed are unknown, so what a "
                    "removed app left in them is unknown, not none."
                ),
                count=len(unread),
                items=[
                    item(
                        "{}: {}".format(location.get("location"), location.get("error")),
                        str(location.get("path", "")),
                    )
                    for location in unread
                ],
                command="",
                command_note=(
                    "Nothing to run. A folder in the Library that will not list usually needs "
                    "Full Disk Access for Downtimer Checks. The helper apps in Application "
                    "Support are found through Spotlight; they are unknown when it is off for "
                    "the disk or does not answer, and the next light 3 run reads them again."
                ),
            )
        )
    return found


def location_order(location: str) -> int:
    labels = [label for label, _ in LOCATIONS]
    return labels.index(location) if location in labels else len(labels)


def examined(status_path: str) -> bool:
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and isinstance(document.get("leftovers"), list)


def refreshed(document: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """(the document with each leftover looked at again, item paths that could not be looked at).

    A leftover that is gone drops; so does a preference file with no keys left, which is what
    `defaults delete` can leave, and a job whose program is back. One that cannot be looked at
    keeps its record and is named, rather than reading as removed.
    """
    kept: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    # The ids db.plist still records as activated, read once; None when it did not read.
    activated: Optional[Set[str]] = None
    extensions_read = False
    for record in [entry for entry in document.get("leftovers") or [] if isinstance(entry, dict)]:
        path = str(record.get("path", ""))
        if record.get("kind") == KIND_EXTENSION:
            if not extensions_read:
                extensions, unread = system_extensions.read()
                # A set comprehension of the activated ids.
                activated = None if unread else {each["identifier"] for each in extensions}
                extensions_read = True
            if activated is None:
                unmeasured[path] = "the system extension database could not be read"
                kept.append(record)
            elif record.get("owner") in activated:
                kept.append(record)
            continue
        presence = staged_updates.presence(path) if path else staged_updates.ABSENT
        if presence == staged_updates.ABSENT:
            continue
        if presence == staged_updates.UNREADABLE:
            unmeasured[path] = "it could not be looked at"
            kept.append(record)
            continue
        if record.get("location") == PREFERENCES and empty_preferences(path):
            continue
        program = str(record.get("program", ""))
        if record.get("kind") == KIND_JOB and staged_updates.presence(program) == (
            staged_updates.PRESENT
        ):
            continue
        kept.append(record)
    fresh = dict(document)
    fresh["leftovers"] = kept
    return fresh, unmeasured


def empty_preferences(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            contents = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return False
    return isinstance(contents, dict) and not contents


def rechecked(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from each leftover looked at again, paths not looked at, why nothing was verified).

    Live and offline: every leftover is on this disk. The artifact names them, so one that will
    not load verifies nothing.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    if not isinstance(document.get("leftovers"), list):
        return [], {}, "{} has no `leftovers` list".format(RECORDS_NAME)
    fresh, unmeasured = refreshed(document)
    return resolve(status_path, fresh), unmeasured, ""
