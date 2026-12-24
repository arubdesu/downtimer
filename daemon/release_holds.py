"""Light 3's cooldown pass: record what each check downloaded, then hold or block each update.

Runs inside `checks_autopkg.check_autopkg`, under light 3's run lock, after the CLI upstream asks
(`apply_to_tools`) and after the recipe checks (`apply_to_checks`), and finishes before the
private cache is pruned (`finish`), so every download is still real when it is hashed and cloned.

Each item behind its recipe's newest release gets a `release_hold` record, decided by
`cooldown.decide` and read by the window and a re-check rather than decided again:

- `blocking`: the update blocks as it always has, and its command installs `install_version`,
  through its kept copy (`kept_copy`) when that is not the newest release.
- `cooling`: reported, blocks nothing (rule 1), with the version, its first sighting and
  `blocks_from_utc`, and the same command under the label *install early*.
- `withheld`: the scanner reported a detection for every release a command could install, so
  there is no command and nothing blocks.

With `AutopkgCooldown` off and no scanner report configured, no item gets a record and nothing
changes; the first-seen record is still kept, so a recipe's history exists when it is turned on.

An app behind the release its update service names (`self_updaters.CURATED_FEEDS`, asked by
both self-updater surveys) is held by the same rules (`hold_for_service`), under decision *A
release an update service names follows the same cooldown as a recipe's*: the service's newest
version is recorded by version alone under `first_seen.service_key`, and `cooldown.decide` holds
the app's `behind` or `stale` record with the same `release_hold`. There is no download, so no
kept copy, no scanner verdict and no command: *install early* is the app's own Check for Updates,
named per service where it skips a staged rollout. Only with `AutopkgCooldown` on, since a
scanner has no bytes to judge.
"""

import datetime
import os
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, TypedDict

import artifacts
import cli_tools
import cooldown
import download_versions
import dtcommon
import dtconfig
import first_seen
import override_download
import scanner_report

LIGHT_KEY = "thirdparty"
HOLD_KEY = "release_hold"
COMMAND_LABEL_INSTALL_EARLY = "install early"


class Pass(TypedDict):
    """One light 3 run's state across the three calls."""

    support_dir: str
    recipes: Dict[str, first_seen.RecipeRecord]
    unread: str
    enabled: bool
    scanner_path: str
    verdicts: Dict[str, Dict[str, Any]]
    scanner_unread: str
    ends_early: bool
    core: Set[str]
    index: Dict[str, Any]
    repo_root: str
    pins: Dict[str, override_download.Pin]
    now: float
    zone: Optional[datetime.tzinfo]
    # Kept copies a hold hands over or may yet: every pinnable release newer than installed.
    needed: Set[str]
    # Recipe identifier -> whether any of its items blocks this run.
    blocking: Dict[str, bool]
    notes: List[str]
    refusals: Dict[str, str]


def open_pass(
    config: Dict[str, Any],
    support_dir: str,
    index: Dict[str, Any],
    repo_root: str,
    pins: Dict[str, override_download.Pin],
    core: Set[str],
    now: Optional[float] = None,
    zone: Optional[datetime.tzinfo] = None,
) -> Pass:
    recipes, unread = first_seen.load(support_dir) if support_dir else ({}, "no support directory")
    scanner_path = str(dtconfig.setting(config, "autopkg", "scanner_report_path") or "")
    verdicts, scanner_unread = scanner_report.load(scanner_path)
    return {
        "support_dir": support_dir,
        "recipes": recipes,
        "unread": unread,
        "enabled": bool(dtconfig.setting(config, "autopkg", "cooldown")),
        "scanner_path": scanner_path,
        "verdicts": verdicts,
        "scanner_unread": scanner_unread,
        "ends_early": bool(dtconfig.setting(config, "autopkg", "scanner_ends_cooldown")),
        "core": core,
        "index": index,
        "repo_root": repo_root,
        "pins": pins,
        "now": time.time() if now is None else now,
        "zone": zone,
        "needed": set(),
        "blocking": {},
        "notes": [],
        "refusals": {},
    }


def holds_apply(state: Pass) -> bool:
    """Whether any item gets a record: the cooldown is on or a scanner report is configured."""
    return state["enabled"] or bool(state["scanner_path"])


def tool_observation(tool: Mapping[str, Any], cache_dir: str) -> Optional[first_seen.Observation]:
    """The download a CLI tool's newest ask left, with its upstream figure; None without one."""
    version = str(tool.get("upstream_version") or "")
    if not version or not cache_dir or not tool.get("recipe"):
        return None
    receipt = download_versions.ask_receipt(
        cache_dir, str(tool["recipe"]), str(tool.get("download_identifier") or ""), 0
    )
    _, download, unread = download_versions.offer_in_receipt(receipt)
    if unread or not download:
        return None
    folder = os.path.basename(os.path.dirname(os.path.dirname(receipt)))
    return {"folder": folder, "version": version, "path": download}


def check_observation(record: Mapping[str, Any]) -> Optional[first_seen.Observation]:
    """The download an app's recipe check left, with the version it offered; None without one."""
    path = str(record.get("offered_path") or "")
    version = str(record.get("offered_version") or "")
    if not path or not version:
        return None
    folder = os.path.basename(os.path.dirname(os.path.dirname(path)))
    return {"folder": folder, "version": version, "path": path}


def apply_to_tools(state: Pass, tools: Sequence[Any], cache_dir: str) -> None:
    """Record each behind CLI tool's download and annotate the tool with its hold."""
    pairs = []
    for tool in tools:
        seen = tool_observation(tool, cache_dir)
        if seen is not None:
            pairs.append((tool, seen))
    record_and_keep(state, [seen for _, seen in pairs])
    for tool, seen in pairs:
        tool.pop(HOLD_KEY, None)
        behind = tool.get("currency") == cli_tools.CURRENCY_BEHIND and tool.get("installable_types")
        if not behind or tool.get("owner") in cli_tools.VERSION_MANAGERS:
            continue
        pin = override_download.pinned(
            state["pins"], [str(tool.get("install_recipe") or ""), str(tool.get("recipe") or "")]
        )
        installed = cli_tools.version_shaped(str(tool.get("version") or ""))
        hold = hold_for(state, seen["folder"], installed, pin["override_path"] if pin else "")
        if hold is not None:
            tool[HOLD_KEY] = hold


def apply_to_checks(state: Pass, records: Sequence[Any]) -> None:
    """Record each recipe check's download and annotate each update-available record."""
    pairs = []
    for record in records:
        seen = check_observation(record)
        if seen is not None:
            pairs.append((record, seen))
    record_and_keep(state, [seen for _, seen in pairs])
    for record, seen in pairs:
        record.pop(HOLD_KEY, None)
        if record.get("verdict") != "update-available":
            continue
        target = str(record.get("target") or "")
        # A generator for the override the check ran, by its identifier.
        pin = next(
            (found for found in state["pins"].values() if found["override_identifier"] == target),
            None,
        )
        installed = str(record.get("installed_version") or "")
        hold = hold_for(state, seen["folder"], installed, pin["override_path"] if pin else "")
        if hold is not None:
            record[HOLD_KEY] = hold


def record_and_keep(state: Pass, observations: List[first_seen.Observation]) -> None:
    state["notes"].extend(first_seen.observe(state["recipes"], observations, state["now"]))
    if state["enabled"] and artifacts.holds_run_lock(state["support_dir"], LIGHT_KEY):
        state["notes"].extend(
            first_seen.keep_copies(state["recipes"], observations, state["support_dir"])
        )


def kept_refusal(state: Pass, override_path: str) -> str:
    """Why this override's run cannot be pinned to a kept copy; "" when it can. Cached per path."""
    if not override_path:
        return "no override was found to check"
    if override_path not in state["refusals"]:
        steps, unread = override_download.chain_steps(
            override_path, state["index"], state["repo_root"]
        )
        state["refusals"][override_path] = unread or override_download.kept_copy_refusal(
            steps, state["core"]
        )
    return state["refusals"][override_path]


def hold_for(
    state: Pass, folder: str, installed: str, override_path: str
) -> Optional[Dict[str, Any]]:
    """The `release_hold` record for one item, None when nothing applies or nothing is newer."""
    record = state["recipes"].get(folder)
    if record is None or not installed or not holds_apply(state):
        return None
    refusal = kept_refusal(state, override_path) if state["enabled"] else "the cooldown is off"
    releases = record["releases"]
    # A set comprehension: the releases whose kept copy is on disk, when the chain allows one.
    pinnable = (
        {entry["sha256"] for entry in releases if entry["kept"] and os.path.isfile(entry["kept"])}
        if not refusal
        else set()
    )
    # A dict comprehension: each release's scanner verdict, only with a report configured.
    verdict_of = (
        {
            entry["sha256"]: scanner_report.verdict(
                state["verdicts"], state["scanner_unread"], entry["sha256"]
            )
            for entry in releases
        }
        if state["scanner_path"]
        else {}
    )
    # Set comprehensions over that dict: detected releases, and clean ones where that ends a wait.
    detected = {
        digest
        for digest, verdict in verdict_of.items()
        if verdict == scanner_report.VERDICT_DETECTED
    }
    clean = (
        {
            digest
            for digest, verdict in verdict_of.items()
            if verdict == scanner_report.VERDICT_CLEAN
        }
        if state["ends_early"]
        else set()
    )
    last_block = first_seen.epoch_of(record["block_started_utc"])
    decision = cooldown.decide(
        releases,
        installed,
        last_block,
        record["blocking"],
        state["now"],
        enabled=state["enabled"],
        pinnable=pinnable,
        detected=detected,
        clean_ends_wait=clean,
        zone=state["zone"],
    )
    if decision is None:
        return None
    # A list comprehension: the releases newer than installed, newest last by version.
    newer = sorted(
        (entry for entry in releases if dtcommon.version_is_below(installed, entry["version"])),
        key=lambda entry: dtcommon.version_key(entry["version"]),
    )
    newest = newer[-1]
    # A generator for the release the decision installs, None when withheld.
    installing = next(
        (entry for entry in newer if entry["sha256"] == decision["install_sha256"]), None
    )
    for entry in newer:
        if entry["sha256"] in pinnable and entry["kept"]:
            state["needed"].add(entry["kept"])
    blocks = decision["state"] == cooldown.STATE_BLOCKING
    state["blocking"][folder] = state["blocking"].get(folder, False) or blocks
    hold = cooldown.as_record(decision)
    hold.update(
        folder=folder,
        enabled=state["enabled"],
        newest_version=newest["version"],
        newest_first_seen_utc=newest["first_seen_utc"],
        install_first_seen_utc=installing["first_seen_utc"] if installing else "",
        # The kept copy is handed over only when the chain allows it and it is on disk.
        kept_copy=installing["kept"] if installing and installing["sha256"] in pinnable else "",
        kept_refusal=refusal,
        # A list comprehension: newer releases whose bytes changed under their version.
        restarted=[
            {
                "version": entry["version"],
                "from_sha256": entry["restarted_from_sha256"],
                "utc": entry["restarted_utc"],
            }
            for entry in newer
            if entry.get("restarted_from_sha256")
        ],
        scanner=verdict_of.get(decision["install_sha256"], "") if installing else "",
        scanner_unread=state["scanner_unread"],
        # A list comprehension: the newer versions the scanner reported a detection for.
        detected=[entry["version"] for entry in newer if entry["sha256"] in detected],
    )
    return hold


def hold_for_service(
    state: Pass,
    bundle_id: str,
    installed: str,
    latest: str,
    behind: bool,
    recipe_folder: str = "",
    install_early: str = "",
) -> Optional[Dict[str, Any]]:
    """Record a service's newest release; the `release_hold` for an app `behind` it, else None.

    Every answer is recorded, behind or not, so the service's release history, which sets W,
    exists before the app falls behind. `recipe_folder` is the app's recipe check folder, whose
    sighting of the same version is the earlier clock when it has one. Nothing is held with the
    cooldown off, and nothing a version comparison here cannot order as newer: the record then
    blocks as it did without a hold.
    """
    key = first_seen.service_key(bundle_id)
    recipe = state["recipes"].get(recipe_folder) if recipe_folder else None
    # A generator for the recipe's own sighting of this version, "" when it never saw it.
    earlier = next(
        (
            entry["version_first_seen_utc"]
            for entry in (recipe["releases"] if recipe else [])
            if entry["version"] == latest
        ),
        "",
    )
    first_seen.observe_version(state["recipes"], key, latest, state["now"], earlier)
    record = state["recipes"].get(key)
    if record is None or not behind or not installed or not state["enabled"]:
        return None
    decision = cooldown.decide(
        record["releases"],
        installed,
        first_seen.epoch_of(record["block_started_utc"]),
        record["blocking"],
        state["now"],
        zone=state["zone"],
    )
    if decision is None or decision["state"] == cooldown.STATE_WITHHELD:
        return None
    # A list comprehension: the releases newer than installed, newest last by version.
    newer = sorted(
        (
            entry
            for entry in record["releases"]
            if dtcommon.version_is_below(installed, entry["version"])
        ),
        key=lambda entry: dtcommon.version_key(entry["version"]),
    )
    # A generator for the release the decision installs; a service's are told apart by version.
    installing = next(
        (entry for entry in newer if entry["version"] == decision["install_version"]), None
    )
    blocks = decision["state"] == cooldown.STATE_BLOCKING
    state["blocking"][key] = state["blocking"].get(key, False) or blocks
    hold = cooldown.as_record(decision)
    hold.update(
        folder=key,
        enabled=True,
        newest_version=newer[-1]["version"],
        newest_first_seen_utc=newer[-1]["first_seen_utc"],
        install_first_seen_utc=installing["first_seen_utc"] if installing else "",
        kept_copy="",
        kept_refusal="an update service's release has no download to keep",
        restarted=[],
        scanner="",
        scanner_unread="",
        detected=[],
        install_early=install_early,
    )
    return hold


def finish(state: Pass) -> List[str]:
    """Record each block's start, prune kept copies, save the record; the light's detail lines."""
    stamp = first_seen.epoch_stamp(state["now"])
    for folder, record in state["recipes"].items():
        blocks = state["blocking"].get(folder, False)
        if blocks and not record["blocking"]:
            record["block_started_utc"] = stamp
        record["blocking"] = blocks
    lines = ["  " + note for note in state["notes"]]
    if artifacts.holds_run_lock(state["support_dir"], LIGHT_KEY):
        needed = state["needed"] if state["enabled"] else set()
        lines.extend(
            "  " + note
            for note in first_seen.prune_kept(state["recipes"], state["support_dir"], needed)
        )
    if state["unread"]:
        lines.append(
            "  first seen: the record did not read ({}); it starts again".format(state["unread"])
        )
    if state["support_dir"]:
        error = first_seen.save(state["support_dir"], state["recipes"])
        if error:
            lines.append("  first seen: not written ({})".format(error))
    lines.append(first_seen.describe_record(state["recipes"]))
    if state["scanner_unread"]:
        lines.append(
            "  scanner report: not read ({}), so every verdict is unknown".format(
                state["scanner_unread"]
            )
        )
    return lines


def is_cooling(item: Mapping[str, Any]) -> bool:
    """Whether an item's hold keeps it from blocking: cooling, or withheld by a detection."""
    hold = item.get(HOLD_KEY)
    return isinstance(hold, dict) and hold.get("state") in (
        cooldown.STATE_COOLING,
        cooldown.STATE_WITHHELD,
    )


def countdown_lines(items: Sequence[Any], now: float, name_key: str) -> List[str]:
    """`<name> <version> (first seen <N>h ago, fails in <M>h)` per cooling item that will block."""
    lines: List[str] = []
    for entry in items:
        hold = entry.get(HOLD_KEY)
        if not isinstance(hold, dict) or hold.get("state") != cooldown.STATE_COOLING:
            continue
        seen = first_seen.epoch_of(str(hold.get("install_first_seen_utc") or ""))
        due = first_seen.epoch_of(str(hold.get("blocks_from_utc") or ""))
        if seen is None or due is None:
            continue
        lines.append(
            "  cooling: {} {} (first seen {} ago, fails in {})".format(
                entry.get(name_key), hold.get("install_version"), span(now - seen), span(due - now)
            )
        )
    return lines


def span(seconds: float) -> str:
    hours = max(0, int(seconds // 3600))
    return "{}h".format(hours) if hours < 48 else "{}d".format(hours // 24)
