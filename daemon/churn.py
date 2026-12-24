#!/usr/bin/env managed_python3
"""Record how often each light's answer changes, so cadence can be set from data.

Decision 36 asserts a churn ordering - AI CLI tooling fastest, then git, then Apple - and that
ordering was never measured. It came from an impression, and the intervals it is supposed to
justify are currently the inverse of it. This module exists to replace the impression.

What it measures is **finding churn**: how often the set of things a light says you should do
changes. That is deliberately not the same as upstream release churn. A release nobody has to
act on generates no notification, and notification fatigue is the thing being traded against
recency - so the actionable set is the honest denominator.

Append-only, one line per light per change, so a year of runs is a few hundred lines:

    python3 daemon/churn.py --report      # markdown table, per light
    python3 daemon/churn.py --json        # the same numbers, unformatted
"""

import argparse
import fcntl
import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

CHURN_FILENAME = "churn.jsonl"
SCHEMA = 1
# Below this many recorded changes a per-light interval is noise, not a rate. Reported anyway,
# flagged, because "not enough data yet" is the answer people need early on.
CONFIDENT_CHANGE_COUNT = 5
SECONDS_PER_DAY = 86400.0


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--support-dir", default=None, help="defaults to the configured one")
    parser.add_argument("--json", action="store_true", help="raw numbers instead of a table")
    arguments = parser.parse_args(argv)

    support_dir = arguments.support_dir
    if not support_dir:
        import dtconfig

        support_dir = os.path.dirname(
            os.path.expanduser(str(dtconfig.FALLBACK_DEFAULTS["status_path"]))
        )
    summary = summarize(support_dir)
    if not summary:
        print("No churn recorded yet at {}.".format(os.path.join(support_dir, CHURN_FILENAME)))
        print("It fills in as the daemon runs; one line per light per change.")
        return 0
    print(json.dumps(summary, indent=2, sort_keys=True) if arguments.json else as_table(summary))
    return 0


def fingerprint(light: Mapping[str, Any], titles: List[str]) -> str:
    """What counts as "the same answer" for churn purposes.

    Pass/fail plus the sorted set of findings, each by `finding_identity`, not the light's
    details: details include incidental text, and a fingerprint that moves when nothing
    actionable changed would inflate every rate this module exists to measure. The material keeps
    its `titles` name, so a light whose findings have no keys hashes as it did before them.
    """
    material = json.dumps(
        {"passed": bool(light.get("passed")), "titles": sorted(titles)}, sort_keys=True
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def record(support_dir: str, lights: Sequence[Mapping[str, Any]], stamp: str) -> Optional[str]:
    """Append a line for each light whose fingerprint differs from its last recorded one.

    Best effort by design: this runs after the status write and must never cost a run its
    verdict, so every failure returns a string for the caller to log and nothing more.

    Read and append happen under a lock on the file itself, because "has this light's answer
    changed" is a read-modify-write and the three checks can run at once - the launchd agents
    coincide every few hours, and a menubar full re-scan now launches all three deliberately.
    Unsynchronized, two passes both read the same last fingerprint and both append, which
    inflates exactly the rates this module exists to measure.
    """
    path = os.path.join(support_dir, CHURN_FILENAME)
    resolutions_by_light = load_resolution_titles(support_dir)
    try:
        with open(path, "a+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                handle.seek(0)
                previous = last_fingerprints(parse_lines(handle.readlines()))
                new_lines = changed_lines(lights, resolutions_by_light, previous, stamp)
                if new_lines:
                    # Opened "a+", so the write appends wherever the read left the offset.
                    handle.write("\n".join(new_lines) + "\n")
                    # Flushed inside the lock, deliberately. Python buffers the write and would
                    # otherwise only push it out when the `with` block closes the file - after
                    # the unlock - so the next recorder could take the lock and read a file that
                    # does not yet contain this line. Both would then append the same first
                    # observation, which is the exact duplicate the lock exists to prevent.
                    handle.flush()
                    os.fsync(handle.fileno())
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError as write_error:
        return "churn not recorded: {}".format(write_error)
    return None


def changed_lines(
    lights: Sequence[Mapping[str, Any]],
    resolutions_by_light: Dict[str, List[str]],
    previous: Dict[str, str],
    stamp: str,
) -> List[str]:
    """The lines to append: one per light whose fingerprint moved. Pure, so it can be tested
    without a file and reused inside the lock without holding it any longer than the write."""
    new_lines: List[str] = []
    for light in lights:
        key = str(light.get("key", ""))
        if not key:
            continue
        current = fingerprint(light, resolutions_by_light.get(key, []))
        if previous.get(key) == current:
            continue
        new_lines.append(
            json.dumps(
                {
                    "schema": SCHEMA,
                    "light": key,
                    "utc": stamp,
                    "fingerprint": current,
                    "passed": bool(light.get("passed")),
                    "finding_count": len(resolutions_by_light.get(key, [])),
                    "first": key not in previous,
                },
                sort_keys=True,
            )
        )
    return new_lines


def load_resolution_titles(support_dir: str) -> Dict[str, List[str]]:
    """Finding identities per light, or an empty mapping if resolutions have not been published."""
    path = os.path.join(support_dir, "resolutions.json")
    try:
        with open(path) as handle:
            report = json.load(handle)
    except (OSError, ValueError):
        return {}
    titles: Dict[str, List[str]] = {}
    for resolution in report.get("resolutions", []):
        if not isinstance(resolution, dict):
            continue
        titles.setdefault(str(resolution.get("light", "")), []).append(finding_identity(resolution))
    return titles


def finding_identity(resolution: Mapping[str, Any]) -> str:
    """A finding as churn counts it: its `title_key` and count, or its title when it has no key.

    The key, because a build that rewords a title has not changed what the light asks anybody to
    do. The count, because a title's number moving always registered as churn, and still does.
    """
    key = str(resolution.get("title_key") or "")
    if not key:
        return str(resolution.get("title", ""))
    return "{}\t{}".format(key, resolution.get("count", 0))


def last_fingerprints(entries: List[Dict[str, Any]]) -> Dict[str, str]:
    """The most recent fingerprint per light. A corrupt line is skipped, not fatal."""
    latest: Dict[str, str] = {}
    for record_line in entries:
        light = str(record_line.get("light", ""))
        if light:
            latest[light] = str(record_line.get("fingerprint", ""))
    return latest


def read_lines(path: str) -> List[Dict[str, Any]]:
    try:
        with open(path) as handle:
            raw = handle.readlines()
    except OSError:
        return []
    return parse_lines(raw)


def parse_lines(raw: List[str]) -> List[Dict[str, Any]]:
    """Split from read_lines so the locked path can parse a handle it already holds open."""
    parsed: List[Dict[str, Any]] = []
    for line in raw:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            parsed.append(item)
    return parsed


def summarize(support_dir: str) -> List[Dict[str, Any]]:
    """Per light: how many changes, over what window, and the mean days between them."""
    entries = read_lines(os.path.join(support_dir, CHURN_FILENAME))
    by_light: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        by_light.setdefault(str(entry.get("light", "")), []).append(entry)
    summary: List[Dict[str, Any]] = []
    for light, records in sorted(by_light.items()):
        stamps = [str(item.get("utc", "")) for item in records if item.get("utc")]
        stamps.sort()
        # The first record is the light appearing, not a change, so intervals come from the rest.
        changes = max(0, len(stamps) - 1)
        window_days, mean_days = interval_days(stamps)
        summary.append(
            {
                "light": light,
                "changes": changes,
                "observations": len(stamps),
                "first_utc": stamps[0] if stamps else "",
                "last_utc": stamps[-1] if stamps else "",
                "window_days": round(window_days, 2),
                "mean_days_between_changes": round(mean_days, 2) if mean_days else None,
                "confident": changes >= CONFIDENT_CHANGE_COUNT,
            }
        )
    return summary


def interval_days(stamps: List[str]) -> Tuple[float, float]:
    """(window in days, mean days between changes). Zero mean when there is nothing to average."""
    import datetime

    parsed: List[datetime.datetime] = []
    for stamp in stamps:
        try:
            parsed.append(datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            continue
    if len(parsed) < 2:
        return 0.0, 0.0
    window = (parsed[-1] - parsed[0]).total_seconds() / SECONDS_PER_DAY
    return window, window / (len(parsed) - 1)


def as_table(summary: List[Dict[str, Any]]) -> str:
    lines = [
        "| Light | Changes | Window (days) | Mean days between | Confident |",
        "| --- | --- | --- | --- | --- |",
    ]
    for item in summary:
        mean = item["mean_days_between_changes"]
        lines.append(
            "| `{}` | {} | {} | {} | {} |".format(
                item["light"],
                item["changes"],
                item["window_days"],
                "-" if mean is None else mean,
                "yes" if item["confident"] else "not yet",
            )
        )
    lines.append("")
    lines.append(
        "A light needs {} recorded changes before its rate means anything; until then the "
        "number is shown but marked. Ordering these columns is what decision 36's convergence "
        "windows should be set from, replacing the impression currently recorded there.".format(
            CONFIDENT_CHANGE_COUNT
        )
    )
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
