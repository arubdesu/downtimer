"""The commands that remove an app, composed from what records attribute to it, layer by layer.

Every app row's item - unused, Rosetta and no-recipe apps - gets two removals, handed over and
never run (decision *An app's removal takes what runs, the bundle and its receipt, and lists what
it keeps*):

  `remove_command`       what runs (each launchd job whose program is in the bundle, or a
                         privileged helper a job names for this bundle id: `launchctl bootout`,
                         then the plist and the helper), the bundle moved to the Trash, and the
                         files its one receipt lists outside the bundle that no other receipt
                         lists, then `pkgutil --forget`. Its note lists what is kept, by kind,
                         count and size, and says what was not read.
  `remove_full_command`  the same, then `defaults delete` of its preferences and each cache and
                         data folder named exactly for its bundle id, moved to the Trash.

Sources, in trust order: a munki pkginfo's `uninstall_method` (`removepackages` or
`uninstall_script`), which `munki_managed` already parses, becomes the default command and is
named; then Homebrew's cask `zap` and `uninstall` paths (`cask_hints`), for a cask matching the
app exactly, each only where it exists on disk: they go to the full removal and the *Kept:* note,
and to the default only when they run code (a launchd plist or a privileged helper) and no munki
command replaced the default; then the records above. Jamf is not read, and the note says so.
Nothing is matched by substring: a path is attributed only by an exact bundle id, a receipt, a
launchd plist whose program is in the bundle, or an exactly matched cask's stanza.

What cannot be read is said, never left out of a list that would then read as complete: privacy
permissions (TCC) and keychain items are always *unknown*, and nothing below the top level of
either Application Support folder, Containers or Group Containers (`APP_DATA_ROOTS`) is listed or
sized: not an app's data folder, a container, a cask path there, nor the folder a cask's wildcard
would list, whose matches are then unknown. Reading inside another app's data can raise macOS's
app-data prompt: a walk of `~/Library/Application Support` did, for Chrome's folder.
"""

import glob
import os
import plistlib
import stat
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

import binary_version
import cask_hints
import cli_removal
import dtcommon
import munki_managed
import pkg_receipts
import system_extensions
from resolution_model import Resolution, shell_argument, shell_command

# The app rows whose items name a bundle a person may remove.
CATEGORIES = ("unused-apps", "rosetta", "autopkg-recipes")
# The account's home, read at call time through `home()` so a test points it at a fixture.
HOME: str = ""
# Where launchd jobs are defined, user domain first; `{home}` is the account's home.
LAUNCHD_DIRECTORIES: Tuple[str, ...] = (
    "{home}/Library/LaunchAgents",
    "/Library/LaunchAgents",
    "/Library/LaunchDaemons",
)
PRIVILEGED_HELPERS = "/Library/PrivilegedHelperTools"
# The folders named for a bundle id, by kind, relative to the home. `{id}` is the bundle id.
CACHE_PATHS = (
    "Library/Caches/{id}",
    "Library/HTTPStorages/{id}",
    "Library/HTTPStorages/{id}.binarycookies",
    "Library/WebKit/{id}",
    "Library/Saved Application State/{id}.savedState",
    "Library/Logs/{id}",
)
DATA_PATHS = ("Library/Application Support/{id}",)
CONTAINER_PATHS = ("Library/Containers/{id}",)
PREFERENCE_PATHS = ("Library/Preferences/{id}.plist",)
BYHOST = "Library/Preferences/ByHost"
GROUP_CONTAINERS = "Library/Group Containers"
# Why a container's or an app's Application Support folder is counted and never sized.
NOT_SIZED = "size not read: reading inside one can ask for access"
# Folders nothing here lists below their top level: each holds other apps' data, which macOS 26
# guards with the app-data prompt. `{home}` is the account's home.
APP_DATA_ROOTS: Tuple[str, ...] = (
    "/Library/Application Support",
    "{home}/Library/Application Support",
    "{home}/Library/Containers",
    "{home}/Library/Group Containers",
)
# A team identifier, which prefixes a group container named for its app.
TEAM_ID_LENGTH = 10
UNKNOWN_LAYERS = "privacy permissions and keychain items: unknown"
# munki's own removal of a package's receipts, the tool `uninstall_method: removepackages` runs.
MUNKI_REMOVEPACKAGES = "/usr/local/munki/removepackages"
# Size reads stop here; a folder larger than this many entries is reported as at least its size.
SIZE_ENTRY_LIMIT = 200_000
# Folders a cask path may lie under but never be: macOS's own, which Homebrew's `cask/macos.rb`
# refuses to remove too, named relative to `/` and to the home.
STANDARD_FOLDERS = (
    "Applications",
    "Library",
    "System",
    "Users",
    "bin",
    "etc",
    "opt",
    "private",
    "sbin",
    "usr",
    "var",
    "Desktop",
    "Documents",
    "Downloads",
    "Movies",
    "Music",
    "Pictures",
    "Public",
)
STANDARD_LIBRARY_FOLDERS = (
    "Application Scripts",
    "Application Support",
    "Audio",
    "Caches",
    "Containers",
    "Extensions",
    "Fonts",
    "Frameworks",
    "Group Containers",
    "HTTPStorages",
    "Internet Plug-Ins",
    "LaunchAgents",
    "LaunchDaemons",
    "Logs",
    "Preferences",
    "PrivilegedHelperTools",
    "Saved Application State",
    "WebKit",
    "Receipts",
    "Services",
    "Cookies",
)
GLOB_MARKS = "*?["


def attach(
    rows: Sequence[Resolution],
    munki_items: Optional[Mapping[str, Mapping[str, Any]]] = None,
    support_dir: str = "",
    munki_unread: str = "",
) -> None:
    """Writes each app item's two removals. `munki_items` is {bundle path: munki's facts}.
    `munki_unread` is why which packages munki enforces is unknown, "" when it is known: then
    no receipt is touched (`compose`).

    An item whose bundle is gone, or whose `Info.plist` names no bundle id, gets the reason and
    no command, because nothing could be attributed to it.
    """
    lookup: Optional[cli_removal.ReceiptLookup] = None
    hints: Optional[Dict[str, Any]] = None
    extensions: List[system_extensions.Extension] = []
    unread = ""
    sip = ""
    for row in rows:
        if row["category"] not in CATEGORIES:
            continue
        for entry in row["items"]:
            path = entry["path"]
            if not path.endswith(".app") or not os.path.isdir(path):
                continue
            if lookup is None:
                lookup = cli_removal.ReceiptLookup(support_dir, dtcommon.run, None)
                hints = cask_hints.load(support_dir)
                extensions, unread = system_extensions.read()
            held = system_extensions.for_app(extensions, path)
            if held and not sip:
                # Asked once, and only when an app on a row holds an extension.
                sip = system_extensions.sip_state(dtcommon.run)
            removal = compose(
                path,
                lookup,
                (munki_items or {}).get(path),
                hints,
                (held, unread, sip),
                munki_unread,
            )
            entry["remove_command"], entry["remove_note"] = removal[0], removal[1]
            entry["remove_full_command"], entry["remove_full_note"] = removal[2], removal[3]
    if lookup is not None:
        lookup.save()


def home() -> str:
    return HOME or os.path.expanduser("~")


def bundle_id(path: str) -> str:
    info_path = os.path.join(path, "Contents", "Info.plist")
    try:
        with open(info_path, "rb") as handle:
            info = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    return str(info.get("CFBundleIdentifier", "")) if isinstance(info, dict) else ""


def compose(
    path: str,
    lookup: cli_removal.ReceiptLookup,
    munki: Optional[Mapping[str, Any]] = None,
    hints: Optional[Mapping[str, Any]] = None,
    held: Optional[Tuple[Sequence[system_extensions.Extension], str, str]] = None,
    munki_unread: str = "",
) -> Tuple[str, str, str, str]:
    """(default command, its note, full command, its note) for one bundle. `hints` is the stored
    `cask-hints.json`; None or {} reads as never fetched. `held` is (the system extensions the
    app holds, why the database did not read, the SIP state), from `attach`. With
    `munki_unread`, the app may be one munki enforces under a name no read catalog matched, so
    its receipt's files and `--forget` are left out and the note says why."""
    if os.path.islink(path):
        # A link to an app: its receipt, jobs and data are the app's, which stays where the link
        # points, so only the link moves. Asked of the selected path itself, before anything is
        # attributed through it: `same_or_within` reads the target as this bundle.
        target = os.path.realpath(path)
        trash = os.path.join(home(), ".Trash")
        return (
            mover(path, os.path.join(trash, os.path.basename(path))),
            "{} is a link to {}, so only the link moves to the Trash; the app it points to, "
            "its receipt and its data are not touched.".format(os.path.basename(path), target),
            "",
            "",
        )
    identifier = bundle_id(path)
    if not identifier:
        reason = "Its Info.plist names no bundle id, so nothing can be attributed to it."
        return "", reason, "", ""
    extensions, unread, sip = held or ((), "", "")
    extension_steps, extension_note = extension_part(extensions, unread, sip)
    jobs = launchd_jobs(path, identifier)
    shared_job = job_shared_with_another_app([plist for plist, _, _ in jobs], identifier)
    if shared_job:
        # Its program is inside this bundle, and another app names the job too: booting it
        # out stops that app's, and moving the bundle breaks it either way.
        return (
            "",
            "Nothing is handed over: {}, and its program is inside this app, so removing "
            "the app takes that job from the other app too.".format(shared_job),
            "",
            "",
        )
    receipt_steps, receipt_note = (
        receipt_part(path, lookup)
        if not munki_unread
        else ([], "; {}, and its receipt is not touched".format(munki_unread_reason(munki_unread)))
    )
    trash = os.path.join(home(), ".Trash")
    running = job_steps(jobs)
    bundle = [mover(path, os.path.join(trash, os.path.basename(path)))]
    kept, full_steps, attributed = kept_layers(identifier, trash)
    covered = {path, *attributed}
    for plist_path, _, helper in jobs:
        covered.update(each for each in (plist_path, helper) if each)
    cask = cask_part(path, identifier, hints or {}, covered, trash)
    notes = []
    if extension_note:
        notes.append(extension_note)
    munki_held = munki_receipts_held(path, munki, lookup)
    if munki_held:
        # Not handed over: the records' steps follow, whose receipt part is withheld the same.
        notes.append(munki_held)
        munki = None
    if munki and munki.get("command"):
        # munki first: its admin's removal replaces what the records compose, named as such.
        default_steps = extension_steps + [str(munki["command"])]
        notes.append(str(munki.get("note", "")))
        full_steps = cask["running"] + full_steps
    else:
        # What runs goes first: its system extensions, then the cask's own registrations with
        # the records' jobs.
        default_steps = extension_steps + running + cask["running"] + bundle + receipt_steps
        notes.append(
            "Quit it first. Removes {}, moves the app to the Trash{}.".format(
                describe_jobs(jobs, bool(extensions)), receipt_note
            )
        )
    full_steps = full_steps + cask["steps"]
    if cask["kept"]:
        kept = kept.replace(UNKNOWN_LAYERS, cask["kept"] + ", " + UNKNOWN_LAYERS)
    if bundle[0].startswith("sudo ") and not (munki and munki.get("command")):
        notes.append(
            "The bundle is not writable by you, so it moves with sudo and stays root's in your "
            "Trash."
        )
    notes.append("Kept: " + kept + ".")
    notes.append(cask["note"] + " Jamf's removal is not read.")
    default = cli_removal.STEP_SEPARATOR.join(step for step in default_steps if step)
    full = cli_removal.STEP_SEPARATOR.join(step for step in [*default_steps, *full_steps] if step)
    full_note = (
        "Also deletes its preferences with `defaults delete` and moves its caches and data "
        "folders to the Trash; a container may need Full Disk Access for the terminal. Still "
        "not removed: " + UNKNOWN_LAYERS + "."
        if full_steps
        else ""
    )
    return default, " ".join(note for note in notes if note), full if full_steps else "", full_note


def launchd_jobs(path: str, identifier: str) -> List[Tuple[str, str, str]]:
    """[(plist, domain, helper)] for each job a record attributes to the bundle.

    A job is the app's when its program is inside the bundle, or when it names this bundle id,
    and no other, in `AssociatedBundleIdentifiers` and runs a program in
    `/Library/PrivilegedHelperTools`, which is then removed with it. A helper job naming another
    app too is that app's as well, so it stays running and on disk; a job whose program is
    inside the bundle is listed whatever it names, and `compose` hands nothing over when it
    names another app (`job_shared_with_another_app`). `domain` is `user`, `agent`
    (/Library/LaunchAgents) or `daemon`.
    """
    found: List[Tuple[str, str, str]] = []
    for template, domain in zip(LAUNCHD_DIRECTORIES, ("user", "agent", "daemon")):
        directory = template.format(home=home())
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            plist_path = os.path.join(directory, name)
            try:
                with open(plist_path, "rb") as handle:
                    job = plistlib.load(handle)
            except dtcommon.PLIST_READ_ERRORS:
                continue
            if not isinstance(job, dict):
                continue
            arguments = job.get("ProgramArguments") or []
            program = str(job.get("Program") or (arguments[0] if arguments else ""))
            associated = job.get("AssociatedBundleIdentifiers") or []
            if isinstance(associated, str):
                associated = [associated]
            if program and cli_removal.within(program, path):
                found.append((plist_path, domain, ""))
            elif only_this_app(associated, identifier) and cli_removal.within(
                program, PRIVILEGED_HELPERS
            ):
                found.append((plist_path, domain, program))
    return found


def job_shared_with_another_app(files: Sequence[str], identifier: str) -> str:
    """The first listed launchd plist, in a `LAUNCHD_DIRECTORIES` folder, whose
    `AssociatedBundleIdentifiers` names anything but `identifier`, described with what it names,
    or one that does not read; "" for none. No id at all says nothing either way."""
    directories = {template.format(home=home()).rstrip("/") for template in LAUNCHD_DIRECTORIES}
    for listed in files:
        if os.path.dirname(listed) not in directories or not listed.endswith(".plist"):
            continue
        try:
            with open(listed, "rb") as handle:
                job = plistlib.load(handle)
        except FileNotFoundError:
            continue
        except dtcommon.PLIST_READ_ERRORS:
            return "{}, a launchd job that could not be read".format(listed)
        associated = job.get("AssociatedBundleIdentifiers") if isinstance(job, dict) else None
        if associated and not only_this_app(associated, identifier):
            named = associated if isinstance(associated, list) else [associated]
            return "{}, a launchd job naming {}".format(
                listed, " and ".join(str(each) for each in named)
            )
    return ""


def only_this_app(associated: Any, identifier: str) -> bool:
    """Whether a job's `AssociatedBundleIdentifiers` names `identifier` and nothing else. An
    entry that is not text names something unknown, so the job is not this app's alone."""
    listed = [associated] if isinstance(associated, str) else associated
    if not isinstance(listed, list) or not all(isinstance(each, str) for each in listed):
        return False
    return set(listed) == {identifier}


def job_steps(jobs: Sequence[Tuple[str, str, str]]) -> List[str]:
    """Each job booted out, then its plist and helper removed. A job that is not loaded fails
    `bootout`, which is no reason to stop, so that step alone may fail without ending the chain."""
    steps: List[str] = []
    for plist_path, domain, helper in jobs:
        target = "system" if domain == "daemon" else "gui/{}".format(os.getuid())
        boot = shell_command(
            "sudo launchctl bootout" if domain == "daemon" else "launchctl bootout",
            shell_argument(target),
            shell_argument(plist_path),
        )
        steps.append("{{ {} || true; }}".format(boot))
        files = [plist_path, helper] if helper else [plist_path]
        for program, paths in cli_removal.removal_groups("rm", files):
            steps.append(shell_command(program, *[shell_argument(each) for each in paths]))
    return steps


def extension_part(
    extensions: Sequence[system_extensions.Extension], unread: str, sip: str
) -> Tuple[List[str], str]:
    """(steps, the note's words) for the system extensions the app holds.

    Apple documents that macOS uninstalls an app's extensions when the app is deleted, and does
    not say whether a `mv` from a terminal counts; `io.tailscale.ipn.macsys.network-extension`
    stayed activated on the development Mac after its app was gone. So each extension is named
    first, removed through the app itself, and `systemextensionsctl uninstall` is handed over
    only where SIP is disabled, the one case it runs.
    """
    if unread:
        return [], "Whether it holds a system extension is unknown: {}.".format(unread)
    if not extensions:
        return [], ""
    named = "; ".join(system_extensions.describe(each) for each in extensions)
    if sip == system_extensions.SIP_DISABLED:
        steps = [system_extensions.uninstall_command(each) for each in extensions]
        return steps, "First uninstalls its {}: {}.".format(
            dtcommon.counted(len(extensions), "system extension"), named
        )
    return [], (
        "First remove its {} through the app itself, its own uninstall or the setting that "
        "turns it off: {}. macOS uninstalls an app's extensions when the app is deleted, and "
        "Apple does not say whether this command's `mv` counts, so check `systemextensionsctl "
        "list` afterwards; {}.".format(
            dtcommon.counted(len(extensions), "system extension"),
            named,
            system_extensions.removal_words(sip),
        )
    )


def describe_jobs(jobs: Sequence[Tuple[str, str, str]], extensions: bool = False) -> str:
    if not jobs and extensions:
        # A system extension is not a launchd job, so "no background job" would be false.
        return "no launchd job (none names a program in it; the system extension is above)"
    if not jobs:
        return "no background job (none names a program in it)"
    helpers = sum(1 for _, _, helper in jobs if helper)
    return "{}{}".format(
        dtcommon.counted(len(jobs), "background job"),
        " and {}".format(dtcommon.counted(helpers, "privileged helper")) if helpers else "",
    )


def mover(source: str, destination: str) -> str:
    """`mv` to the Trash under a name of its own, `sudo` only where the parent, or a directory
    being moved, is not writable by this user (`cli_removal.needs_root`). The moved item keeps
    its owner: a root-owned bundle sits in the user's `~/.Trash` owned by root."""
    program = "sudo mv" if cli_removal.needs_root(source) else "mv"
    return shell_command(program, shell_argument(source), shell_argument(destination))


def munki_unread_reason(note: str) -> str:
    """`munki_managed.unread_note`'s words up to what it withholds, with that said for an app:
    "munki's catalog was not read, so whether munki installed it is unknown"."""
    reason = (
        note[: -len(munki_managed.UNREAD_NOTE_ENDING)]
        if munki_managed.withheld_for_munki(note)
        else note + ", "
    )
    return reason + "so whether munki installed it is unknown"


def receipt_part(path: str, lookup: cli_removal.ReceiptLookup) -> Tuple[List[str], str]:
    """The receipt's own files outside the bundle and `--forget`, with the note's words."""
    owners = lookup.owners_of(path)
    if owners is None:
        return [], "; whether a package installed it is unknown, so no receipt is touched"
    if not owners:
        return [], "; no package receipt lists it"
    if len(owners) > 1:
        return [], "; {} all list it, so their receipts are kept".format(" and ".join(owners))
    package_id = owners[0]
    location = lookup.location_of(package_id)
    listed = lookup.listing(package_id, location) if location else None
    if listed is None:
        return [], "; {}'s lists could not be read, so its receipt is kept".format(package_id)
    files, directories = listed
    # Before any other receipt is read for shared files: a companion bundle keeps the receipt
    # whatever that scan says, so it is named rather than a scan that failed, and costs none.
    others = other_bundles(path, files, directories)
    if others:
        # Its files outside this bundle may be the other app's, and `--forget` would leave that
        # app without the record of what installed it.
        return [], "; {} also installed {}, so its receipt and files are kept".format(
            package_id, " and ".join(others)
        )
    shared_job = job_shared_with_another_app(files, bundle_id(path))
    if shared_job:
        # The job steps keep a job another app shares, and the receipt's file list would
        # remove its plist all the same.
        return [], "; {} lists {}, so its receipt and files are kept".format(package_id, shared_job)
    shared = lookup.shared(package_id, files + directories)
    if shared is None:
        return [], "; {}'s lists could not be read, so its receipt is kept".format(package_id)
    taken = set(shared)
    # A list comprehension: the receipt's files on disk outside the bundle no other lists.
    outside = [
        listed_file
        for listed_file in files
        if not cli_removal.within(listed_file, path)
        and listed_file not in taken
        and os.path.lexists(listed_file)
    ]
    steps = cli_removal.removal_steps([outside], (), package_id).split(cli_removal.STEP_SEPARATOR)
    return steps, ", removes the {} {} lists outside it and forgets its receipt".format(
        dtcommon.counted(len(outside), "file"), package_id
    )


# What makes a listed directory a bundle for the receipt guard (`listed_bundles`): every
# `pkg_receipts.BUNDLE_SUFFIXES`, plus the bundle kinds that name no primary app but stand on
# their own after the app is gone - an Audio Unit, a driver, a system or driver extension, an
# Automator workflow, action or service. Kept apart from BUNDLE_SUFFIXES, which decides a
# payload's primary app and must not start reading a `.component` as one.
GUARD_BUNDLE_SUFFIXES = pkg_receipts.BUNDLE_SUFFIXES + (
    ".component",
    ".driver",
    ".systemextension",
    ".dext",
    ".workflow",
    ".action",
    ".service",
    ".vst",
    ".vst3",
)


def listed_bundles(files: Sequence[str], directories: Sequence[str]) -> List[str]:
    """Every bundle a receipt's listed paths put on disk, by the bundle's own path, sorted.

    A bundle is the first path component ending in any of `GUARD_BUNDLE_SUFFIXES`, compared
    case-insensitively (`Viewer.APP` is an app), a listed file's own name included: a package
    can install an app as a symlink to a folder elsewhere, and the receipt then lists the link
    as a file. A component starting `._` never counts, so an AppleDouble `._Editor.app` is not
    a bundle. The outermost one names it, so a helper inside an app is that app.
    `other_bundles` then keeps only what still stands as a folder (`may_stand`), so a listed
    plain file named like a bundle withholds nothing. Each path is read as listed and with its
    folder resolved on disk (`os.path.realpath` of the parent, its own name kept): a listed
    `shared-support/settings` whose folder is a link into another app names no bundle in its
    text, and `rm` of it deletes inside that app, while a listed link into one is only a link.
    """
    suffixes = tuple(suffix.lower() for suffix in GUARD_BUNDLE_SUFFIXES)
    found: Set[str] = set()
    listed_paths = list(files) + list(directories)
    # The folder resolved, the name kept: `rm` of a listed link deletes the link, never what it
    # names, and a listed link named like a bundle is read by its own name above.
    # Each folder resolved once: a receipt lists thousands of paths in far fewer folders.
    folders: Dict[str, str] = {}
    resolved = []
    for each in listed_paths:
        parent = os.path.dirname(each)
        if parent not in folders:
            folders[parent] = os.path.realpath(parent)
        resolved.append(os.path.join(folders[parent], os.path.basename(each)))
    for listed in listed_paths + resolved:
        components = listed.split("/")
        for position, component in enumerate(components):
            if component.startswith("._"):
                continue
            if component.lower().endswith(suffixes):
                found.add("/".join(components[: position + 1]))
                break
    return sorted(found)


def other_bundles(path: str, files: Sequence[str], directories: Sequence[str]) -> List[str]:
    """`listed_bundles` still on disk, other than `path` and anything inside it ("" excepts
    none), sorted: one package can install two apps, or an app and a framework, plug-in or
    extension.

    "This bundle" is decided by the filesystem, not by the text: a listed `editor.app` is
    `path`'s `Editor.app` only when the two names reach the same folder, which they do on a
    case-insensitive volume and do not on a case-sensitive one, where they are two apps
    (`same_or_within`).
    """
    # A list comprehension over the listed bundles outside this one that may be on disk.
    return [
        bundle
        for bundle in listed_bundles(files, directories)
        if not (path and same_or_within(bundle, path)) and may_stand(bundle)
    ]


def may_stand(bundle: str) -> bool:
    """Whether a listed bundle is on disk or could not be ruled out: a `stat` that fails for any
    reason but the path not being there (a folder this user cannot enter) keeps the receipt,
    where `os.path.isdir` read it as gone. A file where the bundle should be is no bundle."""
    try:
        return stat.S_ISDIR(os.stat(bundle).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def same_or_within(bundle: str, path: str) -> bool:
    """Whether `bundle` is `path` or inside it: by text, or by `bundle` or one of its parent
    folders being the same folder on disk as `path` (`os.path.samefile`). A path that does not
    stat is not the same as anything."""
    if cli_removal.within(bundle, path):
        return True
    try:
        target = os.stat(path)
    except OSError:
        return False
    candidate = bundle.rstrip("/")
    while candidate and candidate != os.path.dirname(candidate):
        try:
            if os.path.samestat(os.stat(candidate), target):
                return True
        except OSError:
            pass
        candidate = os.path.dirname(candidate)
    return False


def orphan_removal(
    package_id: str, location: str, lookup: cli_removal.ReceiptLookup
) -> Tuple[str, str]:
    """(command, what it removes) for a receipt whose app is gone and whose listed files are not.

    Phase A in order: each listed launchd plist booted out (a job not loaded fails that step,
    which is ignored), its plist and a listed privileged helper it runs removed, then the other
    listed files and symlinks no other receipt lists, emptied directories, and `--forget` last,
    all joined by `&&` (decision *An orphaned receipt's installed files are removed before it is
    forgotten*). No command when a list would not read: `--forget` alone would delete the only
    record of the files, and removing them unread could take another package's.
    """
    listed = lookup.listing(package_id, location)
    if listed is None:
        return "", "its bill of materials could not be read, so nothing is handed over"
    files, directories = listed
    standing_bundles = other_bundles("", files, directories)
    if standing_bundles:
        # A bundle it installed is still on disk, so the payload is not gone: its files may be
        # that bundle's, and `--forget` would leave it with no record of what installed it.
        return "", "it also installed {}, still on disk, so nothing is handed over".format(
            " and ".join(standing_bundles)
        )
    # List comprehensions: the listed files and directories still on disk outside any app
    # bundle, whose app is gone by the time this is asked.
    remaining = [
        listed_file
        for listed_file in files
        if os.path.lexists(listed_file) and not inside_app(listed_file)
    ]
    standing = [
        directory
        for directory in directories
        if os.path.isdir(directory) and not inside_app(directory + "/")
    ]
    shared = lookup.shared(package_id, remaining + standing) if remaining else []
    if shared is None:
        return "", (
            "which of its files other receipts list could not be read, so nothing is handed over"
        )
    taken = set(shared)
    mine = [listed_file for listed_file in remaining if listed_file not in taken]
    if not mine:
        return cli_removal.removal_steps([], (), package_id), ""
    # Its app is gone, so which app a job's `AssociatedBundleIdentifiers` named for it is
    # unknown: one naming any app, or one that does not read, may be an installed app's, and
    # booting it out, removing its plist and forgetting the receipt would take it.
    shared_job = job_shared_with_another_app(mine, "")
    if shared_job:
        return "", "it lists {}, so nothing is handed over".format(shared_job)
    mine_set = set(mine)
    jobs: List[Tuple[str, str, str]] = []
    for template, domain in zip(LAUNCHD_DIRECTORIES, ("user", "agent", "daemon")):
        directory = template.format(home=home())
        for plist_path in mine:
            if os.path.dirname(plist_path) != directory or not plist_path.endswith(".plist"):
                continue
            program = job_program(plist_path)
            helper = (
                program
                if program in mine_set and cli_removal.within(program, PRIVILEGED_HELPERS)
                else ""
            )
            jobs.append((plist_path, domain, helper))
    # A set comprehension over the plists and helpers the job steps remove.
    handled = {each for plist_path, _, helper in jobs for each in (plist_path, helper) if each}
    rest = [listed_file for listed_file in mine if listed_file not in handled]
    emptied = cli_removal.removable_directories(standing, mine, shared, location, ())
    steps = job_steps(jobs) + [cli_removal.removal_steps([rest], emptied, package_id)]
    helpers = sum(1 for _, _, helper in jobs if helper)
    words = (
        "the {} it lists that {} still installed{}, removed before the receipt is forgotten".format(
            dtcommon.counted(len(mine), "file"),
            dtcommon.plural_form(len(mine), "is", "are"),
            " ({}{})".format(
                dtcommon.counted(len(jobs), "launchd job"),
                ", {}".format(dtcommon.counted(helpers, "privileged helper")) if helpers else "",
            )
            if jobs
            else "",
        )
    )
    # Files only: every package shares `/Library` with somebody, which nobody needs told.
    kept = [listed_file for listed_file in remaining if listed_file in taken]
    if kept:
        words += "; {} another receipt also lists {}".format(
            dtcommon.counted(len(kept), "file"), dtcommon.plural_form(len(kept), "stays", "stay")
        )
    return cli_removal.STEP_SEPARATOR.join(step for step in steps if step), words


def inside_app(path: str) -> bool:
    """Whether a directory component of `path` is an `.app` bundle."""
    # A generator over the directory components.
    return any(component.endswith(".app") for component in path.split("/")[:-1])


def job_program(plist_path: str) -> str:
    """The program a launchd plist runs, "" when it does not read or names none."""
    try:
        with open(plist_path, "rb") as handle:
            job = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    if not isinstance(job, dict):
        return ""
    arguments = job.get("ProgramArguments") or []
    return str(job.get("Program") or (arguments[0] if arguments else ""))


def kept_layers(identifier: str, trash: str) -> Tuple[str, List[str], List[str]]:
    """(the note's list of what the default keeps, the full removal's extra steps, every path
    it names)."""
    base = home()

    def existing(templates: Sequence[str]) -> List[str]:
        # A list comprehension over each template's path, kept when it exists.
        return [
            os.path.join(base, template.format(id=identifier))
            for template in templates
            if os.path.lexists(os.path.join(base, template.format(id=identifier)))
        ]

    preferences = existing(PREFERENCE_PATHS) + byhost(base, identifier)
    caches = existing(CACHE_PATHS)
    data = existing(DATA_PATHS)
    containers = existing(CONTAINER_PATHS) + group_containers(base, identifier)
    parts = [
        layer_words("preferences", preferences),
        layer_words("caches", caches),
    ]
    if data:
        parts.append("user data ({}, {})".format(dtcommon.counted(len(data), "folder"), NOT_SIZED))
    if containers:
        parts.append("{} ({})".format(dtcommon.counted(len(containers), "container"), NOT_SIZED))
    parts.append(UNKNOWN_LAYERS)
    steps: List[str] = []
    if existing(PREFERENCE_PATHS):
        steps.append(shell_command("defaults delete", shell_argument(identifier)))
    for folder in byhost(base, identifier) + caches + data + containers:
        label = os.path.basename(os.path.dirname(folder))
        steps.append(
            mover(folder, os.path.join(trash, "{} ({})".format(os.path.basename(folder), label)))
        )
    named = preferences + caches + data + containers
    return ", ".join(part for part in parts if part), steps, named


def cask_part(
    path: str,
    identifier: str,
    hints: Mapping[str, Any],
    covered: Set[str],
    trash: str,
) -> Dict[str, Any]:
    """What the exactly matched Homebrew cask adds: `running` steps (its launchd plists and
    privileged helpers), `steps` for the full removal, `kept` words and the `note`."""
    added: Dict[str, Any] = {"running": [], "steps": [], "kept": "", "note": ""}
    found, tokens = cask_hints.match(dict(hints), path, identifier)
    stale = str(hints.get("stale") or "")
    stale_words = "; it is stale ({})".format(stale) if stale else ""
    if found == cask_hints.UNFETCHED:
        added["note"] = (
            "Homebrew's cask data has not been fetched{}, so no cask adds a path.".format(
                " ({})".format(stale) if stale else ""
            )
        )
        return added
    if found == cask_hints.AMBIGUOUS:
        added["note"] = (
            "Homebrew casks {} all name this app and its bundle id, so none adds a path.".format(
                ", ".join(tokens)
            )
        )
        return added
    if found == cask_hints.NO_MATCH:
        added["note"] = (
            "Homebrew cask {} differs per Mac, so it adds no path.".format(tokens[0])
            if tokens
            else "No Homebrew cask names this app and its bundle id, so none adds a path."
        )
        return added
    token = tokens[0]
    record = (hints.get("casks") or {}).get(token)
    if not isinstance(record, dict):
        added["note"] = "Homebrew cask {} matches, and its paths have not been fetched{}.".format(
            token, stale_words
        )
        return added
    taken = set(covered)
    running: List[str] = []
    rest: List[str] = []
    unexpanded: List[str] = []
    for hint in record.get("hints") or []:
        candidates, unread = hint_candidates(str(hint.get("path", "")), path)
        if unread:
            unexpanded.append(unread)
        for candidate in candidates:
            if candidate in taken:
                continue
            taken.add(candidate)
            (running if runs_code(candidate) else rest).append(candidate)
    added["running"] = hint_running_steps(running)
    names: Set[str] = set()
    for each in rest:
        label = os.path.basename(os.path.dirname(each)) or "root"
        name = "{} ({})".format(os.path.basename(each), label)
        while name in names:
            name = "{} ({} {})".format(os.path.basename(each), label, len(names))
        names.add(name)
        added["steps"].append(mover(each, os.path.join(trash, name)))
    kept = [layer_words("Homebrew cask {}'s paths".format(token), rest)]
    if unexpanded:
        kept.append(
            "Homebrew cask {}'s {}: matches unknown".format(
                token, dtcommon.counted(len(unexpanded), "pattern")
            )
        )
    added["kept"] = ", ".join(part for part in kept if part)
    added["note"] = "Homebrew cask {} (fetched {}{}) adds {} to Copy Full Removal{}.{}".format(
        token,
        record.get("fetched_utc") or "at an unrecorded time",
        stale_words,
        dtcommon.counted(len(rest), "path"),
        " and {} that runs code to this command".format(dtcommon.counted(len(running), "path"))
        if running
        else "",
        " Not expanded, so what {} unknown, not none: {}.".format(
            dtcommon.plural_form(len(unexpanded), "it matches is", "they match is"),
            "; ".join(unexpanded),
        )
        if unexpanded
        else "",
    )
    return added


def hint_candidates(raw: str, bundle: str) -> Tuple[List[str], str]:
    """(a cask path's existing matches on this Mac: expanded, globbed by the daemon (never by the
    shell), outside the bundle, and never a standard folder or anything above the home; why its
    matches are unknown, "" when they are known).

    A pattern whose wildcard would list a folder inside another app's data is not globbed: its
    matches are unknown, never none (rule 2), and the reason names the pattern.
    """
    if not raw:
        return [], ""
    expanded = cask_hints.expand(raw, home())
    if any(mark in expanded for mark in GLOB_MARKS):
        listed = glob_folder(expanded)
        if inside_app_data(listed):
            return [], "`{}`, because listing {} can ask for access".format(raw, listed)
        matches = sorted(glob.glob(expanded))
    else:
        matches = [expanded]
    # A list comprehension: the matches a removal may name.
    found = [
        match
        for match in matches
        if os.path.isabs(match)
        and os.path.lexists(match)
        and not cli_removal.within(match, bundle)
        and not standard_folder(match)
    ]
    return found, ""


def glob_folder(pattern: str) -> str:
    """The first folder `glob` lists for `pattern`: the parent of its first wildcard part."""
    parts = pattern.split("/")
    for index, part in enumerate(parts):
        if any(mark in part for mark in GLOB_MARKS):
            return "/".join(parts[:index]) or "/"
    return os.path.dirname(pattern)


def app_data_roots() -> List[str]:
    # A list comprehension: `APP_DATA_ROOTS` with the home filled in.
    return [template.format(home=home()) for template in APP_DATA_ROOTS]


def inside_app_data(path: str) -> bool:
    """Whether `path` is below the top level of an `APP_DATA_ROOTS` folder: another app's data,
    which neither a listing nor a size walk may enter. The root itself may be listed."""
    normal = os.path.normpath(path).lower()
    # A generator expression: strictly under any root, compared as text on a case-insensitive disk.
    return any(normal.startswith(os.path.normpath(root).lower() + "/") for root in app_data_roots())


def standard_folder(path: str) -> bool:
    """Whether `path` is the root, the home or above it, a top-level folder, or a standard folder
    directly inside `/`, the home, or either `Library`."""
    base = home().rstrip("/")
    normal = os.path.normpath(path)
    if normal == "/" or base == normal or base.startswith(normal + "/"):
        return True
    parent, name = os.path.split(normal)
    if parent == "/":
        return True
    if parent in (base, "/") and name in STANDARD_FOLDERS:
        return True
    return parent in (base + "/Library", "/Library") and name in STANDARD_LIBRARY_FOLDERS


def runs_code(path: str) -> bool:
    """A launchd plist in a launchd folder, or a file in `/Library/PrivilegedHelperTools`; a
    folder is moved to the Trash with the rest, since `rm` takes files only."""
    if os.path.isdir(path) and not os.path.islink(path):
        return False
    if cli_removal.within(path, PRIVILEGED_HELPERS) and path != PRIVILEGED_HELPERS:
        return True
    folders = [template.format(home=home()) for template in LAUNCHD_DIRECTORIES]
    return path.endswith(".plist") and os.path.dirname(path) in folders


def hint_running_steps(paths: Sequence[str]) -> List[str]:
    """A cask's launchd plists booted out and removed, then its helpers removed."""
    folders = [template.format(home=home()) for template in LAUNCHD_DIRECTORIES]
    domains = dict(zip(folders, ("user", "agent", "daemon")))
    # A list comprehension: each plist directly in a launchd folder, with that folder's domain.
    plists = [
        (each, domains[os.path.dirname(each)], "")
        for each in paths
        if each.endswith(".plist") and os.path.dirname(each) in domains
    ]
    # A list comprehension: every other path, a helper.
    helpers = [each for each in paths if not any(each == plist for plist, _, _ in plists)]
    steps = job_steps(plists)
    for program, grouped in cli_removal.removal_groups("rm", helpers):
        steps.append(shell_command(program, *[shell_argument(each) for each in grouped]))
    return steps


def byhost(base: str, identifier: str) -> List[str]:
    directory = os.path.join(base, BYHOST)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    # A list comprehension: `<id>.<host UUID>.plist`, the id exact up to its dot.
    return [
        os.path.join(directory, name)
        for name in names
        if name.startswith(identifier + ".")
        and name.endswith(".plist")
        and name.count(".") == identifier.count(".") + 2
    ]


def group_containers(base: str, identifier: str) -> List[str]:
    """`group.<id>` and `<TEAMID>.<id>`: a group container named exactly for the bundle id."""
    directory = os.path.join(base, GROUP_CONTAINERS)
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return []
    found = []
    for name in names:
        prefix, _, rest = name.partition(".")
        team = len(prefix) == TEAM_ID_LENGTH and prefix.isalnum() and prefix.upper() == prefix
        if rest == identifier and (prefix == "group" or team):
            found.append(os.path.join(directory, name))
    return found


def layer_words(kind: str, paths: Sequence[str]) -> str:
    """`preferences (1 file, 4 KB)`, "" for none; the size says *at least* past the limit and
    *unknown* when it could not be read. A path inside another app's data (`inside_app_data`) is
    counted and never sized, as a container is."""
    if not paths:
        return ""
    unsized = [path for path in paths if inside_app_data(path)]
    # A list comprehension: the paths a size walk may enter.
    sized = [path for path in paths if path not in unsized]
    size, complete = measured_size(sized)
    files = sum(1 for path in paths if not os.path.isdir(path))
    folders = len(paths) - files
    counts = ", ".join(
        part
        for part in (
            dtcommon.counted(files, "file") if files else "",
            dtcommon.counted(folders, "folder") if folders else "",
        )
        if part
    )
    if not sized:
        return "{} ({}, {})".format(kind, counts, NOT_SIZED)
    unsized_words = (
        "; {} {}".format(dtcommon.counted(len(unsized), "path"), NOT_SIZED) if unsized else ""
    )
    if size is None:
        return "{} ({}, size unknown{})".format(kind, counts, unsized_words)
    at_least = "" if complete and not unsized else "at least "
    return "{} ({}, {}{}{})".format(kind, counts, at_least, human(size), unsized_words)


def measured_size(paths: Sequence[str]) -> Tuple[Optional[int], bool]:
    """(bytes, whether every entry was read) for `paths`, None when one could not be read.

    `os.walk` drops a folder it cannot list unless `onerror` says so, which would make an
    unreadable folder measure 0 bytes, complete: so a top folder that does not list is unknown,
    and a subfolder that does not list makes the total *at least*."""
    total = 0
    entries = 0
    complete = True
    for path in paths:
        refused: List[OSError] = []
        try:
            if not os.path.isdir(path) or os.path.islink(path):
                total += os.lstat(path).st_size
                continue
            for directory, _, names in os.walk(path, onerror=refused.append):
                for name in names:
                    entries += 1
                    if entries > SIZE_ENTRY_LIMIT:
                        return total, False
                    try:
                        total += os.lstat(os.path.join(directory, name)).st_size
                    except OSError:
                        complete = False
        except OSError:
            return None, False
        if any(error.filename == path for error in refused):
            return None, False
        if refused:
            complete = False
    return total, complete


def human(size: int) -> str:
    value = float(size)
    for unit in ("bytes", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return (
                "{:.0f} {}".format(value, unit)
                if unit == "bytes"
                else "{:.1f} {}".format(value, unit)
            )
        value /= 1024
    return "{:.1f} GB".format(value)


def munki_removals(catalog_dir: str, report_path: str) -> Dict[str, Dict[str, str]]:
    """`munki_removals_read`'s removals alone."""
    return munki_removals_read(catalog_dir, report_path)[0]


def munki_removals_read(
    catalog_dir: str, report_path: str
) -> Tuple[Dict[str, Dict[str, str]], str]:
    """{bundle path: {command, note}} from munki's pkginfo, first in trust order: an admin's
    `uninstall_method` is the best-tested removal there is.

    `removepackages` becomes munki's own `/usr/local/munki/removepackages` over the pkginfo's
    receipts; `uninstall_script` becomes that script, run by the interpreter its first line
    names. An item in the report's `managed_installs_list` keeps its command with a note that
    munki installs it again; any other item says it can be removed in Managed Software Center
    if it is an optional install. Catalogs read by `munki_managed.load_catalogs`, as the
    ownership read does: any catalog that does not read, or a folder that does not list, gives
    {}, since the unread one may hold another pkginfo for the same app, and the records below
    answer instead with the receipt withheld.

    The second value is why, `munki_managed.UNREAD_CATALOG_NOTE`, "" when every catalog read
    or there is no catalog folder (munki is not here, or no folder is configured): the recipe
    map's own reading is from light 3's run, and a catalog that stopped reading since gives {}
    here, which read alone is the same as no uninstall method, and `attach` takes the reason as
    its `munki_unread`, so the receipt is withheld.
    """
    if not catalog_dir:
        return {}, ""
    try:
        os.stat(catalog_dir)
    except (FileNotFoundError, NotADirectoryError):
        return {}, ""
    except OSError:
        return {}, munki_managed.UNREAD_CATALOG_NOTE
    catalogs, unread = munki_managed.load_catalogs(catalog_dir)
    # A folder holding no catalog is unknown, as the ownership readers read zero catalogs.
    if unread is None or unread or not catalogs:
        return {}, munki_managed.UNREAD_CATALOG_NOTE
    report: Any = {}
    try:
        with open(report_path, "rb") as handle:
            report = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        report = {}
    listed = report.get("managed_installs_list") if isinstance(report, dict) else None
    managed = [str(name) for name in listed or []]
    found: Dict[str, Dict[str, str]] = {}
    # Every item's receipts, by name across catalogs, for munki's own sharing rule
    # (`munki_receipts_held`).
    item_receipts: Dict[str, Set[str]] = {}
    for entries in catalogs:
        for entry in entries:
            item_receipts.setdefault(str(entry.get("name", "")), set()).update(
                munki_package_ids(entry)
            )
    for entries in catalogs:
        for entry in entries:
            command = munki_command(entry)
            if not command:
                continue
            item = str(entry.get("name", ""))
            note = (
                "From munki's pkginfo for {}: its uninstall_method, {}, which its admin "
                "wrote and tested.".format(item, entry.get("uninstall_method"))
            )
            if item in managed:
                note += (
                    " It is in managed_installs, so munki installs it again unless an admin "
                    "removes it from the manifest."
                )
            else:
                note += (
                    " If it is an optional install, Managed Software Center can remove it instead."
                )
            # The receipts removepackages would remove, one per line, for `munki_receipts_held`.
            receipts = (
                "\n".join(munki_package_ids(entry))
                if entry.get("uninstall_method") == "removepackages"
                else ""
            )
            # Each other item naming one of these receipts, with all its receipts:
            # "<item>\t<id>,<id>" per line. removepackages only: munki runs an uninstall_script
            # whatever else names a receipt.
            own = set(munki_package_ids(entry)) if receipts else set()
            sharers = "\n".join(
                "{}\t{}".format(other, ",".join(sorted(theirs)))
                for other, theirs in sorted(item_receipts.items())
                if other != item and own and theirs & own
            )
            for path in munki_managed.pkginfo_app_paths(entry):
                found.setdefault(
                    path,
                    {"command": command, "note": note, "receipts": receipts, "sharers": sharers},
                )
    return found, ""


def munki_receipts_held(
    path: str, munki: Optional[Mapping[str, Any]], lookup: cli_removal.ReceiptLookup
) -> str:
    """Why munki's `removepackages` for `path` is not handed over, "" when it may be.

    removepackages removes every file only the receipts it is given list, so each receipt it
    names is held to what `receipt_part` holds `rm` and `--forget` to: it also installed another
    bundle still on disk (`other_bundles`), it lists a launchd job another app names
    (`job_shared_with_another_app`), or its lists do not read. And munki's own rule, which the
    handed-over command bypasses: a receipt another installed munki item also names is not
    removed (`updatecheck/analyze.py` over `catalogs.analyze_installed_pkgs`), so such an item,
    from `munki["sharers"]`, withholds it, installed as munki reads it: every receipt of its
    on this Mac, or one this item does not name, each there or not known to be absent. A
    receipt is skipped only when neither its `.plist` nor its `.bom` is in the receipts folder
    (`receipt_absent`): the receipt catalog leaves out one that does not read, which is not a
    receipt this Mac lacks."""
    if not munki or not munki.get("command"):
        return ""
    held = "munki's removepackages is not handed over: "
    own = set(str(munki.get("receipts", "")).split("\n")) - {""}
    for line in str(munki.get("sharers", "")).split("\n"):
        other, _, named = line.partition("\t")
        theirs = set(named.split(",")) - {""}
        if not other or not theirs:
            continue
        # A list comprehension: its receipts on this Mac, or not known to be absent.
        present = sorted(
            package_id
            for package_id in theirs
            if lookup.location_of(package_id) or not receipt_absent(package_id)
        )
        # munki's `analyze_installed_pkgs`: installed with every receipt there, or with one
        # this item does not name. A third item naming that one too, which munki counts against
        # it, is not read, so this may withhold where munki would remove.
        if present and (len(present) == len(theirs) or set(present) - own):
            return held + "munki's {} also names its receipts and is installed ({}).".format(
                other, ", ".join(present)
            )
    for package_id in str(munki.get("receipts", "")).split("\n"):
        if not package_id:
            continue
        location = lookup.location_of(package_id)
        if not location:
            if receipt_absent(package_id):
                continue
            return held + "{}'s receipt could not be read.".format(package_id)
        listed = lookup.listing(package_id, location)
        if listed is None:
            return held + "{}'s lists could not be read.".format(package_id)
        others = other_bundles(path, *listed)
        if others:
            return held + "{} also installed {}, and removepackages would remove it.".format(
                package_id, " and ".join(others)
            )
        shared_job = job_shared_with_another_app(listed[0], bundle_id(path))
        if shared_job:
            return held + "{} lists {}, and removepackages would remove it.".format(
                package_id, shared_job
            )
    return ""


def receipt_absent(package_id: str) -> bool:
    """Whether this Mac has no receipt for `package_id`: neither `<id>.plist` nor `<id>.bom` in
    the receipts folder, by `os.lstat` raising `FileNotFoundError`. Any other answer, a file
    there that does not read included, and an id that is not one file name, is not absent."""
    if not package_id or "/" in package_id or package_id in (".", ".."):
        return False
    for suffix in (".plist", ".bom"):
        try:
            os.lstat(os.path.join(binary_version.RECEIPTS_DIRECTORY, package_id + suffix))
        except FileNotFoundError:
            continue
        except OSError:
            return False
        return False
    return True


def munki_package_ids(entry: Mapping[str, Any]) -> List[str]:
    """The package ids a pkginfo's `receipts` name, in order."""
    return [
        str(receipt.get("packageid"))
        for receipt in entry.get("receipts") or []
        if isinstance(receipt, dict) and receipt.get("packageid")
    ]


def munki_command(entry: Mapping[str, Any]) -> str:
    """The command a pkginfo's `uninstall_method` stands for, or "" for any other method."""
    method = str(entry.get("uninstall_method", ""))
    if method == "removepackages":
        # A list comprehension over the pkginfo's receipts, each quoted.
        receipts = [shell_argument(package_id) for package_id in munki_package_ids(entry)]
        return shell_command("sudo", MUNKI_REMOVEPACKAGES, *receipts) if receipts else ""
    script = str(entry.get("uninstall_script", ""))
    if method == "uninstall_script" and script:
        first = script.splitlines()[0] if script.splitlines() else ""
        interpreter = first[2:].strip().split(" ")[0] if first.startswith("#!") else "/bin/sh"
        if not os.path.isabs(interpreter):
            interpreter = "/bin/sh"
        return shell_command("sudo", shell_argument(interpreter), "-c", shell_argument(script))
    return ""
