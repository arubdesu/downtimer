#!/usr/bin/env managed_python3
"""T8's measuring run: each light once against a copy of the support folder, and a summary.

For the operator to run; nothing in the suite runs it. It copies the support folder to a new
folder under /tmp (APFS clones through `cp -c`, so a multi-gigabyte AutoPkg cache costs no space),
then runs each light once from this checkout's daemon against the copy:

    /usr/bin/time -l /usr/sbin/taskpolicy -b managed_python3 daemon/downtimer.py --only <light>
        --no-splay --status <copy>/status.json --config <copy>/config.json
        --relocate-cache --measure-children [--max-parallel-checks N]

with `DOWNTIMER_LOG_DIRECTORY` pointing at the copy's logs, so the live support folder and the
operator's logs are never written. `taskpolicy -b` runs it at background priority, as the light
agents' `ProcessType` `Background` does. `--measure-children` turns on per-child readings, and with
them the watchdog's CPU and memory limits, for these runs only; the watchdog's wall-time limit runs
on every light whether or not children are measured. `--max-parallel-checks N` passes the daemon's
one-run worker count for light 3's recipe checks through unchanged, for T25's comparison of 2, 4, 6
and 10 workers on the same copy; without it the copy's configured count (6 under Essentials) runs.
It refuses to start when the copy, or the logs,
would be the live support folder or inside it.

The summary, `summary.md` and `summary.json` beside the copy, has per light: `/usr/bin/time -l`'s
real, user and system seconds, maximum resident set size and peak memory footprint, against
footprint.json's own figures for the same run, so the stage and child figures can be checked to add
up to the run's; the whole process's pass from `process_runs` beside `time -l`'s totals, and what of
it falls outside the light (interpreter start, imports, configuration, publishing); the network
figure with each source nothing counted and how many times it ran; the measuring cost
(`measuring_seconds`) beside each light's CPU, which is what decides whether per-tool figures are
built; the heaviest children; any watchdog stop; and the helper's Low Power Mode reading, with the
steps for a reading with Low Power Mode on.

Exit codes, fatal ones ascending in the order they can first happen: 1 the copy or its logs would
be the live support folder; 2 the copy failed; 3 the summary could not be written. A light that
fails or exits non-zero is recorded in the summary, not fatal.
"""

import argparse
import datetime
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Sequence

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
)
import child_usage  # noqa: E402
import dtcommon  # noqa: E402

LIVE_SUPPORT_DIR = "~/Library/Application Support/Downtimer"
LIVE_LOG_DIR = "~/Library/Logs/Downtimer"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON = os.path.join(REPO_ROOT, "daemon", "downtimer.py")
PYTHON = "/usr/local/bin/managed_python3"
TIME = "/usr/bin/time"
TASKPOLICY = "/usr/sbin/taskpolicy"
CP = "/bin/cp"
# The helper the checkout's daemon finds (munki_managed.INVENTORY_BUILD_SUBPATH), so the reading
# below is the one the run gets; the installed app's when the checkout has not built one.
BUILT_HELPER = os.path.join(REPO_ROOT, "app", ".build", "release", "downtimer-inventory")
INSTALLED_HELPER = "/Applications/Downtimer.app/Contents/Helpers/downtimer-inventory"
HELPER = BUILT_HELPER if os.access(BUILT_HELPER, os.X_OK) else INSTALLED_HELPER
LIGHTS = ("apple", "git", "thirdparty")
LOG_DIRECTORY_ENV = "DOWNTIMER_LOG_DIRECTORY"
LIGHT_TIMEOUT_SECONDS = 3600
# How long the output of a stopped light is read for, past its own SIGKILL.
POST_STOP_READ_SECONDS = 5
# How long the support folder's copy and the helper's reading may take.
COPY_TIMEOUT_SECONDS = 600
HELPER_TIMEOUT_SECONDS = 30
# How long a light has between SIGTERM and SIGKILL: the daemon's own handler needs
# `child_usage.SIGNAL_STOP_GRACE_SECONDS` for its children's groups and up to
# `child_usage.IN_FLIGHT_WAIT_SECONDS` for launches on other threads, plus half a second to exit.
LIGHT_STOP_GRACE_SECONDS = (
    child_usage.SIGNAL_STOP_GRACE_SECONDS + child_usage.IN_FLIGHT_WAIT_SECONDS + 0.5
)
EXIT_LIVE_TARGET = 1
EXIT_COPY_FAILED = 2
EXIT_SUMMARY_FAILED = 3
# `/usr/bin/time -l` on macOS: "  1.23 real  0.45 user  0.12 sys", then "<number>  <label>".
TIME_TOTALS = re.compile(r"([\d.]+)\s+real\s+([\d.]+)\s+user\s+([\d.]+)\s+sys")
TIME_COUNTER = re.compile(r"^\s*(\d+)\s+(.+?)\s*$")
TIME_LABELS = {
    "maximum resident set size": "max_rss_bytes",
    "peak memory footprint": "peak_footprint_bytes",
    "instructions retired": "instructions",
}
LOW_POWER_STEPS = (
    "Low Power Mode: turn it on (System Settings > Battery > Low Power Mode, Always), run "
    "`{helper} --network-path` and `pmset -g | grep -i powermode`, then this runner again with "
    "`--lights thirdparty`: light 3's details should say Low Power Mode on and its recipe checks "
    "postponed. Note whether the helper's `low_power` and pmset's `powermode` agree, on battery "
    "and on the adapter."
)


def main(argv: Sequence[str]) -> int:
    arguments = parse_arguments(argv)
    started = datetime.datetime.now(datetime.timezone.utc)
    print("{} footprint run start".format(stamp(started)), flush=True)
    work = arguments.work_dir or tempfile.mkdtemp(prefix="downtimer-footprint-", dir="/tmp")
    copy = os.path.join(work, "support")
    logs = os.path.join(work, "logs")
    refusal = refuse_live(copy, logs, LIVE_SUPPORT_DIR, LIVE_LOG_DIR)
    if refusal:
        print("refused: " + refusal, file=sys.stderr)
        return EXIT_LIVE_TARGET
    copy_error = copy_support(os.path.expanduser(arguments.support_dir), copy)
    if copy_error:
        print("copy failed: " + copy_error, file=sys.stderr)
        return EXIT_COPY_FAILED
    os.makedirs(logs, exist_ok=True)
    reading = helper_reading(arguments.helper)
    results: List[Dict[str, Any]] = []
    for light in arguments.lights:
        print("{} {}: running".format(stamp(None), light), flush=True)
        result = run_light(light, copy, logs, arguments.python, arguments.max_parallel_checks)
        print(
            "{} {}: exit {} in {}s".format(stamp(None), light, result["exit"], result["real"]),
            flush=True,
        )
        results.append(result)
    summary = summarize(results, os.path.join(copy, "footprint.json"), reading, arguments.helper)
    write_error = write_summary(work, summary)
    if write_error:
        print("summary not written: " + write_error, file=sys.stderr)
        return EXIT_SUMMARY_FAILED
    finished = datetime.datetime.now(datetime.timezone.utc)
    print(
        "{} footprint run done in {:.0f}s; summary: {}".format(
            stamp(finished), (finished - started).total_seconds(), os.path.join(work, "summary.md")
        )
    )
    print(LOW_POWER_STEPS.format(helper=arguments.helper))
    return 0


def parse_arguments(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--support-dir", default=LIVE_SUPPORT_DIR, help="the folder to copy")
    parser.add_argument("--work-dir", default="", help="where the copy goes; a new /tmp folder")
    parser.add_argument("--lights", nargs="+", choices=LIGHTS, default=list(LIGHTS))
    parser.add_argument("--python", default=PYTHON, help="the daemon's interpreter")
    parser.add_argument("--helper", default=HELPER, help="downtimer-inventory, for --network-path")
    parser.add_argument(
        "--max-parallel-checks",
        type=int,
        default=None,
        help="light 3's recipe-check worker count for these runs, passed to the daemon",
    )
    return parser.parse_args(list(argv[1:]))


def stamp(moment: Optional[datetime.datetime]) -> str:
    when = moment or datetime.datetime.now(datetime.timezone.utc)
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def inside(path: str, folder: str) -> bool:
    """Whether `path` is `folder` or anywhere under it, symlinks resolved."""
    resolved_path = os.path.realpath(os.path.expanduser(path))
    resolved_folder = os.path.realpath(os.path.expanduser(folder))
    return os.path.commonpath([resolved_path, resolved_folder]) == resolved_folder


def refuse_live(copy: str, logs: str, live_support: str, live_logs: str) -> str:
    """Why this run would write the live support folder or the operator's logs, or ""."""
    if inside(copy, live_support):
        return "the copy {} is the live support folder or inside it".format(copy)
    if inside(live_support, copy):
        return "the live support folder is inside the copy's folder {}".format(copy)
    for folder in (live_support, live_logs):
        if inside(logs, folder):
            return "the logs {} would be written in {}".format(logs, folder)
    return ""


def copy_support(source: str, copy: str) -> str:
    """Clone `source` to `copy`, falling back to a plain copy off APFS; "" when it worked."""
    if not os.path.isdir(source):
        return "{} is not a folder".format(source)
    if os.path.exists(copy):
        return "{} already exists".format(copy)
    refusal = ""
    for flags in (["-c", "-R", "-p"], ["-R", "-p"]):
        # Through `dtcommon.run`, so the copy runs in a session of its own and a stop of this
        # runner stops it, as every child the daemon starts is.
        code, _, stderr = dtcommon.run([CP] + flags + [source, copy], timeout=COPY_TIMEOUT_SECONDS)
        if code == 0:
            return ""
        refusal = stderr.strip() or "cp exited {}".format(code)
        # A clone that failed partway leaves the folder, and a second `cp -R` would copy into it.
        if os.path.exists(copy):
            return "{} (a partial copy is left at {})".format(refusal, copy)
    return refusal


def helper_reading(helper: str) -> Dict[str, Any]:
    """The helper's `--network-path` answer, Low Power Mode included, or why there is none."""
    if not os.access(helper, os.X_OK):
        return {"error": "no helper at {}".format(helper)}
    # A timeout answers 124 with its reason, where `subprocess.run` raised past this function.
    code, stdout, stderr = dtcommon.run([helper, "--network-path"], timeout=HELPER_TIMEOUT_SECONDS)
    try:
        answer = json.loads(stdout)
    except ValueError:
        return {"error": "exit {}: {}".format(code, stderr.strip())}
    return answer if isinstance(answer, dict) else {"error": "not a JSON object"}


def light_command(
    light: str, copy: str, python: str, max_parallel_checks: Optional[int] = None
) -> List[str]:
    """The daemon run for one light; the worker count is added only when one was given."""
    command = [
        TIME,
        "-l",
        TASKPOLICY,
        "-b",
        python,
        DAEMON,
        "--only",
        light,
        "--no-splay",
        "--status",
        os.path.join(copy, "status.json"),
        "--config",
        os.path.join(copy, "config.json"),
        "--relocate-cache",
        "--measure-children",
    ]
    if max_parallel_checks is not None:
        command += ["--max-parallel-checks", str(max_parallel_checks)]
    return command


def stop_light(process: "subprocess.Popen[str]") -> None:
    """SIGTERM to the light's process group, SIGKILL past `LIGHT_STOP_GRACE_SECONDS`, then what is
    left of its output for a bounded time.

    SIGTERM first, because the daemon under `/usr/bin/time` stops the children it started in
    sessions of their own from its handler, which a SIGKILL never runs. The reads are bounded
    because a descendant out of the group's reach can hold the pipes open for as long as it runs.
    """
    signal_light(process, signal.SIGTERM)
    try:
        process.communicate(timeout=LIGHT_STOP_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    signal_light(process, signal.SIGKILL)
    try:
        process.communicate(timeout=POST_STOP_READ_SECONDS)
    except subprocess.TimeoutExpired:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        # Bounded: a light a SIGKILL does not end is left unreaped, and the run goes on.
        child_usage.reap(process)


def signal_light(process: "subprocess.Popen[str]", signal_number: int) -> None:
    """`signal_number` to the light's group; its pid alone where the group is not reachable."""
    try:
        os.killpg(process.pid, signal_number)
    except ProcessLookupError:
        pass
    except OSError:
        process.send_signal(signal_number)


def run_light(
    light: str, copy: str, logs: str, python: str, max_parallel_checks: Optional[int] = None
) -> Dict[str, Any]:
    environment = dict(os.environ)
    environment[LOG_DIRECTORY_ENV] = logs
    # In a session of its own, so the timeout stops `/usr/bin/time`, the daemon under it and
    # every child the daemon started: a kill of the pid alone stopped `time` and left the
    # measured light running into the next one.
    # Recorded, so a signal stopping this runner stops the light too (`stop_lights_on_signals`).
    process = child_usage.spawn(
        light_command(light, copy, python, max_parallel_checks), None, environment, False, True
    )
    try:
        stdout, stderr = process.communicate(timeout=LIGHT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        stop_light(process)
        return {"light": light, "exit": None, "real": None, "error": "over an hour; stopped"}
    except BaseException:
        # Control-C reaches only this process, since the light runs in a session of its own.
        stop_light(process)
        raise
    finally:
        child_usage.untrack(process.pid)
    completed = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    with open(os.path.join(logs, light + ".stdout.log"), "w") as handle:
        handle.write(completed.stdout)
    with open(os.path.join(logs, light + ".time.log"), "w") as handle:
        handle.write(completed.stderr)
    # The worker count the run was given, None for the configured one, so the summary says it.
    result: Dict[str, Any] = {
        "light": light,
        "exit": completed.returncode,
        "max_parallel_checks": max_parallel_checks,
    }
    result.update(parse_time(completed.stderr))
    return result


def parse_time(stderr: str) -> Dict[str, Any]:
    """`/usr/bin/time -l`'s totals and the counters this summary uses."""
    figures: Dict[str, Any] = {"real": None, "user": None, "sys": None}
    totals = TIME_TOTALS.search(stderr)
    if totals:
        figures.update(
            {name: float(value) for name, value in zip(("real", "user", "sys"), totals.groups())}
        )
    for line in stderr.splitlines():
        counter = TIME_COUNTER.match(line)
        if counter and counter.group(2) in TIME_LABELS:
            figures[TIME_LABELS[counter.group(2)]] = int(counter.group(1))
    return figures


def summarize(
    results: List[Dict[str, Any]], record_path: str, reading: Dict[str, Any], helper: str
) -> Dict[str, Any]:
    """Each light's `time -l` figures beside footprint.json's last run of it."""
    try:
        with open(record_path) as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        record = {}
    lights = record.get("lights") if isinstance(record, dict) else None
    passes = record.get("process_runs") if isinstance(record, dict) else None
    rows = []
    for result in results:
        runs = ((lights or {}).get(result["light"]) or {}).get("runs") or []
        last = runs[-1] if runs else {}
        rows.append(
            {"time": result, "footprint": last, "process": process_pass(passes, result["light"])}
        )
    return {
        "generated_utc": stamp(None),
        "helper": reading,
        "lights": rows,
        "low_power_steps": LOW_POWER_STEPS.format(helper=helper),
    }


def process_pass(passes: Any, light: str) -> Dict[str, Any]:
    """The newest whole-process pass that ran `light` alone, as each run here does; {} for none."""
    for entry in reversed(passes if isinstance(passes, list) else []):
        if isinstance(entry, dict) and entry.get("lights") == [light]:
            return entry
    return {}


def outside(process: Dict[str, Any], recorded: Dict[str, Any], field: str) -> Optional[float]:
    """The whole process's figure minus the light's, what no light row includes; None when either
    is unknown."""
    whole, light = process.get(field), recorded.get(field)
    if not isinstance(whole, (int, float)) or not isinstance(light, (int, float)):
        return None
    return round(float(whole) - float(light), 3)


def network_cell(recorded: Dict[str, Any]) -> str:
    """The network figure, and each source nothing counted with how many times it ran: a source
    at 0 is one the light always has and did not use live this run, still not measured."""
    unmeasured = recorded.get("network_unmeasured") or {}
    named = ", ".join(
        "{} ({} {})".format(name, count, "ask" if count == 1 else "asks")
        for name, count in sorted(unmeasured.items())
    )
    return "{} ({})".format(
        figure(recorded.get("network_bytes")),
        "not counted: " + named if named else "every transfer counted",
    )


def figure(value: Any, digits: int = 1) -> str:
    if value is None:
        return "not measured"
    return "{:.{}f}".format(value, digits) if isinstance(value, float) else str(value)


def write_summary(work: str, summary: Dict[str, Any]) -> str:
    lines = ["# Footprint run {}".format(summary["generated_utc"]), ""]
    lines.append("Helper reading: `{}`".format(json.dumps(summary["helper"], sort_keys=True)))
    for row in summary["lights"]:
        timed, recorded = row["time"], row["footprint"]
        process = row.get("process") or {}
        cpu_recorded = [recorded.get("cpu_seconds_daemon"), recorded.get("cpu_seconds_children")]
        cpu_outside = [
            outside(process, recorded, "cpu_seconds_daemon"),
            outside(process, recorded, "cpu_seconds_children"),
        ]
        lines += [
            "",
            "## {} (exit {}{})".format(
                timed["light"],
                timed.get("exit"),
                ", --max-parallel-checks {}".format(timed["max_parallel_checks"])
                if timed.get("max_parallel_checks") is not None
                else "",
            ),
            "",
            "| Figure | `/usr/bin/time -l` | footprint.json |",
            "| --- | --- | --- |",
            "| seconds | {} | {} |".format(
                figure(timed.get("real")), figure(recorded.get("seconds"))
            ),
            "| CPU seconds (user + sys) | {} | {} daemon + {} children |".format(
                figure((timed.get("user") or 0.0) + (timed.get("sys") or 0.0)),
                figure(cpu_recorded[0], 3),
                figure(cpu_recorded[1], 3),
            ),
            "| peak memory bytes | {} footprint, {} RSS | {} daemon, {} largest child |".format(
                figure(timed.get("peak_footprint_bytes")),
                figure(timed.get("max_rss_bytes")),
                figure(recorded.get("peak_memory_bytes_daemon")),
                figure(recorded.get("peak_memory_bytes_child")),
            ),
            "| energy joules | | {} daemon + {} children |".format(
                figure(recorded.get("energy_joules_daemon"), 3),
                figure(recorded.get("energy_joules_children"), 3),
            ),
            "| whole process seconds | {} | {}, of which {} outside the light |".format(
                figure(timed.get("real")),
                figure(process.get("seconds")),
                figure(outside(process, recorded, "seconds")),
            ),
            "| whole process CPU seconds | {} | {} daemon + {} children, of which {} + {} "
            "outside the light |".format(
                figure((timed.get("user") or 0.0) + (timed.get("sys") or 0.0)),
                figure(process.get("cpu_seconds_daemon"), 3),
                figure(process.get("cpu_seconds_children"), 3),
                figure(cpu_outside[0], 3),
                figure(cpu_outside[1], 3),
            ),
            "| network bytes | | {} |".format(network_cell(recorded)),
            "| measuring cost seconds | | {} |".format(
                figure(recorded.get("measuring_seconds"), 3)
            ),
            "",
            "Heaviest stage: {}".format(recorded.get("heaviest_stage") or "none recorded"),
        ]
        for stop in recorded.get("watchdog_stops") or []:
            lines.append("Watchdog stopped {}: {}".format(stop.get("member"), stop.get("reason")))
        for child in recorded.get("heaviest_children") or []:
            lines.append(
                "- {}: {} CPU s, {} J, {} bytes peak".format(
                    child.get("member"),
                    child.get("cpu_seconds"),
                    child.get("energy_joules"),
                    child.get("peak_memory_bytes"),
                )
            )
    lines += ["", summary["low_power_steps"], ""]
    try:
        with open(os.path.join(work, "summary.md"), "w") as handle:
            handle.write("\n".join(lines))
        with open(os.path.join(work, "summary.json"), "w") as handle:
            json.dump(summary, handle, indent=2, sort_keys=True)
    except OSError as write_error:
        return str(write_error)
    return ""


def stop_lights_on_signals() -> None:
    """The light runs in a session of its own, out of reach of a SIGTERM or Control-C meant for
    this runner; `child_usage`'s handler stops it, with `LIGHT_STOP_GRACE_SECONDS` before the
    SIGKILL, as `stop_light` gives it on a timeout. The handler reads the grace when it runs. The
    assignment is this runner's own: the light's daemon is a process of its own that keeps the
    default 0.5 seconds for its children, so its handler, with its wait for launches in flight,
    ends before the runner's SIGKILL reaches it. Left at 0.5 here, the runner's SIGKILL could
    reach the daemon first, and a grandchild that ignores SIGTERM outlived the run."""
    child_usage.SIGNAL_STOP_GRACE_SECONDS = LIGHT_STOP_GRACE_SECONDS
    child_usage.stop_children_on_signals()


if __name__ == "__main__":
    stop_lights_on_signals()
    sys.exit(main(sys.argv))
