"""`footprint.json`: what each light cost, kept as history, and the notice for a flaky source.

One file in the support folder, apart from `status.json`, which the app reads on every change.
Per light it keeps the last `RUNS_KEPT` runs (totals, the heaviest stage, the retry record), the
last run's stage rows, and one total per UTC day for `DAILY_KEPT_DAYS`: five quarters, so a
year-over-year trend survives an OS upgrade. The periods people reason in (`PERIODS`: 48 hours to
a year) are summed from the daily totals when read, so nothing extra is stored; 24 hours is summed
from the runs. Each run and day is one UTC-stamped row with named fields whose units are in
`UNITS`, graph-ready without parsing a log. A figure nobody measured is None, never 0, in a row
and in a sum: a sum adds what is known and counts, under `not_measured`, the runs that knew none.

Written under `artifacts.state_lock`, read-modify-write, because three lights run as three
processes and each records its own run; atomic and compact through `artifacts`.

The flaky notice (`flaky_notices`) reads the retry record: a source that failed in
`FLAKY_FAILED_RUNS` of the light's last `FLAKY_WINDOW_RUNS` runs, or gave up within
`FLAKY_GIVE_UP_HOURS`, is named on the light, with how old its kept result is. It never fails a
light (rule 1). The thresholds are review 03's starting point, to be tuned from this record.
`attach_row_notices` puts the same notice on the Resolutions rows whose verdict rests on that
source: by category (`SOURCE_CATEGORIES`) for a source a whole category reads, or by the item's
own `source` for one that names a single recipe or app.

Beside the lights, `process_runs` keeps the last `RUNS_KEPT` passes of the whole process
(`footprint.process_row`): what a run cost before, between and after its lights, which no light
row includes.
"""

import datetime
import os
from typing import Any, Dict, Iterable, List, Mapping, Sequence, Tuple

import artifacts
import child_usage
import dtcommon
import dtconfig

FILENAME = "footprint.json"
SCHEMA = 1
RUNS_KEPT = 50
# Five quarters of days, 15 months.
DAILY_KEPT_DAYS = 457
PERIODS: Dict[str, int] = {
    "48h": 2,
    "1w": 7,
    "2w": 14,
    "30d": 30,
    "45d": 45,
    "90d": 90,
    "6mo": 182,
    "1y": 365,
}
# Review 03's answer, a starting point to tune from the record.
FLAKY_FAILED_RUNS = 3
FLAKY_WINDOW_RUNS = 8
FLAKY_GIVE_UP_HOURS = 24
SUMMED_FIELDS = (
    "seconds",
    "cpu_seconds_daemon",
    "cpu_seconds_children",
    "energy_joules_daemon",
    "energy_joules_children",
    "disk_read_bytes_daemon",
    "disk_written_bytes_daemon",
    "disk_read_bytes_children",
    "disk_written_bytes_children",
    "network_bytes",
)
PEAK_FIELDS = ("peak_memory_bytes_daemon", "peak_memory_bytes_child")
UNITS: Dict[str, str] = {
    "seconds": "seconds, wall clock",
    "cpu_seconds_daemon": "seconds, user plus system, the daemon itself",
    "cpu_seconds_children": "seconds, user plus system, every reaped child",
    "energy_joules_daemon": "joules (ri_energy_nj), the daemon itself",
    "energy_joules_children": "joules (ri_energy_nj), measured children only",
    "disk_read_bytes_daemon": "bytes",
    "disk_written_bytes_daemon": "bytes",
    "disk_read_bytes_children": "bytes, measured children only",
    "disk_written_bytes_children": "bytes, measured children only",
    "network_bytes": "bytes received by counted transfers (curl, autopkg downloads)",
    "peak_memory_bytes_daemon": "bytes, lifetime peak physical footprint",
    "peak_memory_bytes_child": "bytes, the largest child's peak",
    "billed_energy": "the kernel's ri_billed_energy, raw; units undocumented",
}
# The keys a run row carries that the store consumes rather than keeps in the run.
CONSUMED_KEYS = ("stages", "answered", "denylist")
# Friendlier names for retry labels in a notice, by exact label or by prefix.
SOURCE_NAMES = {
    "sofa-feed": "SOFA feed",
    "sofa-beta-feed": "SOFA beta feed",
    "sofa-osquery": "SOFA tables (osquery)",
    "softwareupdate": "softwareupdate",
    "itunes-lookup": "App Store lookup",
    "itunes-bundle-lookup": "App Store lookup",
    "autopkg-index": "AutoPkg recipe index",
    "nvm-mirror-index": "node mirror index",
}
SOURCE_PREFIXES = (
    ("jetbrains-releases-", "JetBrains release feed ({})"),
    ("self-updater-", "{}'s update feed"),
    ("autopkg-", "{} recipe check"),
    ("git: GitHub ", "GitHub API ({})"),
)
BYTES_PER_MB = 1024 * 1024
PROCESS_RUNS_KEY = "process_runs"
# Retry labels whose answer every row of these categories rests on, on the light that owns them:
# the macOS and XProtect rows read the SOFA feed, its osquery tables and `softwareupdate`, the
# App Store rows the iTunes lookups. A label that names one recipe or app (`autopkg-<target>`,
# `self-updater-<app>`) is matched on the item's `source`, which its resolver sets, not here.
SOURCE_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "sofa-feed": ("apple-updates",),
    "sofa-beta-feed": ("apple-updates",),
    "sofa-osquery": ("apple-updates",),
    "softwareupdate": ("apple-updates",),
    "itunes-lookup": ("mac-app-store",),
    "itunes-bundle-lookup": ("mac-app-store",),
}
SOURCE_CATEGORY_PREFIXES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("jetbrains-releases-", ("jetbrains-toolbox",)),
)


# One flaky source on a light, as status.json carries it.
Notice = dtcommon.LightNotice


def footprint_path(status_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.expanduser(status_path)), FILENAME)


def measuring_children(config: Dict[str, Any]) -> bool:
    """`FootprintMeasureChildren`, or this run's `--measure-children`."""
    return bool(config.get("measure_children")) or (
        dtconfig.setting(config, "footprint", "measure_children") is True
    )


def watchdog_limits(config: Dict[str, Any]) -> child_usage.Limits:
    """The watchdog's limits from the three settings; one that is not a number is logged and
    falls back to its default."""
    return {
        "cpu_seconds": number(
            dtconfig.setting(config, "footprint", "watchdog_cpu_seconds"), "watchdog_cpu_seconds"
        ),
        "memory_bytes": int(
            number(
                dtconfig.setting(config, "footprint", "watchdog_memory_mb"), "watchdog_memory_mb"
            )
            * BYTES_PER_MB
        ),
        "wall_seconds": number(
            dtconfig.setting(config, "footprint", "watchdog_wall_seconds"), "watchdog_wall_seconds"
        ),
    }


def number(raw: Any, key: str) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        fallback = float(dtconfig.FALLBACK_DEFAULTS["footprint"][key])
        dtcommon.log("footprint: {} {!r} is not a number; using {}".format(key, raw, fallback))
        return fallback


def load(path: str) -> Dict[str, Any]:
    """The record, or a fresh one when there is none or it will not read; the log says which."""
    document, why = artifacts.load(path, SCHEMA)
    if why and os.path.exists(path):
        dtcommon.log("footprint: starting a new record, the old one did not read: " + why)
    if not why and isinstance(document.get("lights"), dict):
        return document
    return {"schema": SCHEMA, "units": dict(UNITS), "lights": {}, "watchdog": {}}


def watchdog_denylist(status_path: str, now: str) -> Dict[str, Dict[str, str]]:
    """The members the watchdog still keeps out, read without the lock: a stale read keeps a
    member out a run longer or lets it in a run early, and either is harmless."""
    document = load(footprint_path(status_path)) if status_path else {}
    held = document.get("watchdog") if isinstance(document.get("watchdog"), dict) else {}
    # A dict comprehension: the held members whose hold has not ended.
    return {
        member: entry
        for member, entry in (held or {}).items()
        if isinstance(entry, dict) and str(entry.get("until_utc", "")) > now
    }


def record_run(
    status_path: str, light: str, row: Dict[str, Any], now: datetime.datetime
) -> Tuple[List[Notice], str]:
    """Add one run to the record and return the light's flaky notices, and an error or ""."""
    path = footprint_path(status_path)
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            dtcommon.log("footprint: recording without the lock: " + lock_error)
        document = load(path)
        merge(document, light, row, now)
        notices = flaky_notices(document, light, now)
        document["schema"] = SCHEMA
        document["generated_utc"] = stamp(now)
        document["units"] = dict(UNITS)
        error = artifacts.write_json_atomically(path, document, compact=True)
    return notices, error


def record_process(status_path: str, row: Dict[str, Any], now: datetime.datetime) -> str:
    """Add one pass of the whole process to `process_runs`, keeping the last `RUNS_KEPT`; the
    write's error, or ""."""
    path = footprint_path(status_path)
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            dtcommon.log("footprint: recording without the lock: " + lock_error)
        document = load(path)
        kept = document.get(PROCESS_RUNS_KEY)
        runs = (
            [entry for entry in kept if isinstance(entry, dict)] if isinstance(kept, list) else []
        )
        document[PROCESS_RUNS_KEY] = (runs + [dict(row)])[-RUNS_KEPT:]
        document["schema"] = SCHEMA
        document["generated_utc"] = stamp(now)
        document["units"] = dict(UNITS)
        return artifacts.write_json_atomically(path, document, compact=True)


def stamp(moment: datetime.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def merge(
    document: Dict[str, Any], light: str, row: Dict[str, Any], now: datetime.datetime
) -> None:
    """Append `row` to `light`'s runs, fold it into its UTC day, and trim both windows."""
    lights = document.setdefault("lights", {})
    record = lights.setdefault(light, {})
    run = {key: value for key, value in row.items() if key not in CONSUMED_KEYS}
    runs = [entry for entry in record.get("runs", []) if isinstance(entry, dict)] + [run]
    record["runs"] = runs[-RUNS_KEPT:]
    record["last_stages"] = list(row.get("stages") or [])
    day = str(row.get("started_utc", stamp(now)))[:10]
    daily = [entry for entry in record.get("daily", []) if isinstance(entry, dict)]
    if daily and daily[-1].get("date") == day:
        daily[-1] = add_up([daily[-1], as_day(run)], day)
    else:
        daily.append(add_up([as_day(run)], day))
    oldest = (now - datetime.timedelta(days=DAILY_KEPT_DAYS)).strftime("%Y-%m-%d")
    record["daily"] = [entry for entry in daily if str(entry.get("date", "")) > oldest]
    results = record.setdefault("last_result_utc", {})
    for label in row.get("answered") or []:
        results[str(label)] = run.get("started_utc", stamp(now))
    oldest_stamp = oldest + "T00:00:00Z"
    record["last_result_utc"] = {
        label: when for label, when in results.items() if str(when) > oldest_stamp
    }
    held = dict(document.get("watchdog") or {})
    held.update(row.get("denylist") or {})
    document["watchdog"] = {
        member: entry
        for member, entry in held.items()
        if isinstance(entry, dict) and str(entry.get("until_utc", "")) > stamp(now)
    }


def as_day(run: Dict[str, Any]) -> Dict[str, Any]:
    """A run as a day of one run, so a day and a run add up the same way."""
    day: Dict[str, Any] = {"runs": 1, "not_measured": {}}
    for field in SUMMED_FIELDS + PEAK_FIELDS:
        value = run.get(field)
        day[field] = value
        if value is None:
            day["not_measured"][field] = 1
    return day


def add_up(rows: Iterable[Dict[str, Any]], date: str = "") -> Dict[str, Any]:
    """Rows (days, or runs as days) added up: sums of what is known, the largest peak, and per
    field the count of runs that knew nothing. A field no row knew is None, never 0."""
    total: Dict[str, Any] = {"runs": 0, "not_measured": {}}
    if date:
        total["date"] = date
    for field in SUMMED_FIELDS + PEAK_FIELDS:
        total[field] = None
    for row in rows:
        total["runs"] += int(row.get("runs", 0))
        for field, count in (row.get("not_measured") or {}).items():
            total["not_measured"][field] = total["not_measured"].get(field, 0) + int(count)
        for field in SUMMED_FIELDS:
            value = row.get(field)
            if isinstance(value, (int, float)):
                total[field] = (total[field] or 0) + value
        for field in PEAK_FIELDS:
            value = row.get(field)
            if isinstance(value, (int, float)):
                total[field] = max(total[field] or 0, value)
    for field in SUMMED_FIELDS:
        if isinstance(total[field], float):
            total[field] = round(total[field], 3)
    return total


def period_totals(
    document: Dict[str, Any], light: str, days: int, today: datetime.date
) -> Dict[str, Any]:
    """`light`'s total over the last `days` UTC days, today included, from the daily totals."""
    first = (today - datetime.timedelta(days=days - 1)).isoformat()
    record = (document.get("lights") or {}).get(light) or {}
    # A list comprehension: the days on or after the first day of the period.
    return add_up([day for day in record.get("daily", []) if str(day.get("date", "")) >= first])


def all_periods(document: Dict[str, Any], light: str, today: datetime.date) -> Dict[str, Any]:
    """Every period in `PERIODS`, by its name."""
    return {name: period_totals(document, light, days, today) for name, days in PERIODS.items()}


def recent_totals(
    document: Dict[str, Any], light: str, hours: int, now: datetime.datetime
) -> Dict[str, Any]:
    """`light`'s runs that started within `hours`, added up, from the kept runs."""
    since = stamp(now - datetime.timedelta(hours=hours))
    record = (document.get("lights") or {}).get(light) or {}
    runs = [run for run in record.get("runs", []) if str(run.get("started_utc", "")) >= since]
    return add_up([as_day(run) for run in runs])


def flaky_notices(document: Dict[str, Any], light: str, now: datetime.datetime) -> List[Notice]:
    """The light's flaky sources: failed in 3 of its last 8 runs, or gave up within 24 hours."""
    record = (document.get("lights") or {}).get(light) or {}
    window = [run for run in record.get("runs", []) if isinstance(run, dict)][-FLAKY_WINDOW_RUNS:]
    recent = stamp(now - datetime.timedelta(hours=FLAKY_GIVE_UP_HOURS))
    results = record.get("last_result_utc") or {}
    labels: List[str] = []
    for run in window:
        for label in run.get("retries") or {}:
            if label not in labels:
                labels.append(label)
    notices: List[Notice] = []
    for label in labels:
        # Comprehension: this label's retry entry in each run of the window that has one.
        entries = [
            (str(run.get("started_utc", "")), run["retries"][label])
            for run in window
            if label in (run.get("retries") or {})
        ]
        failed_runs = sum(1 for _, entry in entries if int(entry.get("failures", 0)) > 0)
        gave_up = any(entry.get("gave_up") and started >= recent for started, entry in entries)
        if failed_runs < FLAKY_FAILED_RUNS and not gave_up:
            continue
        kind = str(entries[-1][1].get("kind", "failed"))
        kept = str(results.get(label, ""))
        if failed_runs >= FLAKY_FAILED_RUNS:
            what = "{} in {} of the last {} runs".format(kind, failed_runs, len(window))
        else:
            what = "gave up in the last {} hours ({})".format(FLAKY_GIVE_UP_HOURS, kind)
        notices.append(
            {
                "source": label,
                "text": "{}: {}, {}".format(source_name(label), what, kept_result(kept, now)),
                "kept_result_utc": kept,
            }
        )
    return notices


def source_name(label: str) -> str:
    if label in SOURCE_NAMES:
        return SOURCE_NAMES[label]
    for prefix, template in SOURCE_PREFIXES:
        if label.startswith(prefix):
            return template.format(label[len(prefix) :])
    return label


def kept_result(kept_utc: str, now: datetime.datetime) -> str:
    """`result from 14 hours ago`, or that the record holds no answer from it."""
    answered = dtcommon.parse_utc_stamp(kept_utc)
    if answered is None:
        return "no result in the record"
    return "result from {} ago".format(span((now - answered).total_seconds()))


def span(seconds: float) -> str:
    if seconds < 3600:
        return dtcommon.counted(max(1, int(seconds // 60)), "minute")
    if seconds < 48 * 3600:
        return dtcommon.counted(int(seconds // 3600), "hour")
    return dtcommon.counted(int(seconds // 86400), "day")


def notice_lines(notices: List[Notice]) -> List[str]:
    """The light's detail lines for its notices; none fails the light."""
    return ["  flaky source (fails no light): " + notice["text"] for notice in notices]


def source_categories(label: str) -> Tuple[str, ...]:
    """The categories whose every row rests on `label`'s answer; () for one matched per item."""
    if label in SOURCE_CATEGORIES:
        return SOURCE_CATEGORIES[label]
    for prefix, categories in SOURCE_CATEGORY_PREFIXES:
        if label.startswith(prefix):
            return categories
    return ()


def row_notices(row: Mapping[str, Any], notices: Sequence[Mapping[str, Any]]) -> List[Notice]:
    """The light's notices whose source this row's verdict rests on."""
    category = str(row.get("category", ""))
    items = row.get("items") if isinstance(row.get("items"), list) else []
    # A set comprehension: the retry labels the row's items name as their source.
    sourced = {
        str(entry["source"])
        for entry in items or []
        if isinstance(entry, dict) and entry.get("source")
    }
    found: List[Notice] = []
    for notice in notices:
        label = str(notice.get("source", ""))
        if label and (category in source_categories(label) or label in sourced):
            found.append(
                {
                    "source": label,
                    "text": str(notice.get("text", "")),
                    "kept_result_utc": str(notice.get("kept_result_utc", "")),
                }
            )
    return found


def attach_row_notices(rows: Sequence[Dict[str, Any]], status: Mapping[str, Any]) -> int:
    """Put each light's flaky notices on its rows whose verdict rests on that source, as
    `notices`; a row with none has no key. Returns how many rows have one. Advice, like the
    light's: nothing here changes whether a row blocks (rule 1)."""
    lights = status.get("lights") if isinstance(status.get("lights"), list) else []
    # A dict comprehension: each light's notices by its key.
    by_light = {
        str(light.get("key")): light.get("notices") or []
        for light in lights or []
        if isinstance(light, dict)
    }
    noticed = 0
    for row in rows:
        found = row_notices(row, by_light.get(str(row.get("light", "")), []))
        if found:
            row["notices"] = found
            noticed += 1
        else:
            row.pop("notices", None)
    return noticed
