"""Which installed apps munki enforces, so the disuse check never proposes deleting one.

An app munki manages is the wrong thing to name as code to remove, on two counts: munki keeps it
patched, so it is not the unpatched liability the removal list is about, and deleting it locally
accomplishes nothing because the next `managedsoftwareupdate` run puts it straight back. So a
managed app is exempted outright - not failed, not listed, not offered as work.

Two files, read two different ways, and the split is forced rather than chosen:

  ManagedInstallReport.plist   what munki resolved  -> osquery `plist` table
  catalogs/<name>              full pkginfo         -> plistlib, directly

The report is read through osquery because it is a dict at the top level, which is the shape the
`plist` table flattens cleanly. It is also the *right* file: `managed_installs_list` and its
siblings are what munki actually decided, with `conditional_items` already evaluated and the
`included_manifests` chain already followed. Reading the manifests themselves would mean
reimplementing NSPredicate to answer conditions like

    SUBQUERY(applications, $app, $app.bundleid BEGINSWITH 'com.jamfsoftware.').@count > 0

which is munki's job, and which munki has already done by the time the report is written.

The catalog cannot go through the same table. It is an *array* at the top level, and the `plist`
table flattens every element into `key='root'` with no index, so `name` and `installs/0/path`
arrive with nothing tying them to the same entry - 79 pkginfos become one undifferentiated soup.
It is parsed directly instead, and only for the paths a managed item claims to install.

That catalog lookup is what makes the mapping trustworthy, because manifest entries are munki
item names rather than app names. `Zoom` installs `/Applications/zoom.us.app`, which no amount of
name matching gets right. A declaration often points at a file *inside* the bundle rather than
the bundle itself, so it is truncated to the enclosing `.app`; see bundle_root, which is what
makes CrowdStrike's sensor resolve to `/Applications/Falcon.app`. Where an item declares no
`installs` or `items_to_copy` - anything
delivered as a payload pkg, tracked by receipts - there is nothing to map and the fallback is an
exact normalized match on the item name, its display name, or an app it declares as blocking.
Fuzzy matching is deliberately not used here: a wrong exemption hides a stale app permanently and
nothing downstream corrects it, where a missed exemption is merely noise a human can dismiss.

The live report is not always on disk. Munki *renames* it into `Archives/` at the start of every
run and only writes the replacement at the end, so for the length of a run the path genuinely
does not exist. An exemption source that is merely absent must never be read as "munki manages
nothing": that reclassifies every app the IT team owns as this tool's problem, which is the one
outcome decision 9 exists to prevent. The newest archived report stands in, bounded by age so
that a Managed Installs directory nobody maintains any more cannot keep exempting an app
forever, and the substitution is recorded so describe() reports a stand-in rather than a clean
read.

Whichever report was read is also read once more with plistlib, for the run that wrote it (client
version, end time, error count) and its enforced items' display names: the data the macadmins
extension's munki_info and munki_installs return, which those tables cannot give during the
rotation because they open only the live path. See read_report_status.

The catalog also lives in a root:admin 0750 directory, so a standard user cannot read it at all.
That degrades to name matching rather than failing, and the count of unmapped items is recorded
either way so the gap is inspectable instead of assumed away.
"""

import datetime
import json
import os
import plistlib
import re
import stat
import time
from typing import Any, Callable, Dict, List, NotRequired, Optional, Set, Tuple, TypedDict

import binary_version
import dependencies
import dtcommon
import osquery_client

MANAGED_INSTALL_REPORT = "/Library/Managed Installs/ManagedInstallReport.plist"
MUNKI_ARCHIVE_DIR = "/Library/Managed Installs/Archives"
MUNKI_CATALOG_DIR = "/Library/Managed Installs/catalogs"
# Munki keeps 100 archived reports and most fleets run it hourly, so a healthy host never has a
# newest archive more than a few days old. Past a week, munki has not completed a run in a week
# and "munki manages this" is a claim nobody is maintaining; 0 removes the bound entirely.
ARCHIVE_MAX_AGE_DAYS = 7
ARCHIVED_REPORT_PREFIX = "ManagedInstallReport-"
ARCHIVED_REPORT_SUFFIX = ".plist"
# The resolved lists munki writes after evaluating conditions, not the manifests it read.
MANAGED_LIST_KEYS = ("managed_installs_list", "managed_updates_list", "managed_uninstalls_list")
APP_SUFFIX = ".app"
OSQUERY_TIMEOUT = 60
NON_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")
VERDICT_MANAGED = "managed"
# How `ManagedPackagesMine` names a munki item: team_managed.MUNKI and its separator.
MINE_PREFIX = "munki:"


# How every note for a command withheld over an unread munki reading ends, which is how a later
# step recognizes such a note whatever went unread (`withheld_for_munki`).
UNREAD_NOTE_ENDING = "so whether munki enforces it is unknown and no command is handed over"
# Said on a package or tool whose command was withheld because munki manages items here and its
# catalog was not read in full, so whether munki enforces this one is unknown.
UNREAD_CATALOG_NOTE = "munki's catalog was not read, " + UNREAD_NOTE_ENDING


def unread_note(managed: Optional["ManagedIndex"]) -> str:
    """Why a command is withheld over munki, by what did not read: munki's report itself, with
    the reason it did not (osqueryi unusable, a failed query), or else its catalog. An index
    without `report_read` read its report exactly when it is `available`; no index at all is
    never withheld over (`ownership_unknown`), and reads as the catalog."""
    if managed and not managed.get("report_read", managed["available"]):
        return "munki's report was not read ({}), {}".format(
            managed["reason"] or "no reason given", UNREAD_NOTE_ENDING
        )
    return UNREAD_CATALOG_NOTE


# `ManagedIndex["reason"]` when `AutopkgExemptMunkiManaged` is off: nothing is exempt, and
# munki's report is not read, so nothing that needs it (carafe's formulae) can be known.
EXEMPTION_OFF_REASON = "disabled by preference"


def withheld_for_munki(note: str) -> bool:
    """Whether `note` is one `unread_note` wrote, so the command it withholds stays withheld."""
    return note.endswith(UNREAD_NOTE_ENDING)


def ownership_unknown(managed: Optional["ManagedIndex"]) -> bool:
    """Whether which packages munki enforces was not read: a catalog did not read, or the report
    itself did not (osqueryi unusable, a failed query), on a Mac with a munki report. Anything
    no read catalog matched may then be munki's. `receipt_ids_read` is true wherever munki does
    not manage this Mac or the exemption is switched off, so those are known, not unknown."""
    return bool(managed and not managed["receipt_ids_read"])


def ownership_note(managed: Optional["ManagedIndex"]) -> str:
    """`unread_note` when `ownership_unknown`, else "": what the recipe map records for the
    report build, which has no index of its own to ask."""
    return unread_note(managed) if ownership_unknown(managed) else ""


class RunStatus(TypedDict):
    """What the report read for the exemption says about the munki run that wrote it."""

    # ManagedInstallVersion: 7.x is the Swift rewrite, 6.x and earlier the Python one.
    client_version: str
    # EndTime as a UTC stamp, "" when the report has none or it does not parse.
    ended: str
    ended_age_hours: Optional[float]
    # Errors is what the extension's munki_info calls `success`: none means the run succeeded.
    error_count: int


class ManagedIndex(TypedDict):
    """Everything munki enforces, in the two forms an installed app can be matched against."""

    available: bool
    reason: str
    item_count: int
    mapped_paths: Set[str]
    mapped_names: Set[str]
    unmapped_items: List[str]
    # Which reader supplied the catalog, so `describe` can say when it degraded.
    catalog_source: str
    # The archived report this was read from, "" when the live one was there. Kept so the
    # exemption line can say it stood in rather than presenting a stand-in as a clean read.
    fallback_report: str
    fallback_age_hours: float
    # Package ids the catalog's `receipts` list for an enforced item, which is how a payload pkg
    # with no app is matched: MacAdmins Python is `python_recommended_signed` to munki and
    # `io.macadmins.python.recommended` to the receipt database, and nothing else ties the two.
    receipt_ids: Set[str]
    # The same ids by the enforced item whose `receipts` list them, so a package can be matched to
    # the one item that lists its siblings: munkitools lists seven `com.googlecode.munki.*` ids.
    receipt_ids_by_item: Dict[str, Set[str]]
    # Whether `receipt_ids` is a measurement. False when munki manages something and its catalog
    # could not be read: an empty set then means "unknown", and pkg_receipts must not read it as
    # "munki enforces none of these" and fail the light over the IT team's packages.
    receipt_ids_read: bool
    # Package ids *any* catalog item lists, enforced here or not. The org packaging something is
    # what makes it IT's tool: Outset is in the catalog and in no manifest this Mac resolves,
    # because the bootstrap installs it. Read in the same pass, so it is as known as the above.
    catalog_receipt_ids: Set[str]
    # The run status of the report the items came from, archive included; None when no report
    # was parsed, which is unknown rather than a run with no errors.
    last_run: Optional[RunStatus]
    # The report the items were read from, the live one or the archive standing in; "" when none
    # was read. `team_managed` reads its versions from the same file, so the two cannot disagree.
    report_path: NotRequired[str]
    # Whether munki's report was read, or there is none because munki does not manage this Mac:
    # either way the enforced list is a reading. Apart from `receipt_ids_read`, which is about
    # the catalog, so a report that read is not named unread for a catalog that did not.
    report_read: NotRequired[bool]


def report_unreachable(report_path: str) -> Optional[str]:
    """Why munki's report could not be reached, "" when it is there, None when it is not:
    `os.stat`'s error for any failure but the path being absent, where `os.path.exists` read a
    folder this user cannot enter as no report at all."""
    try:
        os.stat(report_path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as error:
        return error.strerror or type(error).__name__
    return ""


def load_managed(config: Dict[str, Any], session: Optional[Dict[str, Any]] = None) -> ManagedIndex:
    """Entry point: the exemption set, or an unavailable one with the reason why.

    Takes the light's shared osquery session when there is one, so reading the report costs a
    query rather than another `osqueryi` spawn. Works without it either way.
    """
    usage_config = config.get("autopkg", {}).get("usage", {})
    report_path = os.path.expanduser(
        str(usage_config.get("munki_report_path", "") or MANAGED_INSTALL_REPORT)
    )
    archive_dir = os.path.expanduser(
        str(usage_config.get("munki_archive_dir", "") or MUNKI_ARCHIVE_DIR)
    )
    catalog_dir = os.path.expanduser(
        str(usage_config.get("munki_catalog_dir", "") or MUNKI_CATALOG_DIR)
    )
    max_age_days = int(usage_config.get("munki_archive_max_age_days", ARCHIVE_MAX_AGE_DAYS))
    index: ManagedIndex = {
        "available": False,
        "reason": "",
        "item_count": 0,
        "mapped_paths": set(),
        "mapped_names": set(),
        "unmapped_items": [],
        "fallback_report": "",
        "fallback_age_hours": 0.0,
        "catalog_source": "",
        "receipt_ids": set(),
        "receipt_ids_by_item": {},
        "receipt_ids_read": False,
        "catalog_receipt_ids": set(),
        "last_run": None,
    }

    if not bool(usage_config.get("exempt_munki_managed", True)):
        index["reason"] = EXEMPTION_OFF_REASON
        # The operator's choice that nothing is exempt, so "none" is the answer, not a gap.
        index["receipt_ids_read"] = True
        index["report_read"] = True
        return index
    read_path = report_path
    unreachable = report_unreachable(report_path)
    # An archive that does not read can be newer than the one that did, so what the older one
    # leaves unmatched is not known to be the user's: positive matches stay, the rest is unknown.
    archive_unread: List[str] = []
    if unreachable is None or unreachable:
        read_path, age_hours = newest_archived_report(archive_dir, max_age_days, archive_unread)
        if not read_path and archive_unread and not unreachable:
            # No live report, and archives that would say whether munki ran here do not read:
            # that is not "munki does not manage this Mac", so ownership stays unknown.
            index["reason"] = "munki's archived reports in {} could not be read ({})".format(
                archive_dir, archive_unread[0]
            )
            return index
        if not read_path and unreachable:
            # Not a missing report: a folder this user cannot enter, or a read that failed, says
            # nothing about whether munki manages this Mac, so which packages it enforces stays
            # unknown and no command is handed over for any of them.
            index["reason"] = "munki's install report at {} could not be read ({})".format(
                report_path, unreachable
            )
            return index
        if not read_path:
            index["reason"] = "no munki install report at {}, no usable archive in {}".format(
                report_path, archive_dir
            )
            # No report and no recent archive is a Mac munki does not manage, the same reading
            # the app exemption gives it, so no package is munki's.
            index["receipt_ids_read"] = True
            index["report_read"] = True
            return index
        index["fallback_report"] = read_path
        index["fallback_age_hours"] = age_hours
    osqueryi_ok, osqueryi_detail = dependencies.verify_dependency("osqueryi", config)
    if not osqueryi_ok:
        index["reason"] = dependencies.OSQUERYI_UNUSABLE + osqueryi_detail
        return index

    wanted = list(usage_config.get("munki_exempt_lists", MANAGED_LIST_KEYS))
    osqueryi = dependencies.resolve_path("osqueryi", config)
    items, query_error = query_managed_items(session, osqueryi, read_path, wanted)
    # The rename can also land between the check above and this query, which reads as an empty
    # report rather than a missing one. Re-testing the path separates that from a host where
    # munki really does manage nothing, so the second query is only ever spent on the race.
    if not items and not index["fallback_report"] and not os.path.exists(report_path):
        read_path, age_hours = newest_archived_report(archive_dir, max_age_days)
        if read_path:
            index["fallback_report"] = read_path
            index["fallback_age_hours"] = age_hours
            items, query_error = query_managed_items(session, osqueryi, read_path, wanted)
    if query_error:
        index["reason"] = query_error
        return index
    index["report_read"] = True
    if not items:
        index["reason"] = "munki manages nothing in {}".format(", ".join(wanted))
        # Nothing enforced is a reading, but a package any catalog lists is still IT's, and
        # which those are is only known from a catalog that read in full.
        reading = read_catalog_sources(config, catalog_dir, set())
        index["catalog_receipt_ids"] = reading["catalog_receipt_ids"]
        index["receipt_ids_read"] = reading["complete"] and not archive_unread
        if archive_unread:
            index["reason"] = archive_unread_reason(archive_dir, archive_unread)
        return index
    index["last_run"], report_display_names = read_report_status(read_path, set(items))
    index["report_path"] = read_path
    # An item the operator marked Mine in Settings → Managed Packages is theirs: it is not
    # exempted, so its app, tool or package is checked, offered commands and blocks as anything
    # else they installed does. The report still lists it, so the table keeps its row.
    mine = mine_items(config)
    items = [item for item in items if item not in mine]
    reading = read_catalog_sources(config, catalog_dir, set(items))
    index["catalog_source"] = reading["source"]
    paths = reading["paths"]
    display_names = reading["display_names"]
    mapped_items = reading["mapped_items"]
    # Positive matches from the catalogs that read are kept whether or not every one did: an
    # unread `testing` says nothing about what `production` enforces. Only what is *not* matched
    # is unknown, which `receipt_ids_read` says.
    index["receipt_ids_by_item"] = reading["by_item"]
    index["receipt_ids"] = union_of(reading["by_item"])
    index["catalog_receipt_ids"] = reading["catalog_receipt_ids"]
    index["receipt_ids_read"] = reading["complete"] and not archive_unread
    if archive_unread:
        index["reason"] = archive_unread_reason(archive_dir, archive_unread)
    index["item_count"] = len(items)
    index["mapped_paths"] = paths
    # Display names matter as much as item names: `munkitools` installs an app called Managed
    # Software Center, and nothing about the item name would ever reach it. The report's own
    # display names are what reach it when the catalog is unreadable, as it is to a standard user.
    index["mapped_names"] = {normalize(item) for item in items}
    index["mapped_names"].update(normalize(name) for name in display_names if name)
    index["mapped_names"].update(normalize(name) for name in report_display_names if name)
    index["unmapped_items"] = sorted(set(items) - mapped_items)
    index["available"] = True
    return index


def mine_items(config: Dict[str, Any]) -> Set[str]:
    """The munki items `ManagedPackagesMine` names, by item name: `munki:<name>` entries."""
    entries = config.get("autopkg", {}).get("managed_packages_mine") or []
    if isinstance(entries, str):
        entries = [entries]
    # A set comprehension over the entries for munki, the prefix stripped.
    return {
        str(entry)[len(MINE_PREFIX) :]
        for entry in entries
        if isinstance(entry, str) and entry.startswith(MINE_PREFIX)
    }


def archive_unread_reason(archive_dir: str, archive_unread: List[str]) -> str:
    """Name the archived report that did not read, so ownership left unknown says why."""
    return (
        "an archived munki report in {} could not be read ({}), so a newer report may list "
        "more".format(archive_dir, archive_unread[0])
    )


def newest_archived_report(
    archive_dir: str, max_age_days: int, unread: Optional[List[str]] = None
) -> Tuple[str, float]:
    """(path, age in hours) of the most recent archived report, or ("", 0.0) if none is usable.

    Appended to `unread`: why the folder or an archive in it could not be read, for any failure
    but absence. Absent is no archive; unreadable says nothing about whether munki manages this
    Mac, which `load_managed` then leaves unknown.

    Chosen by mtime rather than by the stamp in the filename, because the two mean different
    things: munki renames the live file, and rename preserves mtime, so mtime dates the run that
    wrote the contents while the name records only when it was rotated out.

    Being absent is normal - no munki, or a report that has never rotated - so it logs and
    degrades rather than raising, exactly as an unreadable catalog does.
    """
    try:
        entry_names = os.listdir(archive_dir)
    except OSError as directory_error:
        dtcommon.log("munki: no archived reports ({})".format(directory_error))
        if unread is not None and not isinstance(
            directory_error, (FileNotFoundError, NotADirectoryError)
        ):
            unread.append(directory_error.strerror or type(directory_error).__name__)
        return "", 0.0

    newest_path = ""
    newest_modified = 0.0
    for entry_name in entry_names:
        if not entry_name.startswith(ARCHIVED_REPORT_PREFIX):
            continue
        if not entry_name.endswith(ARCHIVED_REPORT_SUFFIX):
            continue
        entry_path = os.path.join(archive_dir, entry_name)
        try:
            modified = os.path.getmtime(entry_path)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as entry_error:
            if unread is not None:
                unread.append(entry_error.strerror or type(entry_error).__name__)
            continue
        if modified > newest_modified:
            newest_modified, newest_path = modified, entry_path
    if not newest_path:
        return "", 0.0

    age_hours = (time.time() - newest_modified) / 3600.0
    if max_age_days > 0 and age_hours > max_age_days * 24:
        dtcommon.log(
            "munki: newest archived report is {:.1f}h old, past the {}d bound".format(
                age_hours, max_age_days
            )
        )
        return "", 0.0
    dtcommon.log(
        "munki: live report absent; reading {} ({:.1f}h old)".format(
            os.path.basename(newest_path), age_hours
        )
    )
    return newest_path, age_hours


def query_managed_items(
    session: Optional[Dict[str, Any]], osqueryi: str, report_path: str, wanted_keys: List[str]
) -> Tuple[List[str], str]:
    """The resolved item names, straight out of the report's flat string arrays."""
    quoted = ", ".join("'{}'".format(key) for key in wanted_keys)
    statement = "SELECT key, value FROM plist WHERE path = '{}' AND key IN ({});".format(
        report_path, quoted
    )
    rows, error = osquery_client.query_or_spawn(
        session, osqueryi, statement, timeout=OSQUERY_TIMEOUT
    )
    if error:
        return [], "could not read {}: {}".format(report_path, error)
    # An empty list in the plist still yields one row with an empty value; drop those.
    return [str(row.get("value") or "") for row in rows if row.get("value")], ""


# Munki 6 and earlier wrote StartTime/EndTime as strings in this form; 7 writes plist dates.
MUNKI6_DATE_FORMAT = "%Y-%m-%d %H:%M:%S %z"


def read_report_status(report_path: str, items: Set[str]) -> Tuple[Optional[RunStatus], Set[str]]:
    """(run status, display names of `items`) from the report the items were read from.

    This is the same data the macadmins extension's `munki_info` and `munki_installs` return,
    read here instead because those tables open only the live report and return no rows while
    munki has rotated it into Archives/, which is the race decision 9 closes. `report_path` is
    already the live report or its archived stand-in. plistlib rather than the `plist` table:
    `ManagedInstalls` is an array of dicts, which the table flattens without an index, so an
    item's `name` and `display_name` would arrive with nothing pairing them. The report is
    world-readable, so this answers a standard user who cannot read the catalog.
    """
    try:
        with open(report_path, "rb") as report_handle:
            report = plistlib.load(report_handle)
    except dtcommon.PLIST_READ_ERRORS as report_error:
        dtcommon.log("munki: run status unread from {}: {}".format(report_path, report_error))
        return None, set()
    if not isinstance(report, dict):
        return None, set()
    ended = report_time(report.get("EndTime"))
    status: RunStatus = {
        "client_version": str(report.get("ManagedInstallVersion") or ""),
        "ended": ended.strftime("%Y-%m-%dT%H:%M:%SZ") if ended else "",
        "ended_age_hours": (dtcommon.utc_now() - ended).total_seconds() / 3600.0 if ended else None,
        "error_count": len(report.get("Errors") or []),
    }
    # A set comprehension over the report's install records for the enforced items only.
    display_names = {
        str(record.get("display_name") or "")
        for record in report.get("ManagedInstalls") or []
        if isinstance(record, dict) and str(record.get("name", "")) in items
    }
    return status, display_names - {""}


def report_time(value: Any) -> Optional[datetime.datetime]:
    """A report timestamp as aware UTC: plistlib gives munki 7's dates naive in UTC."""
    if isinstance(value, datetime.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=datetime.timezone.utc)
        return value.astimezone(datetime.timezone.utc)
    try:
        parsed = datetime.datetime.strptime(str(value), MUNKI6_DATE_FORMAT)
        return parsed.astimezone(datetime.timezone.utc)
    except ValueError:
        return None


# Same two candidates and the same order app_provenance uses; see the note there about why the
# bundle path needs two levels up rather than one.
INVENTORY_BUNDLE_SUBPATH: str = "../../Helpers/downtimer-inventory"
INVENTORY_BUILD_SUBPATH: str = "../app/.build/release/downtimer-inventory"
INVENTORY_TIMEOUT = 60


def resolve_inventory_helper(config: Dict[str, Any]) -> str:
    """The bundled Swift helper, or "" when neither candidate is executable."""
    override = str(config.get("tool_paths", {}).get("inventory_helper", ""))
    if override:
        expanded = os.path.expanduser(override)
        return expanded if os.access(expanded, os.X_OK) else ""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (INVENTORY_BUNDLE_SUBPATH, INVENTORY_BUILD_SUBPATH):
        resolved = os.path.normpath(os.path.join(here, candidate))
        if os.access(resolved, os.X_OK):
            return resolved
    return ""


def catalog_via_helper(helper: str, catalog_dir: str) -> Tuple[List[Dict[str, Any]], str]:
    """(pkginfo rows, error). `PropertyListSerialization` reads a top-level array natively.

    plistlib reads it perfectly well too, so this is not a correctness fix - it is the reading
    that osquery's `plist` table cannot do. `catalog` and `errors` are the helper's whole
    document. The plistlib path below stays as the fallback, because a missing helper must cost
    precision rather than the whole exemption.
    """
    code, stdout, stderr = dtcommon.run([helper, catalog_dir], timeout=INVENTORY_TIMEOUT)
    if code != 0:
        return [], "inventory helper failed: {}".format((stderr or stdout).strip()[:160])
    try:
        payload = json.loads(stdout or "{}")
    except ValueError as parse_error:
        return [], "inventory helper returned unparseable json: {}".format(parse_error)
    rows = payload.get("catalog") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return [], "inventory helper returned no catalog array"
    notes = [str(note) for note in payload.get("errors") or []]
    for note in notes:
        dtcommon.log("munki: {}".format(note))
    catalog = [row for row in rows if isinstance(row, dict)]
    # The helper exits 0 when a catalog is unreadable and returns the rows of the rest. Those
    # rows are not every package munki enforces, and returned as rows they would read as
    # "munki enforces none of the others"; as an error they reach the plistlib fallback, which
    # skips Finder's dot files and otherwise says unknown honestly.
    if notes:
        return [], "inventory helper did not read every catalog: {}".format(notes[0][:160])
    return catalog, ""


def paths_from_helper_rows(
    rows: List[Dict[str, Any]], items: Set[str]
) -> Tuple[Set[str], Set[str], Set[str]]:
    """The same three sets read_catalog_paths returns, from the helper's rows.

    The truncation to an enclosing `.app` stays here rather than in Swift: it is a rule about
    what counts as evidence, and it belongs beside bundle_root where its reasoning is written.
    """
    paths: Set[str] = set()
    display_names: Set[str] = set()
    mapped: Set[str] = set()
    for row in rows:
        name = str(row.get("name", ""))
        if name not in items:
            continue
        display_names.add(str(row.get("displayName", "")))
        found = {
            enclosing
            for declared in row.get("declaredPaths") or []
            for enclosing in [bundle_root(str(declared))]
            if enclosing
        }
        if found:
            paths.update(found)
            mapped.add(name)
    return paths, display_names, mapped


def receipts_from_helper_rows(
    rows: List[Dict[str, Any]], items: Optional[Set[str]]
) -> Optional[Set[str]]:
    """Package ids the named items' pkginfos list (None: every item's), or None for an old helper.

    None rather than an empty set, because a helper from an older build omits `receiptIDs` from
    every row, and reading that as "no enforced item installs a package" would hand every one of
    the IT team's packages to pkg_receipts as somebody here's to patch.
    """
    by_item = receipts_by_item_from_helper_rows(rows, items)
    return None if by_item is None else union_of(by_item)


def receipts_by_item_from_helper_rows(
    rows: List[Dict[str, Any]], items: Optional[Set[str]]
) -> Optional[Dict[str, Set[str]]]:
    """{item: the package ids its pkginfo lists}, as receipts_from_helper_rows; None likewise."""
    if rows and not any("receiptIDs" in row for row in rows):
        return None
    by_item: Dict[str, Set[str]] = {}
    for row in rows:
        name = str(row.get("name", ""))
        if items is not None and name not in items:
            continue
        # A set comprehension over the row's receipt ids, skipping blanks.
        listed = {str(package_id) for package_id in row.get("receiptIDs") or [] if package_id}
        if listed:
            by_item.setdefault(name, set()).update(listed)
    return by_item


def union_of(by_item: Dict[str, Set[str]]) -> Set[str]:
    """Every package id any item lists."""
    # A set comprehension flattening the per-item sets.
    return {package_id for listed in by_item.values() for package_id in listed}


class CatalogReading(TypedDict):
    """What munki's catalogs say about the managed items, from the helper or plistlib.

    `by_item` and `catalog_receipt_ids` hold what the catalogs that read list; `complete` is
    whether every catalog read, so that an id missing from them is known not to be listed.
    """

    source: str
    paths: Set[str]
    display_names: Set[str]
    mapped_items: Set[str]
    by_item: Dict[str, Set[str]]
    catalog_receipt_ids: Set[str]
    complete: bool


def read_catalog_sources(
    config: Dict[str, Any], catalog_dir: str, items: Set[str]
) -> CatalogReading:
    """The catalog read for `items`: the inventory helper first, plistlib for whatever it could
    not answer, each catalog parsed once (`load_catalogs`).

    Helper first, plistlib second. Both answer the same question; the helper is where the
    reading lives that osquery cannot do, and its absence costs precision rather than the
    exemption itself.
    """
    reading: CatalogReading = {
        "source": "",
        "paths": set(),
        "display_names": set(),
        "mapped_items": set(),
        "by_item": {},
        "catalog_receipt_ids": set(),
        "complete": False,
    }
    helper = resolve_inventory_helper(config)
    helper_receipts: Optional[Dict[str, Set[str]]] = None
    if helper:
        rows, helper_error = catalog_via_helper(helper, catalog_dir)
        if not helper_error and not rows:
            # No rows and no error reads no catalog: an empty directory, or one of folders only.
            # plistlib reads the same directory and says, from no catalogs, that it is unknown.
            helper_error = "the inventory helper read no catalog"
        if helper_error:
            dtcommon.log("munki: {}; falling back to plistlib".format(helper_error))
        else:
            paths, names, mapped = paths_from_helper_rows(rows, items)
            reading.update({"paths": paths, "display_names": names, "mapped_items": mapped})
            helper_receipts = receipts_by_item_from_helper_rows(rows, items)
            reading["source"] = "downtimer-inventory"
            if helper_receipts is not None:
                reading["by_item"] = helper_receipts
                reading["catalog_receipt_ids"] = receipts_from_helper_rows(rows, None) or set()
                reading["complete"] = True
    # With nothing enforced there is nothing for plistlib to map, so a helper that read every
    # catalog's receipts has answered in full.
    if (reading["mapped_items"] or not items) and helper_receipts is not None:
        return reading
    catalogs, unread = load_catalogs(catalog_dir)
    if not reading["mapped_items"]:
        paths, names, mapped = paths_from_catalogs(catalogs, items)
        reading.update({"paths": paths, "display_names": names, "mapped_items": mapped})
        reading["source"] = reading["source"] or "plistlib"
    if helper_receipts is None:
        # A helper built before it reported receipts, or no helper: plistlib reads them.
        reading["by_item"] = receipts_from_catalogs(catalogs, items)
        reading["catalog_receipt_ids"] = union_of(receipts_from_catalogs(catalogs, None))
        # A receipt entry that is not a package id may be the one naming a package here, so a
        # catalog holding one is not read in full, whatever its valid ids say.
        reading["complete"] = unread == [] and bool(catalogs) and not malformed_receipts(catalogs)
    return reading


def load_catalogs(catalog_dir: str) -> Tuple[List[List[Dict[str, Any]]], Optional[List[str]]]:
    """(each catalog's pkginfo, the names of entries that did not read as one), None in place of
    the names when the directory itself does not list.

    Unreadable is the normal state on a standard-user Mac - the directory is root:admin 0750.
    A name starting with `.` (Finder's `.DS_Store`) and anything that is not a file, such as a
    stray folder, is not a catalog and is skipped; munki writes neither. A file that does not
    parse, or is not a list, is named in the second list and logged, and makes every package's
    ownership unknown to the caller, because the others are not every package munki enforces.
    """
    try:
        catalog_names = sorted(os.listdir(catalog_dir))
    except OSError as directory_error:
        dtcommon.log(
            "munki: catalog directory unread ({}); exemption unknown".format(directory_error)
        )
        return [], None
    catalogs: List[List[Dict[str, Any]]] = []
    unread: List[str] = []
    for catalog_name in catalog_names:
        catalog_path = os.path.join(catalog_dir, catalog_name)
        if catalog_name.startswith("."):
            continue
        # `os.stat`, not `os.path.isfile`: a link into a folder this user cannot enter fails the
        # lookup, which is unread, not a known non-file. Absent (a dangling link) is skipped.
        try:
            mode = os.stat(catalog_path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as lookup_error:
            dtcommon.log("munki: catalog {} unread ({})".format(catalog_name, lookup_error))
            unread.append(catalog_name)
            continue
        if not stat.S_ISREG(mode):
            continue
        try:
            with open(catalog_path, "rb") as catalog_handle:
                entries = plistlib.load(catalog_handle)
        except dtcommon.PLIST_READ_ERRORS as catalog_error:
            dtcommon.log("munki: catalog {} unread ({})".format(catalog_name, catalog_error))
            unread.append(catalog_name)
            continue
        if not isinstance(entries, list):
            dtcommon.log("munki: catalog {} is not a list of pkginfo".format(catalog_name))
            unread.append(catalog_name)
            continue
        if not all(isinstance(entry, dict) for entry in entries):
            # The Swift helper refuses such a catalog, and the entry dropped may be the pkginfo
            # naming an app: kept, the rest would read as the whole catalog.
            dtcommon.log(
                "munki: catalog {} has an entry that is not a pkginfo".format(catalog_name)
            )
            unread.append(catalog_name)
            continue
        catalogs.append(list(entries))
    return catalogs, unread


def paths_from_catalogs(
    catalogs: List[List[Dict[str, Any]]], items: Set[str]
) -> Tuple[Set[str], Set[str], Set[str]]:
    """(app paths, display names, items that declared a path) for the managed set, from pkginfo.

    Parsed with plistlib rather than the `plist` table because a catalog is a top-level array and
    the table drops the index, leaving every pkginfo's fields indistinguishable from every
    other's. A catalog that did not read costs only precision here: its items are matched by name,
    as with the whole directory unread.
    """
    paths: Set[str] = set()
    display_names: Set[str] = set()
    mapped: Set[str] = set()
    for entries in catalogs:
        for entry in entries:
            if str(entry.get("name", "")) not in items:
                continue
            display_names.add(str(entry.get("display_name", "")))
            found = pkginfo_app_paths(entry)
            if found:
                paths.update(found)
                mapped.add(str(entry["name"]))
    return paths, display_names, mapped


def receipts_from_catalogs(
    catalogs: List[List[Dict[str, Any]]], items: Optional[Set[str]]
) -> Dict[str, Set[str]]:
    """{item: package ids in its `receipts`} for the named items (None: every item's)."""
    by_item: Dict[str, Set[str]] = {}
    for entries in catalogs:
        for entry in entries:
            name = str(entry.get("name", ""))
            if items is not None and name not in items:
                continue
            receipts = entry.get("receipts")
            for receipt in receipts if isinstance(receipts, list) else []:
                package_id = str(receipt.get("packageid", "")) if isinstance(receipt, dict) else ""
                if package_id:
                    by_item.setdefault(name, set()).add(package_id)
    return by_item


def malformed_receipts(catalogs: List[List[Dict[str, Any]]]) -> List[str]:
    """The items whose `receipts` is not a list, or lists an entry that is not a dictionary with
    a non-empty `packageid`, sorted. `receipts_from_catalogs` keeps every valid id beside them;
    this is how the read says it was not complete."""
    found: Set[str] = set()
    for entries in catalogs:
        for entry in entries:
            receipts = entry.get("receipts")
            if receipts is None:
                continue
            if not isinstance(receipts, list) or not all(
                isinstance(receipt, dict)
                and isinstance(receipt.get("packageid"), str)
                and receipt["packageid"]
                for receipt in receipts
            ):
                found.add(str(entry.get("name", "")))
    return sorted(found)


def read_catalog_paths(catalog_dir: str, items: Set[str]) -> Tuple[Set[str], Set[str], Set[str]]:
    """`paths_from_catalogs` over the catalogs in `catalog_dir`."""
    return paths_from_catalogs(load_catalogs(catalog_dir)[0], items)


def read_catalog_receipts(catalog_dir: str, items: Optional[Set[str]]) -> Optional[Set[str]]:
    """Package ids in the named items' `receipts` lists (None: every item's), None unless every
    catalog read: that is how unknown stays unknown instead of "munki enforces no package"."""
    by_item = read_catalog_receipts_by_item(catalog_dir, items)
    return None if by_item is None else union_of(by_item)


def read_catalog_receipts_by_item(
    catalog_dir: str, items: Optional[Set[str]]
) -> Optional[Dict[str, Set[str]]]:
    """{item: package ids in its `receipts`}, as read_catalog_receipts; None the same way."""
    catalogs, unread = load_catalogs(catalog_dir)
    if unread != [] or not catalogs or malformed_receipts(catalogs):
        return None
    return receipts_from_catalogs(catalogs, items)


def pkginfo_app_paths(entry: Dict[str, Any]) -> Set[str]:
    """Every .app one pkginfo claims to put on disk, by either delivery mechanism."""
    paths: Set[str] = set()
    for install in entry.get("installs") or []:
        declared = str(install.get("path", "")) if isinstance(install, dict) else ""
        enclosing = bundle_root(declared)
        if enclosing:
            paths.add(enclosing)
    for copied in entry.get("items_to_copy") or []:
        if not isinstance(copied, dict):
            continue
        destination = str(copied.get("destination_path", ""))
        item = str(copied.get("destination_item", "") or copied.get("source_item", ""))
        enclosing = bundle_root(os.path.join(destination, os.path.basename(item)))
        if enclosing:
            paths.add(enclosing)
    return paths


def bundle_root(declared_path: str) -> str:
    """The .app enclosing a declared path, or "" when no component is a bundle.

    A pkginfo routinely declares a file *inside* the bundle rather than the bundle itself,
    because a versioned binary is what makes a useful `installs` check. CrowdStrike's sensor
    declares `/Applications/Falcon.app/Contents/Resources/falconctl`, and requiring the
    declaration to end in `.app` mapped none of those items. Name matching cannot recover them
    either: the munki item is `FalconSensor`, its display name is `CrowdStrike Falcon Sensor`,
    and the app on disk is `Falcon`, so all three normalize apart.

    Truncating at the first `.app` component keeps this exact rather than fuzzy - a declared path
    under a bundle is munki stating it puts files in that bundle - which is what the module's
    refusal to guess requires. The component must *end* in `.app` so a directory that merely
    contains the string, like `Foo.app.bak`, is not read as a bundle.
    """
    components = declared_path.split(os.sep)
    for position, component in enumerate(components):
        if component.endswith(APP_SUFFIX):
            return os.sep.join(components[: position + 1])
    return ""


def is_managed(index: ManagedIndex, app_name: str, app_path: str) -> bool:
    """Exact path first, since the catalog knows; then the item's own name, normalized."""
    if not index["available"]:
        return False
    return app_path in index["mapped_paths"] or normalize(app_name) in index["mapped_names"]


def files_from_enforced_packages(
    index: ManagedIndex,
    real_paths: Set[str],
    runner: Callable[..., Tuple[int, str, str]],
    receipts_directory: str = "",
) -> Optional[Dict[str, str]]:
    """{real path: enforced package id} for the asked paths a package munki enforces laid down.

    None when that cannot be known - the report unread - so the caller changes nothing rather
    than reading "unknown" as "munki installed none of these". With `receipt_ids_read` false the
    ids of the catalogs that did read are still asked, and an owner found is an owner; a path
    left unmatched is then unknown rather than nobody's, which the caller must not cache. A payload
    pkg declares no `installs` path, so its receipt is the only link from a file to munki:
    `<vendor>_turbo` lists `com.<vendor>.turbo`, whose bill of materials lists
    `/opt/<vendor>/lib/Turbo.app/Contents/MacOS/turboctl`, in no app directory light 3 scans.
    Only enforced packages are listed, one `pkgutil --files` each, skipping any whose install
    prefix contains no asked path; paths are compared realpath'd on both sides, as
    `binary_version.receipts_from_boms` does.
    """
    if not index["available"]:
        return None
    owners: Dict[str, str] = {}
    outstanding = set(real_paths)
    installed = binary_version.receipt_catalog(receipts_directory)
    for package_id in sorted(index["receipt_ids"] & set(installed)):
        if not outstanding:
            break
        prefix = installed[package_id][0]
        root = os.path.realpath(prefix).rstrip(os.sep) + os.sep
        if not any(real.startswith(root) for real in outstanding):
            continue
        code, stdout, _ = runner([binary_version.PKGUTIL, "--files", package_id], 30)
        if code != 0:
            dtcommon.log("munki: could not list {}'s files".format(package_id))
            continue
        # A set comprehension resolving every file the package lists, relative to its prefix.
        listed = {
            os.path.realpath(os.path.join(prefix, line)) for line in stdout.splitlines() if line
        }
        for real in sorted(outstanding & listed):
            owners[real] = package_id
            outstanding.discard(real)
    return owners


def normalize(name: str) -> str:
    """'Cloudflare WARP' and 'CloudflareWARP' collapse to one key, as in checks_autopkg."""
    return NON_ALPHANUMERIC.sub("", name.lower())


def describe(index: ManagedIndex) -> str:
    """One line for the disuse block: enough to tell an exemption from a missing app."""
    if not index["available"]:
        return "  munki exemption: OFF ({})".format(index["reason"] or "no reason recorded")
    line = "  munki exemption: {}, {} mapped to a path, {} by name only, {}".format(
        dtcommon.counted(index["item_count"], "managed item"),
        len(index["mapped_paths"]),
        len(index["unmapped_items"]),
        dtcommon.counted(len(index["receipt_ids"]), "package id")
        if index["receipt_ids_read"]
        else "package ids unknown (catalog unread)",
    )
    if index["fallback_report"]:
        line += "; live report absent, read {} ({:.1f}h old)".format(
            os.path.basename(index["fallback_report"]), index["fallback_age_hours"]
        )
    run = index["last_run"]
    if run is None:
        return line + "; munki run status unread"
    line += "; munki {}".format(run["client_version"] or "version unknown")
    if run["ended"] and run["ended_age_hours"] is not None:
        line += ", run ended {} ({:.1f}h ago)".format(run["ended"], run["ended_age_hours"])
    else:
        line += ", run end time unknown"
    return line + ", {}".format(dtcommon.counted(run["error_count"], "error"))
