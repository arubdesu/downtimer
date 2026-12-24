"""When a release newer than the installed copy may block a light: the wait, the gap, the weekday.

Pure decisions over a recipe's first-seen record (`first_seen`) and the clock, so every rule is
tested with fixed epochs. The light decides once per run and records the result on the item
(`release_holds`); the window and a re-check read that, as decision *A store update the App
Store does not offer yet does not fail the light* has the window read light 1's hold.

**The wait W** is per recipe, from its own release history: the median interval between the
first sightings of its last versions. 72 hours for a recipe releasing daily or more often, 16
for weekly or less often, and between them interpolated on a log scale,
`W = 72 - 56 * ln(m / 24) / ln(7)`, because release cadences spread by ratios (daily, every few
days, weekly), so the midpoint of 24h and 168h that matters is their geometric mean, 63.5h,
which maps to 44h. With fewer than 3 recorded releases W is 16h.

**A block** starts when some release newer than the installed copy has waited W (it has
*cooled*), and no sooner than G = max(W, 24h) after the recipe's last block started: the gap, so
an app releasing daily prompts about every three days and no app prompts more than once a day.
The block installs the newest release cooled when it starts, so releases passed over on the way
are never installed separately.

**The 72-hour limit.** The release a block would install never waits more than 72 hours past its
first sighting for the gap: where the gap would hold it longer, the block falls due at that
release's 72nd hour instead, but never inside 24 hours of the last block, which wins when the
two collide (the cooling row's *install early* command is there for that case).

**Tuesday and Thursday.** A block falling due on another local weekday waits for the start of
the next local Tuesday or Thursday, but only if the release it would install is then at most 72
hours past its first sighting; otherwise it blocks on time. Local means the Mac's time zone,
with daylight saving time (`zone` None reads `time.localtime`; tests pass a `ZoneInfo`).
"""

import datetime
import math
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, TypedDict

import dtcommon

HOUR = 3600.0
MIN_WAIT_HOURS = 16.0
MAX_WAIT_HOURS = 72.0
DAILY_HOURS = 24.0
WEEKLY_HOURS = 168.0
# A recipe needs this many releases recorded before its own cadence sets W.
MIN_HISTORY = 3
# No app prompts more than once a day.
DAY_FLOOR_HOURS = 24.0
# No release waits more than this past its first sighting, for the gap or the weekday.
CAP_HOURS = 72.0
# datetime.weekday(): Monday is 0.
PREFERRED_WEEKDAYS = (1, 3)

STATE_BLOCKING = "blocking"
STATE_COOLING = "cooling"
# Every release newer than the installed copy that a command could install has a detection.
STATE_WITHHELD = "withheld"
HELD_COOLING = "cooling"
HELD_GAP = "gap"
HELD_WEEKDAY = "weekday"


class Decision(TypedDict):
    """What the light decided for one recipe at one installed version."""

    state: str
    wait_hours: float
    releases_recorded: int
    # The release a block installs now, or would install when it falls due; "" when withheld.
    install_version: str
    install_sha256: str
    # When a cooling recipe starts blocking, "" otherwise.
    blocks_from_epoch: float
    # Why it is not blocking yet: HELD_COOLING, HELD_GAP or HELD_WEEKDAY; "" when blocking.
    held_by: str


def median_interval_hours(epochs: List[float]) -> Optional[float]:
    """The median gap between consecutive sightings, None with fewer than MIN_HISTORY."""
    ordered = sorted(epochs)
    if len(ordered) < MIN_HISTORY:
        return None
    # A list comprehension: each consecutive pair's distance in hours.
    gaps = sorted((later - earlier) / HOUR for earlier, later in zip(ordered, ordered[1:]))
    middle = len(gaps) // 2
    return gaps[middle] if len(gaps) % 2 else (gaps[middle - 1] + gaps[middle]) / 2


def wait_hours(epochs: List[float]) -> float:
    """W from the first sightings of a recipe's versions; see the module docstring."""
    median = median_interval_hours(epochs)
    if median is None or median >= WEEKLY_HOURS:
        return MIN_WAIT_HOURS
    if median <= DAILY_HOURS:
        return MAX_WAIT_HOURS
    share = math.log(median / DAILY_HOURS) / math.log(WEEKLY_HOURS / DAILY_HOURS)
    return MAX_WAIT_HOURS - (MAX_WAIT_HOURS - MIN_WAIT_HOURS) * share


def local_date(epoch: float, zone: Optional[datetime.tzinfo]) -> datetime.date:
    if zone is not None:
        return datetime.datetime.fromtimestamp(epoch, zone).date()
    local = time.localtime(epoch)
    return datetime.date(local.tm_year, local.tm_mon, local.tm_mday)


def local_midnight(day: datetime.date, zone: Optional[datetime.tzinfo]) -> float:
    if zone is not None:
        return datetime.datetime.combine(day, datetime.time(0), tzinfo=zone).timestamp()
    # isdst -1 lets mktime decide daylight saving time for that date.
    return time.mktime((day.year, day.month, day.day, 0, 0, 0, 0, 0, -1))


def preferred_day_start(epoch: float, zone: Optional[datetime.tzinfo]) -> float:
    """`epoch` itself on a local Tuesday or Thursday, else the start of the next one."""
    day = local_date(epoch, zone)
    if day.weekday() in PREFERRED_WEEKDAYS:
        return epoch
    ahead = 1
    while (day + datetime.timedelta(days=ahead)).weekday() not in PREFERRED_WEEKDAYS:
        ahead += 1
    return local_midnight(day + datetime.timedelta(days=ahead), zone)


def decide(
    releases: Sequence[Mapping[str, Any]],
    installed: str,
    last_block_epoch: Optional[float],
    blocking_now: bool,
    now: float,
    enabled: bool = True,
    pinnable: Optional[Set[str]] = None,
    detected: Optional[Set[str]] = None,
    clean_ends_wait: Optional[Set[str]] = None,
    zone: Optional[datetime.tzinfo] = None,
) -> Optional[Decision]:
    """The hold for one recipe, or None when no recorded release is newer than `installed`.

    `releases` are `first_seen.Release` records. `pinnable` is the sha256 of every release a
    command can install by its kept copy; the newest can always be installed by a plain run, so
    a recipe with nothing pinnable has only the newest as a candidate, and stays a report while
    it cools. `detected` releases are never a candidate. `clean_ends_wait` releases count as
    cooled at once. `enabled` False is no cooldown at all: the newest candidate blocks now.
    """
    history = [first_seen_epoch(entry, "version_first_seen_utc") for entry in releases]
    wait = wait_hours([epoch for epoch in history if epoch is not None]) if enabled else 0.0
    # A list comprehension: the releases newer than the installed copy, with a readable clock.
    newer = [
        entry
        for entry in releases
        if dtcommon.version_is_below(installed, str(entry.get("version", "")))
        and first_seen_epoch(entry, "first_seen_utc") is not None
    ]
    if not newer:
        return None
    newest = max(newer, key=lambda entry: dtcommon.version_key(str(entry["version"])))
    # A list comprehension: what a command could install, the newest and anything kept.
    eligible = [
        entry
        for entry in newer
        if (entry is newest or str(entry.get("sha256")) in (pinnable or set()))
        and str(entry.get("sha256")) not in (detected or set())
    ]
    decision: Decision = {
        "state": STATE_WITHHELD,
        "wait_hours": round(wait, 1),
        "releases_recorded": len(releases),
        "install_version": "",
        "install_sha256": "",
        "blocks_from_epoch": 0.0,
        "held_by": "",
    }
    if not eligible:
        return decision

    def cooled_at(entry: Mapping[str, Any]) -> float:
        clock = first_seen_epoch(entry, "first_seen_utc") or now
        return (
            clock if str(entry.get("sha256")) in (clean_ends_wait or set()) else clock + wait * HOUR
        )

    def newest_cooled(moment: float) -> Optional[Mapping[str, Any]]:
        # A list comprehension: the eligible releases cooled by `moment`.
        cooled = [entry for entry in eligible if cooled_at(entry) <= moment]
        return max(
            cooled, key=lambda entry: dtcommon.version_key(str(entry["version"])), default=None
        )

    current = newest_cooled(now)
    if current is not None and (blocking_now or not enabled):
        return mark(decision, STATE_BLOCKING, current, 0.0, "")
    first_cool = min(cooled_at(entry) for entry in eligible)
    due, held_by = first_cool, HELD_COOLING
    if last_block_epoch is not None and last_block_epoch + max(wait, DAY_FLOOR_HOURS) * HOUR > due:
        due, held_by = last_block_epoch + max(wait, DAY_FLOOR_HOURS) * HOUR, HELD_GAP
    target = newest_cooled(due) or eligible[0]
    clock = first_seen_epoch(target, "first_seen_utc") or now
    if due > clock + CAP_HOURS * HOUR:
        floor = (last_block_epoch or 0.0) + DAY_FLOOR_HOURS * HOUR
        due = max(clock + CAP_HOURS * HOUR, floor)
    deferred = preferred_day_start(due, zone)
    if deferred != due and deferred - clock <= CAP_HOURS * HOUR:
        due, held_by = deferred, HELD_WEEKDAY
    if due <= now:
        return mark(decision, STATE_BLOCKING, newest_cooled(now) or target, 0.0, "")
    return mark(decision, STATE_COOLING, target, due, held_by)


def mark(
    decision: Decision, state: str, release: Mapping[str, Any], due: float, held_by: str
) -> Decision:
    decision["state"] = state
    decision["install_version"] = str(release.get("version", ""))
    decision["install_sha256"] = str(release.get("sha256", ""))
    decision["blocks_from_epoch"] = due
    decision["held_by"] = held_by
    return decision


def first_seen_epoch(entry: Mapping[str, Any], key: str) -> Optional[float]:
    moment = dtcommon.parse_utc_stamp(str(entry.get(key) or ""))
    return None if moment is None else moment.timestamp()


def describe_wait(decision: Mapping[str, Any]) -> str:
    """`72h (from 5 releases)` or `16h (fewer than 3 releases recorded)`."""
    count = int(decision.get("releases_recorded", 0))
    hours = float(decision.get("wait_hours", 0))
    if count < MIN_HISTORY:
        return "{:g}h (fewer than {} releases recorded)".format(hours, MIN_HISTORY)
    return "{:g}h (from {} releases)".format(hours, count)


def as_record(decision: Decision) -> Dict[str, Any]:
    """The decision as plain JSON, its due moment as a stamp."""
    stamp = ""
    if decision["blocks_from_epoch"]:
        moment = datetime.datetime.fromtimestamp(int(decision["blocks_from_epoch"]), datetime.UTC)
        stamp = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    record: Dict[str, Any] = dict(decision)
    del record["blocks_from_epoch"]
    record["blocks_from_utc"] = stamp
    return record
