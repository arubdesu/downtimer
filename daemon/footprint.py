"""One light run's footprint, recorded while the light runs: per light and per stage totals.

Stdlib only plus `child_usage`, because `dtcommon` calls into it from `run`, `stage_mark`,
`log_stage` and `retry_with_backoff`. Everything here is a no-op until `begin` and after `end`,
so a test that calls a check directly records nothing, and the recording is process-global
behind one lock because a light's parallel stages report from worker threads.

What a run records, and where each figure comes from (units are in `footprint_store.UNITS`):

- **CPU.** The daemon's own user and system time from `proc_pid_rusage` on itself, and every
  reaped child's from `getrusage(RUSAGE_CHILDREN)`, which costs nothing per child.
- **Energy and disk.** The daemon's own from `proc_pid_rusage`. Its children's are measured only
  with per-child measurement on (`FootprintMeasureChildren`, off by default, or the daemon's
  `--measure-children`); off, they are None, never 0, because nothing read them.
- **Peak memory.** The daemon's lifetime peak footprint, and the largest reaped child's peak
  resident size. Each is lifetime-of-the-process, so it is recorded for a light only when it rose
  during the light; otherwise the light's own peak is unknown and the field is None.
- **Network.** Bytes from `transfer_bytes`, and the names of transfers nothing counted, each with
  how many times it ran. The field is None when nothing was counted and something was not;
  otherwise the counted sum, which the record and the menu show beside the names of what was not
  counted. A light in `ALWAYS_UNMEASURED` lists its source from the start with a count of 0, so a
  Git light whose every remote answer came from the cache says *git, 0 live asks, not measured*
  rather than 0 bytes: what git moves is never counted, so its absence is not a measurement.
- **Stages.** Each `log_stage` closes a stage opened by the mark it was handed. A stage's figures
  are the process's counters over the stage's span, so two stages that ran at the same time both
  include each other's work: such a stage is marked `overlapped`, and the light's total is the
  figure to trust. A mark this module never saw (one not from `stage_mark` or `log_stage`) gives
  the stage its seconds and None for the rest.
- **Retries.** Each `retry_with_backoff` that failed at least once, by its label, for the flaky
  notice (`footprint_store.flaky_notices`); labels that answered are kept apart, for the age of a
  kept result.
- **The watchdog.** On every child `dtcommon.run` starts during a light, measured or not:
  `child_plan` hands it the limits, or refuses a member stopped within `WATCHDOG_HOLD_SECONDS`,
  which `dtcommon.run` answers as a timeout so every caller already handles it. The CPU and memory
  limits need per-child readings, so without per-child measurement only the wall-time limit
  applies (`wall_only`).
- **The whole process.** `process_snapshot` and `process_row` read the process's own lifetime
  counters, so the record also says what the run cost outside its lights: interpreter start,
  imports and configuration before the first light, and the publishing after each.
"""

import collections
import os
import tempfile
import threading
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple, TypedDict, cast

import child_usage

# How long a member the watchdog stopped is kept out, osquery's denylist idea: long enough that a
# runaway recipe is not started again on every run, short enough to be retried the next day.
WATCHDOG_HOLD_SECONDS = 24 * 3600
# Marks kept for stages still open. Parallel members each take a mark for their own seconds and
# never close a stage, so the oldest are dropped rather than kept for the life of the run.
OPEN_MARKS_KEPT = 4096
# With per-child measurement on, the run keeps this many of its heaviest children by CPU.
HEAVIEST_CHILDREN_KEPT = 10
# Sources a light always uses and nothing counts, listed from the start of its recording with a
# count of 0 so a run in which none of them ran live still says they are not measured: a Git light
# whose remote tips all came from the cache moved no git bytes that anything would have counted
# either way, and 0 would claim it measured that.
ALWAYS_UNMEASURED: Dict[str, Tuple[str, ...]] = {"git": ("git",)}
STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class Snapshot(TypedDict):
    """The process's counters at one moment, for a stage's delta."""

    cpu_daemon: Optional[float]
    energy_daemon: Optional[float]
    disk_read_daemon: Optional[int]
    disk_written_daemon: Optional[int]
    cpu_children: float
    network_bytes: int
    network_unmeasured: int


class ProcessSnapshot(TypedDict):
    """The whole process's lifetime counters at one moment, for what a run cost outside its
    lights."""

    utc: str
    # Since the process started, interpreter start included; None when libproc did not answer.
    seconds: Optional[float]
    cpu_daemon: Optional[float]
    energy_daemon: Optional[float]
    peak_daemon: Optional[int]
    cpu_children: float


class Retry(TypedDict):
    attempts: int
    failures: int
    gave_up: bool
    # timed out, could not resolve the host, refused by GitHub's rate limit, or failed.
    kind: str


class Recording(TypedDict):
    light: str
    started_utc: str
    started_perf: float
    measure_children: bool
    limits: child_usage.Limits
    # Members the watchdog keeps out: member -> {"until_utc", "reason"}.
    denylist: Dict[str, Dict[str, str]]
    start_self: Optional[child_usage.Usage]
    start_children: Tuple[float, int]
    marks: "collections.OrderedDict[float, Snapshot]"
    stages: List[Dict[str, Any]]
    spans: List[Tuple[float, float]]
    network_bytes: int
    network_counted: int
    network_by_source: Dict[str, int]
    network_unmeasured: Dict[str, int]
    retries: Dict[str, Retry]
    answered: Set[str]
    conditions: Dict[str, Optional[bool]]
    child_totals: Dict[str, float]
    child_peak: int
    children: List[Dict[str, Any]]
    watchdog_stops: List[Dict[str, str]]
    measuring_seconds: float


_lock = threading.Lock()
_active: List[Recording] = []


def utc_stamp(epoch: Optional[float] = None) -> str:
    return time.strftime(STAMP_FORMAT, time.gmtime(time.time() if epoch is None else epoch))


def begin(
    light: str,
    measure_children: bool,
    limits: child_usage.Limits,
    denylist: Optional[Dict[str, Dict[str, str]]] = None,
) -> None:
    """Start recording `light`; a recording already open is replaced."""
    recording: Recording = {
        "light": light,
        "started_utc": utc_stamp(),
        "started_perf": time.perf_counter(),
        "measure_children": measure_children,
        "limits": limits,
        "denylist": dict(denylist or {}),
        "start_self": child_usage.self_usage(),
        "start_children": child_usage.children_cpu(),
        "marks": collections.OrderedDict(),
        "stages": [],
        "spans": [],
        "network_bytes": 0,
        "network_counted": 0,
        "network_by_source": {},
        "network_unmeasured": dict.fromkeys(ALWAYS_UNMEASURED.get(light, ()), 0),
        "retries": {},
        "answered": set(),
        "conditions": {"low_data": None, "low_power": None},
        "child_totals": {
            "energy_joules": 0.0,
            "disk_read_bytes": 0.0,
            "disk_written_bytes": 0.0,
        },
        "child_peak": 0,
        "children": [],
        "watchdog_stops": [],
        "measuring_seconds": 0.0,
    }
    with _lock:
        _active[:] = [recording]


def snapshot(recording: Recording) -> Snapshot:
    own = child_usage.self_usage()
    reaped_cpu, _ = child_usage.children_cpu()
    return {
        "cpu_daemon": own["cpu_seconds"] if own else None,
        "energy_daemon": own["energy_joules"] if own else None,
        "disk_read_daemon": own["disk_read_bytes"] if own else None,
        "disk_written_daemon": own["disk_written_bytes"] if own else None,
        "cpu_children": reaped_cpu,
        "network_bytes": recording["network_bytes"],
        "network_unmeasured": sum(recording["network_unmeasured"].values()),
    }


def open_stage(mark: float) -> None:
    """Remember the counters at `mark`, which a later `close_stage` measures from."""
    with _lock:
        if not _active:
            return
        recording = _active[0]
        recording["marks"][mark] = snapshot(recording)
        while len(recording["marks"]) > OPEN_MARKS_KEPT:
            recording["marks"].popitem(last=False)


def difference(later: Optional[float], earlier: Optional[float]) -> Optional[float]:
    return None if later is None or earlier is None else later - earlier


def close_stage(label: str, mark: float, now: float) -> None:
    """Record the stage that ran from `mark` to `now`."""
    with _lock:
        if not _active:
            return
        recording = _active[0]
        start = recording["marks"].pop(mark, None)
        row: Dict[str, Any] = {"stage": label, "seconds": round(now - mark, 3)}
        if start is None:
            row.update(dict.fromkeys(STAGE_MEASURED_FIELDS))
        else:
            end = snapshot(recording)
            row.update(
                {
                    "cpu_seconds_daemon": difference(end["cpu_daemon"], start["cpu_daemon"]),
                    "cpu_seconds_children": end["cpu_children"] - start["cpu_children"],
                    "energy_joules_daemon": difference(
                        end["energy_daemon"], start["energy_daemon"]
                    ),
                    "disk_read_bytes_daemon": difference(
                        end["disk_read_daemon"], start["disk_read_daemon"]
                    ),
                    "disk_written_bytes_daemon": difference(
                        end["disk_written_daemon"], start["disk_written_daemon"]
                    ),
                    "network_bytes": end["network_bytes"] - start["network_bytes"],
                    "network_unmeasured": end["network_unmeasured"] - start["network_unmeasured"],
                }
            )
        recording["stages"].append(row)
        recording["spans"].append((mark, now))


STAGE_MEASURED_FIELDS = (
    "cpu_seconds_daemon",
    "cpu_seconds_children",
    "energy_joules_daemon",
    "disk_read_bytes_daemon",
    "disk_written_bytes_daemon",
    "network_bytes",
    "network_unmeasured",
)


def note_transfer(source: str, size: Optional[int]) -> None:
    """One counted transfer, or one that should have been and stated no size."""
    with _lock:
        if not _active:
            return
        recording = _active[0]
        if size is None:
            unmeasured = recording["network_unmeasured"]
            unmeasured[source] = unmeasured.get(source, 0) + 1
            return
        recording["network_bytes"] += size
        recording["network_counted"] += 1
        by_source = recording["network_by_source"]
        by_source[source] = by_source.get(source, 0) + size


def note_unmeasured(source: str) -> None:
    note_transfer(source, None)


def note_conditions(low_data: Optional[bool], low_power: Optional[bool]) -> None:
    """The download gate's two readings, so the history explains a gap in it."""
    with _lock:
        if _active:
            _active[0]["conditions"] = {"low_data": low_data, "low_power": low_power}


def error_kind(error: str) -> str:
    """The failure in the notice's words, from the last error's text."""
    lowered = error.lower()
    if "timed out" in lowered or "curl 28" in lowered or "(28)" in lowered:
        return "timed out"
    if "curl 6" in lowered or "could not resolve" in lowered:
        return "could not resolve the host"
    if "rate limit" in lowered:
        return "refused by GitHub's rate limit"
    return "failed"


def note_retry(label: str, attempts: int, failures: int, gave_up: bool, last_error: str) -> None:
    """One `retry_with_backoff` outcome: kept when it failed at least once."""
    with _lock:
        if not _active:
            return
        recording = _active[0]
        if not failures:
            recording["answered"].add(label)
            return
        if not gave_up:
            recording["answered"].add(label)
        earlier = recording["retries"].get(label)
        recording["retries"][label] = {
            "attempts": attempts + (earlier["attempts"] if earlier else 0),
            "failures": failures + (earlier["failures"] if earlier else 0),
            "gave_up": gave_up or bool(earlier and earlier["gave_up"]),
            "kind": error_kind(last_error),
        }


def member_key(argv: Sequence[str]) -> str:
    """The watchdog's name for a child: its argv without temporary paths, which change per run
    (a report plist's), so the same recipe check is the same member from one run to the next."""
    scratch = (tempfile.gettempdir(), "/tmp/", "/private/var/folders/")
    kept = [os.path.basename(argv[0])] if argv else []
    # A list comprehension: every argument after the program that names no temporary path.
    kept += [argument for argument in argv[1:] if not any(part in argument for part in scratch)]
    return " ".join(kept)


def wall_only(limits: child_usage.Limits) -> child_usage.Limits:
    """`limits` with only the wall-time limit: CPU and memory need per-child readings."""
    return {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": limits["wall_seconds"]}


def child_plan(argv: Sequence[str]) -> Tuple[Optional[child_usage.Limits], bool, str]:
    """(the watchdog's limits for this child, or None outside a light; whether to read the child's
    counters; why it is kept out, or "").

    The watchdog runs on every child of a light: with per-child measurement off, the limits keep
    only the wall-time one, because CPU and memory are known only from per-child readings.
    """
    with _lock:
        if not _active:
            return None, False, ""
        recording = _active[0]
        held = recording["denylist"].get(member_key(argv))
        if held and held.get("until_utc", "") > utc_stamp():
            return (
                None,
                False,
                "kept out by the footprint watchdog until {}: {}".format(
                    held["until_utc"], held.get("reason", "")
                ),
            )
        measure = recording["measure_children"]
        limits = recording["limits"]
        return (limits if measure else wall_only(limits)), measure, ""


def hold(recording: Recording, member: str, stopped: str) -> None:
    """Keep `member` out for `WATCHDOG_HOLD_SECONDS` and record the stop on the run."""
    until = utc_stamp(time.time() + WATCHDOG_HOLD_SECONDS)
    recording["denylist"][member] = {"until_utc": until, "reason": stopped}
    recording["watchdog_stops"].append({"member": member, "reason": stopped, "until_utc": until})


def note_stop(argv: Sequence[str], stopped: str) -> None:
    """A stop the watchdog made on a child that was not measured."""
    member = member_key(argv)
    with _lock:
        if _active:
            hold(_active[0], member, stopped)


def note_child(
    argv: Sequence[str],
    usage: Optional[child_usage.Usage],
    stopped: str,
    measuring_seconds: float,
) -> None:
    """One measured child's counters, and a stop the watchdog made."""
    member = member_key(argv)
    with _lock:
        if not _active:
            return
        recording = _active[0]
        recording["measuring_seconds"] += measuring_seconds
        if stopped:
            hold(recording, member, stopped)
        if usage is None:
            recording["child_totals"]["unread"] = recording["child_totals"].get("unread", 0) + 1
            return
        totals = recording["child_totals"]
        totals["energy_joules"] += usage["energy_joules"]
        totals["disk_read_bytes"] += usage["disk_read_bytes"]
        totals["disk_written_bytes"] += usage["disk_written_bytes"]
        recording["child_peak"] = max(recording["child_peak"], usage["peak_memory_bytes"])
        recording["children"].append(
            {
                "member": member,
                "cpu_seconds": round(usage["cpu_seconds"], 3),
                "energy_joules": round(usage["energy_joules"], 3),
                "billed_energy": usage["billed_energy"],
                "disk_read_bytes": usage["disk_read_bytes"],
                "disk_written_bytes": usage["disk_written_bytes"],
                "peak_memory_bytes": usage["peak_memory_bytes"],
                "instructions": usage["instructions"],
            }
        )
        # Only the heaviest are kept, so a light with hundreds of children stays small.
        if len(recording["children"]) > HEAVIEST_CHILDREN_KEPT * 4:
            trim_children(recording)


def trim_children(recording: Recording) -> None:
    recording["children"].sort(key=lambda child: -float(child["cpu_seconds"]))
    del recording["children"][HEAVIEST_CHILDREN_KEPT:]


def end() -> Optional[Dict[str, Any]]:
    """The open recording as a run row, closed, or None when nothing was recording.

    The row has two keys the store consumes and does not keep in the run: `answered` (labels
    that got an answer) and `denylist` (the watchdog's members, held and new).
    """
    with _lock:
        if not _active:
            return None
        recording = _active.pop()
    return run_row(recording, child_usage.self_usage(), child_usage.children_cpu())


def grown(later: Optional[int], earlier: Optional[int]) -> Optional[int]:
    """A lifetime peak, if it rose since `earlier`: only then is it this light's peak."""
    if later is None or earlier is None or later <= earlier:
        return None
    return later


def run_row(
    recording: Recording,
    end_self: Optional[child_usage.Usage],
    end_children: Tuple[float, int],
) -> Dict[str, Any]:
    start_self = recording["start_self"]

    def own(field: str) -> Optional[float]:
        if start_self is None or end_self is None:
            return None
        later = cast(Mapping[str, Any], end_self)
        earlier = cast(Mapping[str, Any], start_self)
        return float(later[field]) - float(earlier[field])

    measured = recording["measure_children"]
    totals = recording["child_totals"]
    # Any child whose counters libproc did not answer makes the children's sums partial.
    children_known = measured and not totals.get("unread")
    peak_child = grown(end_children[1], recording["start_children"][1])
    if measured and recording["child_peak"]:
        peak_child = max(peak_child or 0, recording["child_peak"])
    unmeasured = recording["network_unmeasured"]
    trim_children(recording)
    mark_overlaps(recording)
    return {
        "started_utc": recording["started_utc"],
        "seconds": round(time.perf_counter() - recording["started_perf"], 1),
        "cpu_seconds_daemon": rounded(own("cpu_seconds"), 3),
        "cpu_seconds_children": round(end_children[0] - recording["start_children"][0], 3),
        "energy_joules_daemon": rounded(own("energy_joules"), 3),
        "energy_joules_children": rounded(totals["energy_joules"], 3) if children_known else None,
        "disk_read_bytes_daemon": whole(own("disk_read_bytes")),
        "disk_written_bytes_daemon": whole(own("disk_written_bytes")),
        "disk_read_bytes_children": int(totals["disk_read_bytes"]) if children_known else None,
        "disk_written_bytes_children": (
            int(totals["disk_written_bytes"]) if children_known else None
        ),
        "peak_memory_bytes_daemon": grown(
            end_self["peak_memory_bytes"] if end_self else None,
            start_self["peak_memory_bytes"] if start_self else None,
        ),
        "peak_memory_bytes_child": peak_child,
        "network_bytes": (
            None if unmeasured and not recording["network_counted"] else recording["network_bytes"]
        ),
        "network_by_source": dict(recording["network_by_source"]),
        "network_unmeasured": dict(unmeasured),
        "heaviest_stage": heaviest_stage(recording["stages"]),
        "stages": recording["stages"],
        "retries": dict(recording["retries"]),
        "conditions": dict(recording["conditions"]),
        "children_measured": measured,
        "measuring_seconds": round(recording["measuring_seconds"], 3) if measured else None,
        "heaviest_children": list(recording["children"]) if measured else [],
        "watchdog_stops": list(recording["watchdog_stops"]),
        "answered": sorted(recording["answered"]),
        "denylist": dict(recording["denylist"]),
    }


def rounded(value: Optional[float], digits: int) -> Optional[float]:
    return None if value is None else round(value, digits)


def whole(value: Optional[float]) -> Optional[int]:
    return None if value is None else int(value)


def mark_overlaps(recording: Recording) -> None:
    """Mark each stage whose span crossed another's: its figures include that stage's work."""
    spans = recording["spans"]
    for index, (start, finish) in enumerate(spans):
        # A generator: any other span that strictly overlaps this one.
        recording["stages"][index]["overlapped"] = any(
            other_start < finish and start < other_finish
            for other_index, (other_start, other_finish) in enumerate(spans)
            if other_index != index
        )


def heaviest_stage(stages: List[Dict[str, Any]]) -> str:
    """The stage with the most CPU, daemon and children together, else the longest; "" for
    none."""
    if not stages:
        return ""

    def weight(stage: Dict[str, Any]) -> Tuple[float, float]:
        cpu = [stage.get("cpu_seconds_daemon"), stage.get("cpu_seconds_children")]
        known = [float(value) for value in cpu if isinstance(value, (int, float))]
        return (sum(known) if known else -1.0, float(stage.get("seconds", 0.0)))

    return str(max(stages, key=weight)["stage"])


def process_snapshot() -> ProcessSnapshot:
    """The process's lifetime counters now: its own from libproc, every reaped child's total."""
    own = child_usage.self_usage()
    reaped, _ = child_usage.children_cpu()
    return {
        "utc": utc_stamp(),
        "seconds": child_usage.process_seconds(),
        "cpu_daemon": own["cpu_seconds"] if own else None,
        "energy_daemon": own["energy_joules"] if own else None,
        "peak_daemon": own["peak_memory_bytes"] if own else None,
        "cpu_children": reaped,
    }


def process_row(
    since: Optional[ProcessSnapshot],
    lights: Sequence[str],
    at: Optional[ProcessSnapshot] = None,
) -> Dict[str, Any]:
    """What the process cost from `since` to now, or from its own start when `since` is None:
    the whole of a run, its lights and everything around them (interpreter start, imports,
    configuration, each light's publishing, and the run's last writes). `lights` names the lights
    it ran, whose own rows are the part of this one inside them.

    The figures `time -l` gives for the same run, from the process itself, so a measuring run
    can show how much of the run its light rows leave out. With `since`, a later pass of a
    `--interval` loop, the peak is kept only when it rose. `at` is the snapshot to end at, so the
    caller's next `since` is the same moment; now when None.
    """
    now = at or process_snapshot()
    start: ProcessSnapshot = since or {
        "utc": "",
        "seconds": 0.0,
        "cpu_daemon": 0.0,
        "energy_daemon": 0.0,
        "peak_daemon": 0,
        "cpu_children": 0.0,
    }
    seconds = difference(now["seconds"], start["seconds"])
    started = start["utc"] or (
        utc_stamp(time.time() - now["seconds"]) if now["seconds"] is not None else now["utc"]
    )
    return {
        "started_utc": started,
        "seconds": rounded(seconds, 1),
        "cpu_seconds_daemon": rounded(difference(now["cpu_daemon"], start["cpu_daemon"]), 3),
        "cpu_seconds_children": round(now["cpu_children"] - start["cpu_children"], 3),
        "energy_joules_daemon": rounded(
            difference(now["energy_daemon"], start["energy_daemon"]), 3
        ),
        "peak_memory_bytes_daemon": grown(now["peak_daemon"], start["peak_daemon"]),
        "lights": list(lights),
    }
