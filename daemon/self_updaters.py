"""Apps that update themselves, compared against their own updater's feed.

Light 3's remedy for a third-party app is an autopkg `.install`, and an app with no `.install` -
`no_install_recipe` or `no_recipe` in the map - had no version compared at all: Cursor sat at
3.25.9 while its own update service answered 3.28.7, and the only row naming it said
`autopkg search Cursor`. Most such apps have an updater of their own, and that updater is a
known resolution - open the app and it updates - so an app behind its own feed fails the light,
the way a self-updating CLI tool is tracked under decision 38.

Two sources, and neither is guessed:

  Sparkle    the `SUFeedURL` the app's Info.plist declares, read by the provenance helper in the
             same pass that reads its signature; an appcast is a documented format, so any app
             declaring one is read without a table
  curated    an explicit table of feeds no bundle declares: update services that publish a
             version but no standard format (Squirrel and ToDesktop builds such as Cursor), and
             appcasts a Sparkle app sets in code (VirtualBuddy). Never inferred: an endpoint is
             added once somebody has looked at what it returns, and never one the app picks per
             install, since what one install is offered is not what another is

An app with an updater framework and no feed from either is asked through its autopkg `.download`
recipe instead, when it has one that runs only autopkg's own processors: that recipe's `--check`
learns the release the updater would offer. With none of the three, it is reported as such and
never compared - Sparkle apps that set their feed in code and Squirrel apps outside the table.
Every row hands over Open App, because the updater is what closes the gap: knowing before the app
is wanted is the point.

A release a curated service names follows light 3's cooldown, as a recipe's does (decision *A
release an update service names follows the same cooldown as a recipe's*): with `holds`, every
answer is recorded by version in `release-first-seen.json`, and a `behind` record gets the
`release_hold` `release_holds.hold_for_service` decides. A `cooling` one is reported in its own
row and blocks nothing until the wait, the gap, the 72-hour limit and the Tuesday/Thursday
preference say it may. The service's own release date is not read.

The feed is the vendor's own update channel, so this is as trustworthy as the updater that acts on
it, and no more: nothing here downloads, installs or runs anything. The window opens the app.
"""

import functools
import json
import os
import re
import time
import unicodedata
import xml.etree.ElementTree as ElementTree
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NotRequired,
    Optional,
    Sequence,
    Tuple,
    TypedDict,
)

import app_usage
import artifacts
import checks_apple
import cli_tools
import dtcommon
import hold_rows
import release_holds
from resolution_model import (
    TIER_PER_ITEM,
    TIER_READ_OUTPUT,
    Resolution,
    Verification,
    item,
    make_resolution,
)

CATEGORY = "self-updating"
# The map states whose apps have no autopkg channel: these are the only ones asked. An app autopkg
# installs keeps autopkg as its channel, and every managed state is somebody else's. A suite's
# component has no `.install` of its own, so its own updater, where it declares one, is asked too.
ELIGIBLE_STATES = ("no_install_recipe", "no_recipe", "suite_component")
# The states whose channel is an autopkg `.install`. With autopkg missing that channel cannot run
# on this Mac, so their own updater's feed is asked too, as theirs is the only channel left.
AUTOPKG_CHANNEL_STATES = ("ready", "needs_override", "needs_repo")
UPDATER_SPARKLE = "sparkle"
UPDATER_SQUIRREL = "squirrel"
FEED_SPARKLE = "sparkle-appcast"
FEED_JSON_VERSION = "json-version"
# The app's autopkg `.download` recipe, asked with `--check`; `feed_url` is its identifier.
FEED_DOWNLOAD_RECIPE = "autopkg-download"
# The feeds cache key for a recipe's answer, which has no URL. "-stable" because an answer
# cached before `STABLE_CHANNEL_INPUTS` existed can name a beta.
RECIPE_CACHE_PREFIX = "autopkg-recipe-stable:"
# Feeds no bundle declares, by bundle identifier: an update service with no standard format, or a
# Sparkle appcast an app sets in code. Each entry is a measurement: the URL answered as `kind`
# reads it, compared against the installed version named. A feed the app chooses per install (a
# rollout bucket, an installation id) is never an entry, because what one install is offered is
# not what another is: ChatGPT and OrbStack are left out for that reason. A newer release any
# entry names is held by light 3's cooldown (`release_holds.hold_for_service`); `install_early`,
# where present, is how the app's own updater installs it before the wait ends.
CURATED_FEEDS: Dict[str, Dict[str, str]] = {
    # VirtualBuddy sets its feed in code: VirtualCore names `?channel=release` and `?channel=beta`,
    # chosen by its `updateChannel` preference, which is `release` unless changed. Release is
    # asked, the stable channel every updater here is compared on. Measured 2026-12-15: 2.2.1
    # (430) against an installed 2.2.1 (430), where its `.download` recipe's check downloads the
    # release through GitHub.
    "codes.rambo.VirtualBuddy": {
        "kind": FEED_SPARKLE,
        "url": "https://su.virtualbuddy.app/appcast.xml?channel=release",
    },
    # Cursor (ToDesktop over Squirrel). Measured 2026-11-04: {"version":"3.28.7", ...} against an
    # installed 3.25.9, CFBundleShortVersionString and CFBundleVersion both 3.25.9.
    "com.todesktop.230313mzl4w4u92": {
        "kind": FEED_JSON_VERSION,
        "url": "https://api2.cursor.sh/updates/api/download/stable/darwin-universal/cursor",
        "field": "version",
    },
    # GitHub Desktop (Squirrel.Mac). Measured 2026-12-15: {"url": ..., "version": "4.0.0", ...}
    # against an installed 4.0.0, CFBundleShortVersionString and CFBundleVersion both 4.0.0. The
    # service answers 404 without `version` and 204 (no update) to any version, 3.0.0 included,
    # unless `skipGuidCheck=1` lifts the staged rollout its per-install guid gates; `0.0.0` asks
    # for the newest release whatever is installed. So the answer names a release the app's own
    # background check may not offer yet, a staged rollout the cooldown's wait stands in for.
    # About -> Check for Updates calls `checkForUpdates(false, true)`, which skips the guid check
    # (`onCheckForNonStaggeredUpdates` in desktop's `app.tsx`), so it installs the release now.
    "com.github.GitHubClient": {
        "kind": FEED_JSON_VERSION,
        "url": "https://central.github.com/api/deployments/desktop/desktop/latest"
        "?version=0.0.0&env=production&skipGuidCheck=1",
        "field": "version",
        "install_early": (
            "GitHub Desktop > About GitHub Desktop > Check for Updates, which skips the staged "
            "rollout"
        ),
    },
    # Slack (Squirrel.Mac). Its updater asks `should-i-update`, which redirects here, with
    # `os_version` set to Node's `os.release()`, the Darwin kernel release, so the URL carries
    # this Mac's (DARWIN_PLACEHOLDER) rather than one Mac's for all. Measured 2026-12-18 with
    # 27.3.0: {"ok":true,"update_available":true,"version":"4.53.304",...} to `version=0.0.0`,
    # against an installed 4.53.304 (CFBundleVersion 453000304, an encoding, so the marketing
    # version is the one compared); `invalid_arguments` without `channel`. Its updater releases
    # in stages too, which the cooldown's wait stands in for. Slack is munki's on this Mac, so
    # neither survey asks it here yet.
    "com.tinyspeck.slackmacgap": {
        "kind": FEED_JSON_VERSION,
        "url": "https://slack.com/api/desktop.releases.update"
        "?platform=darwin&version=0.0.0&os_version={darwin}&channel=prod",
        "field": "version",
    },
}
# Filled with this Mac's Darwin release (`os.uname().release`, 27.3.0 on macOS 27.3) where a
# curated URL contains it, by `curated_url`. Read locally; nothing is asked to learn it.
DARWIN_PLACEHOLDER = "{darwin}"
SPARKLE_NAMESPACE = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
# The `sparkle:os` values Sparkle's own macOS filter accepts; absent means macOS too.
SPARKLE_MACOS_NAMES = ("macos", "osx")
# An appcast measured here is under 2 KB; a cap three orders larger refuses only what is not one.
MAX_FEED_BYTES = 2_000_000
# Refused before parsing: ElementTree expands internal entities, and no appcast needs a DOCTYPE.
DOCTYPE_PATTERN = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
CURL_MAX_TIME = "20"
CURL_TIMEOUT_SECONDS = 30
# How long a feed's answer is trusted. Apps release on the order of weeks; light 3 runs hourly.
FEED_TTL_HOURS = 12
FEEDS_CACHE_NAME = "self-updater-feeds.json"
FEEDS_CACHE_SCHEMA = 1
RECORDS_NAME = "self-updaters.json"
RECORDS_SCHEMA = 1
STATE_BEHIND = "behind"
STATE_CURRENT = "current"
# The newest release needs a newer macOS than this Mac runs: nothing here can install it.
STATE_HELD = "held"
STATE_UNKNOWN = "unknown"
# An updater is there, and no feed this module can read is declared.
STATE_NOT_DECLARED = "not_declared"
STATES = (
    STATE_BEHIND,
    STATE_CURRENT,
    STATE_HELD,
    STATE_UNKNOWN,
    STATE_NOT_DECLARED,
)

# (status, body, error) for one GET.
Fetcher = Callable[[str], Tuple[int, bytes, str]]
# A map entry -> {"version", "build", "source"} its `.download` recipe offers, or {"error": why}.
RecipeOffer = Callable[[Mapping[str, Any]], Dict[str, Any]]


class UpdaterRecord(TypedDict):
    """One app's path through its own updater's feed, as self-updaters.json records it."""

    app: str
    path: str
    bundle_id: str
    updater: str
    feed_kind: str
    feed_url: str
    installed_version: str
    installed_build: str
    latest_version: str
    latest_build: str
    minimum_os: str
    state: str
    note: str
    # When the feed figure was fetched, and set only when this run could not fetch it again.
    carried_from_utc: str
    # Light 3's cooldown hold on a `behind` record of a curated service (`release_holds`).
    release_hold: NotRequired[Dict[str, Any]]


def survey(
    entries: Sequence[Mapping[str, Any]],
    updaters: Mapping[str, str],
    sparkle_feeds: Mapping[str, str],
    running_macos: str,
    support_dir: str,
    retry_policy: Mapping[str, Any],
    fetcher: Optional[Fetcher] = None,
    recipe_offer: Optional[RecipeOffer] = None,
    eligible_states: Sequence[str] = ELIGIBLE_STATES,
    holds: Optional[release_holds.Pass] = None,
) -> List[UpdaterRecord]:
    """A record for every eligible app with an updater or a curated feed; others are not asked.

    `updaters` and `sparkle_feeds` are the provenance helper's per-path answers. The cache is read
    once and written once, and an entry inside FEED_TTL_HOURS is not asked again. `recipe_offer`
    answers an updater that declares no readable feed from the app's `.download` recipe; None
    leaves those `not_declared`. `eligible_states` widens to AUTOPKG_CHANNEL_STATES when autopkg
    is missing. `holds` is light 3's cooldown pass, which records each curated service's answer
    and holds a `behind` record (`hold_service`); None holds nothing.
    """
    fetch = fetcher or curl_fetch
    cache = load_cache(support_dir)
    changed = False
    records: List[UpdaterRecord] = []
    for entry in sorted(entries, key=lambda found: str(found.get("path", ""))):
        if entry.get("state") not in eligible_states:
            continue
        # Unused apps already block as removals under apps_unused, and Open App - this row's
        # remedy - would reset the very usage that names them. jetbrains_toolbox sets them aside
        # for the same reason.
        if entry.get("usage") == app_usage.VERDICT_UNUSED:
            continue
        path = str(entry.get("path", ""))
        bundle_id = str(entry.get("bundle_id", ""))
        curated = CURATED_FEEDS.get(bundle_id)
        updater = str(updaters.get(path, ""))
        if not updater and not curated:
            continue
        record = new_record(entry, updater)
        records.append(record)
        if curated:
            record["feed_kind"], record["feed_url"] = curated["kind"], curated_url(curated)
        elif sparkle_feeds.get(path):
            record["feed_kind"], record["feed_url"] = FEED_SPARKLE, str(sparkle_feeds[path])
        else:
            undeclared = "{} updater, and no feed it declares that this can read".format(
                updater.capitalize() or "an"
            )
            recipe = str(entry.get("download_recipe", ""))
            if recipe_offer is None or not recipe:
                record["state"], record["note"] = STATE_NOT_DECLARED, undeclared
                continue
            record["feed_kind"], record["feed_url"] = FEED_DOWNLOAD_RECIPE, recipe
            answer, refreshed = recipe_answer(entry, recipe, cache, recipe_offer)
            changed = changed or refreshed
            if answer.get("error"):
                # Still not declared: the recipe was the fallback, and its reason is added.
                record["state"] = STATE_NOT_DECLARED
                record["note"] = "{}; {}".format(undeclared, answer["error"])
                continue
            settle(record, answer)
            continue
        answer, refreshed = feed_answer(record, curated, running_macos, cache, retry_policy, fetch)
        changed = changed or refreshed
        settle(record, answer)
        hold_service(record, curated, holds)
    if changed:
        save_cache(support_dir, cache)
    return records


def new_record(entry: Mapping[str, Any], updater: str) -> UpdaterRecord:
    path = str(entry.get("path", ""))
    short, build = installed_versions(path)
    return {
        "app": str(entry.get("app", "")) or os.path.basename(path),
        "path": path,
        "bundle_id": str(entry.get("bundle_id", "")),
        "updater": updater,
        "feed_kind": "",
        "feed_url": "",
        "installed_version": short or str(entry.get("installed_version", "")),
        "installed_build": build,
        "latest_version": "",
        "latest_build": "",
        "minimum_os": "",
        "state": STATE_UNKNOWN,
        "note": "",
        "carried_from_utc": "",
    }


def curated_url(curated: Mapping[str, str], darwin: Optional[str] = None) -> str:
    """A curated entry's URL with DARWIN_PLACEHOLDER filled from this Mac's Darwin release.

    A service that answers by OS, as Slack's does, offers what the Mac asking can run, so one
    Darwin release written into the table would be true of one Mac and wrong for the rest.
    """
    url = str(curated["url"])
    if DARWIN_PLACEHOLDER not in url:
        return url
    release = os.uname().release if darwin is None else darwin
    return url.replace(DARWIN_PLACEHOLDER, release)


def installed_versions(path: str) -> Tuple[str, str]:
    """(CFBundleShortVersionString, CFBundleVersion), "" for either the bundle does not say."""
    plist = dtcommon.read_plist_file(os.path.join(path, "Contents", "Info.plist"))
    return (
        str(plist.get("CFBundleShortVersionString", "") or ""),
        str(plist.get("CFBundleVersion", "") or ""),
    )


def feed_answer(
    record: UpdaterRecord,
    curated: Optional[Mapping[str, str]],
    running_macos: str,
    cache: Dict[str, Dict[str, Any]],
    retry_policy: Mapping[str, Any],
    fetch: Fetcher,
) -> Tuple[Dict[str, Any], bool]:
    """(answer, whether the cache changed). An answer has version, build, minimum_os or error.

    A fresh cache entry answers without a fetch. A failed fetch keeps an older entry, marked
    `carried`, rather than turning a measured lag into unknown - and never into current.
    """
    url = record["feed_url"]
    held = cache.get(url)
    now = int(time.time())
    if isinstance(held, dict) and now - int(held.get("checked_epoch", 0)) < FEED_TTL_HOURS * 3600:
        return dict(held), False

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        status, body, error = fetch(url)
        if error:
            return None, error
        if status != 200:
            return None, "HTTP {} from {}".format(status, url)
        parsed = (
            parse_json_version(body, (curated or {}).get("field", "version"))
            if record["feed_kind"] == FEED_JSON_VERSION
            else parse_appcast(body, running_macos)
        )
        # A malformed feed is returned rather than retried: asking again gets the same document.
        return parsed, None

    answer, error = dtcommon.retry_with_backoff(
        "self-updater-" + record["app"],
        attempt,
        dict(retry_policy),
        stop_on=lambda message: message.startswith("HTTP 4"),
    )
    if error or answer is None:
        if isinstance(held, dict) and not held.get("error"):
            return dict(held, carried=True, fetch_error=str(error)), False
        return {"error": str(error or "no answer")}, False
    answer = dict(answer, checked_epoch=now)
    if answer.get("error"):
        return answer, False
    cache[url] = answer
    return answer, True


def recipe_answer(
    entry: Mapping[str, Any],
    recipe: str,
    cache: Dict[str, Dict[str, Any]],
    recipe_offer: RecipeOffer,
) -> Tuple[Dict[str, Any], bool]:
    """(answer, whether the cache changed), as `feed_answer` for a feed, keyed by the recipe.

    The same TTL as a feed, because a `--check` costs a download where a feed costs one GET. A
    failed check keeps an older answer, marked `carried`, and never becomes current by itself.
    """
    key = RECIPE_CACHE_PREFIX + recipe
    held = cache.get(key)
    now = int(time.time())
    if isinstance(held, dict) and now - int(held.get("checked_epoch", 0)) < FEED_TTL_HOURS * 3600:
        return dict(held), False
    answer = recipe_offer(entry)
    if answer.get("error"):
        if isinstance(held, dict) and not held.get("error"):
            return dict(held, carried=True, fetch_error=str(answer["error"])), False
        return answer, False
    answer = dict(answer, checked_epoch=now)
    cache[key] = answer
    return answer, True


def settle(record: UpdaterRecord, answer: Mapping[str, Any]) -> None:
    """The state, from what the feed answered against what the bundle says it is."""
    if answer.get("error"):
        record["state"] = STATE_UNKNOWN
        record["note"] = str(answer["error"])
        return
    record["latest_version"] = str(answer.get("version", "") or "")
    record["latest_build"] = str(answer.get("build", "") or "")
    record["minimum_os"] = str(answer.get("minimum_os", "") or "")
    if answer.get("carried"):
        record["carried_from_utc"] = cli_tools.epoch_stamp(int(answer.get("checked_epoch", 0)))
        record["note"] = "the feed did not answer this run ({}); its figure is as fetched {}"
        record["note"] = record["note"].format(
            answer.get("fetch_error", ""), record["carried_from_utc"]
        )
    currency = record_currency(record)
    if currency == cli_tools.CURRENCY_BEHIND:
        record["state"] = STATE_BEHIND
    elif currency == cli_tools.CURRENCY_CURRENT:
        record["state"] = STATE_HELD if answer.get("held_newer") else STATE_CURRENT
        if answer.get("held_newer"):
            record["note"] = (
                "{} needs macOS {}; this Mac's newest supported release is installed".format(
                    answer["held_newer"], answer.get("held_minimum_os", "")
                )
            )
    else:
        record["state"] = STATE_UNKNOWN
        record["note"] = record["note"] or (
            "the installed {} and the feed's {} do not compare".format(
                record["installed_build"] or record["installed_version"],
                record["latest_build"] or record["latest_version"],
            )
        )


def hold_service(
    record: UpdaterRecord,
    curated: Optional[Mapping[str, str]],
    holds: Optional[release_holds.Pass],
) -> None:
    """Record a curated service's answer in the cooldown pass, and hold a `behind` record.

    A feed the bundle declares, or a `.download` recipe's answer, is not a service and is never
    held. With no figure there is nothing to record, so an unread feed records nothing.
    """
    if holds is None or not curated or not record["latest_version"]:
        return
    hold = release_holds.hold_for_service(
        holds,
        record["bundle_id"],
        record["installed_version"],
        record["latest_version"],
        record["state"] == STATE_BEHIND,
        install_early=str(curated.get("install_early", "")),
    )
    if hold is not None:
        record["release_hold"] = hold


def record_currency(record: Mapping[str, Any]) -> str:
    """The installed figures against the feed's, as cli_tools currency, as Sparkle orders them.

    Sparkle offers an item when its sparkle:version orders above the bundle's CFBundleVersion by
    SUStandardVersionComparator, so with both builds present that comparison is the verdict:
    offered is behind, because the app's own updater will install it, whatever the schemes. Not
    offered is current only where it shows the app is current: both builds in one numbering
    scheme, or the marketing versions equal. A plain 1234 orders above a dotted 2.4.0, so
    Sparkle offers nothing, yet nothing shows the two count the same thing - that is unknown.
    Marketing versions decide only when the feed gives no build.
    """
    installed_build = str(record.get("installed_build", "") or "")
    latest_build = str(record.get("latest_build", "") or "")
    installed_version = str(record.get("installed_version", "") or "")
    latest_version = str(record.get("latest_version", "") or "")
    if installed_build and latest_build:
        order = sparkle_compare(installed_build, latest_build)
        if order < 0:
            return cli_tools.CURRENCY_BEHIND
        if order == 0 or same_scheme(installed_build, latest_build):
            return cli_tools.CURRENCY_CURRENT
        # A feed with no shortVersionString puts its marketing figure in sparkle:version.
        marketing = latest_version or latest_build
        if installed_version and dtcommon.version_key(installed_version) == dtcommon.version_key(
            marketing
        ):
            return cli_tools.CURRENCY_CURRENT
        return cli_tools.CURRENCY_UNKNOWN
    return cli_tools.compare_currency(installed_version, latest_version)


def same_scheme(installed: str, latest: str) -> bool:
    """Whether two build figures are both dotted or both a plain counter."""
    return ("." in installed) == ("." in latest)


def sparkle_parts(version: str) -> List[str]:
    """SUStandardVersionComparator's split: runs of digits or of letters, each separator alone.

    A dash ends the version, as Sparkle stops reading at one.
    """
    parts: List[str] = []
    for character in version:
        kind = sparkle_kind(character)
        if kind == "dash":
            break
        if parts and kind in ("number", "string") and sparkle_kind(parts[-1][0]) == kind:
            parts[-1] += character
        else:
            parts.append(character)
    return parts


def sparkle_kind(character: str) -> str:
    if character == "-":
        return "dash"
    # decimalDigitCharacterSet is Unicode Nd. str.isdigit also accepts superscripts such as ²,
    # which int() refuses, and one such bundle raised out of survey and failed all of light 3.
    if unicodedata.category(character) == "Nd":
        return "number"
    # NSCharacterSet's punctuation set is Unicode's P categories; a symbol such as + is a string.
    if character == "." or character.isspace() or unicodedata.category(character).startswith("P"):
        return "separator"
    return "string"


def sparkle_compare(installed: str, latest: str) -> int:
    """-1, 0 or 1 as SUStandardVersionComparator orders `installed` against `latest`.

    Ported from Sparkle 2's comparator, balancing included: the leading number-and-period runs
    are padded to one length with 0 and ".", so 1.0 equals 1.0.0. Past the shorter version, a
    trailing letter run makes the longer one older (1.0 beta < 1.0) and anything else newer.
    """
    left, right = sparkle_parts(installed), sparkle_parts(latest)
    for shorter, longer in ((left, right), (right, left)):
        # The count of leading number and period parts, which balancing pads to equal.
        short_count = next(
            (index for index, part in enumerate(shorter) if not leading_part(part)), len(shorter)
        )
        long_count = next(
            (index for index, part in enumerate(longer) if not leading_part(part)), len(longer)
        )
        for index in range(short_count, long_count):
            shorter.insert(index, "." if longer[index] == "." else "0")
    for left_part, right_part in zip(left, right):
        left_kind, right_kind = sparkle_kind(left_part[0]), sparkle_kind(right_part[0])
        if left_kind == right_kind:
            if left_kind == "number" and int(left_part) != int(right_part):
                return -1 if int(left_part) < int(right_part) else 1
            if left_kind == "string" and left_part != right_part:
                return -1 if left_part < right_part else 1
            continue
        if right_kind == "string":
            return 1
        if left_kind == "string":
            return -1
        return 1 if left_kind == "number" else -1
    if len(left) == len(right):
        return 0
    longer_is_left = len(left) > len(right)
    extra = (left if longer_is_left else right)[min(len(left), len(right))]
    newer = sparkle_kind(extra[0]) != "string"
    return (1 if newer else -1) if longer_is_left else (-1 if newer else 1)


def leading_part(part: str) -> bool:
    return part == "." or sparkle_kind(part[0]) == "number"


def parse_appcast(body: bytes, running_macos: str) -> Dict[str, Any]:
    """The newest default-channel item this macOS can run, from a Sparkle appcast.

    Items on a named channel (`sparkle:channel`, a beta track) are skipped: an app only offers
    them to somebody who opted in, which nothing here can see. An item whose
    `minimumSystemVersion` is above the running macOS is held rather than offered, and its version
    is kept so the record can say a newer release exists. An item whose `maximumSystemVersion` is
    below it is skipped, as Sparkle skips it: this Mac can never install it, so it is not a newer
    release this Mac is behind (rule 1), nor a held one, since no macOS update reaches it.
    """
    if len(body) > MAX_FEED_BYTES:
        return {"error": "feed is {} bytes, over the {} cap".format(len(body), MAX_FEED_BYTES)}
    if DOCTYPE_PATTERN.search(body):
        return {"error": "feed declares a DOCTYPE or ENTITY, which no appcast needs; not parsed"}
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as parse_error:
        return {"error": "feed is not well-formed XML: {}".format(parse_error)}
    offered: List[Dict[str, str]] = []
    held: List[Dict[str, str]] = []
    capped = 0
    for element in root.iter("item"):
        if element.find(SPARKLE_NAMESPACE + "channel") is not None:
            continue
        found = appcast_item(element)
        # Sparkle offers an item only when sparkle:os is absent, macos or osx; a cross-platform
        # feed's Windows build is otherwise the newest release and this Mac reads as behind it.
        if found["os"] and found["os"].lower() not in SPARKLE_MACOS_NAMES:
            continue
        if not found["build"] and not found["version"]:
            continue
        ceiling = found["maximum_os"]
        if ceiling and running_macos and dtcommon.version_is_below(ceiling, running_macos):
            capped += 1
            continue
        needs = found["minimum_os"]
        if needs and running_macos and dtcommon.version_is_below(running_macos, needs):
            held.append(found)
        else:
            offered.append(found)
    if not offered and not held and capped:
        return {
            "error": "every release in the feed has a maximumSystemVersion below {}".format(
                running_macos
            )
        }
    if not offered and not held:
        return {"error": "feed lists no release with a version"}
    if not offered:
        return {
            "error": "every release in the feed needs a newer macOS than {}".format(running_macos)
        }
    # Sparkle's order, the one record_currency compares with: version_key reads 1.2b3.1 above
    # 1.2.0.1, and a beta chosen as newest is older than the installed 1.2 the updater moves past.
    newest = max(offered, key=item_order)
    answer: Dict[str, Any] = dict(newest)
    if held:
        newest_held = max(held, key=item_order)
        if compare_items(newest_held, newest) > 0:
            answer["held_newer"] = newest_held["version"] or newest_held["build"]
            answer["held_minimum_os"] = newest_held["minimum_os"]
    return answer


def appcast_item(element: Any) -> Dict[str, str]:
    """version, build, minimum_os and maximum_os, from an item's elements or enclosure attributes.

    Sparkle 2 writes them as elements; Sparkle 1 feeds put version and shortVersionString on the
    enclosure, and both are still published.
    """
    enclosure = element.find("enclosure")
    attributes = enclosure.attrib if enclosure is not None else {}

    def value(name: str) -> str:
        child = element.find(SPARKLE_NAMESPACE + name)
        if child is not None and (child.text or "").strip():
            return str(child.text).strip()
        return str(attributes.get(SPARKLE_NAMESPACE + name, "")).strip()

    return {
        "build": value("version"),
        "version": value("shortVersionString"),
        "minimum_os": value("minimumSystemVersion"),
        "maximum_os": value("maximumSystemVersion"),
        "os": value("os"),
    }


def item_figure(found: Mapping[str, str]) -> str:
    return found.get("build") or found.get("version") or "0"


def compare_items(left: Mapping[str, str], right: Mapping[str, str]) -> int:
    return sparkle_compare(item_figure(left), item_figure(right))


# functools.cmp_to_key turns compare_items' -1/0/1 into a sort key for max().
item_order = functools.cmp_to_key(compare_items)


def parse_json_version(body: bytes, field: str) -> Dict[str, Any]:
    """{"version": ...} from a curated service's JSON, or why there is none.

    A date the service gives is not read: the cooldown counts from when downtimer first saw the
    release, never from a vendor's date.
    """
    if len(body) > MAX_FEED_BYTES:
        return {"error": "answer is {} bytes, over the {} cap".format(len(body), MAX_FEED_BYTES)}
    try:
        document = json.loads(body.decode("utf-8", "replace"))
    except ValueError as parse_error:
        return {"error": "answer is not JSON: {}".format(parse_error)}
    if not isinstance(document, dict):
        return {"error": "answer is not a JSON object: {}".format(type(document).__name__)}
    version = str(document.get(field, "") or "")
    if not version:
        return {"error": "answer has no {!r}".format(field)}
    return {"version": version, "build": "", "minimum_os": ""}


def curl_fetch(url: str) -> Tuple[int, bytes, str]:
    """curl with `-q` so no ~/.curlrc adds a header; no credential is ever sent to a feed."""
    code, stdout, stderr = dtcommon.run(
        [
            checks_apple.CURL,
            "-q",
            "-sS",
            "-L",
            "-D",
            "-",
            "--max-time",
            CURL_MAX_TIME,
            "-H",
            "User-Agent: downtimer",
            url,
        ],
        timeout=CURL_TIMEOUT_SECONDS,
    )
    if code != 0:
        return 0, b"", "curl {} for {}: {}".format(code, url, stderr.strip()[:120])
    status, _, body = checks_apple.split_curl_response(stdout)
    return status, body.encode("utf-8"), ""


def load_cache(support_dir: str) -> Dict[str, Dict[str, Any]]:
    if not support_dir:
        return {}
    document, error = artifacts.load(
        os.path.join(support_dir, FEEDS_CACHE_NAME), FEEDS_CACHE_SCHEMA
    )
    feeds = document.get("feeds") if not error else None
    # A dict comprehension keeping the cached answers that are dicts, as written.
    return {
        str(url): dict(answer) for url, answer in (feeds or {}).items() if isinstance(answer, dict)
    }


def save_cache(support_dir: str, cache: Mapping[str, Mapping[str, Any]]) -> None:
    if not support_dir:
        return
    error = artifacts.publish(
        os.path.join(support_dir, FEEDS_CACHE_NAME), FEEDS_CACHE_SCHEMA, {"feeds": dict(cache)}
    )
    if error:
        dtcommon.log("autopkg: self-updater feeds not cached: " + error)


def publish(support_dir: str, records: List[UpdaterRecord]) -> None:
    """The per-app outcome, for the resolver, which reads artifacts and never prose."""
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"apps": records},
        "self-updater records not published",
    )


def blocking(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Behind its own feed: the updater is a known resolution, so these fail light 3.

    A record the cooldown holds (`release_holds.is_cooling`) is reported and fails nothing.
    """
    return [
        record
        for record in records
        if record.get("state") == STATE_BEHIND and not release_holds.is_cooling(record)
    ]


def describe(records: Sequence[UpdaterRecord]) -> List[str]:
    """One summary line, then each app that is not plainly current."""
    if not records:
        return []
    # A dict comprehension counting the records per state.
    counts = {state: sum(1 for record in records if record["state"] == state) for state in STATES}
    cooling = sum(
        1
        for record in records
        if record["state"] == STATE_BEHIND and release_holds.is_cooling(record)
    )
    lines = [
        "  self-updating apps: {} with an updater and no autopkg .install; {} behind their own "
        "feed, {} behind a release still cooling, {} current, {} held for a newer macOS, {} "
        "unknown, {} with no readable feed".format(
            len(records),
            counts[STATE_BEHIND] - cooling,
            cooling,
            counts[STATE_CURRENT],
            counts[STATE_HELD],
            counts[STATE_UNKNOWN],
            counts[STATE_NOT_DECLARED],
        )
    ]
    for record in records:
        if record["state"] == STATE_CURRENT:
            continue
        lines.append("    {}: {}".format(record["app"], describe_record(record)))
    return lines


def describe_record(record: Mapping[str, Any]) -> str:
    installed = record.get("installed_version") or "?"
    if record.get("state") == STATE_BEHIND:
        latest = record.get("latest_version") or record.get("latest_build")
        text = "{} -> {}".format(installed, latest)
    elif record.get("state") == STATE_CURRENT:
        text = "{}, current".format(installed)
    else:
        text = "{} ({})".format(installed, record.get("note") or record.get("state"))
    if record.get("feed_kind") == FEED_DOWNLOAD_RECIPE and record.get("state") in (
        STATE_BEHIND,
        STATE_CURRENT,
    ):
        text += " (by its .download recipe's check, {})".format(record.get("feed_url"))
    if record.get("carried_from_utc") and record.get("state") != STATE_UNKNOWN:
        text += " (feed as of {})".format(record.get("carried_from_utc"))
    return text


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """Apps behind their own feed, which block; the ones the cooldown holds and the ones their
    feed cannot settle, which do not.

    `records` is a re-check's fresh reading; absent, the light's artifact is read. A hold is the
    light's, read and never decided again.
    """
    if records is None:
        records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "apps")
    records = sorted(records, key=lambda record: str(record.get("app", "")))
    artifacts.unhandled(
        "self-updater state", [str(record.get("state", "")) for record in records], STATES
    )
    found: List[Resolution] = []
    behind = blocking(records)
    if behind:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_READ_OUTPUT,
                blocks_light=True,
                key="self-updating.behind",
                detail=(
                    "No autopkg .install that runs on this Mac covers these, and each has an"
                    " updater of its own; its feed, or where it declares none its autopkg"
                    " .download recipe's check, names a newer release than the one installed."
                    " Opening the app hands the update to that updater, which is the vendor's own"
                    " channel, before you need the app."
                ),
                count=len(behind),
                items=[
                    item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        str(record.get("path", "")),
                        source=feed_source(record),
                    )
                    for record in behind
                ],
                command="",
                command_note=(
                    "Open App launches it; its updater offers the update, or it is under the app's "
                    "own Check for Updates. Re-check This re-reads the installed version from the "
                    "bundle once it has relaunched."
                ),
            )
        )
    cooling = [
        record
        for record in records
        if record.get("state") == STATE_BEHIND and release_holds.is_cooling(record)
    ]
    if cooling:
        found.append(
            hold_rows.held_self_updating_row(
                [
                    hold_rows.held_item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        str(record.get("path", "")),
                        "",
                        record,
                    )
                    for record in cooling
                ],
            )
        )
    unsettled = [
        record
        for record in records
        if record.get("state") in (STATE_UNKNOWN, STATE_NOT_DECLARED, STATE_HELD)
    ]
    if unsettled:
        found.append(
            make_resolution(
                category=CATEGORY,
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="self-updating.feed-unsettled",
                detail=(
                    "Each has an updater and no autopkg .install that runs here. Unknown is not "
                    "current: a feed "
                    "that could not be read, an updater that declares no feed this can read, or a "
                    "release that needs a newer macOS. Opening the app lets its own updater look."
                ),
                count=len(unsettled),
                items=[
                    item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        str(record.get("path", "")),
                        source=feed_source(record),
                    )
                    for record in unsettled
                ],
                command="",
                command_note=(
                    "Nothing fails over these. Open App starts the app's own update check."
                ),
            )
        )
    return found


def feed_source(record: Mapping[str, Any]) -> str:
    """The retry label the record's feed was read under (`feed_answer`), for a flaky notice."""
    return "self-updater-" + str(record["app"]) if record.get("app") else ""


def verifications(status_path: str) -> List[Verification]:
    """Apps level with their own feed, as confirmations."""
    records = sorted(
        artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "apps"),
        key=lambda record: str(record.get("app", "")),
    )
    current = [record for record in records if record.get("state") == STATE_CURRENT]
    if not current:
        return []
    return [
        {
            "category": CATEGORY,
            "title": "{} at their feed's newest release".format(
                dtcommon.counted(len(current), "self-updating app")
            ),
            "count": len(current),
            "detail": (
                "Read from each app's own update feed and compared with the installed bundle."
            ),
            "items": [
                item(
                    "{} {}".format(record.get("app"), record.get("installed_version")),
                    str(record.get("path", "")),
                )
                for record in current
            ],
        }
    ]


def examined(status_path: str) -> bool:
    """Whether the last light run wrote its records at all."""
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and isinstance(document.get("apps"), list)


def rechecked(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each bundle, behind paths kept unread, why nothing was verified).

    Offline: the update rewrites the bundle, and the feed figure is the one the light measured. A
    bundle that is gone was removed, which closes its row; one that is there and will not read is
    not measured, so a behind app stays behind and is named. A record the cooldown holds keeps its
    `release_hold`, so it closes once installed and is never made to block here: only the light
    decides when a wait has passed.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    refreshed: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in [entry for entry in document.get("apps") or [] if isinstance(entry, dict)]:
        path = str(record.get("path", ""))
        # Removal first: an uninstalled app closes its row whatever state it was recorded in.
        if not path or not os.path.lexists(path):
            continue
        if record.get("state") != STATE_BEHIND:
            refreshed.append(record)
            continue
        short, build = installed_versions(path)
        if not short and not build:
            unmeasured[path] = "bundle unreadable"
            refreshed.append(record)
            continue
        fresh = dict(record, installed_version=short, installed_build=build)
        settle_offline(fresh)
        if fresh["state"] == STATE_UNKNOWN:
            # The re-read bundle and the recorded feed figure share no field to compare - a feed
            # naming only a build against a bundle with no CFBundleVersion - so nothing was
            # measured: it stays behind and is named, rather than becoming advisory and closing.
            unmeasured[path] = "installed and feed figures do not compare"
            refreshed.append(record)
            continue
        refreshed.append(fresh)
    return resolve(status_path, refreshed), unmeasured, ""


def settle_offline(record: Dict[str, Any]) -> None:
    """The recorded feed figure against a re-read bundle; no feed is asked."""
    currency = record_currency(record)
    record["state"] = {
        cli_tools.CURRENCY_BEHIND: STATE_BEHIND,
        cli_tools.CURRENCY_CURRENT: STATE_CURRENT,
    }.get(currency, STATE_UNKNOWN)
