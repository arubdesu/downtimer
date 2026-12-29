#!/usr/bin/env managed_python3
"""Snoozed findings: what the operator chose to set aside, for how long, and what it covers.

A snooze mutes one finding, or one item of it, for a period the operator picks or until the
evidence it was taken against changes. It is the finding-level counterpart of a parked repo:
recorded in a file of its own, listed in the window, and never a reason to stop measuring.

The app writes `snoozes.json` by running this file, so every write goes through `artifacts`
(atomic, schema stamped); the daemon reads it each time it publishes and marks what it covers in
`resolutions.json` and `status.json`. A snoozed finding stays in the report, marked; a reason
whose every blocking row is snoozed stays in its light's `failures`, marked `snoozed`, and a
light passes only when every reason left is snoozed. Nothing is deleted, so expiry needs no undo:
the next publish finds the snooze no longer applies and the reason counts again.

**What "the evidence changed" means.** A snooze records the finding's evidence as it stood: the
`name` and `path` of each of its items, or its exact title when it has no items. The resolvers
put the figures a person would act on into those names - installed and offered versions, update
titles, repo names - so a new version renames an item and a fixed or new offender changes the
set. Either way the evidence differs and the snooze no longer covers the finding. An item snooze
is the same rule for one item: the item must still be listed under that exact name and path.

**Unknown is not snoozed.** A `snoozes.json` that will not read snoozes nothing, and the report
says why under `snooze_error`, so a damaged file costs a light that fails rather than one that
passes for a decision nobody can see.
"""

import argparse
import datetime
import json
import os
import re
import sys
import uuid
from typing import Any, Dict, List, Optional, Set, Tuple

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import artifacts  # noqa: E402 - needs the sys.path line above to resolve
import dtcommon  # noqa: E402
import dtconfig  # noqa: E402
import text_keys  # noqa: E402

SNOOZES_FILENAME = "snoozes.json"
SNOOZES_SCHEMA = 1
# The two documents a snooze is applied to, by the schemas their own writers stamp.
STATUS_SCHEMA = 1
RESOLUTIONS_FILENAME = "resolutions.json"
RESOLUTIONS_SCHEMA = 2
# The periods the window offers, in hours; "evidence" has no clock and ends only when the
# finding's evidence changes. A day is the default, the shortest choice, so a snooze taken
# without reading the menu costs the least.
PERIOD_HOURS = {"1d": 24, "1w": 24 * 7, "1m": 24 * 30, "evidence": 0}
DEFAULT_PERIOD = "1d"
# How each record stands against the report it was applied to, published under `snoozes`.
STATE_ACTIVE = "active"
STATE_EXPIRED = "expired"
STATE_EVIDENCE_CHANGED = "evidence_changed"
STATE_NO_FINDING = "no_finding"
# The keys this module writes onto rows and reasons, removed before every application so a mark
# never outlives the snooze that made it.
ROW_MARKS = ("snoozed", "snoozed_until_utc", "snooze_ids", "snoozed_items")
REASON_MARKS = ("snoozed", "snoozed_until_utc")
# Tab-separated, as the app's seen-findings fingerprints are: no name or path contains one.
SEPARATOR = "\t"

# Ascending in the order main() can first reach them; 2 is argparse's own usage error.
EXIT_BAD_ARGUMENTS = 2
EXIT_BAD_CONFIG = 3
EXIT_LOCK_NOT_TAKEN = 4
EXIT_UNREADABLE = 5
EXIT_NO_FINDING = 6
EXIT_WRITE_FAILED = 7


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", default=dtconfig.DEFAULT_CONFIG_PATH, help="config JSON path")
    parser.add_argument("--status", default=None, help="the status.json whose directory to use")
    parser.add_argument("--category", default="", help="snooze the finding of this category")
    parser.add_argument("--title", default="", help="with --category, the finding's title")
    parser.add_argument("--item-name", default="", help="snooze this item of the finding alone")
    parser.add_argument("--item-path", default="", help="with --item-name, the item's path")
    parser.add_argument("--period", default=DEFAULT_PERIOD, choices=sorted(PERIOD_HOURS))
    parser.add_argument("--cancel", action="append", default=[], metavar="ID")
    arguments = parser.parse_args(argv)
    if not arguments.cancel and not (arguments.category and arguments.title):
        dtcommon.log("snooze: name a finding with --category and --title, or --cancel an ID")
        return EXIT_BAD_ARGUMENTS
    loaded, config_error = dtconfig.load_config(arguments.config)
    # Only the support directory is read from the config, so --status makes it unnecessary.
    if config_error and not arguments.status:
        dtcommon.log("snooze: FATAL config: " + config_error)
        return EXIT_BAD_CONFIG
    status_path = os.path.expanduser(arguments.status or str(loaded["status_path"]))
    support = os.path.dirname(status_path)
    path = os.path.join(support, SNOOZES_FILENAME)
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            dtcommon.log("snooze: not written without the state lock: " + lock_error)
            return EXIT_LOCK_NOT_TAKEN
        records, error = read_records(path)
        if error:
            # Refused rather than overwritten: the file may be one a newer build wrote.
            dtcommon.log("snooze: {}; not overwritten".format(error))
            return EXIT_UNREADABLE
        now = dtcommon.utc_now()
        records = [entry for entry in records if not expired(entry, now)]
        if arguments.cancel:
            records = [entry for entry in records if entry.get("id") not in arguments.cancel]
        else:
            report, report_error = artifacts.load(
                os.path.join(support, RESOLUTIONS_FILENAME), RESOLUTIONS_SCHEMA
            )
            row = find_row(report.get("resolutions", []), arguments.category, arguments.title)
            if report_error or row is None:
                dtcommon.log(
                    "snooze: {} / {} is not in the report{}".format(
                        arguments.category,
                        arguments.title,
                        ": " + report_error if report_error else "",
                    )
                )
                return EXIT_NO_FINDING
            record, record_error = new_record(
                row, arguments.item_name, arguments.item_path, arguments.period, now
            )
            if record_error:
                dtcommon.log("snooze: " + record_error)
                return EXIT_NO_FINDING
            records.append(record)
        error = artifacts.publish(path, SNOOZES_SCHEMA, {"snoozes": records})
        if error:
            dtcommon.log("snooze: " + error)
            return EXIT_WRITE_FAILED
        recorded = dtcommon.counted(len(records), "snooze")
        dtcommon.log("snooze: {} recorded in {}".format(recorded, path))
        apply_published(status_path)
    return 0


def read_records(path: str) -> Tuple[List[Dict[str, Any]], str]:
    """(records, error). No file is no snoozes and no error; anything else unread is an error."""
    document, error = artifacts.load(path, SNOOZES_SCHEMA)
    if error.startswith("no artifact"):
        return [], ""
    if error:
        return [], error
    found = document.get("snoozes")
    if not isinstance(found, list):
        return [], "{} has no snoozes list".format(path)
    return [entry for entry in found if isinstance(entry, dict)], ""


def find_row(rows: Any, category: str, title: str) -> Optional[Dict[str, Any]]:
    """The finding named by category and exact title, as the window names a selection."""
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and row.get("category") == category and row.get("title") == title:
            return row
    return None


def new_record(
    row: Dict[str, Any], item_name: str, item_path: str, period: str, now: datetime.datetime
) -> Tuple[Dict[str, Any], str]:
    """A snooze of `row`, or of one of its items, taken against its evidence as it is now."""
    hours = PERIOD_HOURS[period]
    until = (now + datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ") if hours else ""
    item = ""
    if item_name or item_path:
        item = item_key({"name": item_name, "path": item_path})
        if item not in evidence(row):
            return {}, "{} is not an item of {}".format(item_name, row.get("title"))
    return {
        "id": uuid.uuid4().hex[:12],
        "light": str(row.get("light", "")),
        "category": str(row.get("category", "")),
        "finding": finding_shape(row),
        "title": str(row.get("title", "")),
        "item": item,
        "evidence": [item] if item else evidence(row),
        "period": period,
        "snoozed_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "until_utc": until,
    }, ""


def title_shape(title: str) -> str:
    """A title with its numbers collapsed, the app's `SeenFindings.shape`: titles interpolate
    their own counts, so the digits go or closing one of three would rename the finding."""
    return re.sub(r"[0-9]+", "#", title)


def finding_shape(row: Dict[str, Any]) -> str:
    """What a new snooze of `row` names it by: its `title_key`, the same at every count and in
    every wording, or its masked title for a row with no key."""
    key = str(row.get("title_key") or "")
    return "key" + SEPARATOR + key if key else title_shape(str(row.get("title", "")))


def finding_shapes(row: Dict[str, Any]) -> Set[str]:
    """Every shape a recorded snooze may name `row` by: its key, and the two a build before keys
    recorded, its masked title and its `other` form with `{count}` for the number. Without the
    last two, every snooze taken before keys existed would read as `no_finding` once."""
    shapes = {finding_shape(row), title_shape(str(row.get("title", "")))}
    known = text_keys.TITLES.get(str(row.get("title_key") or ""))
    args = row.get("title_args")
    if known is not None and isinstance(args, dict):
        try:
            # `{count}` stays in the text, as the stored `other` form had it.
            shapes.add(title_shape(known.other.format(**dict(args, count="{count}"))))
        except (KeyError, IndexError, ValueError):
            pass
    return shapes


def item_key(entry: Any) -> str:
    return "{}{}{}".format(entry.get("name", ""), SEPARATOR, entry.get("path", ""))


def evidence(row: Dict[str, Any]) -> List[str]:
    """What a snooze of `row` is taken against: its items by name and path, else its title."""
    items = [entry for entry in row.get("items", []) or [] if isinstance(entry, dict)]
    if items:
        return sorted(item_key(entry) for entry in items)
    return ["title" + SEPARATOR + str(row.get("title", ""))]


def expired(record: Dict[str, Any], now: datetime.datetime) -> bool:
    until = str(record.get("until_utc") or "")
    if not until:
        return False
    moment = dtcommon.parse_utc_stamp(until)
    # An end nobody can read has not been shown to be in the future, so it has ended.
    return moment is None or moment <= now


def earliest(stamps: List[str]) -> str:
    """The first of several ends; "" (until the evidence changes) only when every one is."""
    dated = sorted(stamp for stamp in stamps if stamp)
    return dated[0] if dated else ""


def apply(
    status: Dict[str, Any],
    report: Dict[str, Any],
    records: List[Dict[str, Any]],
    error: str,
    now: datetime.datetime,
) -> None:
    """Mark what `records` cover in both documents, in place, from scratch every time.

    Every earlier mark is removed first, so an expired or voided snooze needs no undo. With
    `error` set nothing is snoozed and the report says why.
    """
    rows = [row for row in report.get("resolutions", []) or [] if isinstance(row, dict)]
    for row in rows:
        for mark in ROW_MARKS:
            row.pop(mark, None)
    standing: List[Dict[str, Any]] = []
    for record in [] if error else records:
        state = mark_rows(rows, record, now)
        standing.append(
            {
                key: record.get(key, "")
                for key in ("id", "light", "category", "title", "item", "period", "until_utc")
            }
        )
        standing[-1]["state"] = state
    for row in rows:
        settle_row(row)
    report["snoozes"] = standing
    report["snooze_error"] = error
    mark_lights(status, rows)


def mark_rows(rows: List[Dict[str, Any]], record: Dict[str, Any], now: datetime.datetime) -> str:
    """Mark the rows one record covers, and say how it stands."""
    category = record.get("category")
    candidates = [
        row
        for row in rows
        if row.get("category") == category and row.get("light") == record.get("light")
    ]
    item = str(record.get("item") or "")
    if item:
        path = item.split(SEPARATOR, 1)[-1]
        holders = [row for row in candidates if item in evidence(row)]
        if not holders:
            # Same path under another name is the same thing at another version.
            renamed = any(
                path and path == str(entry.get("path", ""))
                for row in candidates
                for entry in row.get("items", []) or []
                if isinstance(entry, dict)
            )
            return STATE_EVIDENCE_CHANGED if renamed else STATE_NO_FINDING
        if expired(record, now):
            return STATE_EXPIRED
        name, _, item_path = item.partition(SEPARATOR)
        for row in holders:
            row.setdefault("snoozed_items", []).append(
                {
                    "name": name,
                    "path": item_path,
                    "until_utc": str(record.get("until_utc") or ""),
                    "id": str(record.get("id", "")),
                }
            )
        return STATE_ACTIVE
    shape = record.get("finding")
    matches = [row for row in candidates if shape in finding_shapes(row)]
    if not matches:
        return STATE_NO_FINDING
    if expired(record, now):
        return STATE_EXPIRED
    covered = [row for row in matches if evidence(row) == record.get("evidence")]
    if not covered:
        return STATE_EVIDENCE_CHANGED
    until = str(record.get("until_utc") or "")
    for row in covered:
        # Two snoozes of one finding: it is snoozed until the first of them ends.
        if row.get("snooze_ids"):
            until = earliest([str(row.get("snoozed_until_utc", "")), until])
        row["snoozed"] = True
        row["snoozed_until_utc"] = until
        row.setdefault("snooze_ids", []).append(str(record.get("id", "")))
    return STATE_ACTIVE


def settle_row(row: Dict[str, Any]) -> None:
    """A row whose every item is snoozed one by one is snoozed as a whole."""
    snoozed_items = row.get("snoozed_items") or []
    if row.get("snoozed") or not snoozed_items:
        return
    covered = {item_key(entry) for entry in snoozed_items}
    if set(evidence(row)) <= covered:
        row["snoozed"] = True
        row["snoozed_until_utc"] = earliest([str(entry["until_utc"]) for entry in snoozed_items])
        row["snooze_ids"] = sorted({str(entry["id"]) for entry in snoozed_items})


def unmarked(rows: Any) -> List[Dict[str, Any]]:
    """Copies of `rows` without the marks `apply` writes, for asking whether a merge changed
    anything a light measured."""
    # Comprehension: each row copied with every snooze mark left out.
    return [
        {key: value for key, value in row.items() if key not in ROW_MARKS}
        for row in (rows if isinstance(rows, list) else [])
        if isinstance(row, dict)
    ]


def measured_failing(light: Dict[str, Any]) -> bool:
    """Whether the light measured a failure, including one a snooze lets pass for now.

    A snooze changes `passed`, so a reader asking what the light *found* - the resolver that
    builds the Apple updates row only while light 1 fails for them - asks this instead, or the
    row would vanish on the pass after a snooze, the snooze would cover nothing, and the light
    would fail again on the next.
    """
    # A light switched off measured nothing, so it found no failure either.
    if light.get("off"):
        return False
    return not light.get("passed") or bool(light.get("snoozed"))


def mark_lights(status: Dict[str, Any], rows: List[Dict[str, Any]]) -> None:
    """Mark each reason snoozed or not, and pass a light only when every reason left is snoozed.

    A reason is snoozed when every category it names has blocking rows and all of them are
    snoozed. A category with no blocking rows is not evidence of anything a snooze could cover -
    the light may fail for a cause that never became a row - so a reason naming one stays open,
    as does a reason naming no category at all.
    """
    blocking: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        if row.get("blocks_light"):
            blocking.setdefault(str(row.get("category", "")), []).append(row)
    for light in [entry for entry in status.get("lights", []) or [] if isinstance(entry, dict)]:
        reasons = [entry for entry in light.get("failures", []) or [] if isinstance(entry, dict)]
        if not reasons or not measured_failing(light):
            light.pop("snoozed", None)
            continue
        for reason in reasons:
            for mark in REASON_MARKS:
                reason.pop(mark, None)
            named = [part for part in str(reason.get("category", "")).split(",") if part]
            covering = [row for part in named for row in blocking.get(part, [])]
            snoozed = bool(named) and all(blocking.get(part) for part in named)
            snoozed = snoozed and all(row.get("snoozed") for row in covering)
            reason["snoozed"] = snoozed
            if snoozed:
                reason["snoozed_until_utc"] = earliest(
                    [str(row.get("snoozed_until_utc", "")) for row in covering]
                )
        open_reasons = [reason for reason in reasons if not reason["snoozed"]]
        promoted_before = bool(light.get("snoozed"))
        light["snoozed"] = len(reasons) - len(open_reasons)
        if not light["snoozed"] and not promoted_before:
            # Nothing snoozed now or before: the light's own verdict and wording stand.
            continue
        light["passed"] = not open_reasons
        texts = [str(reason.get("text", "")) for reason in open_reasons or reasons]
        # What the light could not verify (`caveat`) is no reason, so it stays said.
        caveat = str(light.get("caveat", ""))
        light["summary"] = (
            dtcommon.partly_checked(light.get("coverage") or [])
            + ("snoozed: " if not open_reasons else "")
            + "; ".join(texts + ([caveat] if caveat else []))
        )
    lights = [light for light in status.get("lights", []) or [] if isinstance(light, dict)]
    status["all_pass"] = dtcommon.lights_all_pass(lights)


def apply_documents(status_path: str, status: Dict[str, Any], report: Dict[str, Any]) -> None:
    """`apply` with the records read from beside `status_path`, logging an unreadable file."""
    records, error = read_records(os.path.join(os.path.dirname(status_path), SNOOZES_FILENAME))
    if error:
        dtcommon.log("snooze: nothing snoozed, " + error)
    apply(status, report, records, error, dtcommon.utc_now())


def apply_published(status_path: str) -> str:
    """Apply the snoozes to the published documents, rewriting each only if it changed.

    For callers that already hold the state lock: the re-check after it reconciles a light, and
    this file's own command after it records a snooze. Returns an error string, empty when it
    worked or there was nothing to do.
    """
    report_path = os.path.join(os.path.dirname(status_path), RESOLUTIONS_FILENAME)
    status, status_error = artifacts.load(status_path, STATUS_SCHEMA)
    report, report_error = artifacts.load(report_path, RESOLUTIONS_SCHEMA)
    if status_error or report_error:
        return status_error or report_error
    status_before = json.dumps(status, sort_keys=True)
    report_before = json.dumps(report, sort_keys=True)
    apply_documents(status_path, status, report)
    errors = []
    if json.dumps(report, sort_keys=True) != report_before:
        errors.append(artifacts.publish(report_path, RESOLUTIONS_SCHEMA, report))
    if json.dumps(status, sort_keys=True) != status_before:
        errors.append(artifacts.publish(status_path, STATUS_SCHEMA, status))
    return "; ".join(error for error in errors if error)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
