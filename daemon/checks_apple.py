"""Light 1: is the OS, plus everything Apple ships through its own channels, current?

Four independent signals, all of which must be clean for the light to pass:
  * SOFA (via the macadmins osquery extension) - the running ProductVersion is the newest
    release on its train and has zero unpatched CVEs.
  * XProtect config + payload versions, local plists against the SOFA feed.
  * `softwareupdate --list` - anything Apple is offering, which is where Safari and the
    system-delivered updates surface. What it offered is published to apple-updates.json, so
    the window's row names each update without reading this light's details.
  * Mac App Store apps - every bundle containing a _MASReceipt, its adam ID read from Spotlight
    metadata, plus every iPhone or iPad app the store wrapped, its adam ID read from the
    wrapper's iTunesMetadata.plist; both shipping versions come from one batched iTunes lookup.
    `softwareupdate` does not report App Store updates at all, so without this the light was
    blind to them. Behind a release the App Store may not offer yet - one published inside
    MacAppStoreGraceDays, or one needing a newer macOS - is reported and blocks nothing, unless
    the App Store's own update table lists it as pending, which blocks.

Every network-touching step goes through dtcommon.retry_with_backoff, so a blip is retried and
a real outage resigns itself to failing the light with the reason attached.

Both network-fetched documents are cached in the support directory, because everything this
light reads sits in the widest convergence window (decision 36) and neither feed rewards
polling. The SOFA feed revalidates with `If-None-Match`, so past its TTL a run costs a header
exchange rather than ~283KB of body; SOFA asks its consumers to behave that way. The store
version map is TTL-cached per adam ID, and only ever caches a *resolved* version - see
lookup_store_versions for why remembering a miss would be a correctness bug rather than a
stale number.
"""

import csv
import datetime
import io
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from typing import Any, Callable, Dict, List, Optional, Tuple, TypedDict

import artifacts
import child_usage
import dependencies
import dtcommon
import dtconfig
import footprint
import osquery_client
import text_keys

LIGHT_KEY = "apple"
LIGHT_LABEL = "Apple / OS updates"
# Decision 36: Apple, its store and SOFA-syndicated data all sit in the widest convergence
# window - the slowest-churning data the daemon tracks - so one TTL serves every cache here.
# Named for the window rather than for a file, so re-thinking churn moves a single number.
WIDEST_CONVERGENCE_WINDOW_SECONDS = 12 * 60 * 60
# Sidecar shape taken wholesale from recipe_index.py: freshness is read from facts recorded on a
# successful fetch, never from the cache file's mtime, which records when bytes were last
# written rather than when the data was last known good. A restore, an os.replace() or a copy
# into the app bundle all re-date the file without re-verifying anything.
CACHE_META_SUFFIX = ".meta.json"
# How long a machine may sit behind Apple's published XProtect data before that reads as
# delivery being stuck rather than pending. Apple pushes config data in the background with no
# supported way to pull one, so a few hours behind is every Mac shortly after a release;
# weeks behind is a setting somebody turned off or a profile suppressing it.
CONFIG_DATA_GRACE_DAYS_DEFAULT = 7
# When this Mac was first seen behind each XProtect block, so the grace runs from the later of
# Apple's release and that moment: a Mac installed today from an older IPSW cannot have had a
# week of stuck delivery, whatever the feed's date (decision *XProtect's delivery grace runs
# from when this Mac was first seen behind*).
XPROTECT_FIRST_BEHIND_NAME = "xprotect-first-behind.json"
XPROTECT_FIRST_BEHIND_SCHEMA = 1
# Apple's own command for fetching XProtect now, present since macOS 15. It must run as root
# ("Command needs to be ran as root"); `xprotect help update` documents only `--prerelease`.
XPROTECT_TOOL = "/usr/bin/xprotect"
XPROTECT_UPDATE_COMMAND = "sudo xprotect update"
# The oldest a cached SOFA feed may be and still answer after a failed fetch (decision *A cached
# SOFA feed answers a failed fetch for 3 days, and the Apple light's summary says so*). Older, the
# comparison it would answer is refused as unknown: a month-old feed names no XProtect release
# from that month, so the Mac reads as current against it.
STALE_FEED_LIMIT_SECONDS = 3 * 24 * 60 * 60
# How a cache state from `fetch_sofa_feed` begins when a refetch failed and the cached body
# answered, which the light's summary names.
UNVERIFIED_CACHE = "unverified cache, "
CACHE_META_SCHEMA = 1
# The shape of the App Store record cache written beside it.
STORE_RECORDS_SCHEMA = 1
# osqueryi registers extension tables asynchronously and its one-shot --json mode fires the
# query before that lands, so we drive it over stdin and pause between writes instead.
EXTENSION_REGISTER_SECONDS = 8.0
OSQUERY_SESSION_TIMEOUT = 90
RESULT_MARKER = "__downtimer_section__"
# Waited on before querying: their presence is what "the extension loaded" means.
SOFA_TABLES = ("sofa_security_release_info", "sofa_unpatched_cves")
# The sofa tables raise rather than return zero rows when the feed has no entry for a build.
# That is an answer, not an outage, so it must not be retried or treated as a failure.
EXPECTED_EMPTY_MARKERS = ("no security release info found", "no data found for os version")
CURL = "/usr/bin/curl"
FEED_TIMEOUT = 45
SOFA_CACHE_NAME = "sofa-macos-feed.json"
# The beta feed is published on the site host, not the sofafeed bucket: the bucket 403s any key
# outside its released set, so sofafeed.macadmins.io/resources/... is Access Denied.
BETA_FEED_URL = "https://sofa.macadmins.io/resources/apple_beta_feed.json"
BETA_PLATFORM = "macOS"
BETA_CACHE_NAME = "sofa-beta-feed.json"
BETA_DETAIL_PREFIX = "Beta feed: "
BETA_CACHED_CAVEAT = "build compared with a cached SOFA beta feed"
XPROTECT_CONFIG_PLIST = (
    "/Library/Apple/System/Library/CoreServices/XProtect.bundle/Contents/Info.plist"
)
XPROTECT_PAYLOAD_PLIST = (
    "/Library/Apple/System/Library/CoreServices/XProtect.app/Contents/Info.plist"
)
SOFTWAREUPDATE = "/usr/sbin/softwareupdate"
SOFTWAREUPDATE_TIMEOUT = 300
NO_UPDATES_PHRASE = "no new software available"
# `softwareupdate --list` has no machine-readable form - no --json, no -plist - so the set of
# updates offered is read from its prose, here. Each update is a `* Label: <label>` line
# (recommended) or a `- Label: <label>` line (offered, not recommended), then one indented
# `Title: ..., Version: ..., Action: ...` line. A `-` line is still a record: it installs the
# same way, so it is counted, published and blocks (decision: an update Software Update offers
# beyond SOFA's newest release fails light 1, which covers the `-` case too).
OFFERED_UPDATE_LINE = re.compile(r"^\s*([*-])\s+(\S.*)$")
LISTED_AS = {"*": "recommended", "-": "not recommended"}
# The split is on a comma followed by the next `Key: `, so a comma inside a title does not cut it.
UPDATE_ATTRIBUTE_SEPARATOR = re.compile(r",\s*(?=[A-Z][A-Za-z ]*: )")
# The attribute names a record keeps, and the key each is kept under. `Size` is read past on
# purpose: nothing decides on it, and the window does not show it.
UPDATE_ATTRIBUTES = {
    "Title": "title",
    "Version": "version",
    "Action": "action",
    "Recommended": "recommended",
}
# The machine-facing half: softwareupdated writes what its last completed scan recommended as
# `RecommendedUpdates` (`Display Name`, `Display Version`, `Identifier`, `Product Key`), and
# stamps the scan in the date keys. Only recommended (`*`) updates are listed there, so the
# prose still decides *what* is offered; the plist supplies the title and version where it
# names the same update, and is used only when its date says it describes this scan.
SOFTWAREUPDATE_PREFERENCES = "/Library/Preferences/com.apple.SoftwareUpdate.plist"
PREFERENCES_SCAN_DATE_KEYS = ("LastSuccessfulDate", "LastFullSuccessfulDate")
# A Command Line Tools offer is an update decision 54 fails the light for only while the tools
# are installed, older than the offer and not being installed. `xcode-select --install` creates
# the marker for as long as its install runs, and softwareupdate lists the tools because of it, so
# a scan on a new Mac in the middle of Setup's first step saw `Command Line Tools for Xcode
# 27.3-27.3` offered and failed the square for the install the person had just started (a VM,
# 2026-12-27). The receipt is the installed package's, its `PackageVersion` the tools' version.
CLT_LABEL_PREFIX = "Command Line Tools"
CLT_INSTALL_MARKER = "/tmp/.com.apple.dt.CommandLineTools.installondemand.in-progress"
CLT_RECEIPT = "/Library/Apple/System/Library/Receipts/com.apple.pkg.CLTools_Executables.plist"
OFFERED_UPDATES_NAME = "apple-updates.json"
OFFERED_UPDATES_SCHEMA = 1
MDLS = "/usr/bin/mdls"
MAS_RECEIPT_RELATIVE_PATH = "Contents/_MASReceipt"
# An iPhone or iPad app installed on Apple silicon has no _MASReceipt and no Contents/: the store
# wraps the real bundle and records what it installed beside it. `WrappedBundle` is the symlink
# macOS writes to the inner .app, whose name need not match the outer one.
WRAPPED_METADATA_RELATIVE_PATH = "Wrapper/iTunesMetadata.plist"
WRAPPED_INFO_PLIST_RELATIVE_PATH = "WrappedBundle/Info.plist"
# `version_source` in a store record: which file the installed version was read from.
VERSION_FROM_BUNDLE = "Info.plist"
VERSION_FROM_STORE_METADATA = "iTunesMetadata.plist"
ADAM_ID_ATTRIBUTE = "kMDItemAppStoreAdamID"
ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"
# The lookup endpoint accepts many comma-joined ids; keep batches small enough that one
# unlucky id cannot take a whole fleet's worth of apps down with it.
ITUNES_BATCH_SIZE = 20
STORE_VERSION_CACHE_NAME = "mac-app-store-versions.json"
STORE_RECORDS_NAME = "mac-app-store.json"
# A lookup result's `kind` for a Mac-only listing, the one listing whose `minimumOsVersion` is a
# macOS version. A universal listing is `software` - iWork, Vinegar, and every wrapped iPhone or
# iPad app - and has one minimum for the whole listing: Nihongo's reads 18.6 on a Mac running
# 27.0.1, an iOS figure. Comparing that with this Mac's version compares two operating systems.
MAC_ONLY_LISTING_KIND = "mac-software"
# `store_hold` in a store record: why an app behind the store blocks nothing. Empty means it
# blocks. The light decides and records it, and the window reads the record rather than deciding
# again, so a report built minutes later by another light cannot disagree with this one.
HOLD_RELEASED_RECENTLY = "released_recently"
HOLD_NEEDS_NEWER_MACOS = "needs_newer_macos"
# The two holds for an Apple Creator Studio app, the one family where the lookup is known not to
# speak for this install. Keynote, Numbers and Pages Creator Studio 15.4 were listed at 15.4.2
# from 2026-10-23, and for twelve days every App Store check logged `Received 0 server app
# update(s)` for them: the public listing and the update this account is offered differ. For
# these the App Store's own update table decides: a pending row blocks, no row means not offered.
HOLD_NOT_OFFERED = "not_offered"
HOLD_OFFER_UNCONFIRMED = "offer_unconfirmed"
# How a Creator Studio edition is recognized: Apple's, and named so. Measured on all three
# installed here - `com.apple.Keynote`, display name "Keynote Creator Studio", where the classic
# app is `com.apple.iWork.Keynote` named "Keynote". The pro apps' editions have new bundle ids
# too (`com.apple.FinalCutApp`, `com.apple.CompressorApp`), but their display names are unverified.
CREATOR_STUDIO_SUFFIX = " Creator Studio"
APPLE_BUNDLE_PREFIX = "com.apple."
# The App Store's update table. Undocumented, so its schema version is pinned: any other reads as
# unconfirmed, never as "no updates". An offered update is merged in as a row before it is
# installed - Nihongo's on 2026-11-02, `Merged 1 app updates into database`, row stamped at the
# same second - and keeps the row, with `install_date` set, once installed.
APP_STORE_DATABASE = "~/Library/Caches/com.apple.appstoreagent/storeSystem.db"
APP_STORE_UPDATES_SCHEMA = ("app_updates", 27000)
# `store_offer_note` on a record the table decided blocks, ahead of the release window.
STORE_OFFERED_NOTE = "the App Store's Updates list offers it"
# Installed CFBundleIdentifier -> the identifier the storefront lists the app under. Observed,
# not derived: see store_bundle_identifier for why neither the receipt nor the installed id
# reaches the listing for these three.
STORE_BUNDLE_ALIASES = {
    "com.apple.iWork.Numbers": "com.apple.Numbers",
    "com.apple.iWork.Pages": "com.apple.Pages",
    "com.apple.iWork.Keynote": "com.apple.Keynote",
}


class FeedResponse(TypedDict):
    """One conditional GET of a feed: 200 has a body, 304 has only the confirmation."""

    status: int
    body: str
    feed: Dict[str, Any]
    etag: str


class StoreListing(TypedDict):
    """What the storefront says about one app: its version, and what decides if it is offered.

    `released_utc` is the result's `currentVersionReleaseDate`, `minimum_os` its
    `minimumOsVersion`, `kind` its `kind`. Each is empty when Apple did not say, and in a cache
    entry written before they were recorded; empty `released_utc` is a release of unknown age.
    """

    version: str
    released_utc: str
    minimum_os: str
    kind: str


# (label, work), where work returns (details, failures, stage note). The four signals ask
# unrelated questions of unrelated sources - osquery, a feed on disk, softwareupdate, the
# storefront - and no two of them write the same file, so they run concurrently and are merged
# afterwards in the fixed order they are appended in. softwareupdate *reads* the SOFA body the
# xprotect signal may be replacing; the replace is atomic, so it reads the old body or the new.
# Each signal returns (details, failures, its stage note, caveats for the summary).
Signal = Tuple[str, Callable[[], Tuple[List[str], List[dtcommon.LightFailure], str, List[str]]]]


class SignalOutcome(TypedDict):
    """One signal's result plus what it cost, returned from the worker thread that ran it."""

    label: str
    details: List[str]
    failures: List[dtcommon.LightFailure]
    note: str
    # What the summary has to say about evidence the signal used and could not verify (rule 2).
    caveats: List[str]
    seconds: float


def check_apple(config: Dict[str, Any]) -> dtcommon.Light:
    """Entry point called from main(); every sub-signal contributes to details either way."""
    apple_config = config.get("apple", {})
    retry_policy = config.get("retry", {})
    cache_dir = support_directory(config)
    mark = dtcommon.stage_mark()
    details, failures = dependencies.verify_for_light(LIGHT_KEY, config)
    # Degraded mode drops a missing tool's reason and keeps its gap; full mode keeps both. Either
    # way SOFA cannot be asked, and the other three signals still run.
    failures, coverage, mode_line = dependencies.degrade_for_light(LIGHT_KEY, config, failures)
    mark = dtcommon.log_stage("apple: dependencies", mark)

    local = dtcommon.sw_vers()
    product_version = local.get("ProductVersion", "")
    details.append("Running macOS {} ({})".format(product_version, local.get("BuildVersion", "")))

    feed_url = str(apple_config.get("sofa_feed_url", ""))
    # Read before the fan-out starts: `failures` is extended with the signals' own findings as
    # they are merged, and a closure consulting it later would be answering a different question.
    dependencies_unsatisfied = bool(failures)
    # Names rather than a flag: the detail says which tool would let SOFA be asked. Only the
    # non-blocking gaps, which only degraded mode has: in full mode the reason above stops SOFA.
    missing_tools = [gap["tool"] for gap in coverage if not gap["blocks"]]

    def sofa_signal() -> Tuple[List[str], List[dtcommon.LightFailure], str, List[str]]:
        if dependencies_unsatisfied:
            # Without osqueryi or the extension there is no point attempting the sofa queries.
            # Returning rather than being left out keeps the detail in its usual place and keeps
            # the signal named in the stage line: an absent line cannot say whether a stage was
            # skipped or was instant.
            return ["SOFA: skipped, dependencies unsatisfied"], [], "skipped", []
        if missing_tools:
            # Degraded: nothing failed, and nothing was compared. Said as not checked, never as
            # current - the release and CVE verdict is exactly what this signal exists for.
            return (
                [
                    "SOFA: not checked, {} missing: this macOS was not compared with SOFA's "
                    "newest release, its unpatched CVEs or the beta feed".format(
                        ", ".join(missing_tools)
                    )
                ],
                [],
                "not checked, {} missing".format(", ".join(missing_tools)),
                [],
            )
        sofa_details, sofa_failures = evaluate_sofa_light(
            product_version,
            local.get("BuildVersion", ""),
            feed_url,
            str(apple_config.get("beta_feed_url", BETA_FEED_URL)),
            cache_dir,
            retry_policy,
            config,
        )
        # A list comprehension of the beta track's caveat lines, which name a cached feed.
        caveats = [
            line[len(BETA_DETAIL_PREFIX) :]
            for line in sofa_details
            if line.startswith(BETA_DETAIL_PREFIX + BETA_CACHED_CAVEAT)
        ]
        return sofa_details, sofa_failures, "", caveats

    def xprotect_signal() -> Tuple[List[str], List[dtcommon.LightFailure], str, List[str]]:
        xprotect_details, xprotect_failures, feed_state = check_xprotect(
            feed_url,
            cache_dir,
            retry_policy,
            int(apple_config.get("config_data_grace_days", CONFIG_DATA_GRACE_DAYS_DEFAULT)),
        )
        caveats = []
        if feed_state.startswith(UNVERIFIED_CACHE):
            caveats.append(
                "XProtect compared with a cached SOFA feed ({}), as its refetch failed".format(
                    feed_state[len(UNVERIFIED_CACHE) :]
                )
            )
        return xprotect_details, xprotect_failures, "sofa feed " + feed_state, caveats

    def softwareupdate_signal() -> Tuple[List[str], List[dtcommon.LightFailure], str, List[str]]:
        if not apple_config.get("scan_softwareupdate", True):
            return (
                ["softwareupdate: scan disabled by preference"],
                [],
                "disabled by preference",
                [],
            )
        pending_details, pending_failures = check_softwareupdate(
            retry_policy, cache_dir, product_version, feed_url
        )
        return pending_details, pending_failures, "", []

    def store_signal() -> Tuple[List[str], List[dtcommon.LightFailure], str, List[str]]:
        mas_details, mas_failures, store_state = check_mac_app_store(
            config, cache_dir, product_version
        )
        detailed = dtcommon.counted(len(mas_details), "detail")
        return mas_details, mas_failures, "{}, {}".format(detailed, store_state), []

    signals: List[Signal] = [
        ("sofa", sofa_signal),
        ("xprotect", xprotect_signal),
        ("softwareupdate", softwareupdate_signal),
        ("mac app store", store_signal),
    ]
    costs: List[str] = []
    # Returned by each signal and gathered here, on the thread that builds the summary, pass or
    # fail, in the signals' fixed order.
    caveats: List[str] = []
    for outcome in dtcommon.in_parallel(run_signal, signals):
        details.extend(outcome["details"])
        failures.extend(outcome["failures"])
        caveats.extend(outcome["caveats"])
        costs.append(describe_signal(outcome))
    # One stage line for the whole overlapping group: its duration is the wall-clock span, and
    # every signal's own cost is spelled out inside it. Four separate stage lines would each have
    # claimed a share of a clock the others were spending too, and between them they would have
    # added up to visibly more than the light actually took.
    dtcommon.log_stage("apple: signals", mark, "; ".join(costs))
    # Last, so the signals keep their places; the mode says how a missing tool was treated.
    details.append(mode_line)

    # Only a non-blocking gap is added to the summary: a blocking one is already a reason in it.
    unseen = dtcommon.coverage_summary([gap for gap in coverage if not gap["blocks"]])
    # Joined after the gaps, so a summary with neither reads as it always has.
    unseen = "; ".join(part for part in [unseen] + caveats if part)
    if failures:
        light = dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            False,
            # Three at most in the summary; every one of them is listed in `failures`.
            "; ".join(part for part in (dtcommon.failure_summary(failures[:3]), unseen) if part),
            details,
            failures,
        )
    else:
        light = dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            True,
            # A pass that checked less, or against evidence it could not verify, says so in the
            # sentence the menu shows, not only in a key.
            "Apple software current as far as checked; " + unseen
            if unseen
            else "Apple software current",
            details,
        )
    light["coverage"] = coverage
    if caveats:
        # Kept apart from the summary, which a snooze rewrites from the reasons alone.
        light["caveat"] = "; ".join(caveats)
    return light


def support_directory(config: Dict[str, Any]) -> str:
    """Where cached artifacts belong: beside status.json, as the autopkg search index already is.

    Derived rather than configured, so nothing new has to be plumbed through dtconfig to move a
    deployment's support directory. "." keeps a config with no status_path from writing to root.
    """
    status_path = os.path.expanduser(str(config.get("status_path", "")))
    return os.path.dirname(status_path) or "."


def run_signal(signal: Signal) -> SignalOutcome:
    """Run one signal and time it. Returns everything; accumulates nothing.

    Each signal owns its own lists and its own cache file, so nothing here is shared with the
    signals running alongside it and the merge back into the light happens on one thread.
    """
    label, work = signal
    started = dtcommon.stage_mark()
    details, failures, note, caveats = work()
    return {
        "label": label,
        "details": details,
        "failures": failures,
        "note": note,
        "caveats": caveats,
        "seconds": dtcommon.stage_mark() - started,
    }


def describe_signal(outcome: SignalOutcome) -> str:
    """`softwareupdate 4.5s`, plus whatever the signal wanted said about how it got its answer."""
    described = "{} {:.1f}s".format(outcome["label"], outcome["seconds"])
    if not outcome["note"]:
        return described
    return "{} ({})".format(described, outcome["note"])


def evaluate_sofa_light(
    product_version: str,
    build_version: str,
    feed_url: str,
    beta_feed_url: str,
    cache_dir: str,
    retry_policy: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[List[str], List[dtcommon.LightFailure]]:
    """Release feed first; a build the release feed has never heard of falls back to the betas."""
    sofa_rows, sofa_error = query_sofa(product_version, feed_url, retry_policy, config)
    if sofa_error:
        return ["SOFA: " + sofa_error], [dtcommon.failure("sofa_unreachable", sofa_error)]

    details, failures, had_release_data = evaluate_sofa(product_version, sofa_rows)
    if had_release_data:
        return details, failures

    beta_details, beta_failures = evaluate_beta_track(
        product_version, build_version, beta_feed_url, cache_dir, retry_policy
    )
    return details + beta_details, failures + beta_failures


def query_sofa(
    product_version: str,
    feed_url: str,
    retry_policy: Dict[str, Any],
    config: Dict[str, Any],
) -> Tuple[Dict[str, List[Dict[str, str]]], Optional[str]]:
    """Two sofa queries in one session: latest release on the train, unpatched CVE count."""
    train_major = product_version.split(".")[0]
    if not train_major:
        return {}, "could not determine OS major version from '{}'".format(product_version)
    train_version = "{}.0.0".format(train_major)

    statements = [
        (
            "releases",
            "select product_version, release_date, update_name, security_info "
            'from sofa_security_release_info where os_version="{}" and url="{}";'.format(
                train_version, feed_url
            ),
        ),
        (
            "unpatched",
            "select count(*) as unpatched from sofa_unpatched_cves "
            'where os_version="{}" and url="{}";'.format(product_version, feed_url),
        ),
    ]

    def attempt() -> Tuple[Optional[Dict[str, List[Dict[str, str]]]], Optional[str]]:
        # The extension fetches SOFA's feed inside osqueryi, where nothing counts its bytes.
        footprint.note_unmeasured("macadmins extension (SOFA tables)")
        return run_sofa_queries(statements, config)

    sections, error = dtcommon.retry_with_backoff("sofa-osquery", attempt, retry_policy)
    if error or sections is None:
        return {}, error or "sofa query returned nothing"
    return sections, None


def run_sofa_queries(
    statements: List[Tuple[str, str]], config: Dict[str, Any]
) -> Tuple[Optional[Dict[str, List[Dict[str, str]]]], Optional[str]]:
    """Prefer the vendored Thrift client; fall back to driving osqueryi over stdin.

    The client is better on every axis — it polls for table registration instead of sleeping a
    guessed interval, returns structured rows instead of sentinel-delimited CSV, and answers
    several queries from one spawn. The stdin path stays for checkouts or interpreters without
    the vendored bindings, so a dev run never hard-fails on a missing vendor directory.
    """
    osqueryi = dependencies.resolve_path("osqueryi", config)
    extension = dependencies.resolve_path("macadmins_extension", config)

    if osquery_client.available():
        session, open_error = osquery_client.open_session(osqueryi, [extension], SOFA_TABLES)
        if open_error is None and session is not None:
            try:
                sections: Dict[str, List[Dict[str, str]]] = {}
                for section_name, sql in statements:
                    rows, query_error = osquery_client.query(session, sql)
                    if query_error and is_expected_empty(query_error):
                        # The feed genuinely has no row for this build, which is a fact about
                        # the OS rather than a failure to query. Retrying cannot change it, and
                        # treating it as an error would skip the beta-feed fallback that exists
                        # precisely for pre-release builds.
                        sections[section_name] = []
                        continue
                    if query_error:
                        return None, "{}: {}".format(section_name, query_error)
                    sections[section_name] = rows
                return sections, None
            finally:
                osquery_client.close_session(session)
        dtcommon.log("osquery: client unavailable ({}); using stdin fallback".format(open_error))

    stdout, stdin_error = run_osquery_session_stdin(statements, config)
    if stdin_error or stdout is None:
        return None, stdin_error or "osqueryi returned nothing"
    return parse_sections(stdout), None


def run_osquery_session_stdin(
    statements: List[Tuple[str, str]], config: Dict[str, Any]
) -> Tuple[Optional[str], Optional[str]]:
    """Feed osqueryi over stdin, pausing after a warmup query so extension tables can register."""
    osqueryi = dependencies.resolve_path("osqueryi", config)
    extension = dependencies.resolve_path("macadmins_extension", config)
    argv = [osqueryi, "--extension", extension, "--extensions_timeout", "20"]
    try:
        # In a session of its own and recorded, so a timeout or a stop reaches the extensions
        # osqueryi forks as well as osqueryi.
        process = child_usage.spawn(argv, None, None, True, text=True, stderr_to_stdout=True)
    except child_usage.Stopping as stopping:
        return None, str(stopping)
    except OSError as os_error:
        return None, "could not launch osqueryi: {}".format(os_error)
    if process.stdin is None:
        child_usage.stop_and_reap(process)
        return None, "osqueryi stdin unavailable"

    script = io.StringIO()
    script.write(".mode csv\n")
    for section_name, statement in statements:
        script.write("select '{}{}' as section;\n".format(RESULT_MARKER, section_name))
        script.write(statement + "\n")

    try:
        # Warmup statement first, then block while the extension attaches, then the real work.
        process.stdin.write("select 1;\n")
        process.stdin.flush()
        # Woken by a stop within a poll: a plain sleep held Control-C for the whole pause. On a
        # stop, osqueryi is stopped and reaped and the batch is never sent.
        if child_usage.pause_unless_stopping(EXTENSION_REGISTER_SECONDS):
            child_usage.stop_and_reap(process)
            return None, osquery_client.QUERY_STOPPING_ERROR
        # The batch through communicate, under its timeout: a plain write of more than the pipe
        # holds blocked, with no bound, while osqueryi was not reading.
        stdout, _ = process.communicate(input=script.getvalue(), timeout=OSQUERY_SESSION_TIMEOUT)
    except subprocess.TimeoutExpired:
        child_usage.stop_and_reap(process)
        return None, "osqueryi session timed out after {}s".format(OSQUERY_SESSION_TIMEOUT)
    # OSError includes BrokenPipeError, which is the one a session that died early raises.
    except OSError as pipe_error:
        child_usage.stop_and_reap(process)
        return None, "osqueryi session failed: {}".format(pipe_error)
    except BaseException:
        child_usage.stop_and_reap(process)
        raise
    child_usage.untrack(process.pid)

    lowered = stdout.lower()
    if "no such table" in lowered:
        return None, "macadmins sofa tables never registered with osqueryi"
    if "no security release info found" in lowered:
        # Not retryable: the feed genuinely has no row for this build, so say so once.
        return stdout, None
    return stdout, None


def is_expected_empty(message: str) -> bool:
    """Whether a sofa table error means "the feed has no row for this build"."""
    lowered = message.lower()
    return any(marker in lowered for marker in EXPECTED_EMPTY_MARKERS)


def parse_sections(stdout: str) -> Dict[str, List[Dict[str, str]]]:
    """Split marker-delimited csv blocks from one osqueryi session into per-section row lists."""
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line or line == "section":
            continue
        if line.startswith(RESULT_MARKER):
            current = line[len(RESULT_MARKER) :]
            sections[current] = []
            continue
        if current is not None:
            sections[current].append(raw_line)
    parsed: Dict[str, List[Dict[str, str]]] = {}
    for section_name, lines in sections.items():
        if not lines:
            parsed[section_name] = []
            continue
        reader = csv.DictReader(io.StringIO("\n".join(lines)))
        parsed[section_name] = [
            {key: (value or "") for key, value in row.items() if key} for row in reader
        ]
    return parsed


def evaluate_sofa(
    product_version: str, sections: Dict[str, List[Dict[str, str]]]
) -> Tuple[List[str], List[dtcommon.LightFailure], bool]:
    """(details, failures, had_release_data). Newest row on the train is the target.

    The third value matters: with no release rows, the caller must fall back to the beta feed,
    and the unpatched-CVE count below must not be believed. A count of 0 for a version the feed
    has never heard of means "no rows matched", not "nothing unpatched" - reporting that as 0
    was actively reassuring about an OS the feed cannot speak to.
    """
    details: List[str] = []
    failures: List[dtcommon.LightFailure] = []

    releases = sections.get("releases", [])
    if not releases:
        details.append(
            "SOFA release feed has no data for macOS {}; treating as pre-release".format(
                product_version
            )
        )
    else:
        newest = max(releases, key=lambda row: dtcommon.version_key(row.get("product_version", "")))
        latest_version = newest.get("product_version", "?")
        details.append(
            "SOFA latest on train: {} ({}, released {})".format(
                latest_version, newest.get("update_name", "?"), newest.get("release_date", "?")
            )
        )
        if dtcommon.version_is_below(product_version, latest_version):
            failures.append(
                dtcommon.failure(
                    "macos_behind",
                    "macOS {} < {}".format(product_version, latest_version),
                )
            )
            details.append("Security notes: " + newest.get("security_info", "n/a"))

    unpatched_rows = sections.get("unpatched", [])
    if not releases:
        # Apple does not publish CVE data for pre-release builds, so there is nothing to read
        # and nothing to claim either way.
        details.append("SOFA unpatched CVEs: not published for pre-release builds")
    elif unpatched_rows:
        count_text = str(unpatched_rows[0].get("unpatched", "")).strip()
        if not count_text.isdigit():
            # Unknown is not a count. A count that will not read cannot fail the light, because
            # nothing was measured, and the version comparison above already said whether an
            # OS update is due.
            details.append(
                "SOFA unpatched CVEs for {}: unknown (the feed answered {!r})".format(
                    product_version, count_text
                )
            )
            return details, failures, bool(releases)
        unpatched_count = int(count_text)
        details.append("SOFA unpatched CVEs for {}: {}".format(product_version, unpatched_count))
        if unpatched_count != 0:
            failures.append(text_keys.failure("unpatched_cves", count=unpatched_count))
    return details, failures, bool(releases)


def evaluate_beta_track(
    product_version: str,
    build_version: str,
    beta_feed_url: str,
    cache_dir: str,
    retry_policy: Dict[str, Any],
) -> Tuple[List[str], List[dtcommon.LightFailure]]:
    """Judge a pre-release build against the beta feed, which the release feed cannot see.

    Ordered by build, not version string: "27.0 beta 7" is prose, while 26A5421a is exact, and a
    running build newer than the feed's newest (a seed the feed has not listed yet) is not behind.
    Scoped to the running major train so someone deliberately on 26.x is not told they are
    behind 27.x, mirroring how the release check picks its target.
    """
    if not beta_feed_url:
        return (
            ["Beta feed: disabled by preference"],
            [text_keys.failure("beta_feed_disabled")],
        )

    cache_path = os.path.join(cache_dir, BETA_CACHE_NAME)
    feed, feed_error, cache_state = fetch_sofa_feed(
        beta_feed_url, cache_path, "sofa-beta-feed", retry_policy
    )
    dtcommon.log("apple: beta feed " + cache_state)
    if feed_error or feed is None:
        return (
            [BETA_DETAIL_PREFIX + str(feed_error)],
            [text_keys.failure("beta_feed_unavailable")],
        )
    # A detail line rather than a third value: this path runs only on a pre-release build, and
    # `sofa_signal` lifts the line into the summary's caveats.
    cached: List[str] = []
    if cache_state.startswith(UNVERIFIED_CACHE):
        cached.append(
            BETA_DETAIL_PREFIX
            + BETA_CACHED_CAVEAT
            + " ({}), as its refetch failed".format(cache_state[len(UNVERIFIED_CACHE) :])
        )

    train = product_version.split(".")[0]
    candidates = [
        item
        for item in feed.get("items", [])
        if isinstance(item, dict)
        and str(item.get("platform", "")) == BETA_PLATFORM
        and str(item.get("version", "")).split(".")[0] == train
    ]
    if not candidates:
        return (
            ["Beta feed: no macOS {}.x betas listed".format(train)] + cached,
            [
                dtcommon.failure(
                    "no_feed_knows_this_build",
                    "neither release nor beta feed knows macOS " + product_version,
                )
            ],
        )

    newest = max(candidates, key=lambda item: str(item.get("released", "")))
    newest_build = str(newest.get("build", ""))
    details = [
        "Beta feed: newest {}.x beta is {} ({}), released {}".format(
            train, newest.get("version", "?"), newest_build, newest.get("released", "?")
        ),
        "Running build {} on the beta track".format(build_version),
    ] + cached
    running_key = apple_build_key(build_version)
    newest_key = apple_build_key(newest_build)
    if running_key is None or newest_key is None:
        # Ordered or nothing: an exact-match fallback would call any build the feed has not
        # listed behind, including one newer than the feed's newest.
        details.append("Builds {!r} and {!r} do not compare".format(build_version, newest_build))
        return details, [
            dtcommon.failure(
                "beta_build_uncomparable",
                "beta build {} does not compare with the feed's {}".format(
                    build_version or "?", newest_build or "?"
                ),
            )
        ]
    order = apple_build_order(build_version, newest_build)
    if order is None:
        # Both parse, and nothing known orders them: unknown is not behind (rule 2).
        details.append(
            "Builds {} and {} have no known order; not judged".format(build_version, newest_build)
        )
        return details, []
    if order == 0:
        details.append("Build matches the newest published beta")
        return details, []
    if order > 0:
        details.append("Build is newer than the newest published beta")
        return details, []
    return details, [
        dtcommon.failure(
            "beta_build_behind",
            "beta build {} is behind {}".format(build_version, newest_build or "the newest beta"),
        )
    ]


# Apple's build string: train number, a letter, the build number, an optional suffix letter.
APPLE_BUILD_PATTERN = re.compile(r"^(\d+)([A-Z])(\d+)([a-z]?)$")


def apple_build_key(build: str) -> Optional[Tuple[int, str, int, str]]:
    """26A5421a -> (26, "A", 5421, "a"), ordered as Apple numbers builds; None if not one."""
    match = APPLE_BUILD_PATTERN.match(build.strip())
    if match is None:
        return None
    return int(match.group(1)), match.group(2), int(match.group(3)), match.group(4)


# A seed's build number is a 5 before the release-style number it leads up to: macOS 26's betas
# ran 25A5279m to 25A5351b, then RC 25A353. Numeric order puts every seed above its own RC.
SEED_PREFIX = 5000
SEED_DIGITS = 4


def apple_build_order(running: str, newest: str) -> Optional[int]:
    """-1, 0 or 1 as Apple releases `running` against `newest`; None if unparsed or unknown.

    Train and letter order alone. Within one, two seeds or two non-seeds order by number; a seed
    orders against a release build of up to three digits by the number after its 5, and below it
    when that number is equal, as a seed precedes its release. A four-digit non-seed, such as a
    security train's 19H2026, has no known order against a seed, so that pair is None.
    """
    running_key, newest_key = apple_build_key(running), apple_build_key(newest)
    if running_key is None or newest_key is None:
        return None
    if running_key[:2] != newest_key[:2]:
        return -1 if running_key[:2] < newest_key[:2] else 1
    if running_key == newest_key:
        return 0
    running_seed, newest_seed = is_seed_build(running_key[2]), is_seed_build(newest_key[2])
    if running_seed == newest_seed:
        return -1 if running_key[2:] < newest_key[2:] else 1
    seed_number, release_number = (
        (running_key[2], newest_key[2]) if running_seed else (newest_key[2], running_key[2])
    )
    if release_number >= 10 ** (SEED_DIGITS - 1):
        return None
    seed_is_newer = seed_number - SEED_PREFIX > release_number
    return (1 if seed_is_newer else -1) if running_seed else (-1 if seed_is_newer else 1)


def is_seed_build(number: int) -> bool:
    return len(str(number)) == SEED_DIGITS and str(number).startswith("5")


def fetch_sofa_feed(
    feed_url: str, cache_path: str, retry_label: str, retry_policy: Dict[str, Any]
) -> Tuple[Optional[Dict[str, Any]], Optional[str], str]:
    """(feed, error, cache state) for either SOFA feed, served from disk wherever possible.

    Three outcomes in descending order of cost. Inside the TTL the network is not touched at
    all. Past it we revalidate, and a 304 confirms ~283KB we already have for the price of a
    header exchange - SOFA explicitly asks consumers to cache rather than poll, and only a
    conditional request honors that. A fetch that fails outright falls back to the expired body
    rather than to nothing, because a day-old feed still answers the XProtect comparison.
    """
    # One open of the body, so the sidecar is compared with the bytes served (`read_bound_cache`).
    meta, cached = read_bound_cache(cache_path)
    stale, freshness = cache_is_stale(meta, feed_url)
    if not stale and cached is not None:
        return cached, None, "cache hit, " + freshness

    etag = ""
    if meta is not None and cached is not None and str(meta.get("source", "")) == feed_url:
        # Only offered when a matching body is actually on disk: a 304 against a cache we
        # cannot read would leave us with the confirmation and none of the data.
        etag = str(meta.get("etag", ""))

    def attempt() -> Tuple[Optional[FeedResponse], Optional[str]]:
        return conditional_fetch(feed_url, etag)

    response, error = dtcommon.retry_with_backoff(retry_label, attempt, retry_policy)
    if error or response is None:
        if cached is None:
            return None, error or "feed unavailable", "miss, nothing cached"
        age = cache_age_seconds(meta or pre_identity_meta(cache_path), feed_url)
        if age is None or age > STALE_FEED_LIMIT_SECONDS:
            # Refused rather than used: the cache is past the limit, or its age is unknown.
            return (
                None,
                "{}; the cached feed is {}, past the {}-day limit for a failed fetch".format(
                    error or "feed unavailable",
                    "of unknown age" if age is None else "{}h old".format(age // 3600),
                    STALE_FEED_LIMIT_SECONDS // 86400,
                ),
                "refused stale cache, " + freshness,
            )
        return cached, None, UNVERIFIED_CACHE + freshness

    if response["status"] == 304:
        if cached is None:
            return None, "feed answered 304 with no cached body to serve", "miss, cache unusable"
        # The body the sidecar vouched for when it was read, not whatever is there now.
        meta_error = write_cache_meta(
            cache_path, feed_url, etag, True, list((meta or {}).get("body_identity") or [])
        )
        if meta_error:
            dtcommon.log("sofa feed sidecar not written: " + meta_error)
        return cached, None, "not modified (304)"

    body = response["body"]
    # Both renames inside one hold, on whichever thread this runs: a stop between them left the
    # new body under the old sidecar, which the next run read as verified.
    with child_usage.stop_signals_held():
        write_error, body_identity = write_feed_cache(cache_path, body)
        if write_error:
            dtcommon.log("sofa feed not cached: " + write_error)
        else:
            meta_error = write_cache_meta(
                cache_path, feed_url, response["etag"], False, body_identity
            )
            if meta_error:
                # Drop the old sidecar rather than leave one describing the body just replaced:
                # it would otherwise offer a stale ETag for fresh bytes. The next run then
                # refetches unconditionally, which is wasteful and never wrong.
                dtcommon.log("sofa feed sidecar not written: " + meta_error)
                try:
                    os.remove(cache_path + CACHE_META_SUFFIX)
                except OSError as remove_error:
                    dtcommon.log("stale sofa sidecar not removed: {}".format(remove_error))
    return response["feed"], None, "downloaded {} bytes".format(len(body))


def read_json_object(path: str) -> Optional[Dict[str, Any]]:
    """A JSON object from disk, or None if it is absent, unreadable or not an object."""
    try:
        with open(path, "rb") as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def read_bound_cache(
    cache_path: str,
) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """(the sidecar when it names the body read, the body), the body parsed from the same open
    its identity is taken of (`artifacts.read_bound_json`). Checked by path and read by path
    again, a body replaced between the two was served as a verified hit for the feed the sidecar
    named. The body is None when it does not read or is not an object.

    A sidecar that does not name the body (`body_identity`) reads as no sidecar: a miss,
    refetched with no ETag. A stop between the body's rename and the sidecar's, past the
    handler's wait, left the old sidecar vouching for the new body."""
    meta = read_json_object(cache_path + CACHE_META_SUFFIX)
    loaded, identity = artifacts.read_bound_json(cache_path)
    body = loaded if isinstance(loaded, dict) else None
    if meta is None or not identity or meta.get("body_identity") != identity:
        return None, body
    return meta, body


def pre_identity_meta(cache_path: str) -> Optional[Dict[str, Any]]:
    """A sidecar written before sidecars named their body (no `body_identity` key at all), else
    None. Only for dating the body when a fetch failed: offline, the first run after the upgrade
    refused the cached feed as of unknown age. A body that replaced the one it dated (a stop
    between the renames) is newer than it says, so the age it gives errs old. Never for the TTL
    or the ETag, and gone with the next fetch, whose sidecar names its body."""
    meta = read_json_object(cache_path + CACHE_META_SUFFIX)
    return meta if meta is not None and "body_identity" not in meta else None


def cache_is_stale(meta: Optional[Dict[str, Any]], expected_source: str) -> Tuple[bool, str]:
    """(stale, reason). No sidecar means unknown provenance, which is not the same as old.

    A body someone dropped into place is not fresh merely because its mtime is recent, so an
    absent sidecar is treated as stale rather than trusted - the same reasoning as
    recipe_index.is_stale, which this deliberately mirrors.
    """
    if meta is None:
        return True, "no fetch sidecar"
    fetched = meta.get("fetched_epoch")
    if not isinstance(fetched, int):
        return True, "sidecar has no usable timestamp"
    if str(meta.get("source", "")) != expected_source:
        # A configured feed URL change invalidates the body no matter how recently it landed.
        return True, "cached from {}, now configured for {}".format(
            meta.get("source"), expected_source
        )
    age = int(time.time()) - fetched
    if age < 0:
        # A clock set back since: the age is unknown, not fresh.
        return True, "sidecar dated in the future"
    if age > WIDEST_CONVERGENCE_WINDOW_SECONDS:
        return True, "verified {}h ago".format(age // 3600)
    return False, "verified {}m ago".format(age // 60)


def cache_age_seconds(meta: Optional[Dict[str, Any]], expected_source: str) -> Optional[int]:
    """Seconds since the cached body was last known good, from its sidecar; None when the sidecar
    is absent, has no timestamp or describes another feed, since the body's age is then unknown."""
    if meta is None or str(meta.get("source", "")) != expected_source:
        return None
    fetched = meta.get("fetched_epoch")
    if not isinstance(fetched, int):
        return None
    age = int(time.time()) - fetched
    # A stamp in the future (a clock set back since) is of unknown age, not fresh.
    return age if age >= 0 else None


def conditional_fetch(url: str, etag: str) -> Tuple[Optional[FeedResponse], Optional[str]]:
    """curl rather than urllib so system proxy/PAC settings and the system trust store apply.

    `-D -` because the status code and the ETag are both needed and curl will not otherwise say
    what it got. JSON is parsed here, inside the retried operation, so a truncated body is
    retried rather than handed upwards as a permanent decode failure.
    """
    argv = [CURL, "-q", "-sfL", "-D", "-", "--max-time", "30"]
    if etag:
        argv.extend(["-H", "If-None-Match: " + etag])
    argv.append(url)
    code, stdout, stderr = dtcommon.run(argv, timeout=FEED_TIMEOUT)
    if code != 0:
        return None, "curl {} for {}: {}".format(code, url, stderr.strip()[:120])

    status, headers, body = split_curl_response(stdout)
    if status == 304:
        return {"status": 304, "body": "", "feed": {}, "etag": etag}, None
    if status != 200:
        return None, "{} returned HTTP {}".format(url, status)
    try:
        payload = json.loads(body)
    except ValueError as decode_error:
        return None, "{} was not valid JSON: {}".format(url, decode_error)
    if not isinstance(payload, dict):
        return None, "{} did not return a JSON object".format(url)
    return {"status": 200, "body": body, "feed": payload, "etag": headers.get("etag", "")}, None


def split_curl_response(stdout: str) -> Tuple[int, Dict[str, str], str]:
    """(final status, that response's headers, body) from `curl -D -` output.

    Walked forward from the start rather than split on the first blank line: -L dumps one header
    block per redirect hop and only the last describes what we actually got, and scanning for a
    blank line would mistake one inside the body for the end of the headers.
    """
    remaining = stdout.replace("\r\n", "\n")
    status = 0
    headers: Dict[str, str] = {}
    while remaining.startswith("HTTP/"):
        block, _, remaining = remaining.partition("\n\n")
        lines = block.splitlines()
        status_fields = lines[0].split()
        status = int(status_fields[1]) if len(status_fields) > 1 else 0
        headers = {}
        for line in lines[1:]:
            name, colon, value = line.partition(":")
            if colon:
                headers[name.strip().lower()] = value.strip()
    return status, headers, remaining


def write_feed_cache(cache_path: str, body: str) -> Tuple[Optional[str], List[int]]:
    """(error, the `file_identity` of the body this wrote). The body verbatim, so the ETag
    recorded beside it describes exactly these bytes, and the identity from the write itself
    (`artifacts.write_atomically`), so the sidecar names this body and not one another writer
    put there before the sidecar landed.

    Replaced whole or not at all: a body that fails to land leaves the previous one beside the
    previous sidecar, a pair that still agrees, where a truncating write left a prefix under it.
    """
    parent = os.path.dirname(cache_path)
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as directory_error:
        return "{}: {}".format(cache_path, directory_error), []
    landed: List[int] = []
    return artifacts.write_atomically(cache_path, body, landed=landed) or None, landed


def write_cache_meta(
    cache_path: str, source: str, etag: str, revalidated: bool, body_identity: List[int]
) -> Optional[str]:
    """Record that the cached body was known good just now. Written after the body, never before.

    `body_identity` is the body this vouches for (`read_bound_cache`): the one `write_feed_cache`
    wrote, or on a 304 the one the old sidecar named. An empty one vouches for nothing.

    Order matters: a sidecar without its body would claim freshness for a cache that does not
    exist, which is worse than no sidecar at all. A 304 rewrites only this file, which is what
    restarts the TTL - the body it describes is unchanged and does not need rewriting.
    """
    payload = {
        "schema": CACHE_META_SCHEMA,
        "fetched_utc": dtcommon.utc_stamp(),
        "fetched_epoch": int(time.time()),
        "source": source,
        "etag": etag,
        "revalidated": revalidated,
        # The body this describes (`read_bound_cache`).
        "body_identity": body_identity,
    }
    return artifacts.write_json_atomically(cache_path + CACHE_META_SUFFIX, payload) or None


def feed_release_age_days(feed: Dict[str, Any], block: str) -> Optional[float]:
    """Days since Apple published `block`, or None when the feed does not date it.

    The date is what separates "Apple published this an hour ago" from "this machine has not
    taken an update in a month", and a check that cannot tell the two apart should not be
    failing a light over the difference.

    Per block, not per feed. `XProtectPlistConfigData` and `XProtectPayloads` each have their
    own `ReleaseDate` and move on their own schedules; reading whichever one came first and
    applying it to both would judge the payload's lag by the config data's publication date.
    They are identical in today's feed, which is exactly why this would have gone unnoticed
    until the first release that moved only one of them.
    """
    stamp = str(feed.get(block, {}).get("ReleaseDate", ""))
    if not stamp:
        return None
    try:
        published = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None
    published = published.replace(tzinfo=datetime.timezone.utc)
    return max(0.0, (dtcommon.utc_now() - published).total_seconds() / 86400.0)


def load_first_behind(path: str) -> Dict[str, Dict[str, str]]:
    """{feed block: {"local": version, "first_behind_utc": stamp}} from `path`, {} when absent
    or unreadable: a record that does not read starts the grace again, as a first sighting."""
    if not path:
        return {}
    document, _ = artifacts.load(path, XPROTECT_FIRST_BEHIND_SCHEMA)
    blocks = document.get("blocks", {})
    if not isinstance(blocks, dict):
        return {}
    # A dict comprehension keeping each well-formed record, its values read as text.
    return {
        str(block): {
            "local": str(record.get("local", "")),
            "first_behind_utc": str(record.get("first_behind_utc", "")),
        }
        for block, record in blocks.items()
        if isinstance(record, dict)
        and dtcommon.parse_utc_stamp(str(record.get("first_behind_utc", "")))
    }


def behind_since(
    records: Dict[str, Dict[str, str]], block: str, local_version: str
) -> Tuple[datetime.datetime, bool]:
    """(when this Mac was first seen behind `block` at `local_version`, whether that is now).

    A record for another local version is replaced: the local version moving means delivery
    worked, so whatever lag remains started when the new version was seen behind.
    """
    record = records.get(block)
    if record and record["local"] == local_version:
        seen = dtcommon.parse_utc_stamp(record["first_behind_utc"])
        if seen is not None:
            return seen, False
    now = dtcommon.utc_now().replace(microsecond=0)
    records[block] = {
        "local": local_version,
        "first_behind_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    return now, True


def xprotect_update_advice() -> str:
    """The clause naming Apple's command to fetch XProtect now, or "" on a macOS without it."""
    if not os.path.exists(XPROTECT_TOOL):
        return ""
    return ", or run `{}` to fetch it now".format(XPROTECT_UPDATE_COMMAND)


def check_xprotect(
    feed_url: str,
    cache_dir: str,
    retry_policy: Dict[str, Any],
    config_data_grace_days: int = CONFIG_DATA_GRACE_DAYS_DEFAULT,
) -> Tuple[List[str], List[dtcommon.LightFailure], str]:
    """Local XProtect config/payload versions against the same feed the sofa tables read."""
    cache_path = os.path.join(cache_dir, SOFA_CACHE_NAME)
    feed, feed_error, cache_state = fetch_sofa_feed(feed_url, cache_path, "sofa-feed", retry_policy)
    if feed_error or feed is None:
        return (
            ["XProtect: " + str(feed_error)],
            [text_keys.failure("xprotect_unavailable")],
            cache_state,
        )

    details: List[str] = []
    failures: List[dtcommon.LightFailure] = []
    config_expected = str(feed.get("XProtectPlistConfigData", {}).get("com.apple.XProtect", ""))
    payload_expected = str(
        feed.get("XProtectPayloads", {}).get("com.apple.XProtectFramework.XProtect", "")
    )
    # When this Mac was first seen behind each block, kept beside the feed. Only the blocks still
    # behind are kept, so a Mac that catches up and falls behind again starts a new grace.
    first_behind_path = os.path.join(cache_dir, XPROTECT_FIRST_BEHIND_NAME) if cache_dir else ""
    recorded = load_first_behind(first_behind_path)
    still_behind: Dict[str, Dict[str, str]] = {}
    # Whether `still_behind` differs from what is on disk, so a steady state writes nothing.
    changed = False
    # Each comparison's lag, measured once the record is known to have been kept.
    lagging: List[Tuple[str, str, str, float, Optional[float]]] = []
    # The feed block each comparison belongs to travels with it, so the lag is judged against
    # the date Apple published *that* data rather than whichever block was read first.
    comparisons = (
        ("XProtect config", XPROTECT_CONFIG_PLIST, config_expected, "XProtectPlistConfigData"),
        ("XProtect payload", XPROTECT_PAYLOAD_PLIST, payload_expected, "XProtectPayloads"),
    )
    for name, plist_path, expected, block in comparisons:
        local_version = read_bundle_version(plist_path)
        if not local_version:
            details.append("{}: local version unreadable at {}".format(name, plist_path))
            failures.append(
                dtcommon.failure("signal_unreadable", "{} version unreadable".format(name))
            )
            # Nothing was compared, so nothing says the lag ended: its record is kept.
            if block in recorded:
                still_behind[block] = recorded[block]
            continue
        if not expected:
            details.append("{}: local {}, feed silent".format(name, local_version))
            if block in recorded:
                still_behind[block] = recorded[block]
            continue
        details.append("{}: local {}, feed {}".format(name, local_version, expected))
        if not dtcommon.version_is_below(local_version, expected):
            continue
        # Behind is not the same as *stuck*, and only the second is worth a red square.
        # Apple delivers XProtect data in the background on its own schedule, `softwareupdate
        # --list` offers nothing, and a machine sitting a revision behind for a few hours is the
        # normal state of every Mac in the world shortly after Apple publishes. Failing over that
        # is a light that means "wait", which is the one meaning a light may not have.
        published = feed_release_age_days(feed, block)
        seen, first_sighting = behind_since(recorded, block, local_version)
        still_behind[block] = recorded[block]
        changed = changed or first_sighting
        seen_days = max(0.0, (dtcommon.utc_now() - seen).total_seconds() / 86400.0)
        lagging.append((name, local_version, expected, seen_days, published))
    if set(still_behind) != set(recorded):
        changed = True
    # The record is what lets a Mac's own lag be measured at all. Not written, every run would be
    # a first sighting and the light could never fail, so the grace falls back to the feed's date
    # alone, as it was measured before the record existed.
    write_error = ""
    if changed and first_behind_path:
        write_error = artifacts.publish(
            first_behind_path, XPROTECT_FIRST_BEHIND_SCHEMA, {"blocks": still_behind}
        )
    if not first_behind_path:
        write_error = "no support directory"
    if write_error:
        dtcommon.log("xprotect: first-behind record not kept: " + write_error)
    advice = xprotect_update_advice()
    for name, local_version, expected, seen_days, published in lagging:
        if published is None:
            # The feed named a newer revision but not when Apple published it, so how long this
            # machine has been behind is unmeasured - and "delivery looks stuck" is a claim
            # about elapsed time. Reported, never failed: a light may only fail for something
            # with a known resolution, and the resolution here is "check a setting" only once
            # the lag is longer than ordinary background delivery.
            details.append(
                "  {} is behind, and the feed does not say when Apple published it, so "
                "whether delivery is stuck cannot be told from here".format(name)
            )
            continue
        # The later of Apple's release and this Mac's first sighting: a Mac cannot have been
        # stuck for longer than it has been watched, and one installed today from an older IPSW
        # has had no time to receive anything.
        lag = published if write_error else min(published, seen_days)
        if lag < config_data_grace_days:
            details.append(
                "  {} was published {:.1f} days ago, and this Mac has been seen behind it "
                "for {:.1f} days; Apple pushes these in the background, so it fails nothing "
                "until both are over {}{}".format(
                    name,
                    published,
                    seen_days,
                    dtcommon.counted(config_data_grace_days, "day"),
                    advice,
                )
            )
            continue
        # Old enough that delivery looks stuck rather than pending, which *is* actionable:
        # automatic config-data installation can be off, or a profile can be suppressing it.
        details.append(
            "  {} has been behind for over {}, so background delivery looks stuck: "
            "check System Settings > General > Software Update > Automatic Updates > Install "
            "system data files and security updates, and any profile setting "
            "ConfigDataInstall{}".format(
                name, dtcommon.counted(config_data_grace_days, "day"), advice
            )
        )
        failures.append(
            dtcommon.failure(
                "signal_delivery_stalled",
                "{} {} < {} for over {}d".format(
                    name, local_version, expected, config_data_grace_days
                ),
            )
        )
    return details, failures, cache_state


def read_bundle_version(plist_path: str) -> str:
    try:
        with open(plist_path, "rb") as plist_handle:
            contents = plistlib.load(plist_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    # A root that is not a dict parses and has no version; "" is how unreadable is spelled.
    if not isinstance(contents, dict):
        return ""
    return str(contents.get("CFBundleShortVersionString", ""))


def check_softwareupdate(
    retry_policy: Dict[str, Any], cache_dir: str, running_macos: str, feed_url: str = ""
) -> Tuple[List[str], List[dtcommon.LightFailure]]:
    """A full (non-cached) scan; any offered update fails, but a flaky scan is retried first.
    `feed_url` is SOFA's, whose cached feed each macOS update is compared with
    (`sofa_latest_by_major`).

    Every outcome is published to `apple-updates.json`, a scan that could not run included, so
    the file never outlives the scan that wrote it: the window builds its row from that file, and
    a list left over from an earlier scan would name updates this one did not see.
    """
    # Second precision, because the plist's dates have no finer one.
    scan_started = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)

    def attempt() -> Tuple[Optional[str], Optional[str]]:
        code, stdout, stderr = dtcommon.run(
            [SOFTWAREUPDATE, "--list"], timeout=SOFTWAREUPDATE_TIMEOUT
        )
        combined = (stdout + stderr).strip()
        if code == 124:
            return None, "scan timed out: " + combined[:120]
        if NO_UPDATES_PHRASE in combined.lower():
            return combined, None
        # Output with only `-` lines is a list of offered updates, not an unparsable one.
        if any(OFFERED_UPDATE_LINE.match(line) for line in combined.splitlines()):
            return combined, None
        return None, "unparsable output: " + combined[:160]

    combined, error = dtcommon.retry_with_backoff("softwareupdate", attempt, retry_policy)
    if error or combined is None:
        publish_offered_updates(cache_dir, None, running_macos, str(error))
        return (
            ["softwareupdate: " + str(error)],
            [text_keys.failure("softwareupdate_unavailable")],
        )
    if NO_UPDATES_PHRASE in combined.lower():
        publish_offered_updates(cache_dir, [], running_macos)
        return ["softwareupdate: no updates offered"], []
    updates = parse_offered_updates(combined)
    entries, preferences_note = read_recommended_updates(SOFTWAREUPDATE_PREFERENCES, scan_started)
    unmatched = attach_recommended_updates(updates, entries)
    compare_with_sofa(updates, sofa_latest_by_major(cache_dir, feed_url))
    mark_installing_command_line_tools(updates, CLT_INSTALL_MARKER, CLT_RECEIPT)
    publish_offered_updates(
        cache_dir, updates, running_macos, preferences=preferences_note, unmatched=unmatched
    )
    # Comprehension: one detail line per record, the `-` ones and the installing ones saying so.
    details = [
        "softwareupdate offers{}: {}{}".format(
            " (not recommended)" if update["listed_as"] == LISTED_AS["-"] else "",
            update["label"],
            ", not counted: " + update["installing"] if update["installing"] else "",
        )
        for update in updates
    ]
    # Comprehension: the records the light fails for, every one but an install in progress.
    updates = [update for update in updates if not update["installing"]]
    not_recommended = sum(1 for update in updates if update["listed_as"] == LISTED_AS["-"])
    if preferences_note:
        details.append("softwareupdate preferences not used: " + preferences_note)
    if unmatched:
        details.append(
            "softwareupdate preferences recommend, unmatched to any listed label: "
            + "; ".join(unmatched)
        )
    if not updates:
        return details, []
    return (
        details,
        [
            dtcommon.failure(
                "apple_updates_offered",
                "{} offered{}".format(
                    dtcommon.counted(len(updates), "Apple update"),
                    ", {} not recommended".format(not_recommended) if not_recommended else "",
                ),
                category="apple-updates",
                count=len(updates),
            )
        ],
    )


def mark_installing_command_line_tools(
    updates: List[Dict[str, Any]], marker_path: str, receipt_path: str
) -> None:
    """Sets every record's `installing`: why a Command Line Tools offer is the install itself.

    "" for every other record, and for a Command Line Tools offer newer than the tools installed
    while no install runs, which is an update and fails the light under decision 54. Otherwise
    the reason: the install marker exists, no tools are installed, or the installed tools are
    already the offered version, as when the receipt landed after the scan listed the offer.
    """
    installed = read_package_version(receipt_path)
    for update in updates:
        update["installing"] = ""
        name = str(update.get("title") or update.get("label") or "")
        if not name.startswith(CLT_LABEL_PREFIX):
            continue
        offered = str(update.get("version") or "")
        if os.path.exists(marker_path):
            update["installing"] = "the Command Line Tools are being installed"
        elif not installed:
            update["installing"] = "the Command Line Tools are not installed, so this installs them"
        elif offered and not dtcommon.version_is_below(installed, offered):
            update["installing"] = "the Command Line Tools {} are installed".format(installed)


def read_package_version(receipt_path: str) -> str:
    """A package receipt's `PackageVersion`, or "" when there is no readable receipt."""
    try:
        with open(receipt_path, "rb") as handle:
            contents = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    return str(contents.get("PackageVersion", "")) if isinstance(contents, dict) else ""


def parse_offered_updates(combined: str) -> List[Dict[str, Any]]:
    """One record per `*` or `-` line: its label, and the attributes the indented line names.

    An unindented line that is not a label is a header and describes no record. An indented line
    under a record that yields none of `UPDATE_ATTRIBUTES` - a shape this parser does not know, or
    a second attribute line - is kept verbatim in the record's `unparsed`, so a record with no
    title says why rather than reading as a complete one. Output from before `Label:` existed
    keeps the bare line as label.
    """
    updates: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    for line in combined.splitlines():
        stripped = line.strip()
        offered = OFFERED_UPDATE_LINE.match(line)
        if offered:
            entry = offered.group(2).strip()
            label = entry[len("Label:") :].strip() if entry.startswith("Label:") else entry
            current = {
                "label": label,
                "listed_as": LISTED_AS[offered.group(1)],
                "title": "",
                "version": "",
                "action": "",
                "recommended": "",
                "product_key": "",
                "attributes_from": "",
                "unparsed": [],
            }
            updates.append(current)
            continue
        if not line[:1].isspace():
            current = None
            continue
        if not stripped:
            continue
        if current is None:
            dtcommon.log("softwareupdate line under no update, not read: " + stripped[:160])
            continue
        found: Dict[str, str] = {}
        if not current["attributes_from"]:
            for part in UPDATE_ATTRIBUTE_SEPARATOR.split(stripped.rstrip(", ")):
                name, separator, value = part.partition(": ")
                if separator and name.strip() in UPDATE_ATTRIBUTES:
                    found[UPDATE_ATTRIBUTES[name.strip()]] = value.strip()
        if not found:
            current["unparsed"].append(stripped)
            continue
        current.update(found)
        current["attributes_from"] = "text"
    return updates


def read_recommended_updates(
    path: str, scan_started: datetime.datetime
) -> Tuple[List[Dict[str, Any]], str]:
    """(`RecommendedUpdates` entries, why they were not used): only from a scan this one ran.

    The file records the last scan softwareupdated completed, which can be an earlier one: a
    scan that failed in the daemon leaves the previous list in place. So a plist whose newest
    scan date is before this scan started is not read as this scan's answer.
    """
    try:
        with open(path, "rb") as handle:
            contents = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as error:
        return [], "unreadable: {}".format(error)
    if not isinstance(contents, dict):
        return [], "its root is not a dictionary"
    # Comprehension: the scan dates the file records, as UTC; plistlib returns them naive.
    dates = [
        value.replace(tzinfo=datetime.timezone.utc)
        for value in (contents.get(key) for key in PREFERENCES_SCAN_DATE_KEYS)
        if isinstance(value, datetime.datetime)
    ]
    if not dates:
        return [], "it records no scan date"
    if max(dates) < scan_started:
        return [], "its last scan, {}, is older than this one".format(
            max(dates).strftime("%Y-%m-%dT%H:%M:%SZ")
        )
    entries = contents.get("RecommendedUpdates")
    if not isinstance(entries, list):
        return [], "it has no RecommendedUpdates list"
    return [entry for entry in entries if isinstance(entry, dict)], ""


def attach_recommended_updates(
    updates: List[Dict[str, Any]], entries: List[Dict[str, Any]]
) -> List[str]:
    """Title, version and product key from the plist entry naming each recommended record.

    A label is `<Display Name>-<build>` for a macOS update (`macOS 27.2-26B123` against `macOS
    27.2`) and `<Identifier>-<version>` for the rest, so an entry names a record when the label
    is one of those names or starts with it and a hyphen. Exactly one entry must match, or the
    record keeps what the text said. Returns the entries no record matched, by name, so a
    recommendation the prose did not list is reported rather than dropped.
    """
    matched_indexes: List[int] = []
    for update in updates:
        if update["listed_as"] != LISTED_AS["*"]:
            continue
        label = str(update["label"])
        # Comprehension: indexes of entries whose display name or identifier the label names.
        matches = [
            index
            for index, entry in enumerate(entries)
            if any(
                name and (label == name or label.startswith(name + "-"))
                for name in (str(entry.get("Display Name", "")), str(entry.get("Identifier", "")))
            )
        ]
        if len(matches) != 1:
            continue
        entry = entries[matches[0]]
        matched_indexes.append(matches[0])
        update["title"] = str(entry.get("Display Name") or update["title"])
        update["version"] = str(entry.get("Display Version") or update["version"])
        update["product_key"] = str(entry.get("Product Key", ""))
        update["attributes_from"] = "preferences"
    # Comprehension: what the plist recommended that no listed label matched.
    return [
        str(entry.get("Display Name") or entry.get("Identifier") or entry.get("Product Key", ""))
        for index, entry in enumerate(entries)
        if index not in matched_indexes
    ]


def sofa_latest_by_major(cache_dir: str, feed_url: str) -> Dict[str, str]:
    """Major version -> the newest release the cached SOFA feed lists for it; empty with no feed.

    Keyed by the major of each `Latest.ProductVersion` rather than by parsing `OSVersion`, whose
    value is a marketing name such as `Golden Gate 27`.

    Empty too for a cache past `STALE_FEED_LIMIT_SECONDS`, or of unknown age or of another feed
    (`cache_age_seconds`): the same limit the SOFA signal refuses such a cache at, since a
    week-old feed calls a release out since then newer than SOFA's newest.
    """
    cache_path = os.path.join(cache_dir, SOFA_CACHE_NAME)
    # The feed compared is the one its sidecar dates (`read_bound_cache`).
    meta, cached = read_bound_cache(cache_path)
    age = cache_age_seconds(meta, feed_url)
    if age is None or age > STALE_FEED_LIMIT_SECONDS:
        if os.path.exists(cache_path):
            dtcommon.log(
                "softwareupdate: SOFA's cached feed is {}, past the {}-day limit, "
                "so it is not compared".format(
                    "of unknown age" if age is None else "{}h old".format(age // 3600),
                    STALE_FEED_LIMIT_SECONDS // 86400,
                )
            )
        return {}
    feed = cached or {}
    latest: Dict[str, str] = {}
    for entry in feed.get("OSVersions", []) or []:
        newest = entry.get("Latest") if isinstance(entry, dict) else None
        version = str(newest.get("ProductVersion", "")) if isinstance(newest, dict) else ""
        if version:
            latest[version.split(".")[0]] = version
    return latest


def compare_with_sofa(updates: List[Dict[str, Any]], latest: Dict[str, str]) -> None:
    """Stamp each macOS update with SOFA's newest release on its train, and whether it is newer.

    Decided here and recorded, as `store_hold` is, so the window reads the record rather than the
    feed. Newer than SOFA is reported and never changes what blocks (decision: an update Software
    Update offers beyond SOFA's newest release fails light 1): it can be a beta or seed offered
    because this Mac is enrolled, or a release SOFA has not caught up with, which cannot be told
    from here, and installing it closes the gap either way. Only a macOS update is compared -
    Safari's version is not on a macOS train - and with no feed, or no entry for the train,
    nothing is claimed.
    """
    for update in updates:
        named = str(update["title"] or update["label"])
        version = str(update["version"])
        sofa = latest.get(version.split(".")[0], "") if named.startswith("macOS ") else ""
        update["sofa_latest"] = sofa
        update["beyond_sofa"] = bool(sofa and version) and dtcommon.version_is_below(sofa, version)


def publish_offered_updates(
    cache_dir: str,
    updates: Optional[List[Dict[str, Any]]],
    running_macos: str,
    error: str = "",
    preferences: str = "",
    unmatched: Optional[List[str]] = None,
) -> None:
    """Write what the scan offered. `updates` None is a scan that did not run, and says so.

    `scanned` is what lets the window tell *offered nothing* from *never asked*: both are an
    empty list, and only the first examined anything. `preferences` is why the plist's
    recommendations were not used, and `unmatched` what they named that no label did.
    """
    artifacts.publish_or_log(
        os.path.join(cache_dir, OFFERED_UPDATES_NAME),
        OFFERED_UPDATES_SCHEMA,
        {
            "scanned": updates is not None,
            "error": error,
            "running_macos": running_macos,
            "updates": updates or [],
            "preferences_not_used": preferences,
            "preferences_unmatched": unmatched or [],
        },
        "offered updates not published",
    )


def check_mac_app_store(
    config: Dict[str, Any], cache_dir: str, running_macos: str
) -> Tuple[List[str], List[dtcommon.LightFailure], str]:
    """Compare every receipted or wrapped store app against the version Apple's store reports.

    `running_macos` is this Mac's ProductVersion, handed in so a test never asks the Mac it runs
    on. Empty means the macOS gate in store_hold cannot apply, and the app blocks.
    """
    apple_config = config.get("apple", {})
    retry_policy = config.get("retry", {})
    app_dirs = list(dtconfig.setting(config, "autopkg", "app_dirs"))
    country = str(apple_config.get("mac_app_store_country", "us"))
    unresolved_fails = bool(apple_config.get("mac_app_store_unresolved_fails", False))
    grace_days = int(dtconfig.setting(config, "apple", "mac_app_store_grace_days"))

    installed, skipped = discover_mas_apps(app_dirs)
    # Reported, never failing: a wrapper whose metadata will not read is compared by nobody, and
    # saying so is the honest answer when there is nothing to act on.
    skipped_details = ["  skipped {}".format(note) for note in skipped]
    if not installed:
        # Measured empty, so published empty: the previous pass's records would otherwise keep
        # an uninstalled app's update-available row blocking the light. A skipped wrapper is an
        # app nobody read, not an empty inventory, so then the previous records stand.
        if skipped:
            skipped_details.append("  inventory incomplete; previous store records kept")
        else:
            publish_store_records(cache_dir, [], grace_days, running_macos)
        return (
            ["Mac App Store: no receipted or wrapped store apps found"] + skipped_details,
            [],
            "no store apps",
        )

    wrapped_count = sum(1 for entry in installed.values() if entry["via"] == "wrapped")
    counted = "{} receipted + {} wrapped".format(len(installed) - wrapped_count, wrapped_count)
    # One set of adam IDs for both shapes, so a wrapped app is one more ID in the same request.
    adam_ids = sorted({entry["adam_id"] for entry in installed.values() if entry["adam_id"]})
    cache_path = os.path.join(cache_dir, STORE_VERSION_CACHE_NAME)
    store_listings, lookup_error, cache_state = lookup_store_versions(
        adam_ids, country, cache_path, retry_policy
    )
    if lookup_error or store_listings is None:
        return (
            ["Mac App Store: " + str(lookup_error)],
            [text_keys.failure("store_lookup_unavailable")],
            "{}, {}".format(counted, cache_state),
        )

    details = [
        "Mac App Store: {} ({}), {} resolved from the {} storefront".format(
            dtcommon.counted(len(installed), "app"), counted, len(store_listings), country
        )
    ]
    details.extend(skipped_details)
    # A list comprehension over the wrapped apps whose bundle would not read, so each says its
    # version is what the store installed rather than what is on disk.
    details.extend(
        "  {}: version from {}, which records what the store installed; the wrapped Info.plist "
        "was unreadable".format(app_name, VERSION_FROM_STORE_METADATA)
        for app_name, entry in sorted(installed.items())
        if entry["version_source"] == VERSION_FROM_STORE_METADATA
    )
    failures: List[dtcommon.LightFailure] = []
    unresolved: List[str] = []
    records: List[Dict[str, str]] = []
    # (app, installed version, listing, its record) for every app behind, from both routes, so
    # one judgment below decides which of them block.
    behind: List[Tuple[str, str, StoreListing, Dict[str, str]]] = []
    for app_name in sorted(installed):
        entry = installed[app_name]
        adam_id = entry["adam_id"]
        local_version = entry["version"]
        if not local_version:
            # Unknown is neither current nor behind, so it is unresolved rather than compared.
            unresolved.append("{} (installed version unreadable)".format(app_name))
            continue
        if not adam_id:
            unresolved.append(
                "{} (no adam ID in {})".format(
                    app_name,
                    "iTunesMetadata.plist" if entry["via"] == "wrapped" else "Spotlight metadata",
                )
            )
            continue
        listing = store_listings.get(adam_id)
        if listing is None:
            unresolved.append("{} (adam {} absent from lookup)".format(app_name, adam_id))
            continue
        record = {
            "app": app_name,
            "version": local_version,
            "store_version": listing["version"],
            "store_adam_id": adam_id,
            "bundle_id": entry.get("bundle_id", ""),
            "via": entry["via"],
            "version_source": entry["version_source"],
            "path": entry.get("path", ""),
            "store_released_utc": listing["released_utc"],
            "store_minimum_os": listing["minimum_os"],
            "store_kind": listing["kind"],
            "store_hold": "",
            "store_blocks_from_utc": "",
        }
        records.append(record)
        if dtcommon.version_is_below(local_version, listing["version"]):
            behind.append((app_name, local_version, listing, record))
        else:
            details.append("  {}: {} current".format(app_name, local_version))

    # Second pass: an app the adam ID could not resolve may still be listed under a different
    # bundle identifier. Only the leftovers, so the common case costs nothing extra.
    # An alias target that is *also installed* means the old app was superseded rather than left
    # behind: Apple shipped the replacement under a new name and bundle id, so the stale copy is
    # residue, not an app awaiting an update. Comparing it against its replacement's listing
    # produces a true "behind" number and an entirely wrong remedy.
    present = {str(entry.get("bundle_id", "")) for entry in installed.values()}
    still_unresolved: List[str] = []
    for note in unresolved:
        app_name = note.split(" (")[0]
        bundle_id = installed.get(app_name, {}).get("bundle_id", "")
        # The bundle-ID route asks about the Mac listing, and a wrapped app is the iPhone or iPad
        # one: anything it matched would be a different product's version. With no installed
        # version there is nothing to compare a listing with.
        if installed.get(app_name, {}).get("via") == "wrapped" or not installed.get(
            app_name, {}
        ).get("version"):
            still_unresolved.append(note)
            continue
        alias = STORE_BUNDLE_ALIASES.get(bundle_id, "")
        if alias and alias in present:
            superseded = sorted(
                name
                for name, entry in installed.items()
                if str(entry.get("bundle_id", "")) == alias
            )
            records.append(
                {
                    "app": app_name,
                    "version": installed[app_name]["version"],
                    "store_version": "",
                    "store_adam_id": "",
                    "bundle_id": bundle_id,
                    "via": "superseded",
                    "version_source": installed[app_name]["version_source"],
                    "path": installed[app_name].get("path", ""),
                    "superseded_by": superseded[0] if superseded else "",
                }
            )
            details.append(
                "  {}: {} superseded by {} on this machine".format(
                    app_name, installed[app_name]["version"], superseded[0] if superseded else "?"
                )
            )
            continue
        listing, store_adam = (
            lookup_by_bundle_id(bundle_id, country, retry_policy)
            if bundle_id
            else (store_listing({}), "")
        )
        if not listing["version"]:
            still_unresolved.append(note)
            continue
        local_version = installed[app_name]["version"]
        # `via` records which route resolved it. An app-bundle member only resolves by bundle ID,
        # and it is the one case where the Updates page will not list the update at all.
        record = {
            "app": app_name,
            "version": local_version,
            "store_version": listing["version"],
            "store_adam_id": store_adam,
            "bundle_id": bundle_id,
            "via": "bundle-id",
            "version_source": installed[app_name]["version_source"],
            "path": installed[app_name].get("path", ""),
            "store_released_utc": listing["released_utc"],
            "store_minimum_os": listing["minimum_os"],
            "store_kind": listing["kind"],
            "store_hold": "",
            "store_blocks_from_utc": "",
        }
        records.append(record)
        if dtcommon.version_is_below(local_version, listing["version"]):
            behind.append((app_name, local_version, listing, record))
        else:
            details.append("  {}: {} current (by bundle ID)".format(app_name, local_version))
    unresolved = still_unresolved

    # Judged once for both routes and stamped on the record, which is what the window reads: an
    # app the App Store may not offer yet is reported here and blocks nothing there.
    now = dtcommon.utc_now()
    outdated: List[str] = []
    held: List[str] = []
    # Read only when an app is behind, and once for all of them.
    offers: Optional[StoreOffers] = None
    for app_name, local_version, listing, record in behind:
        comparison = "{} {} < {}".format(app_name, local_version, listing["version"])
        # The installed identifier, as offer_hold reads it. The table's keys match it for every
        # app measured. A classic iWork app (`com.apple.iWork.Keynote`) matches no row: the
        # `com.apple.Keynote` row its store identifier reaches is the Creator Studio edition's
        # installed id, so mapping it would judge one app by the other's offer.
        bundle_id = str(record.get("bundle_id", ""))
        if offers is None:
            offers = read_store_offers()
        if is_creator_studio(app_name, bundle_id):
            hold, why = offer_hold(listing, bundle_id, offers)
            record["store_hold"] = hold
            record["store_offer_note"] = why
            if hold:
                held.append("{}: Creator Studio edition, {}".format(comparison, why))
            else:
                outdated.append(comparison)
            continue
        # A pending row is the App Store offering an update this Mac can install, so it blocks
        # whatever the release date or the listing's minimum macOS. Anything else - a table that
        # did not read, no row, a row already installed - says nothing, and store_hold decides.
        if not offers["error"] and offers["pending"].get(bundle_id):
            record["store_offer_note"] = STORE_OFFERED_NOTE
            outdated.append("{} ({})".format(comparison, STORE_OFFERED_NOTE))
            continue
        hold, blocks_from = store_hold(listing, running_macos, grace_days, now)
        record["store_hold"] = hold
        record["store_blocks_from_utc"] = blocks_from
        if hold == HOLD_NEEDS_NEWER_MACOS:
            held.append(
                "{}: needs macOS {} and this Mac runs {}, and the App Store does not offer an "
                "update the running macOS cannot install".format(
                    comparison, listing["minimum_os"], running_macos
                )
            )
        elif hold == HOLD_RELEASED_RECENTLY:
            held.append(
                "{}: released {}, inside MacAppStoreGraceDays={}, so the App Store may not offer "
                "it yet; blocks from {}".format(
                    comparison, listing["released_utc"], grace_days, blocks_from
                )
            )
        else:
            outdated.append(comparison)
    publish_store_records(cache_dir, records, grace_days, running_macos)

    # `OUTDATED` only for what blocks, so that prefix still means a finding; `HELD` the rest.
    for item in outdated:
        details.append("  OUTDATED {}".format(item))
    for item in held:
        details.append("  HELD {}".format(item))
    for item in unresolved:
        details.append("  unresolved {}".format(item))

    if outdated:
        failures.append(
            text_keys.failure("store_apps_outdated", category="mac-app-store", count=len(outdated))
        )
    if unresolved:
        # Apple's lookup API genuinely omits some titles - the bundled iWork apps among them -
        # so failing on that by default would red-light the light forever for no action anyone
        # can take. Preference-controlled, reported either way, never silently dropped.
        details.append(
            "  {}; MacAppStoreUnresolvedFails={}".format(
                dtcommon.counted(len(unresolved), "unresolved app"), unresolved_fails
            )
        )
        if unresolved_fails:
            failures.append(text_keys.failure("store_apps_unresolved", count=len(unresolved)))
    return details, failures, "{}, {}".format(counted, cache_state)


def discover_mas_apps(app_dirs: List[str]) -> Tuple[Dict[str, Dict[str, str]], List[str]]:
    """(app name -> {adam_id, bundle_id, version, version_source, via, path}, wrappers skipped).

    Two shapes in one walk: a Mac bundle containing a receipt, and an iPhone or iPad app the store
    wrapped. Light 3 already counts the second as store-managed by its signing authority, and
    before this nothing compared it with the store at all.
    """
    installed: Dict[str, Dict[str, str]] = {}
    skipped: List[str] = []
    for app_dir in app_dirs:
        expanded = os.path.expanduser(app_dir)
        if not os.path.isdir(expanded):
            continue
        for entry_name in sorted(os.listdir(expanded)):
            if not entry_name.endswith(".app"):
                continue
            app_path = os.path.join(expanded, entry_name)
            app_name = entry_name[: -len(".app")]
            if app_name in installed:
                # Keyed by name, so the first directory listed keeps it: /Applications is listed
                # first, and a same-named copy elsewhere must not stand in for it.
                continue
            if os.path.isdir(os.path.join(app_path, MAS_RECEIPT_RELATIVE_PATH)):
                info_plist = os.path.join(app_path, "Contents", "Info.plist")
                installed[app_name] = {
                    "adam_id": read_adam_id(app_path),
                    "bundle_id": read_bundle_identifier(info_plist),
                    "version": read_bundle_version(info_plist),
                    "version_source": VERSION_FROM_BUNDLE,
                    "via": "adam-id",
                    "path": app_path,
                }
            elif os.path.isfile(os.path.join(app_path, WRAPPED_METADATA_RELATIVE_PATH)):
                wrapped = read_wrapped_app(app_path)
                if wrapped is None:
                    skipped.append(
                        "{} ({} unreadable)".format(app_name, WRAPPED_METADATA_RELATIVE_PATH)
                    )
                else:
                    installed[app_name] = dict(wrapped, path=app_path)
    return installed, skipped


def read_wrapped_app(app_path: str) -> Optional[Dict[str, str]]:
    """A wrapped app's store fields, or None when its iTunesMetadata.plist will not read.

    The version comes from the wrapped bundle's own Info.plist, because the metadata records what
    the store installed and the bundle is what is on disk now. The metadata's copy answers only
    when the bundle will not, and `version_source` says which file did.
    """
    metadata = dtcommon.read_plist_file(os.path.join(app_path, WRAPPED_METADATA_RELATIVE_PATH))
    if not metadata:
        return None
    bundle = dtcommon.read_plist_file(os.path.join(app_path, WRAPPED_INFO_PLIST_RELATIVE_PATH))
    adam_id = str(metadata.get("itemId", ""))
    bundle_version = str(bundle.get("CFBundleShortVersionString", ""))
    version = bundle_version or str(metadata.get("bundleShortVersionString", ""))
    # Nested conditional: the bundle answered, else the metadata did, else neither and no source.
    source = (
        VERSION_FROM_BUNDLE if bundle_version else VERSION_FROM_STORE_METADATA if version else ""
    )
    return {
        "adam_id": adam_id if adam_id.isdigit() else "",
        "bundle_id": str(
            bundle.get("CFBundleIdentifier", "") or metadata.get("softwareVersionBundleId", "")
        ),
        "version": version,
        "version_source": source,
        "via": "wrapped",
    }


def installed_versions_at_recorded_paths(
    recorded: List[Dict[str, Any]],
) -> Tuple[Dict[str, str], List[str]]:
    """(CFBundleIdentifier -> CFBundleShortVersionString, names of recorded apps not measured).

    Plist reads per bundle and nothing else: no Spotlight, no receipt, no network. It answers
    the only question a re-check of a store row has to ask - what is on disk *now* - which is
    exactly what changed when somebody pressed Update in the App Store and came back. The store
    figure itself is whatever the light last measured, and moving that does need the network, so
    the two halves are read from different places on purpose.

    Each app is read at the `path` the light recorded for it and nowhere else. Discovery keeps
    the first app directory containing a name, so a same-named copy in a later directory is a
    different bundle: reading it would close a row for the copy light 1 checked, or keep one open
    after that copy was updated, and a broken unrelated copy would mark an uninstalled app
    unreadable. A recorded bundle that has gone is uninstalled and is left out, which closes its
    row. One still on disk whose identifier or version will not read, or a record with no path,
    is returned by name rather than dropped: it is unknown, not uninstalled.

    A wrapped iPhone or iPad app has no Contents/Info.plist, so it is read the way the light read
    it.
    """
    installed: Dict[str, str] = {}
    unreadable: List[str] = []
    for app in recorded:
        app_name = str(app.get("app", ""))
        app_path = str(app.get("path", ""))
        if not app_path:
            unreadable.append(app_name)
            continue
        if not os.path.lexists(app_path):
            continue
        wrapped = (
            read_wrapped_app(app_path)
            if os.path.isfile(os.path.join(app_path, WRAPPED_METADATA_RELATIVE_PATH))
            else None
        )
        info_plist = os.path.join(app_path, "Contents", "Info.plist")
        bundle_id = wrapped["bundle_id"] if wrapped else read_bundle_identifier(info_plist)
        version = wrapped["version"] if wrapped else read_bundle_version(info_plist)
        if bundle_id and version:
            installed[bundle_id] = version
        else:
            unreadable.append(app_name)
    return installed, unreadable


def is_creator_studio(app_name: str, bundle_id: str) -> bool:
    """Whether an installed app is an Apple Creator Studio edition, by its name and publisher."""
    return bundle_id.startswith(APPLE_BUNDLE_PREFIX) and app_name.endswith(CREATOR_STUDIO_SUFFIX)


class StoreOffers(TypedDict):
    """The App Store's update table, as read: which bundles it has a row for, and when."""

    # bundle id -> True when the row is an update offered and not yet installed.
    pending: Dict[str, bool]
    refreshed_epoch: float
    error: str


def read_store_offers(database: str = "") -> StoreOffers:
    """The App Store's own record of which updates it offers this account.

    Read from a copy, database and write-ahead log together, so the App Store's live files are
    never opened. `refreshed_epoch` is the newer of the two files' mtimes: the table is rewritten
    on every update check, so it says when the App Store last looked.
    """
    # Resolved at call time, not as a default, so a test's patch of the constant is honored.
    path = os.path.expanduser(database or APP_STORE_DATABASE)
    offers: StoreOffers = {"pending": {}, "refreshed_epoch": 0.0, "error": ""}
    if not os.path.isfile(path):
        offers["error"] = "no App Store update table at {}".format(path)
        return offers
    scratch = tempfile.mkdtemp(prefix="downtimer-appstore-")
    # Held for the stop handler, which ends the process without running the `finally` below.
    child_usage.hold_temporary(scratch)
    try:
        mtimes = []
        for suffix in ("", "-wal", "-shm"):
            source = path + suffix
            if os.path.isfile(source):
                mtimes.append(os.stat(source).st_mtime)
                shutil.copy2(source, os.path.join(scratch, os.path.basename(source)))
        offers["refreshed_epoch"] = max(mtimes)
        connection = sqlite3.connect(os.path.join(scratch, os.path.basename(path)))
        try:
            versions = connection.execute("SELECT * FROM schema_version").fetchall()
            if tuple(APP_STORE_UPDATES_SCHEMA) not in {tuple(row[:2]) for row in versions}:
                offers["error"] = "App Store update table schema is not {} {}".format(
                    *APP_STORE_UPDATES_SCHEMA
                )
                return offers
            rows = connection.execute(
                "SELECT bundle_id, install_date FROM mapi_app_update"
            ).fetchall()
        finally:
            connection.close()
        # A dict comprehension: a row with no install date is an offer still waiting.
        offers["pending"] = {str(bundle): installed is None for bundle, installed in rows}
    except (OSError, sqlite3.Error) as read_error:
        offers["error"] = "App Store update table unreadable: {}".format(read_error)
    finally:
        child_usage.release_temporary(scratch)
        shutil.rmtree(scratch, ignore_errors=True)
    return offers


def offer_hold(listing: StoreListing, bundle_id: str, offers: StoreOffers) -> Tuple[str, str]:
    """(hold, why) for a Creator Studio app the lookup lists newer; ("", why) means it blocks.

    Unconfirmed is never "no update": a table that could not be read, or one the App Store has
    not rewritten since the release, says nothing about whether it was offered.
    """
    if offers["error"]:
        return HOLD_OFFER_UNCONFIRMED, offers["error"]
    released = dtcommon.parse_utc_stamp(listing["released_utc"])
    if released is not None and offers["refreshed_epoch"] < released.timestamp():
        return HOLD_OFFER_UNCONFIRMED, "the App Store has not checked for updates since {}".format(
            listing["released_utc"]
        )
    if offers["pending"].get(bundle_id):
        return "", "the App Store offers it"
    return HOLD_NOT_OFFERED, "the App Store's update table has no offer for {}".format(bundle_id)


def store_hold(
    listing: StoreListing, running_macos: str, grace_days: int, now: datetime.datetime
) -> Tuple[str, str]:
    """(hold, the UTC moment it ends) for an app behind `listing`; ("", "") means it blocks.

    Rule 1: an update the App Store does not offer is something to wait for, and a light may not
    mean "wait". Two kinds are known not to be offered. One needing a newer macOS than this Mac
    runs is never offered here, so it is held with no end - and only for a Mac-only listing, the
    one whose minimum is a macOS version. One released inside the grace window may not be offered
    yet, because the lookup lists a version the moment Apple publishes it, before the storefront
    necessarily offers it; it is held until the window closes, then blocks as before. Only an app
    the App Store's update table does not list as pending reaches this: a pending row blocks.

    Unknown is not recent. A release with no date - Apple gave none, or the cache entry was
    written before dates were recorded - blocks, which is what every app behind the store did
    before the window existed.
    """
    if listing["kind"] == MAC_ONLY_LISTING_KIND and dtcommon.version_is_below(
        running_macos, listing["minimum_os"]
    ):
        return HOLD_NEEDS_NEWER_MACOS, ""
    released = dtcommon.parse_utc_stamp(listing["released_utc"])
    if released is None or grace_days <= 0:
        return "", ""
    blocks_from = released + datetime.timedelta(days=grace_days)
    if now >= blocks_from:
        return "", ""
    return HOLD_RELEASED_RECENTLY, blocks_from.strftime("%Y-%m-%dT%H:%M:%SZ")


def publish_store_records(
    cache_dir: str, records: List[Dict[str, str]], grace_days: int, running_macos: str
) -> None:
    """Write the per-app store comparison beside the other artifacts.

    Resolutions read this instead of re-parsing the light's detail prose, which is what they did
    before and what decision 8 rules out: the wording is not an interface, and the store adam
    ID a per-app link needs was never in it. `grace_days` and `running_macos` are the two inputs
    each record's `store_hold` was decided with, so a held row can say what held it.
    """
    artifacts.publish_or_log(
        os.path.join(cache_dir, STORE_RECORDS_NAME),
        STORE_RECORDS_SCHEMA,
        {"apps": records, "grace_days": grace_days, "running_macos": running_macos},
        "store records not published",
    )


def read_bundle_identifier(plist_path: str) -> str:
    """CFBundleIdentifier, for the bundle-ID fallback the adam ID cannot cover."""
    try:
        with open(plist_path, "rb") as handle:
            contents = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    if not isinstance(contents, dict):
        return ""
    return str(contents.get("CFBundleIdentifier", ""))


def store_bundle_identifier(installed_bundle_id: str) -> str:
    """The identifier the storefront lists this app under, which is not always the installed one.

    A pre-installed iWork app has `com.apple.iWork.Numbers` while its store listing is
    `com.apple.Numbers`, and the receipt points at a *different product record* again - adam
    409203825 for the bundled SKU against 361304891 in the catalog. So neither the receipt nor
    the installed identifier reaches the listing, and the mapping cannot be derived; it is
    observed. iMovie, GarageBand, Xcode and Apple Configurator all resolve from their installed
    identifiers unchanged, so this is specific to iWork rather than to Apple or to bundling.
    """
    return STORE_BUNDLE_ALIASES.get(installed_bundle_id, installed_bundle_id)


def lookup_by_bundle_id(
    bundle_id: str, country: str, retry_policy: Dict[str, Any]
) -> Tuple[StoreListing, str]:
    """(listing, store adam ID) for one bundle ID - `entity=macSoftware` required.

    The listing's version is "" when nothing is listed. Without the entity filter the endpoint
    answers about the iOS listing where one exists, which for a universal app is a different
    version entirely.

    The adam ID comes back because it is the only way to link to *this* app's store page, and
    for an app-bundle member that page is the only route to an update at all - decision 33.
    """
    url = "{}?bundleId={}&entity=macSoftware&country={}".format(
        ITUNES_LOOKUP_URL, store_bundle_identifier(bundle_id), country
    )

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        return fetch_json(url)

    payload, error = dtcommon.retry_with_backoff("itunes-bundle-lookup", attempt, retry_policy)
    if error or not payload:
        return store_listing({}), ""
    results = payload.get("results") or []
    if not results or not isinstance(results[0], dict):
        return store_listing({}), ""
    return store_listing(results[0]), str(results[0].get("trackId", ""))


def store_listing(result: Dict[str, Any]) -> StoreListing:
    """One lookup result's fields, each a string and empty when Apple left it out.

    `{}` gives the listing a lookup that found nothing answers, a fresh one each time.
    """
    return {
        "version": str(result.get("version") or ""),
        "released_utc": str(result.get("currentVersionReleaseDate") or ""),
        "minimum_os": str(result.get("minimumOsVersion") or ""),
        "kind": str(result.get("kind") or ""),
    }


def read_adam_id(app_path: str) -> str:
    """Spotlight already indexes the store's item id; parsing the receipt itself is not needed."""
    code, stdout, _ = dtcommon.run([MDLS, "-raw", "-name", ADAM_ID_ATTRIBUTE, app_path], timeout=30)
    if code != 0:
        return ""
    value = stdout.strip()
    return value if value.isdigit() else ""


def lookup_store_versions(
    adam_ids: List[str], country: str, cache_path: str, retry_policy: Dict[str, Any]
) -> Tuple[Optional[Dict[str, StoreListing]], Optional[str], str]:
    """adam id -> shipping listing, batched and cached. No `entity` filter: it drops results.

    Successes only are ever written. An id Apple does not list is re-asked on every run, because
    remembering "unresolved" would hide an app for a whole TTL the moment Apple started
    publishing it - and Apple omits first-party titles outright today (decision 33). That
    asymmetry is the whole design: a remembered version is merely stale, a remembered miss is
    wrong. When every installed app is a cache hit no request is made at all, which is the
    common case for data that only moves when an app is actually updated.
    """
    cached = read_store_cache(cache_path, country)
    kept = {adam_id: cached[adam_id] for adam_id in adam_ids if adam_id in cached}
    missing = [adam_id for adam_id in adam_ids if adam_id not in kept]
    cache_state = "{}/{} from cache".format(len(kept), len(adam_ids))
    if not missing:
        return listings_only(kept), None, cache_state

    fetched_epoch = int(time.time())
    for batch_start in range(0, len(missing), ITUNES_BATCH_SIZE):
        batch = missing[batch_start : batch_start + ITUNES_BATCH_SIZE]
        url = "{}?id={}&country={}".format(ITUNES_LOOKUP_URL, ",".join(batch), country)

        def attempt(lookup_url: str = url) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
            return fetch_json(lookup_url)

        payload, error = dtcommon.retry_with_backoff("itunes-lookup", attempt, retry_policy)
        if error or payload is None:
            return None, error or "lookup returned nothing", cache_state
        for result in payload.get("results", []):
            if not isinstance(result, dict):
                continue
            track_id = result.get("trackId")
            listing = store_listing(result)
            if track_id is not None and listing["version"]:
                entry: Dict[str, Any] = dict(listing)
                entry["fetched_epoch"] = fetched_epoch
                kept[str(track_id)] = entry

    write_error = write_store_cache(cache_path, country, kept)
    if write_error:
        # The next run re-asks Apple. Wasteful, never wrong.
        dtcommon.log("store versions not cached: " + write_error)
    return listings_only(kept), None, "{}, {} asked of Apple".format(cache_state, len(missing))


def read_store_cache(cache_path: str, country: str) -> Dict[str, Dict[str, Any]]:
    """adam id -> a StoreListing plus fetched_epoch, for entries inside the convergence window.

    Storefront-scoped, not merged: the same adam id ships a different version per country, so a
    changed mac_app_store_country discards every entry rather than mixing two storefronts.

    An entry written before the release date, minimum OS and kind were recorded reads them as
    empty, which store_hold treats as a release of unknown age: it blocks, as every app behind
    the store did then, until the entry ages out of the window and is re-asked with them.
    """
    payload = read_json_object(cache_path)
    if payload is None or str(payload.get("country", "")) != country:
        return {}
    stored = payload.get("versions")
    if not isinstance(stored, dict):
        return {}
    now = int(time.time())
    fresh: Dict[str, Dict[str, Any]] = {}
    for adam_id, record in stored.items():
        if not isinstance(record, dict):
            continue
        fetched = record.get("fetched_epoch")
        version = record.get("version")
        if not isinstance(fetched, int) or not version:
            continue
        if now - fetched > WIDEST_CONVERGENCE_WINDOW_SECONDS:
            continue
        fresh[str(adam_id)] = {
            "version": str(version),
            "released_utc": str(record.get("released_utc", "")),
            "minimum_os": str(record.get("minimum_os", "")),
            "kind": str(record.get("kind", "")),
            "fetched_epoch": fetched,
        }
    return fresh


def listings_only(records: Dict[str, Dict[str, Any]]) -> Dict[str, StoreListing]:
    """Drop the per-entry timestamps callers outside this module have no use for."""
    # A dict comprehension building one StoreListing per cached entry.
    return {
        adam_id: {
            "version": str(record["version"]),
            "released_utc": str(record.get("released_utc", "")),
            "minimum_os": str(record.get("minimum_os", "")),
            "kind": str(record.get("kind", "")),
        }
        for adam_id, record in records.items()
    }


def write_store_cache(
    cache_path: str, country: str, records: Dict[str, Dict[str, Any]]
) -> Optional[str]:
    """Successes only, each with the epoch it was fetched at rather than one map-wide stamp.

    Per-entry stamps are what let a cache hit keep its original age: restamping on read would
    extend the TTL indefinitely and the version would never be re-asked. No `.meta.json` sidecar
    here, unlike the feeds - the timestamps that decide freshness are inside the file, so there
    is no separate provenance to record. `records` is already scoped to the installed apps, which
    is what prunes an uninstalled one instead of letting the file grow forever.
    """
    payload = {
        "schema": CACHE_META_SCHEMA,
        "written_utc": dtcommon.utc_stamp(),
        "country": country,
        "versions": records,
    }
    parent = os.path.dirname(cache_path)
    try:
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as directory_error:
        return "{}: {}".format(cache_path, directory_error)
    return artifacts.write_json_atomically(cache_path, payload) or None


def fetch_json(url: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Unconditional, unlike the feeds: the lookup endpoint keys on an id list that varies per
    run, so there is no stable document for an ETag to describe. TTL caching above is the lever
    that applies here instead."""
    code, stdout, stderr = dtcommon.run(
        [CURL, "-q", "-sfL", "--max-time", "30", url], timeout=FEED_TIMEOUT
    )
    if code != 0:
        return None, "curl {} for {}: {}".format(code, url, stderr.strip()[:120])
    try:
        payload = json.loads(stdout)
    except ValueError as decode_error:
        return None, "{} was not valid JSON: {}".format(url, decode_error)
    return payload if isinstance(payload, dict) else {}, None
