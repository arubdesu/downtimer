"""Apps light 3 judges by a recipe check, also asked of their own update feed.

A recipe check says `current` when the installed bundle is at least the version its recipe offered,
which is true of the feed the recipe reads and of nothing else. A recipe can read an older feed
than the app's own: Kaleidoscope 7.1 declares `https://updates.kaleidoscope.app/v7/prod/appcast`,
which offers 7.1.1, while the SPARKLE_FEED_URL its recipe and override set is the `v3` feed, whose
newest is 7.1. The check offered 7.1 and the light called the app current.

So every ready app whose bundle declares an `SUFeedURL` is compared against that feed too, and
an app with none whose bundle id is in `self_updaters.CURATED_FEEDS` against that service: a
Squirrel app names no feed anywhere a bounded read finds it, so its service is looked at once and
recorded there (GitHub Desktop). Both go through `self_updaters`' fetch, cache, parse and
comparison: one curl, one `self-updater-feeds.json`, one FEED_TTL_HOURS, one `sparkle_compare`, the
same channel, held and minimum-OS rules. Nothing here parses a feed or orders a version on its own.

Every ready app gets one record, in one of these states, and every state is accounted for: the
blocking row reads `stale`, the confirmed-current row reads `agrees`, `held`, `unread` and
`no_feed`, the updates row reads the two `update_` states, and the light's details count all of
them. A `stale` record behind a curated service's release carries the `release_hold` light 3's
cooldown decided (`release_holds.hold_for_service`), and a `cooling` one is reported in its own
row and blocks nothing, as a cooling recipe release is (decision *A release an update service
names follows the same cooldown as a recipe's*).

`unchanged` (nothing new downloaded, the offered version not read) is settled as `current` is, and
`update-unconfirmed` (a new download whose version was not read) as `update-available` is: the
app's own feed is then the only figure compared with the bundle.

  stale               the recipe check said current and the app's own feed offers a newer
                      release: this blocks, because the app is measurably behind its vendor's
                      feed and either the override's feed or the app's own updater closes it
  agrees              the recipe check said current and so does the app's own feed
  held                as agrees, except the feed's newest needs a newer macOS than this one
  unread              the feed could not be read or its figures do not compare: the recipe's
                      verdict stands, and nothing claims the app's feed agreed
  update_confirmed    the recipe check found an update and the app's feed offers one too
  update_unconfirmed  the recipe check found an update the app's feed does not offer
  not_compared        the recipe check reached no verdict (seeded, error, a refusal kept as
                      unknown), so there is nothing for the feed to agree or disagree with
  no_feed             the bundle declares no SUFeedURL and has no curated feed; the recipe's
                      verdict is all there is
"""

import json
import os
import re
from typing import Any, Dict, List, Mapping, NotRequired, Optional, Sequence, Tuple, TypedDict

import artifacts
import cli_tools
import dtcommon
import hold_rows
import recipe_index
import release_holds
import self_updaters
from resolution_model import (
    TIER_READ_OUTPUT,
    Resolution,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

CATEGORY = "recipe-feeds"
RECORDS_NAME = "recipe-feeds.json"
RECORDS_SCHEMA = 1
# The verdicts a recipe check reaches about upstream; `seeded`, `error` and `unknown` reach none.
COMPARED_VERDICTS = ("current", "update-available", "unchanged", "update-unconfirmed")
# Where `checks_autopkg` read the version a recipe offered: the bundle inside the zip the check
# resolved, the `version` a step before EndOfCheckPhase output, the `version` the operator's
# own full run of the same download output after it, or the bundle inside the disk image, read by
# mounting it when `AutopkgMountDiskImagesForVersions` is on. "" when none answered.
OFFER_FROM_DOWNLOAD = "download"
OFFER_FROM_RECIPE = "recipe"
OFFER_FROM_OPERATOR_RUN = "operator-run"
OFFER_FROM_MOUNTED_DMG = "mounted-dmg"
OFFER_SOURCES = (
    OFFER_FROM_DOWNLOAD,
    OFFER_FROM_RECIPE,
    OFFER_FROM_OPERATOR_RUN,
    OFFER_FROM_MOUNTED_DMG,
    "",
)
# The sources that state one figure, a marketing version or a build, rather than both.
SINGLE_FIGURE_SOURCES = (OFFER_FROM_RECIPE, OFFER_FROM_OPERATOR_RUN)
# The sources that read the bundle's Info.plist, so state both figures.
BUNDLE_SOURCES = (OFFER_FROM_DOWNLOAD, OFFER_FROM_MOUNTED_DMG)
STATE_STALE = "stale"
STATE_AGREES = "agrees"
STATE_HELD = "held"
STATE_UNREAD = "unread"
STATE_UPDATE_CONFIRMED = "update_confirmed"
STATE_UPDATE_UNCONFIRMED = "update_unconfirmed"
STATE_NOT_COMPARED = "not_compared"
STATE_NO_FEED = "no_feed"
STATES = (
    STATE_STALE,
    STATE_AGREES,
    STATE_HELD,
    STATE_UNREAD,
    STATE_UPDATE_CONFIRMED,
    STATE_UPDATE_UNCONFIRMED,
    STATE_NOT_COMPARED,
    STATE_NO_FEED,
)
# (recipe verdict, the app feed's self_updaters state) -> this record's state. A feed that does
# not settle is `unread` whatever the recipe said, so it never reads as agreement.
STATE_BY_READING = {
    ("current", self_updaters.STATE_BEHIND): STATE_STALE,
    ("current", self_updaters.STATE_CURRENT): STATE_AGREES,
    ("current", self_updaters.STATE_HELD): STATE_HELD,
    ("update-available", self_updaters.STATE_BEHIND): STATE_UPDATE_CONFIRMED,
    ("update-available", self_updaters.STATE_CURRENT): STATE_UPDATE_UNCONFIRMED,
    ("update-available", self_updaters.STATE_HELD): STATE_UPDATE_UNCONFIRMED,
    ("unchanged", self_updaters.STATE_BEHIND): STATE_STALE,
    ("unchanged", self_updaters.STATE_CURRENT): STATE_AGREES,
    ("unchanged", self_updaters.STATE_HELD): STATE_HELD,
    ("update-unconfirmed", self_updaters.STATE_BEHIND): STATE_UPDATE_CONFIRMED,
    ("update-unconfirmed", self_updaters.STATE_CURRENT): STATE_UPDATE_UNCONFIRMED,
    ("update-unconfirmed", self_updaters.STATE_HELD): STATE_UPDATE_UNCONFIRMED,
}
FEED_INPUT = "SPARKLE_FEED_URL"
FEED_REFERENCE = "%{}%".format(FEED_INPUT)
# Where a stale record's recipe takes its feed from, which decides the command its row hands over.
INPUT_OVERRIDE = "override"  # the override's Input sets it: PlistBuddy Set
INPUT_CHAIN = "chain"  # a step reads it and the override does not set it: PlistBuddy Add
INPUT_SAME_FEED = "same_feed"  # the recipe already reads the app's feed: only the run
INPUT_NOT_TAKEN = "not_taken"  # no step in the chain reads it: no single command
INPUT_UNREAD = "unread"  # the override or its chain could not be read: no single command
# The app's feed is a curated service, not an appcast: no SPARKLE_FEED_URL can take it, so a
# command that set one would point a Sparkle step at JSON. No single command.
INPUT_NOT_APPCAST = "not_appcast"
INPUT_SOURCES = (
    INPUT_OVERRIDE,
    INPUT_CHAIN,
    INPUT_SAME_FEED,
    INPUT_NOT_TAKEN,
    INPUT_UNREAD,
    INPUT_NOT_APPCAST,
)
# PlistBuddy splits its own command on whitespace and reads quotes, so a feed containing either is
# not handed over inside one; shell quoting cannot fix what PlistBuddy does with the string.
PLISTBUDDY_SAFE = re.compile(r"^[^\s'\"\\]+$")


class FeedCheck(TypedDict):
    """One ready app's recipe verdict against its own feed, as recipe-feeds.json records it."""

    app: str
    path: str
    recipe: str
    # The identifier the recipe check ran, so the row's run names the same override.
    target: str
    override_path: str
    recipe_verdict: str
    installed_version: str
    installed_build: str
    app_feed_url: str
    latest_version: str
    latest_build: str
    minimum_os: str
    # When the app feed's figure was fetched, set only when this run could not fetch it again.
    carried_from_utc: str
    # Read for a stale record only: what the recipe reads, from where, and its newest release.
    recipe_feed_url: str
    recipe_feed_input: str
    recipe_feed_note: str
    recipe_latest_version: str
    recipe_latest_build: str
    state: str
    note: str
    # Light 3's cooldown hold on a `stale` record behind a curated service (`release_holds`).
    release_hold: NotRequired[Dict[str, Any]]


def survey(
    ready: Sequence[Mapping[str, Any]],
    checks: Sequence[Mapping[str, Any]],
    sparkle_feeds: Mapping[str, str],
    running_macos: str,
    support_dir: str,
    retry_policy: Mapping[str, Any],
    index: Dict[str, Any],
    repo_root: str,
    fetcher: Optional[self_updaters.Fetcher] = None,
    holds: Optional[release_holds.Pass] = None,
) -> List[FeedCheck]:
    """A record for every ready entry; only those with a feed and a recipe verdict are fetched.

    `checks` are this run's settled recipe checks, matched to an entry by the target they ran.
    The feed cache is self_updaters', read once and written once. `holds` is light 3's cooldown
    pass: each curated service's answer is recorded in it, and a `stale` record behind that
    service gets its `release_hold`; None holds nothing.
    """
    fetch = fetcher or self_updaters.curl_fetch
    cache = self_updaters.load_cache(support_dir)
    changed = False
    # A dict comprehension: each check's verdict by the target it ran.
    verdicts = {str(check.get("target", "")): str(check.get("verdict", "")) for check in checks}
    # A dict comprehension: the folder each check's download was recorded under, by target, so a
    # service's release the recipe already saw keeps the recipe's earlier sighting.
    folders = {
        str(check.get("target", "")): found["folder"]
        for check in checks
        for found in [release_holds.check_observation(check)]
        if found is not None
    }
    records: List[FeedCheck] = []
    for entry in sorted(ready, key=lambda found: str(found.get("path", ""))):
        target = str(entry.get("override_identifier") or entry.get("recipe") or "")
        record = new_record(entry, target, verdicts.get(target, ""))
        record["app_feed_url"] = str(sparkle_feeds.get(record["path"], "") or "")
        curated = (
            None
            if record["app_feed_url"]
            else self_updaters.CURATED_FEEDS.get(str(entry.get("bundle_id", "")))
        )
        if curated:
            record["app_feed_url"] = self_updaters.curated_url(curated)
        records.append(record)
        if not record["app_feed_url"]:
            record["state"] = STATE_NO_FEED
            continue
        if record["recipe_verdict"] not in COMPARED_VERDICTS:
            record["state"] = STATE_NOT_COMPARED
            record["note"] = "the recipe check reached no verdict ({}) to compare with".format(
                record["recipe_verdict"] or "none recorded"
            )
            continue
        reading, refreshed = read_feed(
            entry,
            record["app_feed_url"],
            running_macos,
            cache,
            retry_policy,
            fetch,
            curated,
        )
        changed = changed or refreshed
        record["installed_version"] = reading["installed_version"]
        record["installed_build"] = reading["installed_build"]
        record["latest_version"] = reading["latest_version"]
        record["latest_build"] = reading["latest_build"]
        record["minimum_os"] = reading["minimum_os"]
        record["carried_from_utc"] = reading["carried_from_utc"]
        record["note"] = reading["note"]
        record["state"] = STATE_BY_READING.get(
            (record["recipe_verdict"], reading["state"]), STATE_UNREAD
        )
        if curated and holds is not None and reading["latest_version"]:
            # Only a stale record is held: an update the recipe found is held by the recipe's
            # own release, keyed on its bytes, and the service's sighting is history.
            hold = release_holds.hold_for_service(
                holds,
                str(entry.get("bundle_id", "")),
                reading["installed_version"],
                reading["latest_version"],
                record["state"] == STATE_STALE,
                folders.get(target, ""),
                str(curated.get("install_early", "")),
            )
            if hold is not None:
                record["release_hold"] = hold
        if record["state"] != STATE_STALE:
            continue
        if curated:
            record["recipe_feed_input"] = INPUT_NOT_APPCAST
            record["recipe_feed_note"] = "its own feed is an update service, not an appcast"
            continue
        source, url, note = recipe_feed_input(entry, record["app_feed_url"], index, repo_root)
        record["recipe_feed_input"], record["recipe_feed_url"] = source, url
        record["recipe_feed_note"] = note
        if source in (INPUT_SAME_FEED, INPUT_NOT_TAKEN, INPUT_UNREAD) or not url:
            continue
        # The recipe's own feed, read the same way, so the row states its newest as measured.
        recipe_reading, refreshed = read_feed(entry, url, running_macos, cache, retry_policy, fetch)
        changed = changed or refreshed
        if recipe_reading["state"] == self_updaters.STATE_UNKNOWN:
            record["recipe_feed_note"] += "; that feed was not read ({})".format(
                recipe_reading["note"]
            )
        else:
            record["recipe_latest_version"] = recipe_reading["latest_version"]
            record["recipe_latest_build"] = recipe_reading["latest_build"]
    if changed:
        self_updaters.save_cache(support_dir, cache)
    return records


def offer_currency(record: Mapping[str, Any]) -> str:
    """A recipe check's installed figures against what its recipe offered, as cli_tools currency.

    Ordered by `self_updaters.record_currency`, the comparison this module's cross-check uses, so
    a recipe check and the app's own feed never order the same two figures differently. A
    download's bundle gives both figures. A recipe step's `version` is one figure, a marketing
    version or a build: SparkleUpdateInfoProvider outputs the feed's shortVersionString when it has
    one and sparkle:version otherwise, and a Versioner the key it was given. A dotless figure is
    set against CFBundleVersion only when that is dotless too, so a tag `4` is never ordered
    against a build `1.35554366823`. A mounted disk image's bundle gives both, as a zip's does.
    """
    figure = str(record.get("offered_version", "") or "")
    build = str(record.get("offered_build", "") or "")
    source = str(record.get("offered_source", "") or "")
    installed_build = str(record.get("installed_build", "") or "")
    if source in SINGLE_FIGURE_SOURCES and figure and not build:
        if "." not in figure and installed_build and "." not in installed_build:
            figure, build = "", figure
    elif source not in BUNDLE_SOURCES or not (figure or build):
        return cli_tools.CURRENCY_UNKNOWN
    return self_updaters.record_currency(
        {
            "installed_version": record.get("installed_version", ""),
            "installed_build": installed_build,
            "latest_version": figure,
            "latest_build": build,
        }
    )


def new_record(entry: Mapping[str, Any], target: str, verdict: str) -> FeedCheck:
    return {
        "app": str(entry.get("app", "")),
        "path": str(entry.get("path", "")),
        "recipe": str(entry.get("recipe", "")),
        "target": target,
        "override_path": str(entry.get("override_path", "")),
        "recipe_verdict": verdict,
        "installed_version": str(entry.get("installed_version", "")),
        "installed_build": "",
        "app_feed_url": "",
        "latest_version": "",
        "latest_build": "",
        "minimum_os": "",
        "carried_from_utc": "",
        "recipe_feed_url": "",
        "recipe_feed_input": "",
        "recipe_feed_note": "",
        "recipe_latest_version": "",
        "recipe_latest_build": "",
        "state": STATE_UNREAD,
        "note": "",
    }


def read_feed(
    entry: Mapping[str, Any],
    url: str,
    running_macos: str,
    cache: Dict[str, Dict[str, Any]],
    retry_policy: Mapping[str, Any],
    fetch: self_updaters.Fetcher,
    curated: Optional[Mapping[str, str]] = None,
) -> Tuple[self_updaters.UpdaterRecord, bool]:
    """self_updaters' reading of one feed against the bundle, and whether the cache changed.

    An appcast unless `curated`, a CURATED_FEEDS entry, names the service and its kind.
    """
    reading = self_updaters.new_record(
        entry, self_updaters.UPDATER_SQUIRREL if curated else self_updaters.UPDATER_SPARKLE
    )
    reading["feed_kind"] = curated["kind"] if curated else self_updaters.FEED_SPARKLE
    reading["feed_url"] = url
    answer, refreshed = self_updaters.feed_answer(
        reading, curated, running_macos, cache, retry_policy, fetch
    )
    self_updaters.settle(reading, answer)
    return reading, refreshed


def recipe_feed_input(
    entry: Mapping[str, Any], app_feed: str, index: Dict[str, Any], repo_root: str
) -> Tuple[str, str, str]:
    """(INPUT_ source, the SPARKLE_FEED_URL the recipe runs with, where that came from).

    The chain is the one `autopkg run` assembles, as `recipe_index.install_target` reads it:
    walked from the override's parent, Input merged top down with the override's over all. A
    recipe takes the feed when one of its steps reads `%SPARKLE_FEED_URL%`; an Input nothing
    reads would accept a new value and change nothing.
    """
    override_path = str(entry.get("override_path", ""))
    if not override_path:
        return INPUT_UNREAD, "", "its override's path was not recorded"
    override, unread = recipe_index.read_recipe(override_path)
    if override is None:
        return (
            INPUT_UNREAD,
            "",
            "its override {} was not read ({})".format(os.path.basename(override_path), unread),
        )
    override_input = recipe_index.mapping(override.get("Input"))
    start = str(
        override.get("ParentRecipe")
        or override.get("Recipe")
        or entry.get("recipe_identifier")
        or ""
    )
    chain, gap = recipe_index.recipe_chain(start, index, repo_root)
    inputs: Dict[str, Any] = {}
    for recipe in reversed(chain):
        inputs.update(recipe_index.mapping(recipe.get("Input")))
    inputs.update(override_input)
    url = str(inputs.get(FEED_INPUT, "") or "")
    # Serialized so an argument nested at any depth is found; default=str for plist data values.
    reads = any(
        FEED_REFERENCE in json.dumps(recipe.get("Process") or [], default=str) for recipe in chain
    )
    if not reads:
        if gap:
            return (
                INPUT_UNREAD,
                url,
                "no recipe read in its chain uses {}, and {}".format(FEED_REFERENCE, gap),
            )
        return INPUT_NOT_TAKEN, url, "no step in its chain reads {}".format(FEED_REFERENCE)
    if url and url.rstrip("/") == app_feed.rstrip("/"):
        return INPUT_SAME_FEED, url, "it already reads the app's own feed"
    if FEED_INPUT in override_input:
        return INPUT_OVERRIDE, url, "set in its override"
    return INPUT_CHAIN, url, "set by its parent recipe" if url else "set by no Input in its chain"


def publish(support_dir: str, records: List[FeedCheck]) -> None:
    """The per-app outcome, for the resolver, which reads artifacts and never prose."""
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, RECORDS_NAME),
        RECORDS_SCHEMA,
        {"apps": records},
        "recipe feed cross-checks not published",
    )


def blocking(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Behind the app's own feed while the recipe check said current: these fail light 3.

    A record the cooldown holds (`release_holds.is_cooling`) is reported and fails nothing.
    """
    return [
        record
        for record in records
        if record.get("state") == STATE_STALE and not release_holds.is_cooling(record)
    ]


def cooling(records: Sequence[Mapping[str, Any]]) -> List[Mapping[str, Any]]:
    """Stale records the cooldown holds: reported in their own row, failing nothing."""
    return [
        record
        for record in records
        if record.get("state") == STATE_STALE and release_holds.is_cooling(record)
    ]


def describe(records: Sequence[FeedCheck]) -> List[str]:
    """One summary line, then each app whose feed disagreed with its recipe or did not settle."""
    if not records:
        return []
    # A dict comprehension counting the records per state.
    counts = {state: sum(1 for record in records if record["state"] == state) for state in STATES}
    held = len(cooling(records))
    lines = [
        "  recipe feed cross-check: {}; {} behind their own feed while the recipe "
        "check said current, {} behind a release still cooling, {} agree, {} "
        "held for a newer macOS, {} unread, {} the feed confirms, {} it does not, {} with no "
        "recipe verdict, {} declaring no feed".format(
            dtcommon.counted(len(records), "ready app"),
            counts[STATE_STALE] - held,
            held,
            counts[STATE_AGREES],
            counts[STATE_HELD],
            dtcommon.counted(counts[STATE_UNREAD], "feed"),
            dtcommon.counted(counts[STATE_UPDATE_CONFIRMED], "update"),
            counts[STATE_UPDATE_UNCONFIRMED],
            counts[STATE_NOT_COMPARED],
            counts[STATE_NO_FEED],
        )
    ]
    for record in records:
        if record["state"] in (STATE_STALE, STATE_UNREAD, STATE_UPDATE_UNCONFIRMED):
            lines.append("    {}: {}".format(record["app"], describe_record(record)))
    return lines


def figure(version: Any, build: Any) -> str:
    """`7.1.1 (11287)`, or whichever half is known."""
    version, build = str(version or ""), str(build or "")
    if version and build and version != build:
        return "{} ({})".format(version, build)
    return version or build or "?"


def describe_record(record: Mapping[str, Any]) -> str:
    installed = figure(record.get("installed_version"), record.get("installed_build"))
    latest = figure(record.get("latest_version"), record.get("latest_build"))
    carried = (
        " (feed as of {})".format(record.get("carried_from_utc"))
        if record.get("carried_from_utc")
        else ""
    )
    state = record.get("state")
    if state == STATE_STALE:
        recipe_side = "the recipe reads {} ({})".format(
            record.get("recipe_feed_url") or "no SPARKLE_FEED_URL",
            record.get("recipe_feed_note") or "source not read",
        )
        if record.get("recipe_latest_version") or record.get("recipe_latest_build"):
            recipe_side += ", whose newest is " + figure(
                record.get("recipe_latest_version"), record.get("recipe_latest_build")
            )
        return "{} installed; its own feed {} offers {}{}; {}".format(
            installed, record.get("app_feed_url"), latest, carried, recipe_side
        )
    if state == STATE_UNREAD:
        return "{}; its own feed {} did not settle it ({}); the recipe's verdict stands".format(
            installed, record.get("app_feed_url"), record.get("note") or "no answer"
        )
    if state == STATE_UPDATE_UNCONFIRMED:
        return "{}; the recipe found an update its own feed does not offer (newest {}){}".format(
            installed, latest, carried
        )
    return "{}, {}".format(installed, state)


def records_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(status_path), RECORDS_NAME)


def by_target(status_path: str) -> Dict[str, Dict[str, Any]]:
    """The last run's records by the target their recipe check ran, for the recipe rows."""
    # A dict comprehension keyed on target, so a recipe check finds its own cross-check.
    return {
        str(record.get("target", "")): record
        for record in artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "apps")
    }


def resolve(status_path: str, records: Optional[List[Dict[str, Any]]] = None) -> List[Resolution]:
    """The stale records, as one blocking row and one held row; every other state is read by a
    recipe row.

    `records` is a re-check's fresh reading; absent, the light's artifact is read. A hold is the
    light's, read and never decided again.
    """
    if records is None:
        records = artifacts.rows(records_path(status_path), RECORDS_SCHEMA, "apps")
    artifacts.unhandled(
        "recipe feed state", [str(record.get("state", "")) for record in records], STATES
    )
    stale = sorted(blocking(records), key=lambda record: str(record.get("app", "")))
    artifacts.unhandled(
        "recipe feed input",
        [str(record.get("recipe_feed_input", "")) for record in stale],
        INPUT_SOURCES,
    )
    held = sorted(cooling(records), key=lambda record: str(record.get("app", "")))
    found = (
        [
            hold_rows.held_recipe_feeds_row(
                [
                    hold_rows.held_item(
                        "{} {}".format(record.get("app"), describe_record(record)),
                        str(record.get("path", "")),
                        "",
                        record,
                    )
                    for record in held
                ],
            )
        ]
        if held
        else []
    )
    if not stale:
        return found
    return found + [
        make_resolution(
            category=CATEGORY,
            tier=TIER_READ_OUTPUT,
            blocks_light=True,
            key="recipe-feeds.behind-feed",
            detail=(
                "The override's `--check` downloaded nothing, which is current only for the feed "
                "the recipe reads. Each app has an update feed of its own, a Sparkle feed its "
                "bundle declares or an update service looked at once and recorded, and that "
                "feed offers a newer release than the one installed, so the recipe reads a feed "
                "that has stopped moving or never listed this release."
            ),
            count=len(stale),
            command="",
            command_note=(
                "Where the recipe reads SPARKLE_FEED_URL, each command points the override at the "
                "app's own feed with PlistBuddy - Set when the override already sets it, Add when "
                "its value comes from a parent - then runs the override, which installs the "
                "release. Read the override afterwards; the change is yours to keep or send "
                "upstream. Where the recipe reads no such input, its chain could not be read, "
                "or the app's feed is an update service rather than an appcast, no single "
                "command closes it: open the app and use its own Check for Updates. "
                "Re-check This re-reads the installed version from the bundle."
            ),
            items=[
                item(
                    "{} {}".format(record.get("app"), describe_record(record)),
                    str(record.get("path", "")),
                    shell_command(
                        "/usr/libexec/PlistBuddy -c",
                        shell_argument(
                            "{} :Input:{} {}{}".format(
                                "Set"
                                if record.get("recipe_feed_input") == INPUT_OVERRIDE
                                else "Add",
                                FEED_INPUT,
                                ""
                                if record.get("recipe_feed_input") == INPUT_OVERRIDE
                                else "string ",
                                record.get("app_feed_url"),
                            )
                        ),
                        shell_argument(str(record.get("override_path", ""))),
                        "&& autopkg run -v",
                        shell_argument(str(record.get("target", ""))),
                    )
                    if record.get("recipe_feed_input") in (INPUT_OVERRIDE, INPUT_CHAIN)
                    and record.get("override_path")
                    and record.get("target")
                    and PLISTBUDDY_SAFE.match(str(record.get("app_feed_url", "")))
                    else (
                        shell_command("autopkg run -v", shell_argument(str(record.get("target"))))
                        if record.get("recipe_feed_input") == INPUT_SAME_FEED
                        and record.get("target")
                        else ""
                    ),
                )
                for record in stale
            ],
        )
    ]


def confirmation_suffix(record: Optional[Mapping[str, Any]]) -> str:
    """What the app's own feed said beside a recipe check's `current`, for its confirmed item."""
    if record is None:
        return " (its own feed was not cross-checked)"
    state = record.get("state")
    if state == STATE_AGREES:
        return " (its own feed agrees)"
    if state == STATE_HELD:
        return " (its own feed agrees; a newer release there needs a newer macOS)"
    if state == STATE_UNREAD:
        return " (its own feed was not read: {})".format(record.get("note") or "no answer")
    # no_feed, the one other state a `current` verdict reaches.
    return ""


def update_suffix(record: Optional[Mapping[str, Any]]) -> str:
    """What the app's own feed said beside a recipe check's `update-available`."""
    if record is None:
        return ""
    latest = figure(record.get("latest_version"), record.get("latest_build"))
    if record.get("state") == STATE_UPDATE_CONFIRMED:
        return " (its own feed agrees: it offers {})".format(latest)
    if record.get("state") == STATE_UPDATE_UNCONFIRMED:
        return " (its own feed does not offer it; its newest is {})".format(latest)
    return ""


def examined(status_path: str) -> bool:
    """Whether the last light run wrote its records at all."""
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    return not error and isinstance(document.get("apps"), list)


def rechecked(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each stale bundle, stale paths kept unread, why nothing was).

    Offline, as self_updaters' re-check is: the install rewrites the bundle, and the feed figure is
    the one the light measured. A bundle that is gone closes its row; one that will not read, or
    whose figures no longer compare with the feed's, is not measured and stays stale. A record
    the cooldown holds keeps its `release_hold`, so it closes once installed and is never made to
    block here: only the light decides when a wait has passed.
    """
    document, error = artifacts.load(records_path(status_path), RECORDS_SCHEMA)
    if error:
        return [], {}, error
    refreshed: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for record in [entry for entry in document.get("apps") or [] if isinstance(entry, dict)]:
        path = str(record.get("path", ""))
        if not path or not os.path.lexists(path):
            continue
        if record.get("state") != STATE_STALE:
            refreshed.append(record)
            continue
        short, build = self_updaters.installed_versions(path)
        if not short and not build:
            unmeasured[path] = "bundle unreadable"
            refreshed.append(record)
            continue
        fresh = dict(record, installed_version=short, installed_build=build)
        currency = self_updaters.record_currency(fresh)
        if currency == cli_tools.CURRENCY_CURRENT:
            fresh["state"] = STATE_AGREES
        elif currency != cli_tools.CURRENCY_BEHIND:
            unmeasured[path] = "installed and feed figures do not compare"
            refreshed.append(record)
            continue
        refreshed.append(fresh)
    return resolve(status_path, refreshed), unmeasured, ""
