#!/usr/bin/env managed_python3
"""Sample the running menubar app's memory and live view counts until stopped, then judge growth.

Reads a running process and launches nothing: `footprint` for its physical footprint and `heap`
for live object counts by class. An offscreen test cannot see the growth this watches for, because
it came from AppKit keeping row views of an on-screen window, so this is the check for it.
"""

import argparse
import datetime
import os
import re
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

PROCESS_NAME = "Downtimer"
# The scheduled checks run as `Downtimer --run-checks ...` under the same process name.
CHECK_RUN_FLAG = "--run-checks"
# A copy opened by hand hands off to launchd's copy and quits, and the app waits up to 10s
# (AgentRegistration.handOffWait) for it, so a copy is sampled only once it has been the only
# menubar copy for longer than that.
HANDOFF_SETTLE_SECONDS = 15
LAUNCH_WAIT_SECONDS = 45
DEFAULT_INTERVAL_SECONDS = 300
# The row views are what grew; text fields, buttons and observers came with them.
WATCHED_CLASSES = (
    "ResolutionWindow.SpanningRowView",
    "NSTextField",
    "NSButton",
    "__NSObserver",
)
DEFAULT_MAX_GROWTH_MB = 50.0
DEFAULT_MAX_ROW_VIEW_GROWTH = 200
HEAP_TIMEOUT_SECONDS = 300
FOOTPRINT_PATTERN = re.compile(r"Footprint:\s+([\d.]+)\s+(B|KB|MB|GB)\b")
# `heap` prints COUNT BYTES AVG CLASS_NAME TYPE BINARY; class names may contain single spaces, and
# the gap before TYPE is always two or more.
HEAP_LINE_PATTERN = re.compile(r"^\s*(\d+)\s+\d+\s+[\d.]+\s+(\S.*?)\s{2,}\S")
UNIT_MB = {"B": 1 / 1048576, "KB": 1 / 1024, "MB": 1.0, "GB": 1024.0}
EXIT_NO_APP = 3
EXIT_APP_EXITED = 4
EXIT_GREW = 5
EXIT_INCOMPLETE = 6
VERDICT_GREW = "grew"
VERDICT_STEADY = "steady"
# Too few samples, or row views unmeasured at an end, with no measured limit passed: not steady.
VERDICT_INCOMPLETE = "incomplete"

# Elapsed seconds, footprint in MB, and class counts; None where footprint or heap could not
# measure, which is not the same as zero.
Sample = Tuple[float, Optional[float], Optional[Dict[str, int]]]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, help="the menubar app's pid; found by name if omitted")
    parser.add_argument(
        "--interval", type=int, default=DEFAULT_INTERVAL_SECONDS, help="seconds between samples"
    )
    parser.add_argument(
        "--samples", type=int, default=0, help="stop after this many samples; 0 runs until Ctrl-C"
    )
    parser.add_argument("--max-growth-mb", type=float, default=DEFAULT_MAX_GROWTH_MB)
    parser.add_argument("--max-row-view-growth", type=int, default=DEFAULT_MAX_ROW_VIEW_GROWTH)
    arguments = parser.parse_args()

    started = time.monotonic()
    pid = arguments.pid or wait_for_menubar_pid(LAUNCH_WAIT_SECONDS)
    if pid is None:
        log("no running {} menubar app within {}s".format(PROCESS_NAME, LAUNCH_WAIT_SECONDS))
        return EXIT_NO_APP
    log(
        "sampling pid {} every {}s; open the Resolutions window and leave it open, since that is "
        "where growth showed. Ctrl-C ends the run and prints the verdict".format(
            pid, arguments.interval
        )
    )
    samples: List[Sample] = []
    exited = False
    try:
        while True:
            footprint_mb = read_footprint_mb(pid)
            # An unreadable footprint is not an exit: footprint can fail or change its output on
            # a live process, so exit is confirmed by signal 0, which sends nothing.
            if footprint_mb is None and not process_alive(pid):
                exited = True
                break
            heap_started = time.monotonic()
            counts = read_class_counts(pid, WATCHED_CLASSES)
            elapsed = time.monotonic() - started
            samples.append((elapsed, footprint_mb, counts))
            # One "name count" pair per watched class, in WATCHED_CLASSES order.
            counted = (
                "counts unmeasured"
                if counts is None
                else " ".join("{} {}".format(name, counts.get(name, 0)) for name in WATCHED_CLASSES)
            )
            log(
                "sample {} +{:.0f}m footprint {} {} (heap {:.1f}s)".format(
                    len(samples),
                    elapsed / 60,
                    "unmeasured" if footprint_mb is None else "{:.1f} MB".format(footprint_mb),
                    counted,
                    time.monotonic() - heap_started,
                )
            )
            if arguments.samples and len(samples) >= arguments.samples:
                break
            time.sleep(arguments.interval)
    except KeyboardInterrupt:
        log("stopped")

    if exited:
        log("pid {} is gone".format(pid))
    verdict = judge(samples, arguments.max_growth_mb, arguments.max_row_view_growth)
    log("total runtime {:.0f}s over {} sample(s)".format(time.monotonic() - started, len(samples)))
    if exited:
        return EXIT_APP_EXITED
    if verdict == VERDICT_GREW:
        return EXIT_GREW
    return EXIT_INCOMPLETE if verdict == VERDICT_INCOMPLETE else 0


def wait_for_menubar_pid(
    wait_seconds: int, settle_seconds: float = HANDOFF_SETTLE_SECONDS
) -> Optional[int]:
    """The pid of the menubar copy once it has been the only one for `settle_seconds`."""
    deadline = time.monotonic() + wait_seconds
    first_seen: Dict[int, float] = {}
    while True:
        listed = subprocess.run(
            ["/usr/bin/pgrep", "-x", PROCESS_NAME], capture_output=True, text=True, check=False
        )
        menubar: List[int] = []
        for candidate in listed.stdout.split():
            command = subprocess.run(
                ["/bin/ps", "-o", "args=", "-p", candidate],
                capture_output=True,
                text=True,
                check=False,
            )
            if command.stdout.strip() and CHECK_RUN_FLAG not in command.stdout:
                menubar.append(int(candidate))
        now = time.monotonic()
        # A copy that left the listing starts its settle period again if it comes back.
        first_seen = {found: first_seen.get(found, now) for found in menubar}
        if len(menubar) == 1 and now - first_seen[menubar[0]] >= settle_seconds:
            return menubar[0]
        if now >= deadline:
            return None
        time.sleep(1)


def log(message: str) -> None:
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print("{} {}".format(stamp, message), flush=True)


def read_footprint_mb(pid: int) -> Optional[float]:
    """Physical footprint in MB, or None when footprint did not answer with one."""
    result = subprocess.run(
        ["/usr/bin/footprint", str(pid)], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        log("footprint exited {}; footprint unmeasured".format(result.returncode))
        return None
    found = parse_footprint_mb(result.stdout)
    if found is None:
        log("footprint printed no Footprint: line; footprint unmeasured")
    return found


def process_alive(pid: int) -> bool:
    """Whether `pid` exists; one owned by another user still exists."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def parse_footprint_mb(output: str) -> Optional[float]:
    found = FOOTPRINT_PATTERN.search(output)
    if not found:
        return None
    return float(found.group(1)) * UNIT_MB[found.group(2)]


def read_class_counts(pid: int, names: Tuple[str, ...]) -> Optional[Dict[str, int]]:
    """Live instance counts for `names`; None when heap could not read the process."""
    try:
        result = subprocess.run(
            ["/usr/bin/heap", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=HEAP_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        log("heap did not finish within {}s; counts skipped".format(HEAP_TIMEOUT_SECONDS))
        return None
    if result.returncode != 0:
        log("heap exited {}; counts skipped".format(result.returncode))
        return None
    return parse_class_counts(result.stdout, names)


def parse_class_counts(output: str, names: Tuple[str, ...]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for line in output.splitlines():
        matched = HEAP_LINE_PATTERN.match(line)
        # Exact names only: `NSTextFieldCell` is not an `NSTextField`.
        if matched and matched.group(2) in names:
            counts[matched.group(2)] = counts.get(matched.group(2), 0) + int(matched.group(1))
    return counts


def judge(samples: List[Sample], max_growth_mb: float, max_row_view_growth: int) -> str:
    """Logs first against last sample per measure; a measured limit passed is grew, even when
    another measure is missing."""
    if len(samples) < 2:
        log("verdict: {}: fewer than two samples".format(VERDICT_INCOMPLETE))
        return VERDICT_INCOMPLETE
    _, first_mb, first_counts = samples[0]
    _, last_mb, last_counts = samples[-1]
    # Each measure is compared only when both ends were measured: an unmeasured end is unknown,
    # and reading it as zero would invent growth or hide it.
    footprint_measured = first_mb is not None and last_mb is not None
    grew = False
    if first_mb is None or last_mb is None:
        log("footprint not compared: footprint did not measure the first or the last sample")
    else:
        log("footprint {:.1f} -> {:.1f} MB ({:+.1f})".format(first_mb, last_mb, last_mb - first_mb))
        grew = last_mb - first_mb > max_growth_mb
    counts_measured = first_counts is not None and last_counts is not None
    if first_counts is None or last_counts is None:
        log("view counts not compared: heap did not measure the first or the last sample")
    else:
        for name in WATCHED_CLASSES:
            before, after = first_counts.get(name, 0), last_counts.get(name, 0)
            log("{} {} -> {} ({:+d})".format(name, before, after, after - before))
        row_views = WATCHED_CLASSES[0]
        row_growth = last_counts.get(row_views, 0) - first_counts.get(row_views, 0)
        grew = grew or row_growth > max_row_view_growth
    if grew:
        verdict = VERDICT_GREW
    else:
        verdict = VERDICT_STEADY if counts_measured and footprint_measured else VERDICT_INCOMPLETE
    log(
        "verdict: {} (limits {:+.0f} MB, {:+d} row views)".format(
            verdict, max_growth_mb, max_row_view_growth
        )
    )
    return verdict


if __name__ == "__main__":
    sys.exit(main())
