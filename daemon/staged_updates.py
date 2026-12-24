"""Squirrel.Mac updates staged to swap in when their app quits, against the installed copy.

An Electron app's `autoUpdater` downloads a release into `~/Library/Caches/<bundle id>.ShipIt/`
and writes `ShipItState.plist` there naming it (`updateBundleURL`) and the bundle it replaces
(`targetBundleURL`). The `ShipIt` helper waits for the app to quit and then moves the staged copy
over the installed one, whatever either version is. So a release installed by anything else while
an older one is staged - an `autopkg run`, a package, a drag - is undone on the next quit, and
running the same `autopkg run` again changes nothing, because its download is unchanged.

Read from disk only: the state plist and each bundle's Info.plist, nothing executed and nothing
fetched. Versions are ordered by `self_updaters.record_currency`, the ordering light 3 uses for an
app's installed copy against any other figure for it.

  older      the staged copy orders below the installed one: quitting downgrades the app, and
             removing the staged update is the resolution, so it fails light 3
  newer      it orders above: the update applies on quit, which is the updater doing its job
  same       the same release: the swap on quit changes nothing
  unknown    a staged bundle or an installed one whose version will not read, or figures that do
             not compare; reported, never failing

A request whose staged bundle is gone is not recorded: ShipIt finds nothing to install and aborts,
and every ShipIt directory keeps its state plist after an install completes, so the plist alone
says nothing is pending. Nor is one whose target bundle is not installed.
"""

import json
import os
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, TypedDict, cast

import artifacts
import cli_tools
import dtcommon
import self_updaters
from resolution_model import (
    TIER_ONE_COMMAND,
    TIER_PER_ITEM,
    Resolution,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

CATEGORY = "staged-updates"
# Where Squirrel keeps a ShipIt job's files: `NSCachesDirectory` in the user domain, one directory
# per job label, the label being the app's bundle identifier plus `.ShipIt` (SQRLDirectoryManager,
# SQRLShipItLauncher.shipItJobLabel).
# Typed as str rather than its literal: tests/host_guard.py points it somewhere that cannot exist.
USER_CACHES: str = "~/Library/Caches"
SHIPIT_SUFFIX = ".ShipIt"
STATE_FILENAME = "ShipItState.plist"
# A request is five keys, about 300 bytes here; a cap far above that refuses only what is not one.
MAX_REQUEST_BYTES = 65536
RECORDS_NAME = "staged-updates.json"
RECORDS_SCHEMA = 1
STATE_OLDER = "older"
STATE_NEWER = "newer"
STATE_SAME = "same"
STATE_UNKNOWN = "unknown"
STATES = (STATE_OLDER, STATE_NEWER, STATE_SAME, STATE_UNKNOWN)
PRESENT = "present"
ABSENT = "absent"
UNREADABLE = "unreadable"


class StagedRecord(TypedDict):
    """One staged update against the bundle it would replace, as staged-updates.json records it."""

    app: str
    bundle_id: str
    shipit_dir: str
    target_path: str
    staged_path: str
    # The directory the staged bundle sits in, inside `shipit_dir`; "" where it is anywhere else,
    # and then nothing is offered for removal.
    staged_dir: str
    installed_version: str
    installed_build: str
    staged_version: str
    staged_build: str
    state: str
    note: str


def survey(caches_dir: str) -> Tuple[List[StagedRecord], List[str]]:
    """(a record per staged update whose target is installed, a line per request not recorded)."""
    root = os.path.expanduser(caches_dir)
    records: List[StagedRecord] = []
    skipped: List[str] = []
    try:
        names = sorted(name for name in os.listdir(root) if name.endswith(SHIPIT_SUFFIX))
    except OSError as list_error:
        return [], ["{} did not list ({})".format(root, type(list_error).__name__)]
    for name in names:
        shipit_dir = os.path.join(root, name)
        state_path = os.path.join(shipit_dir, STATE_FILENAME)
        if not os.path.isfile(state_path):
            continue
        request, unread = read_request(state_path)
        if unread:
            skipped.append("{}: {} {}".format(name, STATE_FILENAME, unread))
            continue
        target = file_url_path(request.get("targetBundleURL"))
        staged = file_url_path(request.get("updateBundleURL"))
        if not target or not staged:
            skipped.append(
                "{}: {} names no target or no staged bundle".format(name, STATE_FILENAME)
            )
            continue
        installed, staged_there = presence(target), presence(staged)
        if installed == ABSENT:
            skipped.append("{}: {} is not installed".format(name, target))
            continue
        if staged_there == ABSENT:
            skipped.append("{}: nothing staged".format(name))
            continue
        bundle_id = str(request.get("bundleIdentifier", "") or name[: -len(SHIPIT_SUFFIX)])
        record: StagedRecord = {
            "app": os.path.splitext(os.path.basename(target))[0],
            "bundle_id": bundle_id,
            "shipit_dir": shipit_dir,
            "target_path": target,
            "staged_path": staged,
            "staged_dir": staged_directory(shipit_dir, staged),
            "installed_version": "",
            "installed_build": "",
            "staged_version": "",
            "staged_build": "",
            "state": STATE_UNKNOWN,
            "note": "",
        }
        if UNREADABLE in (installed, staged_there):
            record["note"] = "{} could not be looked at".format(
                staged if staged_there == UNREADABLE else target
            )
        else:
            settle(record)
        records.append(record)
    return records, skipped


def presence(path: str) -> str:
    """PRESENT, ABSENT, or UNREADABLE when the question itself failed.

    `os.path.lexists` answers False for a path it was refused, under a folder that cannot be
    searched, and absent is how a removed staged update is spelled - so a refusal would read as
    the remedy. Only FileNotFoundError and NotADirectoryError say the path is not there.
    """
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return ABSENT
    except OSError:
        return UNREADABLE
    return PRESENT


def read_request(path: str) -> Tuple[Dict[str, Any], str]:
    """(the request ShipIt will read, why it did not read). JSON despite the `.plist` name.

    `SQRLShipItRequest` writes and reads it through `NSJSONSerialization`; `plutil -p` prints it
    like a plist because plutil reads JSON too, and `plistlib` refuses it.
    """
    try:
        with open(path, "rb") as handle:
            content = handle.read(MAX_REQUEST_BYTES + 1)
    except OSError as read_error:
        return {}, "did not read ({})".format(type(read_error).__name__)
    if len(content) > MAX_REQUEST_BYTES:
        return {}, "is larger than any request ShipIt writes"
    try:
        request = json.loads(content)
    except ValueError as parse_error:
        return {}, "is not JSON ({})".format(type(parse_error).__name__)
    if not isinstance(request, dict):
        return {}, "is not a JSON object"
    return request, ""


def file_url_path(value: Any) -> str:
    """The path a `file://` URL names, without its trailing slash; "" for anything else."""
    parsed = urllib.parse.urlparse(str(value or ""))
    if parsed.scheme != "file" or not parsed.path:
        return ""
    return urllib.parse.unquote(parsed.path).rstrip("/") or "/"


def staged_directory(shipit_dir: str, staged: str) -> str:
    """The staged bundle's directory when it is a direct child of the ShipIt directory, else "".

    Squirrel stages into `<ShipIt dir>/update.<random>/<App>.app`. A request naming a bundle
    anywhere else is not one this can say is safe to remove, so no removal is handed over for it.
    """
    parent = os.path.dirname(staged)
    if os.path.dirname(os.path.realpath(parent)) != os.path.realpath(shipit_dir):
        return ""
    return parent


def settle(record: StagedRecord) -> None:
    """The state, from the staged bundle's figures against the installed bundle's."""
    record["installed_version"], record["installed_build"] = self_updaters.installed_versions(
        record["target_path"]
    )
    record["staged_version"], record["staged_build"] = self_updaters.installed_versions(
        record["staged_path"]
    )
    record["note"] = ""
    if not record["staged_version"] and not record["staged_build"]:
        record["state"], record["note"] = STATE_UNKNOWN, "the staged bundle's version did not read"
        return
    if not record["installed_version"] and not record["installed_build"]:
        record["state"], record["note"] = (
            STATE_UNKNOWN,
            "the installed bundle's version did not read",
        )
        return
    # Asked twice with the roles swapped, because `record_currency` answers only "is the first
    # behind the second": the staged copy behind the installed one is a downgrade on quit.
    staged_against_installed = self_updaters.record_currency(
        {
            "installed_version": record["staged_version"],
            "installed_build": record["staged_build"],
            "latest_version": record["installed_version"],
            "latest_build": record["installed_build"],
        }
    )
    installed_against_staged = self_updaters.record_currency(
        {
            "installed_version": record["installed_version"],
            "installed_build": record["installed_build"],
            "latest_version": record["staged_version"],
            "latest_build": record["staged_build"],
        }
    )
    if staged_against_installed == cli_tools.CURRENCY_BEHIND:
        record["state"] = STATE_OLDER
    elif installed_against_staged == cli_tools.CURRENCY_BEHIND:
        record["state"] = STATE_NEWER
    elif installed_against_staged == cli_tools.CURRENCY_CURRENT == staged_against_installed:
        record["state"] = STATE_SAME
    else:
        record["state"] = STATE_UNKNOWN
        record["note"] = "the installed {} and the staged {} do not compare".format(
            figure(record, "installed"), figure(record, "staged")
        )


def figure(record: Mapping[str, Any], side: str) -> str:
    version = str(record.get(side + "_version", "") or "")
    build = str(record.get(side + "_build", "") or "")
    if version and build and build != version:
        return "{} ({})".format(version, build)
    return version or build or "?"


def publish(support_dir: str, records: List[StagedRecord]) -> None:
    """The per-update outcome, for the resolver, which reads artifacts and never prose."""
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"updates": records},
        "staged update records not published",
    )


def blocking(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Older than the installed copy: quitting the app downgrades it, so these fail light 3."""
    return [record for record in records if record.get("state") == STATE_OLDER]


def describe(records: Sequence[StagedRecord], skipped: Sequence[str]) -> List[str]:
    """One summary line, each staged update, then each request not recorded and why."""
    if not records and not skipped:
        return []
    # A dict comprehension counting the records per state.
    counts = {state: sum(1 for record in records if record["state"] == state) for state in STATES}
    lines = [
        "  staged Squirrel updates: {} staged; {} older than the installed copy, {} newer, {} the "
        "same, {} unknown; {} not recorded".format(
            len(records),
            counts[STATE_OLDER],
            counts[STATE_NEWER],
            counts[STATE_SAME],
            counts[STATE_UNKNOWN],
            dtcommon.counted(len(skipped), "request"),
        )
    ]
    lines.extend("    {}: {}".format(record["app"], describe_record(record)) for record in records)
    lines.extend("    " + line for line in skipped)
    return lines


def describe_record(record: Mapping[str, Any]) -> str:
    state = record.get("state")
    if state == STATE_OLDER:
        return "installed {}, staged {}: quitting it installs the older copy".format(
            figure(record, "installed"), figure(record, "staged")
        )
    if state == STATE_NEWER:
        return "installed {}, staged {}: applies when it quits".format(
            figure(record, "installed"), figure(record, "staged")
        )
    if state == STATE_SAME:
        return "installed and staged {}: the swap on quit changes nothing".format(
            figure(record, "installed")
        )
    return "installed {}, staged {} ({})".format(
        figure(record, "installed"), figure(record, "staged"), record.get("note") or state
    )


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def removal_command(record: Mapping[str, Any]) -> str:
    """`rm -rf` of the staged update's own directory, and nothing else, or "" where none is safe.

    The state plist stays. ShipIt re-reads it after the app quits, finds the staged bundle gone
    and aborts (Squirrel.Mac `ShipIt-main.m`, `updateMissing`, since 5c9e213); before that change
    its install failed validating the missing bundle, before touching the installed copy, and
    gave up after three attempts. Removing the plist instead would leave a waiting ShipIt unable
    to read its request, an error exit, and launchd restarts the job on any unsuccessful exit
    (`KeepAlive` `SuccessfulExit` false in `SQRLShipItLauncher`), so it would fail again on every
    restart.
    """
    staged_dir = str(record.get("staged_dir", "") or "")
    if not staged_dir:
        return ""
    return shell_command("rm -rf", shell_argument(staged_dir))


def item_path(record: Mapping[str, Any]) -> str:
    """The staged bundle: what the row is about, and the key a re-check marks items by."""
    return str(record.get("staged_path", "") or "")


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """Staged updates older than the installed copy, which block; the rest, which do not.

    Read from disk every time, from the requests the light recorded: both bundles are local, so
    a staged update removed since, or an app updated or uninstalled since, is answered by the
    report itself rather than standing until light 3 runs again. `records` is a re-check's
    reading, already refreshed; absent, the light's artifact is read and refreshed here.
    """
    if records is None:
        records, _ = refreshed(artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "updates"))
    records = sorted(records, key=lambda record: str(record.get("app", "")))
    artifacts.unhandled(
        "staged update state", [str(record.get("state", "")) for record in records], STATES
    )
    found: List[Resolution] = []
    older = [record for record in records if record.get("state") == STATE_OLDER]
    if older:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_ONE_COMMAND,
                blocks_light=True,
                key="staged-updates.older-than-installed",
                detail=(
                    "Each app's Squirrel updater downloaded a release and staged it for its ShipIt "
                    "helper, which moves it over the installed app when the app quits. Something "
                    "else has since installed a newer release - an autopkg run, a package - so the "
                    "next quit puts the older copy back. Removing the staged update stops that; "
                    "the app's updater asks again from the version installed."
                ),
                count=len(older),
                items=[
                    item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        item_path(record),
                        removal_command(record),
                    )
                    for record in older
                ],
                command="",
                command_note=(
                    "Each command removes one staged update's directory inside the app's ShipIt "
                    "folder in ~/Library/Caches, and leaves ShipItState.plist: ShipIt reads it "
                    "after the app quits, finds nothing staged and gives up without touching the "
                    "app. It is safe with the app running. An item with no command names a staged "
                    "bundle outside its ShipIt folder, which is not removed for you. Re-check This "
                    "reads the ShipIt folder and both bundles again."
                ),
            )
        )
    pending = [record for record in records if record.get("state") in (STATE_NEWER, STATE_SAME)]
    if pending:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="staged-updates.applies-on-quit",
                detail=(
                    "Each app's Squirrel updater staged a release at least as new as the installed "
                    "copy, which its ShipIt helper installs when the app quits. That is the "
                    "updater doing its job, so nothing fails for it."
                ),
                count=len(pending),
                items=[
                    item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        item_path(record),
                    )
                    for record in pending
                ],
                command="",
                command_note="Nothing to run. Quitting the app applies it.",
            )
        )
    unknown = [record for record in records if record.get("state") == STATE_UNKNOWN]
    if unknown:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="staged-updates.not-compared",
                detail=(
                    "Each app's Squirrel updater staged a bundle that its ShipIt helper installs "
                    "when the app quits, and either that bundle's version or the installed one's "
                    "did not read, or the two do not compare. Unknown is not newer: whether "
                    "quitting downgrades the app was not measured, so nothing fails for it."
                ),
                count=len(unknown),
                items=[
                    item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        item_path(record),
                    )
                    for record in unknown
                ],
                command="",
                command_note=(
                    "Nothing is handed over: removing a staged update is right only when it is "
                    "older. Compare the two bundles' versions in Finder's Get Info."
                ),
            )
        )
    return found


def examined(status_path: str) -> bool:
    """Whether the last light run wrote its records at all."""
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and isinstance(document.get("updates"), list)


def refreshed(records: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
    """(each recorded staged update read again from disk, older item paths that no longer read).

    A staged bundle that is gone, or an app no longer installed, drops its record. An older
    update whose figures no longer read or compare is not measured, so it keeps its recorded
    state and is named rather than becoming unknown and failing nothing.
    """
    fresh_records: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in [entry for entry in records if isinstance(entry, dict)]:
        target = str(record.get("target_path", ""))
        staged = str(record.get("staged_path", ""))
        if not target or not staged:
            continue
        installed, staged_there = presence(target), presence(staged)
        if ABSENT in (installed, staged_there):
            continue
        fresh = cast(StagedRecord, dict(record))
        if UNREADABLE in (installed, staged_there):
            fresh["state"] = STATE_UNKNOWN
            fresh["note"] = "{} could not be looked at".format(
                staged if staged_there == UNREADABLE else target
            )
        else:
            settle(fresh)
        if record.get("state") == STATE_OLDER and fresh["state"] == STATE_UNKNOWN:
            unmeasured[item_path(record)] = str(fresh["note"])
            fresh_records.append(record)
            continue
        fresh_records.append(cast(Dict[str, Any], fresh))
    return fresh_records, unmeasured


def rechecked(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each staged update, paths kept unread, why nothing was verified).

    Offline and authoritative: both halves are on this disk. The artifact is what names the
    requests, so one that will not load verifies nothing.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    listed = document.get("updates")
    if not isinstance(listed, list):
        return [], {}, "{} has no `updates` list".format(RECORDS_NAME)
    records, unmeasured = refreshed(listed)
    return resolve(status_path, records), unmeasured, ""
