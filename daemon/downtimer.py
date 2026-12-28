#!/usr/bin/env managed_python3
"""Downtimer daemon: runs the three currency checks and publishes status.json for the menubar.

Control flow lives in main(): resolve settings, confirm the interpreter, run each check in
isolation, merge under a lock, write status atomically. A failing check is a red light and
still exits 0; only being unable to do the job at all uses a non-zero exit code (see EXIT_*,
ascending in the order they can first be encountered). EXIT_ALREADY_RUNNING sits outside that
ladder: every light asked for was running in another process, or an update swapped the app's
files, so this run did nothing.

Settings are never edited in this file. FALLBACK_DEFAULTS below exists so a fresh machine works
with nothing configured; the com.github.arubdesu.downtimer preference domain outranks it and
everything else, precisely so a signed copy of this code never needs changing.
"""

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, cast

# Never write .pyc beside the source. When this file runs from inside the app bundle those
# directories are covered by CodeResources, so a single __pycache__ write invalidates the code
# signature - which on a signed build means Gatekeeper refuses to launch it. build.sh ships
# precompiled bytecode with PEP 552 unchecked-hash invalidation instead, so nothing is lost.
sys.dont_write_bytecode = True

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# Which file this process started from, read before any other daemon module loads, so a run can
# tell when an update replaced the bundle under it (`replaced_since_start`).
STARTED_FROM = os.stat(os.path.abspath(__file__))

import artifacts  # noqa: E402 - needs the sys.path line above to resolve
import checks_apple  # noqa: E402
import checks_autopkg  # noqa: E402
import checks_git  # noqa: E402
import child_usage  # noqa: E402
import churn  # noqa: E402
import dependencies  # noqa: E402
import dtcommon  # noqa: E402
import dtconfig  # noqa: E402
import footprint  # noqa: E402
import footprint_store  # noqa: E402
import progress  # noqa: E402
import resolutions  # noqa: E402

EXIT_BAD_CONFIG = 1
EXIT_UNSUPPORTED_INTERPRETER = 2
EXIT_STATUS_DIR_UNWRITABLE = 3
EXIT_STATUS_LOCK_FAILED = 4
EXIT_STATUS_WRITE_FAILED = 5
# Not a failure and not one of the fatal codes above: every light asked for was already running
# in another process, so this run measured and published nothing. Or an update's swap of the
# app's files holds the checks lock or happened after this process started, and the run stops
# before a light imports anything (`artifacts.checks_lock`, `replaced_since_start`). sysexits'
# EX_TEMPFAIL. The app
# reads it to show the running light's progress, and its check mode turns it into 0 for launchd,
# which logs any other status as an abnormal exit.
EXIT_ALREADY_RUNNING = 75

STATUS_SCHEMA_VERSION = 1
# The highest `--max-parallel-checks`, the range Settings allows `AutopkgMaxParallelChecks`.
MAX_PARALLEL_CHECKS_LIMIT = 64
# Read-only fallbacks so an unconfigured machine still works. This is NOT the customization
# surface: use `defaults write com.github.arubdesu.downtimer <Key>`. Nothing in the running
# system requires editing, or re-signing, this file.
# Icon order is array order: leftmost square first, so Apple, then git, then third-party.
# Display order, which is deliberately not the order the lights were written in: git is the
# most tractable of the three, so it sits where somebody will act on it.
LIGHT_ORDER = ("apple", "git", "thirdparty")
# Flat preference keys map onto the nested settings above, so a single `defaults write` reaches
# any setting without anyone hand-authoring a nested plist dict.


def main(argv: List[str]) -> int:
    arguments = parse_arguments(argv)
    # Named for the checks being run, so the three agents write three separate logs.
    log_error = dtcommon.open_log_file("-".join(arguments.only) if arguments.only else "all")
    if log_error:
        dtcommon.log("log file unavailable, continuing on stdout only: " + log_error)
    # Stamped before the read, so every manifest this process publishes is ordered by the
    # config it was measured against - this one, however long the run or the loop lasts.
    config_loaded = time.time()
    config, config_error = dtconfig.load_config(arguments.config)
    if config_error:
        dtcommon.log("FATAL config: " + config_error)
        return EXIT_BAD_CONFIG

    interpreter_ok, interpreter_detail = dependencies.running_interpreter_is_approved(config)
    dtcommon.log("interpreter: " + interpreter_detail)
    if not interpreter_ok:
        return EXIT_UNSUPPORTED_INTERPRETER

    status_path = os.path.expanduser(arguments.status or str(config["status_path"]))
    # Put the effective path back into config, or --status relocates status.json alone while
    # every cache derived from config["status_path"] keeps writing to the configured directory.
    # A test run pointed at a scratch path would otherwise still touch the real support dir.
    dtconfig.relocate_status(config, status_path, move_cache=arguments.relocate_cache)
    # The status menu's one-time *Check anyway*: held in this process's config only, never
    # written to a preference, so the next scheduled run skips on a low data connection again.
    config["check_anyway"] = bool(arguments.check_anyway)
    # The measuring runner's per-child readings, and with them the watchdog's CPU and memory
    # limits, for this process only, as above. The wall-time limit applies on every light.
    config["measure_children"] = bool(arguments.measure_children)
    # T25's worker-count comparison: after load_config, so after Essentials, which fixes the count
    # at 6 and so outranks any config.json a measuring copy carries; this process's config only.
    override_max_parallel_checks(config, arguments.max_parallel_checks)
    directory_error = ensure_parent_directory(status_path)
    if directory_error:
        dtcommon.log("FATAL status dir: " + directory_error)
        return EXIT_STATUS_DIR_UNWRITABLE

    splay_window = resolve_splay(config, arguments)
    try:
        return run_passes(arguments, config, status_path, config_loaded, splay_window)
    except BundleReplaced as replaced:
        dtcommon.log(
            "{}; this run stops, and the next one starts from the new build".format(replaced)
        )
        return EXIT_ALREADY_RUNNING


class BundleReplaced(Exception):
    """An update replaced the daemon's files after this process started (`replaced_since_start`)."""


def replaced_since_start() -> bool:
    """Whether this file is not the one the process started from: an update swapped the bundle.

    The checks lock keeps an update's install from swapping under a run, but a swap while the run
    was asleep in its start delay, a rollback of a build that failed its health check, and finishing
    an interrupted install do not wait for it (decision *An automatic update restart waits for
    the scheduled checks*). Asked before the start delay, after it, and as each light takes its
    run lock, before the light imports anything, so the run stops rather than mixing two builds'
    modules.
    A file that does not stat counts as replaced.
    """
    try:
        current = os.stat(os.path.abspath(__file__))
    except OSError:
        return True
    return (current.st_dev, current.st_ino) != (STARTED_FROM.st_dev, STARTED_FROM.st_ino)


def run_passes(
    arguments: argparse.Namespace,
    config: Dict[str, Any],
    status_path: str,
    config_loaded: float,
    splay_window: int,
) -> int:
    """Every pass this process runs: one, or one every `--interval` seconds until stopped."""
    if replaced_since_start():
        raise BundleReplaced("an update replaced the app while this run started")
    # What the process has cost before this pass: None for the first, so its record starts at the
    # process's own start and includes the interpreter and every import (footprint.process_row).
    process_mark: Optional[footprint.ProcessSnapshot] = None
    while True:
        dtcommon.splay_and_wait(splay_window, "|".join(arguments.only or LIGHT_ORDER))
        # After the start delay and released before the `--interval` sleep, so an update's swap
        # waits for a pass that is running and never for a process that is asleep.
        with artifacts.checks_lock(os.path.dirname(status_path)) as free:
            if not free:
                dtcommon.log(
                    "an update is replacing the app; this run did nothing, and the next one "
                    "starts from the new build"
                )
                return EXIT_ALREADY_RUNNING
            if replaced_since_start():
                raise BundleReplaced("an update replaced the app while this run waited to start")
            code, stop, process_mark = one_pass(
                arguments, config, status_path, config_loaded, process_mark
            )
        if stop or arguments.interval <= 0:
            return code
        dtcommon.log("sleeping {}s until next run".format(arguments.interval))
        time.sleep(arguments.interval)


def one_pass(
    arguments: argparse.Namespace,
    config: Dict[str, Any],
    status_path: str,
    config_loaded: float,
    process_mark: Optional[footprint.ProcessSnapshot],
) -> Tuple[int, bool, Optional[footprint.ProcessSnapshot]]:
    """One pass over the lights, under the checks lock: its exit code, whether that code ends an
    `--interval` run too, and the mark the next pass's cost is measured from."""
    started = dtcommon.utc_now()
    dtcommon.log("run start; status_path={}".format(status_path))
    # Checks run unlocked; only the read-merge-write inside publish_pass is serialized, so
    # the per-check agents overlapping (30min, 90min and 180min do coincide) cannot clobber
    # each other - and neither can three of these launched at once for a full re-scan.
    lights: List[dtcommon.Light] = []
    completed: List[dtcommon.Light] = []
    busy: List[str] = []
    for light in iter_checks(config, arguments.only, arguments.bootstrap, busy):
        completed.append(light)
        lights, stop_code = publish_pass(status_path, config, completed, started, config_loaded)
        if stop_code is not None:
            return stop_code, True, process_mark
    if busy and not completed:
        # Nothing ran, so nothing is published: a kept pass written now would
        # race the run that holds the light, and churn has nothing new to record.
        return EXIT_ALREADY_RUNNING, False, process_mark
    if not completed:
        # Every light was skipped by --only. Still publish, or the kept verdicts
        # never get their stamp refreshed and the run leaves no trace at all.
        lights, stop_code = publish_pass(status_path, config, completed, started, config_loaded)
        if stop_code is not None:
            return stop_code, True, process_mark
    elapsed = (dtcommon.utc_now() - started).total_seconds()
    # Once per run, not once per light: churn fingerprints the actionable set, and recording
    # it against a pass that is still half-published would count a partial state as a change.
    # `completed` rather than the merged list, so a kept verdict is not re-observed
    # under this run's timestamp - it was already recorded by the pass that produced it, and
    # with three checks running as separate processes each would otherwise speak for all three.
    churn_error = churn.record(
        os.path.dirname(status_path), completed, started.strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    if churn_error:
        dtcommon.log(churn_error)
    process_mark = record_process(status_path, completed, process_mark)
    dtcommon.log(
        "run done in {:.1f}s; {}".format(
            elapsed,
            ", ".join("{}={}".format(light["key"], light_word(light)) for light in lights),
        )
    )
    return 0, False, process_mark


def record_process(
    status_path: str,
    completed: List[dtcommon.Light],
    since: Optional[footprint.ProcessSnapshot],
) -> footprint.ProcessSnapshot:
    """Add what this pass cost the whole process to footprint.json, and return the mark the next
    pass measures from. A pass that ran no light records nothing: it cost a publish and nothing a
    light row could be compared with. A record that will not write costs a log line."""
    mark = footprint.process_snapshot()
    if not completed:
        return mark
    row = footprint.process_row(since, [light["key"] for light in completed], mark)
    error = footprint_store.record_process(status_path, row, dtcommon.utc_now())
    if error:
        dtcommon.log("footprint: process not recorded: " + error)
    return mark


def light_word(light: dtcommon.Light) -> str:
    """A light's state for the run's last log line."""
    if light.get("off"):
        return "off"
    return "pass" if light["passed"] else "FAIL"


def parse_arguments(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", default=dtconfig.DEFAULT_CONFIG_PATH, help="config JSON path")
    parser.add_argument("--status", default=None, help="override status.json output path")
    parser.add_argument(
        "--interval",
        type=int,
        default=0,
        help="loop forever every N seconds; 0 (default) runs once, letting launchd schedule",
    )
    parser.add_argument(
        "--only",
        action="append",
        choices=list(LIGHT_ORDER),
        default=None,
        help="run only the named check; repeatable. Others keep their prior verdict",
    )
    parser.add_argument(
        "--splay",
        type=int,
        default=-1,
        help="sleep a random 0..N seconds before starting; -1 (default) defers to preferences",
    )
    parser.add_argument(
        "--no-splay",
        action="store_true",
        help="force zero splay for this invocation, whatever preferences say",
    )
    parser.add_argument(
        "--check-anyway",
        action="store_true",
        help="run the checks a low data connection would skip, this once; nothing is stored",
    )
    parser.add_argument(
        "--measure-children",
        action="store_true",
        help="read each child's CPU, energy, disk and memory, with the watchdog's CPU and memory "
        "limits, this once",
    )
    parser.add_argument(
        "--max-parallel-checks",
        type=parallel_checks_count,
        default=None,
        help="run this many light-3 recipe checks at once, this once (1-{}); nothing is "
        "stored".format(MAX_PARALLEL_CHECKS_LIMIT),
    )
    parser.add_argument(
        "--relocate-cache",
        action="store_true",
        help="with --status, move the private AutoPkg cache beside it too (the measuring run)",
    )
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="run `autopkg make-override` for approved recipe-map entries that lack one",
    )
    return parser.parse_args(argv[1:])


def parallel_checks_count(value: str) -> int:
    """argparse's reading of `--max-parallel-checks`: an integer in the range Settings allows."""
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("{!r} is not a whole number".format(value)) from None
    if not 1 <= count <= MAX_PARALLEL_CHECKS_LIMIT:
        raise argparse.ArgumentTypeError(
            "{} is outside 1-{}".format(count, MAX_PARALLEL_CHECKS_LIMIT)
        )
    return count


def override_max_parallel_checks(config: Dict[str, Any], count: Optional[int]) -> None:
    """Replace the recipe-check worker count in `config` for this process, and log that it did.

    None leaves the configured count. Never written to a preference or a file, so the next
    scheduled run uses the configured count again.
    """
    if count is None:
        return
    autopkg_config = config.setdefault("autopkg", {})
    configured = autopkg_config.get("max_parallel_checks", 6)
    autopkg_config["max_parallel_checks"] = count
    # A spine line, with no subsystem before its colon, so narrowing the log cannot drop it.
    dtcommon.log(
        "max parallel checks: {} for this run (--max-parallel-checks), over the configured "
        "{}".format(count, configured)
    )


def resolve_splay(config: Dict[str, Any], arguments: argparse.Namespace) -> int:
    """--no-splay beats everything; otherwise preferences beat the agent's --splay.

    The LaunchAgent supplies a per-check window sized to its own interval, so --splay is the
    normal source. A SplaySeconds preference exists so a fleet can widen or narrow every window
    at once without reinstalling agents, and --no-splay keeps hand-run checks instant.
    """
    if arguments.no_splay:
        return 0
    preference_value = config.get("splay_seconds", 0)
    if preference_value:
        return int(preference_value)
    return max(0, int(arguments.splay))


def ensure_parent_directory(status_path: str) -> Optional[str]:
    parent = os.path.dirname(status_path)
    try:
        os.makedirs(parent, exist_ok=True)
    except OSError as directory_error:
        return "{}: {}".format(parent, directory_error)
    if not os.access(parent, os.W_OK):
        return "{}: not writable".format(parent)
    return None


def iter_checks(
    config: Dict[str, Any],
    only: Optional[List[str]],
    bootstrap: bool,
    busy: Optional[List[str]] = None,
) -> Iterator[dtcommon.Light]:
    """Yield each light as it finishes, so the caller can publish before the next one starts.

    A generator rather than a list because the slowest check is several times the other two put
    together, and holding all three back until it returns is what made the menubar sit unchanged
    for a minute. Each check is still wrapped so an exception in one becomes its own red light
    rather than a dead run.

    Each light runs under its own run lock, held across the yield so the caller publishes the
    light before another run can start it. A light already running elsewhere is skipped, logged
    and appended to `busy`, and nothing of it is touched - its progress file included, which
    belongs to the run that holds it.
    """
    wanted = set(only) if only else set(LIGHT_ORDER)
    # Opt-in, so a run asked for git while it is off - a re-scan started before the switch
    # moved, or an agent the app has not yet unregistered - runs nothing. The pass still
    # publishes, and `merge_with_previous` records the light as off rather than keeping its
    # earlier verdict.
    git_enabled = bool(dtconfig.setting(config, "git", "enabled"))
    status_path = str(config.get("status_path", ""))
    support_dir = os.path.dirname(os.path.expanduser(status_path)) or "."
    for index, light_key in enumerate(LIGHT_ORDER, start=1):
        if light_key not in wanted:
            dtcommon.log(
                "check {}/{} {}: skipped by --only".format(index, len(LIGHT_ORDER), light_key)
            )
            continue
        if light_key == "git" and not git_enabled:
            dtcommon.log(
                "check {}/{} git: off (GitLightEnabled is not true); not run".format(
                    index, len(LIGHT_ORDER)
                )
            )
            continue
        # `status_path` empty is a test's bare config, which runs unlocked rather than writing a
        # lock file into whatever directory the suite happens to run from.
        with artifacts.run_lock(support_dir if status_path else "", light_key) as holder:
            if holder:
                dtcommon.log(
                    "{} is already running ({}); this run did nothing".format(light_key, holder)
                )
                if busy is not None:
                    busy.append(light_key)
                continue
            # Under the run lock, which a rollback's swap takes too, and before the light imports
            # anything: a swap in the start delay leaves this process's modules on the old build.
            if replaced_since_start():
                raise BundleReplaced(
                    "an update replaced the app before {} started".format(light_key)
                )
            dtcommon.log("check {}/{} {}: start".format(index, len(LIGHT_ORDER), light_key))
            # Under the light's lock and before it publishes, so a fresh install's first light
            # records its mode before any status.json exists to mark the directory as existing.
            # A run that finds every light busy records nothing. Later calls read the record.
            dtcommon.log(dtconfig.record_check_mode(config))
            started = dtcommon.utc_now()
            begin_footprint(light_key, config, status_path, started)
            try:
                light = run_one_check(light_key, config, bootstrap)
            finally:
                # Whatever happened, this light is no longer working: a count left beside a
                # finished verdict says the opposite. `finally` rather than a line after the
                # call, so which layer catches a failing check cannot decide whether the count
                # survives.
                progress.clear(support_dir, light_key)
                run_row = footprint.end()
            duration = (dtcommon.utc_now() - started).total_seconds()
            light["duration_seconds"] = round(duration, 1)
            record_footprint(light, run_row, status_path)
            dtcommon.log(
                "check {}/{} {}: {} in {:.1f}s".format(
                    index,
                    len(LIGHT_ORDER),
                    light_key,
                    "pass" if light["passed"] else "FAIL",
                    duration,
                )
            )
            yield light


def begin_footprint(light_key: str, config: Dict[str, Any], status_path: str, started: Any) -> None:
    """Start recording what this light costs, per child only when asked, under the watchdog
    (footprint.py)."""
    measure = footprint_store.measuring_children(config)
    # The watchdog runs on every light, measured or not, so its denylist is always read.
    footprint.begin(
        light_key,
        measure,
        footprint_store.watchdog_limits(config),
        footprint_store.watchdog_denylist(status_path, footprint_store.stamp(started)),
    )
    if measure:
        dtcommon.log("footprint: measuring each child of {} under the watchdog".format(light_key))


def record_footprint(
    light: dtcommon.Light, run_row: Optional[Dict[str, Any]], status_path: str
) -> None:
    """Add the run to footprint.json and put the light's flaky notices on it.

    `status_path` empty is a test's bare config, which records nothing, as it takes no lock.
    A record that will not write costs a log line, never the verdict.
    """
    if not status_path or run_row is None:
        return
    notices, error = footprint_store.record_run(
        status_path, light["key"], run_row, dtcommon.utc_now()
    )
    if error:
        dtcommon.log("footprint: not recorded: " + error)
    for stop in run_row.get("watchdog_stops") or []:
        light["details"].append(
            "  footprint watchdog stopped {} ({}); kept out until {}".format(
                stop["member"], stop["reason"], stop["until_utc"]
            )
        )
    if notices:
        light["notices"] = notices
        light["details"].extend(footprint_store.notice_lines(notices))
        for notice in notices:
            dtcommon.log("{}: flaky source: {}".format(light["key"], notice["text"]))


def run_one_check(light_key: str, config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
    try:
        if light_key == "apple":
            return checks_apple.check_apple(config)
        if light_key == "thirdparty":
            return checks_autopkg.check_autopkg(config, bootstrap)
        return checks_git.check_git(config)
    except Exception as check_error:  # noqa: BLE001 - fail that one light, keep the daemon alive
        return dtcommon.failed_light(
            light_key,
            LIGHT_LABELS[light_key],
            "{}: {}".format(type(check_error).__name__, check_error),
        )


# status.json's key while resolutions.json is an earlier pass's: {"error", "report_generated_utc"}.
# Matched by the app (`Status.reportNotRefreshed`).
REPORT_NOT_REFRESHED_KEY = resolutions.REPORT_NOT_REFRESHED_KEY
# The mark's error between a pass's status write and its report, and after a run stopped there.
# That mark has `"pending": true`: the app says nothing while this process holds the state lock,
# and says it once the lock is free, which is a run that stopped before its report.
REPORT_PENDING_ERROR = (
    "this pass's report was not written yet: it is being built, or the run stopped"
)
# Each light's label, for a light this process has no measurement of: a failed check, or one
# switched off.
LIGHT_LABELS = {
    "apple": checks_apple.LIGHT_LABEL,
    "git": checks_git.LIGHT_LABEL,
    "thirdparty": checks_autopkg.LIGHT_LABEL,
}


def publish_pass(
    status_path: str,
    config: Dict[str, Any],
    completed: List[dtcommon.Light],
    started: Any,
    config_loaded: Optional[float] = None,
) -> Tuple[List[dtcommon.Light], Optional[int]]:
    """Merge what has been checked so far into status.json, then refresh what reads from it.

    Called after every light rather than once at the end. The menubar watches this directory, so
    a write here is what turns one square while the slower checks are still running, and
    republishing resolutions each time is what lets somebody start on light 2's work without
    waiting for light 3.

    `completed` is every light finished this pass, not just the newest. Passing only the newest
    would let merge_with_previous stamp CARRIED_NOTE onto lights this same pass had already
    re-run, describing a verdict seconds old as kept from an earlier run.

    Returns the merged lights, and an exit code the caller should stop on - None to keep going.
    """
    # One critical section for the status write *and* the artifacts derived from it, because
    # the two have to agree with each other. Taking the lock twice with a gap between them -
    # which is what this did - leaves a window where the re-check acquires it, closes the
    # reasons a light was failing for and publishes both files, after which this run rebuilds
    # resolutions.json wholesale and puts those rows back: a status saying a light passes
    # beside a report still listing what blocks it, until some later run agrees with itself.
    #
    # Three agents overlap several times a day and each rebuilds the same derived artifacts, so
    # the lock is what makes a read and a rename one step rather than two racing ones.
    # `artifacts.state_lock` is the same lock on the same file the re-check takes, which is the
    # only reason the two serialize against each other at all.
    #
    # Dependencies are measured before the lock, once, and handed to both readers: codesign and
    # a version flag per tool read nothing the lock protects, and inside it they were run twice
    # over - once for the manifest and again for the report. Being outside, two writers can
    # finish in either order, so the manifest is ordered by `config_loaded`: see
    # `dependencies.publish_manifest`.
    as_of = time.time() if config_loaded is None else config_loaded
    verdicts = dependencies.measure_all(config, os.path.dirname(status_path), status_path)
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            # Fatal here and nowhere else: this is the write the whole run exists to make.
            dtcommon.log("FATAL status lock: " + lock_error)
            return [], EXIT_STATUS_LOCK_FAILED
        lights = merge_with_previous(completed, status_path, dtconfig.lights_off(config))
        elapsed = (dtcommon.utc_now() - started).total_seconds()
        status = build_status(lights, started, elapsed)
        # Marked in this write, whether or not an earlier pass left a mark, and cleared only once
        # the report lands: a run stopped between the two writes, or a second write refused,
        # would otherwise leave fresh lights beside the earlier pass's rows with nothing saying
        # so. An earlier pass's mark is kept as it is, since it says why its report failed.
        status[REPORT_NOT_REFRESHED_KEY] = carried_report_mark(status_path) or dict(
            report_mark(status_path, REPORT_PENDING_ERROR), pending=True
        )
        # Through the one atomic writer every artifact uses, so status.json gets its fsync
        # and a temp name `sweep_abandoned` can recognize after a killed run.
        write_error = artifacts.write_json_atomically(status_path, status)
        if write_error:
            dtcommon.log("FATAL status write: " + write_error)
            return lights, EXIT_STATUS_WRITE_FAILED
        # Best effort from here on: a derived artifact that will not write costs a window row
        # or a cached figure, never a verdict.
        publish_dependency_manifest(status_path, config, verdicts, as_of)
        resolution_error = publish_report(status_path, config, verdicts)
        if resolution_error:
            dtcommon.log("resolutions not published: " + resolution_error)
            mark_report_not_refreshed(status_path, status, resolution_error)
        else:
            clear_report_mark(status_path)
        swept = artifacts.sweep_abandoned(os.path.dirname(status_path))
        if swept:
            dtcommon.log("swept {}".format(dtcommon.counted(swept, "abandoned temp file")))
    return lights, None


def publish_report(
    status_path: str, config: Dict[str, Any], verdicts: Dict[str, dependencies.Verdict]
) -> str:
    """`resolutions.publish`, with a resolver that raises contained as the checks are: an
    exception escaping here ended the run, and the lights after it in the pass went unpublished.
    Returns why the report was not written, "" when it was."""
    try:
        return resolutions.publish(status_path, config, verdicts) or ""
    except Exception as report_error:  # noqa: BLE001 - one failed report must not end the pass
        return "building it raised {}: {}".format(type(report_error).__name__, report_error)


def carried_report_mark(status_path: str) -> Dict[str, Any]:
    """The `report_not_refreshed` mark status.json has now, or {} when it has none."""
    previous, _ = artifacts.load(status_path, resolutions.STATUS_SCHEMA)
    mark = previous.get(REPORT_NOT_REFRESHED_KEY)
    return dict(mark) if isinstance(mark, dict) else {}


def clear_report_mark(status_path: str) -> None:
    """status.json without the mark, once the report landed. Read from disk again, not this
    pass's copy, since the report's publish may have rewritten it with snooze marks."""
    status, load_error = artifacts.load(status_path, resolutions.STATUS_SCHEMA)
    if load_error or REPORT_NOT_REFRESHED_KEY not in status:
        return
    status.pop(REPORT_NOT_REFRESHED_KEY)
    write_error = artifacts.write_json_atomically(status_path, status)
    if write_error:
        # Left saying not refreshed, which is the safe way round; the next pass tries again.
        dtcommon.log("status.json not cleared of the unrefreshed report: " + write_error)


def report_mark(status_path: str, error: str) -> Dict[str, Any]:
    """The `report_not_refreshed` mark: `error`, and when the report on disk now was built."""
    report, report_error = artifacts.load(
        os.path.join(os.path.dirname(status_path), resolutions.RESOLUTIONS_FILENAME),
        resolutions.RESOLUTIONS_SCHEMA,
    )
    return {
        "error": error,
        # "" when there is no readable report at all, which the menu says as such.
        "report_generated_utc": "" if report_error else str(report.get("generated_utc", "")),
    }


def mark_report_not_refreshed(status_path: str, status: Dict[str, Any], error: str) -> None:
    """Say in status.json that resolutions.json is the one an earlier pass wrote, and when, so the
    menu does not show fresh lights beside older rows as one answer. Unknown, not empty: the rows
    on disk are left as they were. The next pass carries the key through its status write and
    takes it off once its report lands (`clear_report_mark`)."""
    status[REPORT_NOT_REFRESHED_KEY] = report_mark(status_path, error)
    write_error = artifacts.write_json_atomically(status_path, status)
    if write_error:
        dtcommon.log("status.json not marked with the unrefreshed report: " + write_error)


# Appended to a light that was skipped this pass. Added at most once however many passes skip
# it, because the menu re-scan makes partial runs a per-minute event rather than a per-hour one
# and an unguarded append grows this line without bound.
CARRIED_NOTE = "(not re-run this pass; kept from an earlier run)"


def newer_of(fresh: dtcommon.Light, previous: Optional[dtcommon.Light]) -> dtcommon.Light:
    """The more recently measured of two verdicts for the same light.

    The lock serializes the writes and says nothing about their order. Two runs of one light can
    overlap - a scheduled agent and a menu re-scan, or two re-scans - and the slower one
    finishes last, so a scan that started first could publish over a newer result and the icon
    would go backwards while looking freshly written.

    Compared on `checked_utc`, which is when the verdict was *measured* rather than when it was
    written. A kept light keeps its original stamp precisely so this comparison means
    something. Missing or unparsable on either side defers to the fresh one: an undated verdict
    cannot be shown to be older, and refusing a write on a stamp nobody can read would strand
    the light for ever.
    """
    if previous is None:
        return fresh
    fresh_stamp = str(fresh.get("checked_utc") or "")
    previous_stamp = str(previous.get("checked_utc") or "")
    if not fresh_stamp or not previous_stamp:
        return fresh
    if fresh_stamp >= previous_stamp:
        return fresh
    dtcommon.log(
        "{}: kept the verdict from {} over an older scan that finished later ({})".format(
            light_key_of(previous), previous_stamp, fresh_stamp
        )
    )
    return previous


def light_key_of(light: Mapping[str, Any]) -> str:
    """The key, for a log line about a light that may have come off disk.

    `Mapping` because it only reads, and because a `Light` is not a `Dict[str, Any]`: a
    TypedDict is assignable to the read-only type and to no mutable one.
    """
    return str(light.get("key", "?"))


def merge_with_previous(
    fresh: List[dtcommon.Light], status_path: str, lights_off: Sequence[str] = ()
) -> List[dtcommon.Light]:
    """Always emit all three lights in LIGHT_ORDER so the icon's squares never shift position.

    A check skipped by --only keeps its previous verdict, annotated with the run it
    came from; with no previous status to keep, it lands as an explicit unknown-and-failing
    light rather than silently vanishing from the array.

    A light in `lights_off` is recorded as off whatever this pass or an earlier one measured:
    a kept verdict would describe a light nobody asked for, and `all_pass` would count it.
    """
    by_key = {light["key"]: light for light in fresh}
    previous, previous_stamp = read_previous_lights(status_path)
    ordered: List[dtcommon.Light] = []
    for light_key in LIGHT_ORDER:
        if light_key in lights_off:
            ordered.append(dtcommon.off_light(light_key, LIGHT_LABELS[light_key]))
            continue
        if light_key in by_key:
            ordered.append(newer_of(by_key[light_key], previous.get(light_key)))
            continue
        carried = previous.get(light_key)
        if carried is None:
            ordered.append(
                dtcommon.failed_light(light_key, light_key, "never run; no earlier verdict to keep")
            )
            continue
        details = list(carried["details"])
        if CARRIED_NOTE not in details:
            details.append(CARRIED_NOTE)
        carried["details"] = details
        # A status.json written before checked_utc existed has none, so date the verdict from
        # the run that produced it. Losing a light's age would make a kept verdict look as
        # fresh as the one just re-run, which is the whole thing this field exists to prevent.
        if not carried.get("checked_utc"):
            carried["checked_utc"] = previous_stamp
        carried.setdefault("duration_seconds", 0.0)
        # A status.json from before coverage existed: nothing is known to have been skipped.
        carried.setdefault("coverage", [])
        ordered.append(carried)
    return ordered


def read_previous_lights(status_path: str) -> Tuple[Dict[str, dtcommon.Light], str]:
    """(lights by key, that file's generated_utc). Best effort: a missing or corrupt previous
    status just means nothing to keep. The stamp is returned for use as a fallback
    per-light date, and is empty when the file could not be read."""
    try:
        with open(status_path) as status_handle:
            previous = json.load(status_handle)
    # RecursionError: nested past the decoder's depth, which is no ValueError.
    except (OSError, ValueError, RecursionError):
        return {}, ""
    if not isinstance(previous, dict):
        return {}, ""
    stamp = previous.get("generated_utc")
    carried: Dict[str, dtcommon.Light] = {}
    for light in previous.get("lights", []):
        if isinstance(light, dict) and isinstance(light.get("key"), str):
            # We wrote this file ourselves; cast beats re-validating every field.
            carried[light["key"]] = cast(dtcommon.Light, light)
    return carried, stamp if isinstance(stamp, str) else ""


def publish_dependency_manifest(
    status_path: str,
    config: Dict[str, Any],
    verdicts: Dict[str, dependencies.Verdict],
    as_of: float,
) -> None:
    """Write dependencies.json beside status.json for the app's Preferences window.

    The window renders this instead of hard-coding versions and paths in Swift, so what a user
    sees is exactly what the daemon enforced on this machine, this run.
    """
    publish_error = dependencies.publish_manifest(status_path, config, verdicts, as_of)
    if publish_error:
        dtcommon.log("dependency manifest not published: " + publish_error)


def build_status(lights: List[dtcommon.Light], started: Any, elapsed: float) -> Dict[str, Any]:
    return {
        "schema": STATUS_SCHEMA_VERSION,
        "generated_utc": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "duration_seconds": round(elapsed, 1),
        # Only the lights that are on: one switched off has no verdict to count.
        "all_pass": dtcommon.lights_all_pass(lights),
        "lights": lights,
    }


if __name__ == "__main__":
    # Its children run in sessions of their own, so a stop meant for this process stops them too.
    child_usage.stop_children_on_signals()
    sys.exit(main(sys.argv))
