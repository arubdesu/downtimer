"""JetBrains Toolbox: which IDEs it installed, and whether each is at its channel's newest release.

Toolbox is an update manager the way the App Store is one. It installs an IDE, records the path it
installed to, and keeps it current on a channel the operator chose, so an IDE at one of those
paths is Toolbox's to update and never autopkg's. Matched by name instead, `~/Applications/
PyCharm.app` paired with `PyCharm.install`, whose `InstallFromDMG` copies `PyCharm CE.app` into
`/Applications`: a different product in a different place, filed as one `make-override` away.

Two questions, in the order light 3 asks them:

  which bundles Toolbox owns   each tool's `installLocation` in state.json; never reaches recipes
  is each one current          its Info.plist against JetBrains' release feed, one request per
                               channel quality, cached for the widest convergence window

Each compared tool ends `current`, `behind` or `unknown`. Only `behind` blocks the light, because
only it has a resolution: update in Toolbox. `unknown` - no feed code for the toolId, a channel
whose quality has no feed type, a feed that would not answer, a version nothing could read - is
reported on its own row and is never shown as current.

macOS has no supported headless update. JetBrains' `tb-cli` is a JAR that needs a JRE, is
documented as work in progress, and documents only `install <code> <build>`; the one third-party
updater is Linux-only and works by toggling Toolbox's own setting and watching its logs. So the
row's command opens Toolbox, whose automatic tool updates are the vendor's headless path, and this
module verifies what they did.
"""

import json
import os
import plistlib
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, TypedDict

import artifacts
import checks_apple
import dtcommon
import dtconfig
from resolution_model import (
    TIER_PER_ITEM,
    TIER_READ_OUTPUT,
    Resolution,
    Verification,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

# Toolbox's own record of what it installed. Read, never written.
TOOLBOX_DIR = "~/Library/Application Support/JetBrains/Toolbox"
STATE_FILENAME = "state.json"
CHANNELS_DIRNAME = "channels"
# Why the tool list says what it says. Absent is a Mac without Toolbox and is examined-and-empty;
# unreadable is a file that could not be used, which is nothing examined at all.
STATE_READ = "read"
STATE_ABSENT = "absent"
STATE_UNREADABLE = "unreadable"
CATEGORY = "jetbrains-toolbox"
# Toolbox's `toolId` -> the code JetBrains' release feed lists the product under. Neither
# `productCode` (`PY`) nor the channel's `salesCode` (`PC`) is the feed's code (`PCP`), so the
# mapping is a table. Keys are lowercased: Toolbox spells GoLand `Goland`. A toolId missing here is
# unknown, never current, because asking the feed under a guessed code compares another product.
#
# The toolIds are Toolbox's own feed's entry ids and every code answers the release feed (both
# read 2026-12-15). `PyCharm-C` and `IDEA-C` are absent on purpose: the feed's `PCC` and `IIC`
# stopped at 2025.3, and Toolbox's feed declares `PyCharm-P` and `IDEA-U` their successors from
# build 253, so a Community install at 2025.3 would read current against a line Toolbox no longer
# updates it on. Unknown says only what was measured.
FEED_CODES = {
    "pycharm-p": "PCP",
    "goland": "GO",
    "idea-u": "IIU",
    "gateway": "GW",
    "webstorm": "WS",
    "clion": "CL",
    "rider": "RD",
    "rubymine": "RM",
    "phpstorm": "PS",
    "datagrip": "DG",
    "rustrover": "RR",
    "dataspell": "DS",
}
# `channel.updateFilter.quality_filter.name` -> the feed's `type`. Anything else is unknown.
FEED_TYPES = {"Release": "release", "EAP": "eap"}
FEED_TYPE_RELEASE = "release"
FEED_TYPE_EAP = "eap"
VERSION_FROM_BUNDLE = "Info.plist"
VERSION_FROM_STATE = "state.json"
FEED_URL = "https://data.services.jetbrains.com/products/releases"
RELEASES_CACHE_NAME = "jetbrains-releases.json"
RELEASES_CACHE_SCHEMA = 1
# Vendor IDE releases move at the App Store's pace - weeks between point releases - so they sit
# in the widest window of *Cache windows follow churn*, and one constant names that window.
RELEASES_TTL_SECONDS = checks_apple.WIDEST_CONVERGENCE_WINDOW_SECONDS
CURRENCY_CURRENT = "current"
CURRENCY_BEHIND = "behind"
CURRENCY_UNKNOWN = "unknown"
# Not compared, because `AutopkgToolboxCurrency` is off: the operator's choice, not a failure.
CURRENCY_NOT_ASKED = ""
# Every currency a record can have, split by what the resolver does with it.
CURRENCY_REPORTED = (CURRENCY_BEHIND, CURRENCY_UNKNOWN)
CURRENCY_QUIET = (CURRENCY_CURRENT, CURRENCY_NOT_ASKED)
RECORDS_NAME = "jetbrains-toolbox.json"
RECORDS_SCHEMA = 1
TOOLBOX_APP_NAME = "JetBrains Toolbox"

Runner = Callable[[List[str], int], Tuple[int, str, str]]


class ToolboxTool(TypedDict):
    """One entry of state.json's `tools`, with the install path expanded."""

    tool_id: str
    name: str
    path: str
    channel_id: str
    display_version: str
    build_number: str


class ToolboxState(TypedDict):
    # The directory state.json was read from; the channel files sit beside it.
    root: str
    state: str
    note: str
    app_version: str
    tools: List[ToolboxTool]
    # The real path of every installLocation: what provenance compares a bundle against.
    paths: Set[str]


class ToolboxRecord(TypedDict):
    """One tool's comparison, as published for the resolver."""

    tool_id: str
    name: str
    path: str
    feed_code: str
    channel_type: str
    installed_version: str
    installed_build: str
    version_source: str
    latest_version: str
    latest_build: str
    # The feed's release date, kept for a cooldown that counts from it (todo T13).
    latest_date: str
    currency: str
    reason: str
    # Superseded by the removal list: an unused IDE is code to remove, not to update.
    unused: bool


def load_state(toolbox_dir: str = "") -> ToolboxState:
    """What Toolbox says it installed. Absent, unreadable or malformed means it manages nothing."""
    root = os.path.expanduser(toolbox_dir or TOOLBOX_DIR)
    state_path = os.path.join(root, STATE_FILENAME)
    found: ToolboxState = {
        "root": root,
        "state": STATE_ABSENT,
        "note": "",
        "app_version": "",
        "tools": [],
        "paths": set(),
    }
    document, error = read_json_document(state_path)
    if document is None:
        found["state"] = STATE_UNREADABLE if error else STATE_ABSENT
        found["note"] = error or "no {}".format(state_path)
        dtcommon.log("jetbrains: {}; no app is treated as Toolbox-managed".format(found["note"]))
        return found
    listed = document.get("tools")
    if not isinstance(listed, list):
        found["state"] = STATE_UNREADABLE
        found["note"] = "{} has no `tools` list".format(state_path)
        dtcommon.log("jetbrains: {}; no app is treated as Toolbox-managed".format(found["note"]))
        return found
    found["state"] = STATE_READ
    found["app_version"] = str(document.get("appVersion") or "")
    skipped = 0
    for entry in listed:
        location = str(entry.get("installLocation") or "") if isinstance(entry, dict) else ""
        if not location:
            skipped += 1
            continue
        path = os.path.expanduser(location)
        found["tools"].append(
            {
                "tool_id": str(entry.get("toolId") or ""),
                "name": str(
                    entry.get("displayName") or os.path.splitext(os.path.basename(path))[0]
                ),
                "path": path,
                "channel_id": str(entry.get("channelId") or ""),
                "display_version": str(entry.get("displayVersion") or ""),
                "build_number": str(entry.get("buildNumber") or ""),
            }
        )
        found["paths"].add(os.path.realpath(path))
    if skipped:
        found["note"] = "{} no installLocation".format(
            dtcommon.counted(skipped, "state.json entry names", "state.json entries name")
        )
        dtcommon.log("jetbrains: " + found["note"])
    return found


def read_json_document(path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """(object, error). A missing file is (None, ""), so absence and damage stay distinct."""
    try:
        with open(path, "rb") as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return None, ""
    except (OSError, ValueError) as read_error:
        return None, "could not read {}: {}".format(path, read_error)
    if not isinstance(document, dict):
        return None, "{} is not a JSON object".format(path)
    return document, ""


def manages(paths: Set[str], app_path: str) -> bool:
    """Whether Toolbox installed the bundle at `app_path`, compared as real paths."""
    return bool(paths) and os.path.realpath(os.path.expanduser(app_path)) in paths


def check(
    config: Dict[str, Any],
    state: ToolboxState,
    removal_paths: Set[str],
    runner: Runner = dtcommon.run,
) -> Tuple[List[str], List[dtcommon.LightFailure], str]:
    """(details, failures, stage note) for light 3. Only a tool behind its channel fails it."""
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    if state["state"] == STATE_UNREADABLE:
        publish(support_dir, state, [], False)
        return (
            ["JetBrains Toolbox: {}, so nothing was compared".format(state["note"])],
            [],
            ("state.json unreadable"),
        )
    # On in dtconfig's defaults, and a config missing the key gets the same.
    enabled = bool(dtconfig.setting(config, "autopkg", "toolbox_currency_enabled"))
    records, releases_note = compare_tools(
        state,
        os.path.join(support_dir, RELEASES_CACHE_NAME) if support_dir else "",
        config.get("retry", {}),
        runner,
        enabled,
    )
    removal = {os.path.realpath(path) for path in removal_paths}
    for record in records:
        record["unused"] = os.path.realpath(record["path"]) in removal
    publish(support_dir, state, records, enabled)
    details = describe(state, records, releases_note, enabled)
    behind = [
        record
        for record in records
        if record["currency"] == CURRENCY_BEHIND and not record["unused"]
    ]
    failures: List[dtcommon.LightFailure] = []
    if behind:
        failures.append(
            dtcommon.failure(
                "toolbox_tools_behind",
                "{} behind their Toolbox channel: {}".format(
                    dtcommon.counted(len(behind), "JetBrains tool"),
                    ", ".join(
                        "{} {} < {}".format(
                            record["name"], record["installed_version"], record["latest_version"]
                        )
                        for record in behind
                    ),
                ),
                category=CATEGORY,
                count=len(behind),
            )
        )
    counts = {value: 0 for value in (CURRENCY_BEHIND, CURRENCY_CURRENT, CURRENCY_UNKNOWN)}
    for record in records:
        if record["currency"] in counts:
            counts[record["currency"]] += 1
    note = "{}: {} behind, {} current, {} unknown; {}".format(
        dtcommon.counted(len(records), "tool"),
        counts[CURRENCY_BEHIND],
        counts[CURRENCY_CURRENT],
        counts[CURRENCY_UNKNOWN],
        releases_note,
    )
    return details, failures, note


def compare_tools(
    state: ToolboxState,
    cache_path: str,
    retry_policy: Dict[str, Any],
    runner: Runner,
    enabled: bool,
) -> Tuple[List[ToolboxRecord], str]:
    """One record per tool on disk, and a note on where the release figures came from."""
    records: List[ToolboxRecord] = []
    # Which codes each feed type has to answer for. An EAP channel also offers releases, so its
    # code is asked of both, and it is compared against whichever is newer.
    wanted: Dict[str, Set[str]] = {}
    for tool in state["tools"]:
        if not os.path.isdir(tool["path"]):
            dtcommon.log(
                "jetbrains: {} lists {} at {}, which is not on disk".format(
                    STATE_FILENAME, tool["tool_id"] or tool["name"], tool["path"]
                )
            )
            continue
        version, build, source = installed_version(tool)
        record: ToolboxRecord = {
            "tool_id": tool["tool_id"],
            "name": tool["name"],
            "path": tool["path"],
            "feed_code": FEED_CODES.get(tool["tool_id"].lower(), ""),
            "channel_type": "",
            "installed_version": version,
            "installed_build": build,
            "version_source": source,
            "latest_version": "",
            "latest_build": "",
            "latest_date": "",
            "currency": CURRENCY_UNKNOWN if enabled else CURRENCY_NOT_ASKED,
            "reason": "" if enabled else "not compared: AutopkgToolboxCurrency is off",
            "unused": False,
        }
        records.append(record)
        if not enabled:
            continue
        feed_type, channel_reason = channel_type(state, tool["channel_id"])
        record["channel_type"] = feed_type
        if not record["feed_code"]:
            record["reason"] = "no feed code is known for toolId {!r}".format(tool["tool_id"])
        elif not feed_type:
            record["reason"] = channel_reason
        elif not version:
            record["reason"] = "installed version unreadable in Info.plist and state.json"
        else:
            for asked_type in sorted({feed_type, FEED_TYPE_RELEASE}):
                wanted.setdefault(asked_type, set()).add(record["feed_code"])
    if not wanted:
        return records, "no release asked"
    releases, errors, releases_note = latest_releases(wanted, cache_path, retry_policy, runner)
    for record in records:
        if record["reason"] or record["currency"] == CURRENCY_NOT_ASKED:
            continue
        # The channel's own figure is required: an EAP tool compared with the release alone would
        # read current while a newer EAP waits. The release only ever adds a newer candidate.
        own = releases.get(release_key(record["channel_type"], record["feed_code"]))
        if own is None:
            failed = errors.get(record["channel_type"], "")
            record["reason"] = (
                "release feed unavailable: {}".format(failed)
                if failed
                else (
                    "the feed lists no {} release for {}".format(
                        record["channel_type"], record["feed_code"]
                    )
                )
            )
            continue
        released = releases.get(release_key(FEED_TYPE_RELEASE, record["feed_code"]))
        newest = newest_release([own] + ([released] if released else [])) or own
        record["latest_version"] = str(newest.get("version", ""))
        record["latest_build"] = str(newest.get("build", ""))
        record["latest_date"] = str(newest.get("date", ""))
        record["currency"] = currency_of(
            record["installed_version"],
            record["installed_build"],
            record["latest_version"],
            record["latest_build"],
        )
    return records, releases_note


def installed_version(tool: ToolboxTool) -> Tuple[str, str, str]:
    """(version, build, source). The bundle first; state.json records what Toolbox installed."""
    version, build = read_bundle_versions(tool["path"])
    if version:
        return version, build, VERSION_FROM_BUNDLE
    if tool["display_version"]:
        return tool["display_version"], tool["build_number"], VERSION_FROM_STATE
    return "", "", ""


def read_bundle_versions(app_path: str) -> Tuple[str, str]:
    """(CFBundleShortVersionString, the build in CFBundleVersion), or ("", "") when unreadable.

    CFBundleVersion has the product code ahead of the build - `PY-262.10968.92` - and the
    feed's `build` is the part after it.
    """
    info_plist = os.path.join(app_path, "Contents", "Info.plist")
    try:
        with open(info_plist, "rb") as handle:
            contents = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return "", ""
    if not isinstance(contents, dict):
        return "", ""
    bundle_build = str(contents.get("CFBundleVersion") or "")
    return str(contents.get("CFBundleShortVersionString") or ""), bundle_build.rsplit("-", 1)[-1]


def channel_type(state: ToolboxState, channel_id: str) -> Tuple[str, str]:
    """(the feed type for this channel's quality, why it is unknown when it is empty)."""
    if not channel_id or os.path.basename(channel_id) != channel_id:
        return "", "state.json names no usable channel"
    channel_path = os.path.join(state["root"], CHANNELS_DIRNAME, channel_id + ".json")
    document, error = read_json_document(channel_path)
    if document is None:
        return "", error or "no channel file {}".format(os.path.basename(channel_path))
    quality: Any = document
    for key in ("channel", "updateFilter", "quality_filter", "name"):
        quality = quality.get(key) if isinstance(quality, dict) else None
    feed_type = FEED_TYPES.get(str(quality or ""), "")
    if not feed_type:
        return "", "channel quality {!r} has no feed type".format(quality)
    return feed_type, ""


def release_key(feed_type: str, code: str) -> str:
    return "{}:{}".format(feed_type, code)


def latest_releases(
    wanted: Dict[str, Set[str]], cache_path: str, retry_policy: Dict[str, Any], runner: Runner
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, str], str]:
    """("type:code" -> release, feed type -> error, note). One request per type, for misses only.

    Successes only are cached, for the reason the store cache gives: a remembered miss would hide
    a product for a whole TTL the moment the feed started listing it.
    """
    cached = read_release_cache(cache_path) if cache_path else {}
    # The cached releases still wanted, so a product no longer installed is pruned on write.
    kept = {
        release_key(feed_type, code): cached[release_key(feed_type, code)]
        for feed_type, codes in wanted.items()
        for code in codes
        if release_key(feed_type, code) in cached
    }
    total = sum(len(codes) for codes in wanted.values())
    from_cache = len(kept)
    errors: Dict[str, str] = {}
    asked: List[str] = []
    fetched_epoch = int(time.time())
    for feed_type in sorted(wanted):
        missing = sorted(
            code for code in wanted[feed_type] if release_key(feed_type, code) not in kept
        )
        if not missing:
            continue
        asked.append(feed_type)
        payload, error = fetch_releases(missing, feed_type, retry_policy, runner)
        if error or payload is None:
            errors[feed_type] = error or "the feed returned nothing"
            continue
        for code in missing:
            newest = newest_release(
                [entry for entry in payload.get(code) or [] if isinstance(entry, dict)]
            )
            if newest is not None and newest.get("version"):
                kept[release_key(feed_type, code)] = {
                    "version": str(newest["version"]),
                    "build": str(newest.get("build") or ""),
                    "date": str(newest.get("date") or ""),
                    "fetched_epoch": fetched_epoch,
                }
    if cache_path and len(errors) < len(asked):
        write_error = artifacts.write_json_atomically(
            cache_path,
            {
                "schema": RELEASES_CACHE_SCHEMA,
                "written_utc": dtcommon.utc_stamp(),
                "releases": kept,
            },
        )
        if write_error:
            # The next run asks again. Wasteful, never wrong.
            dtcommon.log("jetbrains: releases not cached: " + write_error)
    note = "{}/{} {} from cache, {}{}".format(
        from_cache,
        total,
        dtcommon.plural_form(total, "release"),
        dtcommon.counted(len(asked), "feed request"),
        "; failed: " + ", ".join(sorted(errors)) if errors else "",
    )
    return kept, errors, note


def read_release_cache(cache_path: str) -> Dict[str, Dict[str, Any]]:
    """ "type:code" -> release, keeping only entries inside the window. Per-entry stamps, so a
    hit keeps its own age rather than being restamped on every read."""
    document, error = artifacts.load(cache_path, RELEASES_CACHE_SCHEMA)
    if error:
        if not error.startswith("no artifact"):
            dtcommon.log("jetbrains: release cache ignored: " + error)
        return {}
    stored = document.get("releases")
    if not isinstance(stored, dict):
        return {}
    now = int(time.time())
    fresh: Dict[str, Dict[str, Any]] = {}
    for key, release in stored.items():
        if not isinstance(release, dict) or not release.get("version"):
            continue
        fetched = release.get("fetched_epoch")
        if not isinstance(fetched, int) or now - fetched > RELEASES_TTL_SECONDS:
            continue
        fresh[str(key)] = release
    return fresh


def fetch_releases(
    codes: List[str], feed_type: str, retry_policy: Dict[str, Any], runner: Runner
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """One feed request for every code, retried and backed off like the store lookup."""
    argv = release_feed_argv(codes, feed_type)

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        exit_code, stdout, stderr = runner(argv, checks_apple.FEED_TIMEOUT)
        if exit_code != 0:
            return None, "curl {} for {}: {}".format(exit_code, argv[-1], stderr.strip()[:120])
        try:
            payload = json.loads(stdout)
        except ValueError as decode_error:
            return None, "{} was not valid JSON: {}".format(argv[-1], decode_error)
        if not isinstance(payload, dict):
            return None, "{} returned {}, not an object".format(argv[-1], type(payload).__name__)
        return payload, None

    return dtcommon.retry_with_backoff("jetbrains-releases-" + feed_type, attempt, retry_policy)


def release_feed_argv(codes: List[str], feed_type: str) -> List[str]:
    """curl, for the system proxy and trust store, as the store lookup does."""
    url = "{}?code={}&latest=true&type={}".format(FEED_URL, ",".join(sorted(codes)), feed_type)
    return [checks_apple.CURL, "-q", "-sfL", "--max-time", "30", url]


def newest_release(releases: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The newest by version then build, rather than trusting the feed's order."""
    newest: Optional[Dict[str, Any]] = None
    for release in releases:
        if not release.get("version"):
            continue
        if newest is None or is_behind(
            str(newest.get("version", "")),
            str(newest.get("build", "")),
            str(release.get("version", "")),
            str(release.get("build", "")),
        ):
            newest = release
    return newest


def is_behind(version: str, build: str, latest_version: str, latest_build: str) -> bool:
    """Whether (version, build) is older than the latest. Unknown on either side is not behind."""
    if dtcommon.version_is_below(version, latest_version):
        return True
    if dtcommon.version_is_below(latest_version, version):
        return False
    # Same marketing version: an EAP or a respin moves only the build.
    return dtcommon.version_is_below(build, latest_build)


def currency_of(version: str, build: str, latest_version: str, latest_build: str) -> str:
    if not version or not latest_version:
        return CURRENCY_UNKNOWN
    if is_behind(version, build, latest_version, latest_build):
        return CURRENCY_BEHIND
    return CURRENCY_CURRENT


def publish(
    support_dir: str, state: ToolboxState, records: List[ToolboxRecord], enabled: bool
) -> None:
    """The per-tool comparison, for the resolver, which reads artifacts and never prose."""
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {
            "toolbox": {
                "state": state["state"],
                "note": state["note"],
                "app_version": state["app_version"],
                "currency_enabled": enabled,
            },
            "tools": records,
        },
        "jetbrains toolbox records not published",
    )


def describe(
    state: ToolboxState, records: List[ToolboxRecord], releases_note: str, enabled: bool
) -> List[str]:
    if state["state"] == STATE_ABSENT:
        return ["JetBrains Toolbox: not installed ({})".format(state["note"])]
    lines = [
        "JetBrains Toolbox {}: {} in state.json, {} on disk; {}".format(
            state["app_version"] or "(version unknown)",
            dtcommon.counted(len(state["tools"]), "tool"),
            len(records),
            releases_note if enabled else "currency off (AutopkgToolboxCurrency)",
        )
    ]
    for record in records:
        shown = "{} {}".format(record["name"], record["installed_version"] or "?")
        if record["version_source"] == VERSION_FROM_STATE:
            shown += " (from state.json: Info.plist unreadable)"
        if record["currency"] == CURRENCY_BEHIND:
            lines.append(
                "  OUTDATED {} < {} ({} channel, released {}){}".format(
                    shown,
                    record["latest_version"],
                    record["channel_type"],
                    record["latest_date"],
                    "; set aside as unused" if record["unused"] else "",
                )
            )
        elif record["currency"] == CURRENCY_CURRENT:
            lines.append(
                "  {}: current ({} {})".format(
                    shown, record["channel_type"], record["latest_version"]
                )
            )
        elif record["currency"] == CURRENCY_UNKNOWN:
            lines.append("  unknown {} ({})".format(shown, record["reason"]))
    return lines


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def by_name(record: Dict[str, Any]) -> str:
    """Sort key, so rows and confirmations list tools in the same order every run."""
    return str(record.get("name", ""))


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """Tools behind their channel, which block, and tools that could not be compared, which do
    not. `records` is a re-check's fresh reading; absent, the light's artifact is read."""
    if records is None:
        records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "tools")
    artifacts.unhandled(
        "jetbrains toolbox currency",
        [str(record.get("currency", "")) for record in records],
        CURRENCY_REPORTED + CURRENCY_QUIET,
    )
    ordered = sorted(records, key=by_name)
    # Unused ones are already rows under unused-apps, whose remedy is removal rather than update.
    behind = [
        record
        for record in ordered
        if record.get("currency") == CURRENCY_BEHIND and not record.get("unused")
    ]
    unknown = [record for record in ordered if record.get("currency") == CURRENCY_UNKNOWN]
    found: List[Resolution] = []
    if behind:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_READ_OUTPUT,
                blocks_light=True,
                key="jetbrains-toolbox.behind",
                detail=(
                    "Toolbox installed these and updates them; the newer release is the one "
                    "JetBrains' feed lists for the channel each follows. "
                    + ", ".join(
                        "{} {} < {} ({}, released {})".format(
                            record.get("name"),
                            record.get("installed_version"),
                            record.get("latest_version"),
                            record.get("channel_type"),
                            record.get("latest_date") or "on an unlisted date",
                        )
                        for record in behind
                    )
                ),
                count=len(behind),
                items=[
                    item(
                        "{} {} -> {}".format(
                            record.get("name"),
                            record.get("installed_version"),
                            record.get("latest_version"),
                        ),
                        str(record.get("path", "")),
                    )
                    for record in behind
                ],
                command=shell_command("open -a", shell_argument(TOOLBOX_APP_NAME)),
                command_note=(
                    "Opens Toolbox, which offers the update. macOS has no supported headless "
                    "update: JetBrains' tb-cli is a work-in-progress JAR documenting only "
                    "`install`. Toolbox's own automatic updates close this without a click; "
                    "re-check after."
                ),
            )
        )
    if unknown:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="jetbrains-toolbox.not-compared",
                detail=(
                    "Unknown is not current: nothing established these are at their channel's "
                    "newest release. Each names what was missing."
                ),
                count=len(unknown),
                items=[
                    item(
                        "{} {} ({})".format(
                            record.get("name"),
                            record.get("installed_version") or "?",
                            record.get("reason"),
                        ),
                        str(record.get("path", "")),
                    )
                    for record in unknown
                ],
                command="",
                command_note="Nothing to run: an unmapped toolId or channel needs code, a feed "
                "outage passes, and an unreadable bundle is worth a look in Finder.",
            )
        )
    return found


def verifications(status_path: str) -> List[Verification]:
    """Tools at their channel's newest release, and, with currency off, tools only delivered."""
    records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "tools")
    ordered = sorted(records, key=by_name)
    groups = (
        (
            CURRENCY_CURRENT,
            "JetBrains tool",
            "{} at their channel's newest release",
            "Read from each bundle's Info.plist and compared with the newest release JetBrains' "
            "feed lists for the channel Toolbox follows, so the version is verified, not assumed.",
        ),
        (
            CURRENCY_NOT_ASKED,
            "app",
            "{} JetBrains Toolbox installs",
            "Delivery is the claim, not currency: AutopkgToolboxCurrency is off, so Toolbox is the "
            "update channel and no version was compared.",
        ),
    )
    found: List[Verification] = []
    for currency, noun, title, detail in groups:
        matching = [record for record in ordered if record.get("currency") == currency]
        if not matching:
            continue
        found.append(
            {
                "category": CATEGORY,
                "title": title.format(dtcommon.counted(len(matching), noun)),
                "count": len(matching),
                "detail": detail,
                "items": [
                    item(
                        "{} {}".format(record.get("name"), record.get("installed_version")).strip(),
                        str(record.get("path", "")),
                    )
                    for record in matching
                ],
            }
        )
    return found


def examined(status_path: str) -> bool:
    """Whether the last light run looked: an artifact written from a state.json it could use."""
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return False
    toolbox = document.get("toolbox")
    return isinstance(toolbox, dict) and toolbox.get("state") in (STATE_READ, STATE_ABSENT)


def rechecked(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of every bundle, behind paths kept because they could not be
    read, why nothing could be verified).

    Offline: the bundle is what Toolbox changes, and the latest figure is the one the light
    measured. A bundle that is gone was uninstalled, which closes its row. One that is there and
    will not read is not measured, so a behind tool stays behind and is named, and the caller
    answers unknown when nothing else was measured open.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    toolbox = document.get("toolbox")
    if not isinstance(toolbox, dict) or toolbox.get("state") == STATE_UNREADABLE:
        return [], {}, "the last light run could not read Toolbox's state.json"
    refreshed: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in [entry for entry in document.get("tools") or [] if isinstance(entry, dict)]:
        path = str(record.get("path", ""))
        if not path or not os.path.lexists(path):
            continue
        version, build = read_bundle_versions(path)
        if not version:
            if record.get("currency") == CURRENCY_BEHIND:
                unmeasured[path] = "Info.plist unreadable"
            if record.get("currency") in (CURRENCY_BEHIND, CURRENCY_NOT_ASKED):
                refreshed.append(record)
            else:
                refreshed.append(
                    dict(record, currency=CURRENCY_UNKNOWN, reason="Info.plist unreadable")
                )
            continue
        fresh = dict(
            record,
            installed_version=version,
            installed_build=build,
            version_source=VERSION_FROM_BUNDLE,
        )
        if record.get("currency") != CURRENCY_NOT_ASKED and record.get("latest_version"):
            fresh["currency"] = currency_of(
                version,
                build,
                str(record.get("latest_version", "")),
                str(record.get("latest_build", "")),
            )
            fresh["reason"] = ""
        refreshed.append(fresh)
    return resolve(status_path, refreshed), unmeasured, ""
