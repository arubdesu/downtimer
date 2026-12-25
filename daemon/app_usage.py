"""Munki's application usage database, read through osquery automatic table construction.

Munki's `app_usage_monitor` records an NSWorkspace event per app launch, activation and quit into
a plain SQLite file. Read alongside LaunchServices' own last-launch date, that answers a question
light 3 could not ask: whether an app is still worth managing at all.

**Two dated sources, because neither is a superset of the other.** Munki's monitor hears
NSWorkspace, so it sees apps Spotlight has no launch record for - but it never sees a menubar app,
and it read `UTC Time` at 293 days idle while Spotlight had it at 3. Spotlight, via core osquery's
`mdls` table, records the launch itself - but never sees a bundle driven from a shell
(`Xcode` reads 174 days in both) and has no row at all for an iPad app on Apple Silicon, so
`Nihongo` is invisible to it. Whichever source saw an app more recently wins. Spotlight is read in
the session light 3 opens with the macadmins extension, and with no session there is no Spotlight
read, so losing the extension costs a source rather than the check.

An app nobody has opened in months is not a recipe waiting to be authored. It is unpatched
executable code sitting on disk, and the fix is to take it off rather than to wire up machinery
that keeps it current. Disuse therefore never excuses an app from the light: it moves it into a
different failing category, one whose remedy is removal.

osquery reads the file through automatic table construction (ATC): a config block naming the
path, the SELECT to run against it, and the columns that yields, after which the rows are
queryable as an ordinary osquery table. Going through osqueryi is deliberate rather than
incidental - the same signed, version-pinned binary the apple light already depends on does the
reading, instead of this daemon opening a root-owned database directly.

Five verdicts. All but `unused` are ways of saying "do not conclude disuse from this":

  in-use       a dated record inside the threshold
  running      the record says otherwise, but the app is alive right now
  depended-on  nobody opens it, but something else needs it where it is
  unused       a dated record older than it -> fails light 3 as code to remove
  unknown      no dated record, or no database trustworthy enough to ask

`depended-on` exists because both dated sources record *launches*, so a bundle driven entirely
from a shell is invisible to them however heavily it is used. Xcode is the case that forced it: 174
days without a launch, and at the same time the active toolchain behind every `xcodebuild` and
`swift` on the machine, this repo's own `build.sh` included. Deleting it on the strength of an
activation date would have broken the builds that were running that same day. Two signals catch
it, consulted only when a verdict of `unused` is otherwise about to be returned:

  * `xcode-select -p` resolving inside the bundle. Authoritative, and an admitted special case.
  * a *non-primary* executable inside the bundle with a recent access time.

The second is a heuristic and its shape was measured rather than assumed. Access times on the
bundle's own primary executable are worthless: macOS touches them for icon, registration and
notarization work, so `iMovie` showed 1 day and `Fake` 15 while both had been idle for months.
Excluding `CFBundleExecutable` and looking at its siblings separates the two cases exactly -
Xcode's `Contents/Developer/usr/bin/git` had been read that day, while iMovie and Fake had nothing
recent outside their main binary. Wrong in the safe direction either way: a false `depended-on`
leaves a stale app on disk for another run, which is the error this module already prefers.

`running` exists because the dated record is not always trustworthy either, and this is the
failure mode that matters most. The monitor hears NSWorkspace, so it only ever sees apps that
reach the window server. Two common shapes never do:

  * a menubar app (`LSUIElement`) has no window to bring to the front, so it never `activate`s
  * a login item starts before the monitor's own agent is loaded, so its `launch` is missed

Both then sit at whatever date they were last opened by hand - often the day the Mac was set up -
while running continuously ever since. On the machine this was written against, `UTC Time` read
293 days idle while it had two live processes, and `Secretive` read 269 while its bundled
`SecretAgent` posted notifications all day. Neither is abandoned; both would have been condemned.

So a dated record is checked against `processes` before it is believed. A live process outranks
a stale row, and only two locations inside a bundle count as the app itself being alive:

  Contents/MacOS/               its main executable
  Contents/Library/LoginItems/  the helper it ships to run on its own behalf

Everything else in a bundle is deliberately excluded, because a running process is not the same
as a running *app*. `Xcode` had a live `Contents/Developer/.../python3.9` - a vendored
interpreter some other editor's tooling invoked - which says nothing about whether anybody opens
Xcode. Crediting that would have quietly exempted it. Liveness is also why menubar apps are not
exempted as a class: `Tailscale` is `LSUIElement` too, and it is genuinely unused.

The process table, not `NSWorkspace`, because the two disagree in both directions and the gap
that matters runs against NSWorkspace. `runningApplications`, compared against this query on
2026-12-15, credited 73 bundles to this query's 73 with 12 different on each side, and
`downtimer-inventory` does not report it, because nothing would read it. NSWorkspace lists only
processes registered with Launch Services, so a daemon running from `Contents/MacOS` is
invisible to it: `Turbo.app`'s `turbod` keeps Turbo `running` here, at 160 days idle, and
without it the verdict falls to the access-time heuristic. Its `bundleURL` also names widget
extensions (`Clock.app/Contents/PlugIns/WorldClockWidget.appex`), the case excluded above, so the
subpath rule would still have to be applied to it.

An app with *no row at all* is `unknown`, not `unused`. The monitor only sees apps that reach the
window server, so a background security agent - Falcon, on the machine this was written against -
never appears no matter how essential it is. Under these semantics a wrong `unused` is not a
missed chore, it is advice to delete a running EDR agent, so it takes a *dated* record to call
anything unused. `unmonitored_apps_unused` flips that where nothing runs headless.

The threshold is refused outright when the database cannot support it. A file created yesterday
makes every app look recently used, so its oldest record is measured first: if it has not been
collecting for at least as long as the threshold, every verdict is `unknown`. Every degraded path
lands there - absent file, unverified osqueryi, malformed rows - and the effect is always that
nothing gets named for removal. Under-reporting leaves a stale app on disk for another run;
over-reporting tells somebody to delete software they depend on, so the failure goes one way.
"""

import datetime
import json
import os
import plistlib
import tempfile
from typing import Any, Dict, List, Optional, Set, Tuple, TypedDict

import child_usage
import dependencies
import dtcommon
import osquery_client

# Munki's own default location. Root-owned, world-readable, written by app_usage_monitor.
MUNKI_USAGE_DB = "/Library/Managed Installs/application_usage.sqlite"
# LaunchServices' own record of the last launch, via core osquery's `mdls` table.
# A second dated source, because munki's monitor and Spotlight miss different things.
SPOTLIGHT_TABLE = "mdls"
SPOTLIGHT_LAST_USED_KEY = "kMDItemLastUsedDate"
# The main executable's architectures as the indexer read them; the table joins the CFArray with
# commas, `arm64,x86_64`. rosetta.py reads it, with the provenance helper's header read behind it.
SPOTLIGHT_ARCHITECTURES_KEY = "kMDItemExecutableArchitectures"
ATC_TABLE = "munki_application_usage"
ATC_COLUMNS = ("event", "bundle_id", "app_path", "last_time")
# `launch` covers an app started without ever being brought to the front; taking the later of the
# two keeps a long-running app that is rarely clicked on from reading as abandoned.
USAGE_EVENTS = ("activate", "launch")
# Spotlight's own record of the last launch, used only to second-guess a condemnation. Same
# mechanism checks_apple already uses for kMDItemAppStoreAdamID, so no new dependency and no
# privilege: mdls reads metadata the indexer collected, not the app.
MDLS = "/usr/bin/mdls"
LAST_USED_ATTRIBUTE = "kMDItemLastUsedDate"
MDLS_TIMEOUT = 15
MDLS_NULL = "(null)"
# mdls prints "2026-03-06 07:00:10 +0000"; the offset is always present but strptime wants it
# split out, so only the leading 19 characters are parsed and UTC is assumed.
MDLS_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
MDLS_DATE_LENGTH = 19
DEFAULT_UNUSED_AFTER_DAYS = 90
# How close to the threshold counts as "about to cross it". A light that starts failing with
# no warning
# gives you no chance to act deliberately; two weeks is enough to notice and decide.
DEFAULT_APPROACHING_DAYS = 14
SECONDS_PER_DAY = 86400
OSQUERY_TIMEOUT = 60
DEVELOPER_DIR_TIMEOUT = 15
VERDICT_IN_USE = "in-use"
VERDICT_RUNNING = "running"
VERDICT_DEPENDED_ON = "depended-on"
VERDICT_UNUSED = "unused"
VERDICT_UNKNOWN = "unknown"
APP_BUNDLE_SUFFIX = ".app"
XCODE_SELECT = "/usr/bin/xcode-select"
# Executable locations probed for access time, to catch a bundle driven from the command line
# rather than the Dock. The bundle's *primary* executable is deliberately skipped: macOS reads it
# for icon, registration and notarization checks, so its atime moves on apps nobody has opened -
# measured at 1 day on an iMovie idle for 292, and 15 on a Fake idle for 254. A *sibling* tool
# being read is far better evidence that somebody actually invoked something in here.
EXECUTABLE_PROBE_DIRS = (
    "Contents/MacOS",
    "Contents/Developer/usr/bin",
    "Contents/Helpers",
    "Contents/Library/LoginItems",
    "Contents/Resources/bin",
)
# The only two places a process proves the *app* is alive rather than merely that something
# inside its bundle was invoked. See the module docstring for why the rest are excluded.
LIVE_BUNDLE_SUBPATHS = ("Contents/MacOS/", "Contents/Library/LoginItems/")


class UsageIndex(TypedDict):
    """Every app's last-used epoch, plus what the index is and is not entitled to conclude."""

    available: bool
    reason: str
    db_path: str
    threshold_days: int
    coverage_days: int
    unmonitored_unused: bool
    approaching_days: int
    now_epoch: int
    record_count: int
    spotlight_count: int
    last_used: Dict[str, int]
    live_roots: Set[str]
    developer_bundle: str


def load_usage(
    config: Dict[str, Any],
    session: Optional[Dict[str, Any]] = None,
    atc_config_path: str = "",
    app_paths: Optional[List[str]] = None,
) -> UsageIndex:
    """Entry point: build the index, or an unavailable one with the reason why.

    `session` and `atc_config_path` are both optional. With a shared osquery session the two
    reads here cost nothing extra; without one they fall back to an `osqueryi` spawn apiece, and
    the ATC declaration has to travel on the command line instead of the session's config.
    """
    usage_config = config.get("autopkg", {}).get("usage", {})
    db_path = os.path.expanduser(str(usage_config.get("db_path", "") or MUNKI_USAGE_DB))
    threshold_days = int(usage_config.get("unused_after_days", DEFAULT_UNUSED_AFTER_DAYS))
    index: UsageIndex = {
        "available": False,
        "reason": "",
        "db_path": db_path,
        "threshold_days": threshold_days,
        "coverage_days": 0,
        "unmonitored_unused": bool(usage_config.get("unmonitored_apps_unused", False)),
        "approaching_days": int(usage_config.get("approaching_days", DEFAULT_APPROACHING_DAYS)),
        "now_epoch": int(dtcommon.utc_now().timestamp()),
        "record_count": 0,
        "spotlight_count": 0,
        "last_used": {},
        "live_roots": set(),
        "developer_bundle": selected_developer_bundle(),
    }

    if not bool(usage_config.get("enabled", True)):
        index["reason"] = "disabled by preference"
        return index
    if threshold_days < 1:
        index["reason"] = "unused_after_days is {}, refusing to judge".format(threshold_days)
        return index
    if not os.path.exists(db_path):
        index["reason"] = "munki usage database not present at " + db_path
        return index
    # osqueryi is a hard dependency of the apple light only, so it is verified here rather than
    # through verify_for_light: an unverified binary disables the gate instead of failing light 3.
    osqueryi_ok, osqueryi_detail = dependencies.verify_dependency("osqueryi", config)
    if not osqueryi_ok:
        index["reason"] = dependencies.OSQUERYI_UNUSABLE + osqueryi_detail
        return index

    osqueryi = dependencies.resolve_path("osqueryi", config)
    rows, query_error = query_usage_rows(session, osqueryi, db_path, atc_config_path)
    if query_error:
        index["reason"] = query_error
        return index
    last_used = index_rows(rows)
    if not last_used:
        index["reason"] = "usage database has no launch or activate records"
        return index

    # Coverage is measured before Spotlight is merged in: it asks how long *munki's monitor* has
    # been collecting, and a recent Spotlight date would flatter that into meaninglessness.
    oldest = min(last_used.values())
    index["record_count"] = len(rows)
    index["coverage_days"] = int((index["now_epoch"] - oldest) // SECONDS_PER_DAY)
    spotlight, spotlight_error = query_spotlight_dates(session, osqueryi, app_paths or [])
    if spotlight_error:
        dtcommon.log("usage: no Spotlight dates ({}); munki records only".format(spotlight_error))
    index["spotlight_count"] = len(spotlight)
    for path, epoch in spotlight.items():
        # Whichever source saw the app more recently wins. Neither is a superset of the other:
        # munki's monitor sees apps Spotlight has no launch record for, and Spotlight caught
        # `UTC Time` at 3 days where munki's database still read 293.
        if epoch > last_used.get(path, 0):
            last_used[path] = epoch
    index["last_used"] = last_used
    if index["coverage_days"] < threshold_days:
        # A young database makes everything look fresh, so it would name nothing for removal;
        # saying so beats silently reporting in-use verdicts nobody should rely on.
        index["reason"] = "database covers only {}, short of the {}-day threshold".format(
            dtcommon.counted(index["coverage_days"], "day"), threshold_days
        )
        return index
    # Only worth asking once the records are trustworthy enough to contradict: with no usable
    # database every verdict is `unknown` already, and nothing needs outranking.
    live_roots, live_error = query_running_bundles(session, osqueryi)
    if live_error:
        # Losing liveness alone is not fatal, but it removes the guard against condemning a
        # menubar app on a stale row, so the whole judgment is withheld rather than skewed.
        index["reason"] = "could not read running processes: " + live_error
        return index
    index["live_roots"] = live_roots
    index["available"] = True
    return index


def remeasure(
    config: Dict[str, Any], apps: List[Tuple[str, str]]
) -> Tuple[Dict[str, Tuple[str, Optional[int]]], str]:
    """Each (bundle id, path)'s verdict as of now: (verdict and days idle by path, "") or ({}, why).

    The second entry point, for a re-check of `unused-apps`. Opening an app is the remedy that
    row offers for one worth keeping, and it changes nothing in the recipe map, so the light's
    verdict is asked again here through the light's own chain: a fresh index, `classify`, then
    the Spotlight veto. An app opened since reads `running` while it is open, and `in-use` once
    munki's monitor has recorded the launch - measured here, the database's mtime matched its
    newest event to the second, and Spotlight's date landed within four seconds of munki's.

    No shared session, and no `app_paths`: the bare osqueryi this spawns has no `mdls` table, so
    asking it would spend a spawn on an error, and the veto already asks Spotlight per app
    through `/usr/bin/mdls`. The munki-managed relabel is not repeated, so an app munki took over
    since the light ran still reads `unused` here until light 3 runs again.
    """
    if not apps:
        return {}, ""
    index = load_usage(config)
    if not index["available"]:
        return {}, "usage could not be measured ({})".format(index["reason"] or "no reason given")
    measured: Dict[str, Tuple[str, Optional[int]]] = {}
    for bundle_id, app_path in apps:
        verdict, days_idle = classify(index, bundle_id, app_path)
        measured[app_path] = apply_launch_guard(verdict, days_idle, app_path, index)
    return measured, ""


def selected_developer_bundle() -> str:
    """The .app `xcode-select` points into, which is never ours to name for removal.

    An authoritative signal and a deliberate special case rather than a general rule. Xcode was
    the app that forced it: 174 days without a launch, and simultaneously the active toolchain
    for every `xcodebuild` and `swift` on the machine, including this repo's own build.
    """
    code, stdout, _ = dtcommon.run([XCODE_SELECT, "-p"], timeout=DEVELOPER_DIR_TIMEOUT)
    if code != 0 or not stdout.strip():
        return ""
    root, _ = partition_bundle(stdout.strip() + "/")
    return root


def newest_helper_atime(app_path: str) -> Optional[int]:
    """Newest access time among executables in the bundle other than its primary one.

    Only the direct children of a short list of conventional directories are stat'd - no walk.
    Xcode ships well over a hundred thousand files and a recursive scan of /Applications would
    cost more than the rest of the light put together.
    """
    primary = primary_executable_name(app_path)
    newest = 0
    for probe_dir in EXECUTABLE_PROBE_DIRS:
        directory = os.path.join(app_path, probe_dir)
        try:
            entries = os.listdir(directory)
        except OSError:
            continue
        for entry_name in entries:
            if entry_name == primary:
                continue
            try:
                accessed = int(os.lstat(os.path.join(directory, entry_name)).st_atime)
            except OSError:
                continue
            newest = max(newest, accessed)
    return newest or None


def primary_executable_name(app_path: str) -> str:
    """CFBundleExecutable, the one name in Contents/MacOS whose atime cannot be trusted."""
    info_plist = os.path.join(app_path, "Contents", "Info.plist")
    try:
        with open(info_plist, "rb") as plist_handle:
            contents = plistlib.load(plist_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    return str(contents.get("CFBundleExecutable", "")) if isinstance(contents, dict) else ""


def depended_on(index: UsageIndex, app_path: str) -> bool:
    """Whether something other than a person opening it keeps this bundle load-bearing."""
    if app_path and app_path == index["developer_bundle"]:
        return True
    accessed = newest_helper_atime(app_path)
    if accessed is None:
        return False
    idle_days = (index["now_epoch"] - accessed) // SECONDS_PER_DAY
    return idle_days <= index["threshold_days"]


def query_spotlight_dates(
    session: Optional[Dict[str, Any]], osqueryi: str, app_paths: List[str]
) -> Tuple[Dict[str, int], str]:
    """LaunchServices' last-launch date per bundle, keyed by path.

    A second dated source rather than a replacement, because the two miss different things and
    the union is stronger than either. Munki's monitor hears NSWorkspace, so it never sees a
    menubar app; Spotlight records the launch itself, which is why `UTC Time` read 3 days here
    against 293 in the database. Spotlight in turn never sees a bundle driven from a shell -
    `Xcode` reads 174 days in both - and has no row at all for an iPad app on Apple Silicon, so
    `Nihongo` is invisible to it.

    Needs the macadmins extension, so this is session-only: the subprocess fallback spawns a bare
    osqueryi with no extension and therefore no `mdls` table. Losing it costs a source, not the
    check, which is why the error is logged rather than returned upward.
    """
    if not app_paths:
        return {}, ""
    quoted = ", ".join("'{}'".format(path.replace("'", "''")) for path in app_paths)
    statement = "SELECT path, value FROM {} WHERE path IN ({}) AND key = '{}';".format(
        SPOTLIGHT_TABLE, quoted, SPOTLIGHT_LAST_USED_KEY
    )
    rows, error = osquery_client.query_or_spawn(
        session, osqueryi, statement, timeout=OSQUERY_TIMEOUT
    )
    if error:
        return {}, error
    dates: Dict[str, int] = {}
    for row in rows:
        path = str(row.get("path") or "")
        try:
            epoch = int(row.get("value") or 0)
        except (TypeError, ValueError):
            continue
        if path and epoch > 0:
            dates[path] = max(epoch, dates.get(path, 0))
    return dates, ""


def query_spotlight_architectures(
    session: Optional[Dict[str, Any]], osqueryi: str, app_paths: List[str]
) -> Tuple[Dict[str, List[str]], str]:
    """Each bundle's executable architectures as Spotlight indexed them, keyed by path.

    The same table and session as `query_spotlight_dates`, asked separately because that read
    runs only when munki's usage database does. Measured over 51 bundles here: 44 answered in
    0.5s, the same verdict as the header for each. A bundle with no value - no executable, no
    Info.plist, or not indexed - is absent, which is unknown rather than Intel.
    """
    if not app_paths:
        return {}, ""
    quoted = ", ".join("'{}'".format(path.replace("'", "''")) for path in app_paths)
    statement = "SELECT path, value FROM {} WHERE path IN ({}) AND key = '{}';".format(
        SPOTLIGHT_TABLE, quoted, SPOTLIGHT_ARCHITECTURES_KEY
    )
    rows, error = osquery_client.query_or_spawn(
        session, osqueryi, statement, timeout=OSQUERY_TIMEOUT
    )
    if error:
        return {}, error
    found: Dict[str, List[str]] = {}
    for row in rows:
        path = str(row.get("path") or "")
        # A set comprehension: Safari's value repeats `arm64`, once for arm64e.
        names = sorted({name.strip() for name in str(row.get("value") or "").split(",")} - {""})
        if path and names:
            found[path] = names
    return found, ""


def query_running_bundles(session: Optional[Dict[str, Any]], osqueryi: str) -> Tuple[Set[str], str]:
    """App bundles with a live process in one of the two locations that mean the app itself."""
    statement = "SELECT path FROM processes WHERE path LIKE '%{}/%';".format(APP_BUNDLE_SUFFIX)
    rows, error = osquery_client.query_or_spawn(
        session, osqueryi, statement, timeout=OSQUERY_TIMEOUT
    )
    if error:
        return set(), error
    return live_bundle_roots([str(row.get("path") or "") for row in rows]), ""


def live_bundle_roots(process_paths: List[str]) -> Set[str]:
    """Credit each live process to the outermost .app that ships it, when the location counts."""
    roots: Set[str] = set()
    for process_path in process_paths:
        root, remainder = partition_bundle(process_path)
        # startswith takes the tuple directly, so both locations are one test.
        if root and remainder.startswith(LIVE_BUNDLE_SUBPATHS):
            roots.add(root)
    return roots


def partition_bundle(process_path: str) -> Tuple[str, str]:
    """Split at the *outermost* .app, so a nested helper is credited to the app that ships it.

    Secretive's agent lives at Secretive.app/Contents/Library/LoginItems/SecretAgent.app/..., and
    splitting at the innermost bundle would credit SecretAgent rather than the app on disk.
    """
    marker = APP_BUNDLE_SUFFIX + "/"
    marker_at = process_path.find(marker)
    if marker_at < 0:
        return "", ""
    root = process_path[: marker_at + len(APP_BUNDLE_SUFFIX)]
    return root, process_path[marker_at + len(marker) :]


def query_usage_rows(
    session: Optional[Dict[str, Any]], osqueryi: str, db_path: str, atc_config_path: str
) -> Tuple[List[Dict[str, str]], str]:
    """The ATC table, over the shared session if there is one; ([], reason) on any failure.

    With no session and no config handed down, a throwaway ATC config is written for this one
    query and removed again, so the table never outlives the read that needed it.
    """
    events = ", ".join("'{}'".format(event) for event in USAGE_EVENTS)
    statement = (
        "SELECT bundle_id, app_path, MAX(last_time) AS last_used FROM {} "
        "WHERE event IN ({}) GROUP BY bundle_id, app_path;".format(ATC_TABLE, events)
    )
    own_config = "" if (session is not None or atc_config_path) else write_atc_config(db_path)
    try:
        rows, error = osquery_client.query_or_spawn(
            session, osqueryi, statement, atc_config_path or own_config, OSQUERY_TIMEOUT
        )
    finally:
        remove_atc_config(own_config)
    if error:
        return [], "could not read {}: {}".format(db_path, error)
    return rows, ""


def write_atc_config(db_path: str) -> str:
    """ATC is configured, not queried, so the table only exists for the life of this file."""
    payload = {
        "auto_table_construction": {
            ATC_TABLE: {
                "query": "SELECT {} FROM application_usage".format(", ".join(ATC_COLUMNS)),
                "path": db_path,
                "columns": list(ATC_COLUMNS),
                "platform": "darwin",
            }
        }
    }
    config_handle, config_path = tempfile.mkstemp(prefix="downtimer-atc-", suffix=".conf")
    # Held for the stop handler, which ends the process without running the `finally` that
    # removes it (`remove_atc_config`).
    child_usage.hold_temporary(config_path)
    try:
        with os.fdopen(config_handle, "w") as config_file:
            json.dump(payload, config_file)
    except BaseException:
        # Raised before the caller has the path to remove: left, the file stayed, held for a
        # stop handler that may never come.
        remove_atc_config(config_path)
        raise
    return config_path


def remove_atc_config(config_path: str) -> None:
    """Remove a config `write_atc_config` wrote, and stop holding it for the stop handler."""
    if not config_path:
        return
    child_usage.release_temporary(config_path)
    if os.path.exists(config_path):
        os.unlink(config_path)


def index_rows(rows: List[Dict[str, str]]) -> Dict[str, int]:
    """Bundle id and app path both key the same epoch, so either can match an installed app.

    osquery hands every column back as a string, including the integer this whole module turns
    on, so each one is converted explicitly and a row that will not convert is dropped rather
    than defaulted to zero - a zero reads as 1970 and would condemn a perfectly current app.
    """
    last_used: Dict[str, int] = {}
    for row in rows:
        try:
            epoch = int(row.get("last_used") or 0)
        except (TypeError, ValueError):
            continue
        if epoch <= 0:
            continue
        for key in (str(row.get("bundle_id") or ""), str(row.get("app_path") or "")):
            if key and epoch > last_used.get(key, 0):
                last_used[key] = epoch
    return last_used


def classify(index: UsageIndex, bundle_id: str, app_path: str) -> Tuple[str, Optional[int]]:
    """(verdict, whole days idle). Days are None whenever no dated record backed the verdict.

    Liveness is consulted only where the record would otherwise have condemned the app or said
    nothing, so `running` always means the process outranked the record rather than agreed
    with it.
    """
    if not index["available"]:
        return VERDICT_UNKNOWN, None
    # The later of the two keys, not the first that hits. Munki's rows are keyed by bundle id
    # *and* path while Spotlight's are path-only, so an `or` chain would let a stale bundle-id
    # record shadow a fresher path one - which is exactly how `UTC Time` read 293 days idle
    # while Spotlight had it at 3.
    epoch = max(index["last_used"].get(bundle_id, 0), index["last_used"].get(app_path, 0)) or None
    days_idle: Optional[int] = None
    if epoch:
        days_idle = int((index["now_epoch"] - epoch) // SECONDS_PER_DAY)
        if days_idle <= index["threshold_days"]:
            return VERDICT_IN_USE, days_idle
    if app_path in index["live_roots"]:
        return VERDICT_RUNNING, days_idle
    # Only now, on the path to condemning something, are the costlier signals consulted. This
    # branch is a handful of apps rather than all of /Applications, so the filesystem work is
    # bounded by the size of the removal list rather than by the size of the disk.
    if depended_on(index, app_path):
        return VERDICT_DEPENDED_ON, days_idle
    if epoch is None:
        return (VERDICT_UNUSED if index["unmonitored_unused"] else VERDICT_UNKNOWN), None
    return VERDICT_UNUSED, days_idle


def apply_launch_guard(
    verdict: str, days_idle: Optional[int], app_path: str, index: UsageIndex
) -> Tuple[str, Optional[int]]:
    """Second-guess an `unused` verdict against Spotlight's last-launch date.

    Layered at the call site rather than folded into classify() for the same reason the
    munki-managed relabel is: it only ever applies where the record would have condemned the
    app, so it cannot quietly relabel most of /Applications, and classify() stays pure.

    Two honest limits, both of which fail toward the existing verdict:

    * Spotlight has no date for every app - iMovie and Apple Configurator among them here - and
      an absent date is not evidence of disuse, so it changes nothing.
    * A date *older* than the threshold is not used to condemn an app either. This only ever
      rescues; the munki record remains the only thing that can name something for removal.

    Measured on this machine, the two sources agreed to the day on every app where both had
    data, so this changes no verdict today. Its value is the case they would disagree: munki's
    usage monitor dying leaves a frozen database whose dates keep aging, and every app would
    eventually be condemned by data that simply stopped being written. Spotlight is the
    independent second source that catches that.
    """
    if verdict != VERDICT_UNUSED:
        return verdict, days_idle
    launch_epoch = spotlight_last_used(app_path)
    if launch_epoch is None:
        return verdict, days_idle
    launch_days = int((index["now_epoch"] - launch_epoch) // SECONDS_PER_DAY)
    if launch_days > index["threshold_days"]:
        return verdict, days_idle
    dtcommon.log(
        "usage: {} looked unused at {} idle, but Spotlight records a launch {} "
        "ago; treating as {}".format(
            app_path,
            "unknown days" if days_idle is None else dtcommon.counted(days_idle, "day"),
            dtcommon.counted(launch_days, "day"),
            VERDICT_IN_USE,
        )
    )
    return VERDICT_IN_USE, launch_days


def spotlight_last_used(app_path: str) -> Optional[int]:
    """Epoch of kMDItemLastUsedDate, or None when absent, unparsable, or mdls failed.

    Every failure returns None rather than a date, because the only caller uses a date to
    *spare* an app: a wrong date here would rescue something that should be removed, which is
    the harmless direction, while None simply leaves the record's verdict standing.
    """
    code, stdout, _ = dtcommon.run(
        [MDLS, "-raw", "-name", LAST_USED_ATTRIBUTE, app_path], timeout=MDLS_TIMEOUT
    )
    if code != 0:
        return None
    raw = stdout.strip()
    if not raw or raw == MDLS_NULL:
        return None
    try:
        stamp = datetime.datetime.strptime(raw[:MDLS_DATE_LENGTH], MDLS_DATE_FORMAT)
    except ValueError:
        return None
    return int(stamp.replace(tzinfo=datetime.timezone.utc).timestamp())


def days_until_unused(index: UsageIndex, verdict: str, days_idle: Optional[int]) -> Optional[int]:
    """How many days before this app would cross the threshold, or None if that is not pending.

    Only ever answered for an app that is currently fine on a dated record. Something already
    `unused` has crossed; `running`, `depended-on` and `unknown` are not on the clock at all,
    because what holds them back is not a date and will not expire on one.

    The point is that a light going red should be foreseeable. An app at 85 days against a 90-day
    threshold turns light 3 red within the week, and knowing that is what makes the difference
    between deciding to remove something and discovering it decided for you.
    """
    if verdict != VERDICT_IN_USE or days_idle is None:
        return None
    remaining = index["threshold_days"] - days_idle
    if remaining < 0 or remaining > index["approaching_days"]:
        return None
    return remaining


def describe(index: UsageIndex) -> List[str]:
    """One block for the light's details, saying plainly whether disuse was evaluated at all."""
    if not index["available"]:
        return [
            "disuse check: OFF, so nothing is named for removal ({})".format(
                index["reason"] or "no reason recorded"
            )
        ]
    return [
        "disuse check: ON - unused after {} idle".format(
            dtcommon.counted(index["threshold_days"], "day")
        ),
        "  source: {} via osquery ATC table {}".format(index["db_path"], ATC_TABLE),
        "  {} covering {}, {}; apps neither source saw are {}".format(
            dtcommon.counted(index["record_count"], "munki record"),
            dtcommon.counted(index["coverage_days"], "day"),
            dtcommon.counted(index["spotlight_count"], "Spotlight date"),
            VERDICT_UNUSED if index["unmonitored_unused"] else VERDICT_UNKNOWN,
        ),
        "  {} a live main executable or login item, outranking any stale record".format(
            dtcommon.counted(len(index["live_roots"]), "bundle has", "bundles have")
        ),
        "  warning {} ahead of the threshold".format(
            dtcommon.counted(index["approaching_days"], "day")
        ),
    ]
