"""Light 3's download gate: which `autopkg run --check` asks wait for a better connection.

Every check that can transfer a whole installer goes through one call, `autopkg run --check`:
light 3's recipe checks, the CLI tools' and packages' `.download` asks, and the `.download` an
app with an updater but no feed is asked through. On a low data connection this gate skips each
one whose last download was over `LowDataSkipThresholdMB`, or that has no recorded download at
all, because a size nobody measured is not a small size. Everything else runs as it does on any
connection. The approach follows Munki 7.4's low data deferral (munki/munki#1371, by Graham
Gilbert, Apache License 2.0); no code is copied from it.

The connection is read once per light run, from the bundled Swift helper's `--network-path`
mode, which asks Network.framework's `NWPathMonitor` for its current path. Expensive (cellular, a
personal hotspot) and constrained (Low Data Mode) count as one signal, as in Munki, and the log
names which was set. A helper that is missing, fails, times out or answers something unreadable
leaves the connection *unknown*: the checks then run as on a normal connection, because a
stalled reading must not stop every check without a word, and the details say *unknown* rather
than *normal*. Unknown is never logged as *not low data*.

Three answers, each a separate state rather than an empty list:

  skipped      the check did not run this pass; it keeps its last result, dated, and the
               light's coverage says *not checked: third-party recipe checks (low data
               connection)*. A skip never fails a light
  checked      the gate was open: no low data connection, the preference is off, or this run
               is the menu's one-time *Check anyway*
  unknown      the connection could not be read, so nothing was skipped and the details say so

The gate holds a list of reasons rather than one flag. The second is T8's Low Power Mode, read
from the same helper answer (`low_power`, `ProcessInfo.isLowPowerModeEnabled`): while it is on,
on battery or on the adapter, every check in the gate's set is postponed whatever its last
download's size, because the cost a person turned the mode on to avoid is the checking itself,
not the bytes. There is no preference for it: the person already chose, and *Check anyway* runs
the set once. A missing or unreadable `low_power` is unknown and postpones nothing. When both
conditions hold, Low Power Mode is the reason named, since it postpones more. The Git light's
`ls-remote` walk and `GitFetchFirst` are not in the set and run as usual (review 03).
"""

import glob
import json
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple, TypedDict

import dtcommon
import dtconfig
import footprint
import github_budget

# The reasons a check can be skipped for, and the words the coverage line puts in parentheses.
REASON_LOW_DATA = "low_data"
REASON_LOW_POWER = "low_power"
# The phrase each reason takes in a sentence, "3 checks skipped on a low data connection".
REASON_PHRASE: Dict[str, str] = {
    REASON_LOW_DATA: "on a low data connection",
    REASON_LOW_POWER: "in Low Power Mode",
}
REASON_TEXT: Dict[str, str] = dtcommon.CONDITION_TEXT
# Every skip note starts with NOT_ASKED, which the CLI and receipt surveys already read as "kept
# its last figure, and says why".
NOT_ASKED = github_budget.NOT_ASKED
# The three connection states the helper's answer reduces to.
CONNECTION_LOW_DATA = "low_data"
CONNECTION_NORMAL = "normal"
CONNECTION_UNKNOWN = "unknown"
# MB as the operator measured them and as Finder's "apparent size" reads in binary units:
# 200 MB is 200 * 2**20 bytes. The default is dtconfig's, below a typical Electron app's ~250 MB
# download: measured 2026-12-17, ChatGPT 555, GitHub Desktop 531, Claude 336, Orion 234,
# JetBrains Toolbox 201, Vault 199, node 100.
BYTES_PER_MB = 1024 * 1024
THRESHOLD_MB_DEFAULT = dtconfig.FALLBACK_DEFAULTS["autopkg"]["low_data_skip_threshold_mb"]
# The helper waits up to 5s for the monitor's first path, as Munki's does; this bounds the
# process around that wait.
HELPER_TIMEOUT = 15
NETWORK_PATH_FLAG = "--network-path"
# The download folder's sidecars and Finder's litter are not part of the download.
SIDECAR_SUFFIX = ".info.json"

Runner = Callable[..., Tuple[int, str, str]]


class Reading(TypedDict):
    """What the helper said about the current path, reduced to one of the three states."""

    state: str
    # Both None when the state is unknown: nothing measured either.
    expensive: Optional[bool]
    constrained: Optional[bool]
    # Which of the two was set, why the state is unknown, or "" for a normal connection.
    note: str
    # Low Power Mode from the same answer, read apart from the path: None when not stated.
    low_power: Optional[bool]


class Gate(TypedDict):
    """One light-3 run's download gate, shared by every stage that runs `autopkg run --check`."""

    # The conditions in force this run, each a key of REASON_TEXT; empty means nothing is skipped.
    reasons: List[str]
    threshold_bytes: int
    # Set by `downtimer.py --check-anyway`, the status menu's one-time item: nothing is skipped,
    # and nothing is stored, so the next scheduled run skips again.
    check_anyway: bool
    # The preference, so the details can say the skip is off rather than that nothing was low.
    enabled: bool
    reading: Reading
    # What each stage skipped, by stage label then check label; written from worker threads.
    skipped: Dict[str, List[str]]
    lock: threading.Lock


def open_gate(
    config: Dict[str, Any],
    helper: str,
    runner: Optional[Runner] = None,
    check_anyway: bool = False,
) -> Gate:
    """This run's gate, from the helper's reading and the two preferences.

    `helper` is the inventory helper's path, "" when there is none, which reads as unknown.
    """
    enabled = setting_enabled(config)
    reading = read_connection(helper, runner)
    # Low Power Mode first: it postpones every check in the set, so it is the reason named.
    reasons = [REASON_LOW_POWER] if reading["low_power"] is True else []
    if enabled and reading["state"] == CONNECTION_LOW_DATA:
        reasons.append(REASON_LOW_DATA)
    footprint.note_conditions(
        None if reading["state"] == CONNECTION_UNKNOWN else reading["state"] == CONNECTION_LOW_DATA,
        reading["low_power"],
    )
    gate: Gate = {
        "reasons": reasons,
        "threshold_bytes": threshold_bytes(config),
        "check_anyway": check_anyway,
        "enabled": enabled,
        "reading": reading,
        "skipped": {},
        "lock": threading.Lock(),
    }
    dtcommon.log("download gate: " + describe_reading(gate))
    return gate


def setting_enabled(config: Dict[str, Any]) -> bool:
    """`SkipDownloadsOnLowData`, on unless set to false."""
    return dtconfig.setting(config, "autopkg", "skip_downloads_on_low_data") is not False


def threshold_bytes(config: Dict[str, Any]) -> int:
    """`LowDataSkipThresholdMB` in bytes. A value that is not a number is logged and the default
    used; a negative one is read as 0, so every download with a size is over it."""
    raw = dtconfig.setting(config, "autopkg", "low_data_skip_threshold_mb")
    try:
        megabytes = float(raw)
    except (TypeError, ValueError):
        dtcommon.log(
            "download gate: LowDataSkipThresholdMB {!r} is not a number; using {}".format(
                raw, THRESHOLD_MB_DEFAULT
            )
        )
        megabytes = float(THRESHOLD_MB_DEFAULT)
    return max(0, int(megabytes * BYTES_PER_MB))


def read_connection(helper: str, runner: Optional[Runner] = None) -> Reading:
    """The helper's answer, or unknown with the reason when there is no answer to read.

    `runner` None is `dtcommon.run`, looked up at the call, so a test's patch of it is honored.
    """
    if not helper:
        return unknown_reading("the inventory helper is missing")
    run = runner or dtcommon.run
    code, stdout, stderr = run([helper, NETWORK_PATH_FLAG], timeout=HELPER_TIMEOUT)
    if code != 0:
        return unknown_reading(
            "the inventory helper exited {}: {}".format(code, (stderr or stdout).strip()[:160])
        )
    return parse_reading(stdout)


def unknown_reading(why: str, low_power: Optional[bool] = None) -> Reading:
    return {
        "state": CONNECTION_UNKNOWN,
        "expensive": None,
        "constrained": None,
        "note": why,
        "low_power": low_power,
    }


def parse_reading(stdout: str) -> Reading:
    """One `--network-path` document reduced to a state.

    `expensive` and `constrained` must both be booleans; anything else is unknown, as a timed-out
    monitor is, because a missing field is not a false one.
    """
    try:
        document = json.loads(stdout or "")
    except ValueError as parse_error:
        return unknown_reading("the helper's answer is not JSON: {}".format(parse_error))
    if not isinstance(document, dict):
        return unknown_reading("the helper's answer is not a JSON object")
    # Read apart from the path: ProcessInfo answers even when the monitor timed out.
    stated = document.get("low_power")
    low_power = stated if isinstance(stated, bool) else None
    if document.get("timed_out") is True:
        return unknown_reading("the network path monitor did not answer in time", low_power)
    expensive = document.get("expensive")
    constrained = document.get("constrained")
    if not isinstance(expensive, bool) or not isinstance(constrained, bool):
        return unknown_reading(
            "the helper's answer has no expensive or constrained flag", low_power
        )
    if not expensive and not constrained:
        return {
            "state": CONNECTION_NORMAL,
            "expensive": False,
            "constrained": False,
            "note": "",
            "low_power": low_power,
        }
    # A list comprehension: the names of the flags that were set, for the log and the details.
    which = [
        name
        for name, flagged in (
            ("expensive: cellular or a personal hotspot", expensive),
            ("constrained: Low Data Mode", constrained),
        )
        if flagged
    ]
    return {
        "state": CONNECTION_LOW_DATA,
        "expensive": expensive,
        "constrained": constrained,
        "note": "; ".join(which),
        "low_power": low_power,
    }


def skips(gate: Optional[Gate]) -> bool:
    """Whether this run skips anything at all."""
    return gate is not None and bool(gate["reasons"]) and not gate["check_anyway"]


def low_data_reading(gate: Optional[Gate]) -> bool:
    """Whether the connection read as low data with the preference on, `Check anyway` or not.

    The recipe index's refresh interval follows this rather than `skips`: a one-time check runs
    the skipped checks, and the index is not one of them.
    """
    return gate is not None and REASON_LOW_DATA in gate["reasons"]


def primary_reason(gate: Gate) -> str:
    """The reason this run's skips are named for: Low Power Mode when it holds, as it skips more."""
    return gate["reasons"][0]


def reason_phrase(gate: Optional[Gate]) -> str:
    """ "on a low data connection" or "in Low Power Mode", for the stage and summary lines."""
    if gate is None or not gate["reasons"]:
        return REASON_PHRASE[REASON_LOW_DATA]
    return REASON_PHRASE[primary_reason(gate)]


def skip_note(gate: Optional[Gate], last_bytes: Optional[int]) -> str:
    """Why a check whose last download was `last_bytes` is not run, or "" when it runs.

    In Low Power Mode every check in the set is postponed, whatever its size. On a low data
    connection, None is a download nobody recorded, and it is skipped: unknown is not small. A
    recipe whose new installer is far bigger than its last one is not caught by this, since the
    size of a download is known only once it is made.
    """
    if not skips(gate) or gate is None:
        return ""
    if primary_reason(gate) == REASON_LOW_POWER:
        return "{}: {}".format(NOT_ASKED, REASON_TEXT[REASON_LOW_POWER])
    reason = REASON_TEXT[REASON_LOW_DATA]
    if last_bytes is None:
        return "{}: {}; no recorded download size".format(NOT_ASKED, reason)
    if last_bytes > gate["threshold_bytes"]:
        return "{}: {}; last download {}, over {}".format(
            NOT_ASKED, reason, megabytes(last_bytes), megabytes(gate["threshold_bytes"])
        )
    return ""


def is_skip_note(note: str) -> bool:
    """Whether a kept figure's note is this gate's, rather than GitHub's or another skip's."""
    return any(note.startswith("{}: {}".format(NOT_ASKED, text)) for text in REASON_TEXT.values())


def note_reason(notes: List[str]) -> str:
    """The reason a set of kept skip notes was written for: Low Power Mode if any says so."""
    low_power = "{}: {}".format(NOT_ASKED, REASON_TEXT[REASON_LOW_POWER])
    return (
        REASON_LOW_POWER if any(note.startswith(low_power) for note in notes) else REASON_LOW_DATA
    )


def megabytes(size: int) -> str:
    return "{} MB".format(int(round(size / BYTES_PER_MB)))


def record_skip(gate: Optional[Gate], stage: str, label: str) -> None:
    """Count one skipped check under its stage; called from worker threads."""
    if gate is None:
        return
    with gate["lock"]:
        gate["skipped"].setdefault(stage, []).append(label)


def skipped_count(gate: Optional[Gate]) -> int:
    if gate is None:
        return 0
    with gate["lock"]:
        return sum(len(labels) for labels in gate["skipped"].values())


def last_download_bytes(cache_dir: str, identifier: str) -> Optional[int]:
    """The apparent size of what the recipe's last download left, or None for none recorded.

    Every regular file under `<cache>/<identifier>/downloads`, at its apparent size, sidecars and
    dot files aside. Apparent, because cache_prune replaces a download it has read with a
    size-exact sparse stand-in: the stand-in holds no bytes, and its size is still the size of the
    download it stands for, which is what a new release would transfer again. Summed, because a
    recipe such as AppleCLTools leaves its packages in a folder beside its catalog.
    """
    if not cache_dir or not identifier:
        return None
    downloads = os.path.join(cache_dir, identifier, "downloads")
    total = 0
    found = False
    for root, directories, names in os.walk(downloads):
        directories[:] = [name for name in directories if not name.startswith(".")]
        for name in names:
            if name.startswith(".") or name.endswith(SIDECAR_SUFFIX):
                continue
            path = os.path.join(root, name)
            try:
                status = os.lstat(path)
            except OSError:
                continue
            if not os.path.isfile(path) or os.path.islink(path):
                continue
            total += status.st_size
            found = True
    return total if found else None


def download_identifier(cache_dir: str, receipt_stem: str) -> str:
    """The identifier folder a `<stem>.download` ask by shortname wrote into, or "".

    autopkg names the receipt for the recipe argument minus its last extension, under an
    identifier the command line does not name, so the folder holding the newest such receipt is
    the one its download is in, as download_versions.check_receipt finds a receipt.
    """
    if not cache_dir or not receipt_stem:
        return ""
    pattern = os.path.join(
        glob.escape(cache_dir), "*", "receipts", glob.escape(receipt_stem) + "-receipt-*.plist"
    )
    newest, newest_mtime = "", -1.0
    for path in glob.glob(pattern):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = path, mtime
    return os.path.basename(os.path.dirname(os.path.dirname(newest))) if newest else ""


# The gap's `tool`. Not a dependency, so it is not in dependencies.COVERAGE, whose keys are the
# tools the app's setup hints match on: it is the connection, a condition of the run, and its
# `tool_state` is the reason, which dtcommon.CONDITION_TEXT words for the summary.
GAP_TOOL = "connection"
GAP_TOOL_POWER = "power"
GAP_TOOLS = (GAP_TOOL, GAP_TOOL_POWER)
GAP_UNSEEN = ["recipe_checks", "cli_tool_upstream", "package_upstream", "download_recipe_offers"]
GAP_UNSEEN_TEXT = "third-party recipe checks"


def coverage_gap(gate: Optional[Gate]) -> List[dtcommon.CoverageGap]:
    """The light's gap for what this run skipped, or [] when it skipped nothing.

    `would_add_count` is the number of checks skipped, measured; a skip never blocks.
    """
    count = skipped_count(gate)
    if gate is None or not count:
        return []
    reason = primary_reason(gate)
    return [
        {
            "tool": GAP_TOOL_POWER if reason == REASON_LOW_POWER else GAP_TOOL,
            "tool_state": reason,
            "unseen": list(GAP_UNSEEN),
            "unseen_text": GAP_UNSEEN_TEXT,
            "text": "{}, this light did not run {} that can download a whole installer".format(
                REASON_PHRASE[reason][0].upper() + REASON_PHRASE[reason][1:],
                dtcommon.counted(count, "check"),
            ),
            "would_add_count": count,
            "would_add_detail": {},
            "blocks": False,
        }
    ]


def describe_reading(gate: Gate) -> str:
    """One line for the log and the details: the connection, and what the gate does about it."""
    reading = gate["reading"]
    if reading["state"] == CONNECTION_UNKNOWN:
        return "connection type unknown ({}); checks run as on a normal connection".format(
            reading["note"]
        )
    if reading["state"] == CONNECTION_NORMAL:
        return "connection not low data (neither expensive nor constrained)"
    if not gate["enabled"]:
        return "low data connection ({}); SkipDownloadsOnLowData is off, nothing skipped".format(
            reading["note"]
        )
    if gate["check_anyway"]:
        return "low data connection ({}); Check anyway: every check runs once".format(
            reading["note"]
        )
    return "low data connection ({}); checks whose last download was over {} are skipped".format(
        reading["note"], megabytes(gate["threshold_bytes"])
    )


def describe_power(gate: Gate) -> str:
    """One line for the details: Low Power Mode, and what the gate does about it."""
    low_power = gate["reading"]["low_power"]
    if low_power is None:
        return "Low Power Mode unknown (the helper did not say); nothing postponed for it"
    if not low_power:
        return "Low Power Mode off"
    if gate["check_anyway"]:
        return "Low Power Mode on; Check anyway: every check runs once"
    return "Low Power Mode on; checks that can download a whole installer are postponed"


def describe(gate: Optional[Gate]) -> List[str]:
    """The light's detail lines: the connection, and how many checks each stage skipped."""
    if gate is None:
        return []
    lines = ["  connection: " + describe_reading(gate), "  power: " + describe_power(gate)]
    with gate["lock"]:
        by_stage = {stage: sorted(labels) for stage, labels in gate["skipped"].items()}
    if not by_stage:
        return lines
    total = sum(len(labels) for labels in by_stage.values())
    if primary_reason(gate) == REASON_LOW_POWER:
        lines.append(
            "  {} not run in Low Power Mode, each keeping its last result; none fails the light. "
            "Check anyway in the status menu runs them once: {}".format(
                dtcommon.counted(total, "check"),
                "; ".join(
                    "{} ({})".format(stage, ", ".join(labels)) for stage, labels in by_stage.items()
                ),
            )
        )
        return lines
    lines.append(
        "  {} not run on a {}, each over {} last time or with no recorded download, and each "
        "keeping its last result; none fails the light. Check anyway in the status menu runs "
        "them once: {}".format(
            dtcommon.counted(total, "check"),
            REASON_TEXT[gate["reasons"][0]],
            megabytes(gate["threshold_bytes"]),
            "; ".join(
                "{} ({})".format(stage, ", ".join(labels)) for stage, labels in by_stage.items()
            ),
        )
    )
    return lines
