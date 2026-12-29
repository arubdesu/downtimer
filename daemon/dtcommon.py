"""Shared helpers: subprocess wrapping, concurrency, UTC stamps, lights, preferences, retries."""

import concurrent.futures
import datetime
import getpass
import os
import plistlib
import random
import subprocess
import sys
import threading
import time
import xml.parsers.expat
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NotRequired,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
    TypeVar,
)

# managed_python3 ships pyobjc, so CFPreferences is available and is the correct way to read
# settings: it applies the full search order, including the managed (MDM) layer, in one call.
# The manual layering below is the fallback for interpreters without pyobjc (/usr/bin/python3).
try:
    # pyobjc ships no stubs or py.typed marker, so mypy --strict needs the import muted.
    # `unused-ignore` is muted alongside it: whether the ignore is needed depends on whether
    # pyobjc is installed wherever mypy runs, and it is absent under /usr/bin/python3.
    from CoreFoundation import (  # type: ignore[import-untyped,unused-ignore]  # noqa: F401
        CFPreferencesAppValueIsForced,
        CFPreferencesCopyAppValue,
        CFPreferencesCopyValue,
        kCFPreferencesAnyHost,
        kCFPreferencesCurrentUser,
    )

    PYOBJC_AVAILABLE = True
except ImportError:  # pragma: no cover - depends on which interpreter is running
    PYOBJC_AVAILABLE = False

# Stdlib-only modules, so neither imports this one back: what a light run cost (T8).
import child_usage  # noqa: E402
import footprint  # noqa: E402
import transfer_bytes  # noqa: E402

DEFAULT_TIMEOUT_SECONDS = 120
LOG_DIRECTORY = "~/Library/Logs/Downtimer"
# Set by tools/footprint_run.py, so a measuring run against a copy of the support folder logs
# beside the copy and never into the operator's log.
LOG_DIRECTORY_ENV = "DOWNTIMER_LOG_DIRECTORY"
# launchd cannot expand ~ or $HOME inside a plist, so rather than have some installer rewrite
# StandardOutPath per machine, the daemon owns its own log file and computes the path itself.
# That keeps the LaunchAgent plists static and therefore packageable as-is.
LOG_MAX_BYTES = 5 * 1024 * 1024
# Two settings, not a ladder. The distinction that survives contact is audience - somebody
# watching a run versus somebody diagnosing one - and levels beyond that get used to encode
# importance, which is what makes a five-level scheme decay into everything at one level.
#
# What belongs at the default level has an objective definition rather than a taste call: the
# **T**-marked stages in `docs/control-flow.md` are the 2,000-foot view, so a stage on that
# diagram logs by default and anything underneath one is debug. Errors are deliberately not a
# level here - anything a person must act on already reaches them as a red light with the
# reason, and a second copy in a channel nobody watches is not a second chance to notice it.
LOG_LEVEL_ENV = "DOWNTIMER_LOG"
LOG_SUBSYSTEM_ENV = "DOWNTIMER_LOG_SUBSYSTEM"
LEVEL_DEBUG = "debug"
# `apple: signals`, `autopkg: recipe checks`, `git: dependencies` - every stage label already
# names its subsystem before the colon, so narrowing needs no new vocabulary. Lines with no
# prefix are the run's own spine (`run start`, `check 1/3 ...`) and are never filtered out:
# hiding those would leave a filtered log with no way to tell a skipped stage from a fast one.
SUBSYSTEM_SEPARATOR = ": "
_log_handle: Optional[Any] = None
# Held across both writes in log(). Checks fan out over threads now, and two half-lines spliced
# together is worse than useless in the one artifact used to explain a slow run.
_log_lock = threading.Lock()
PREFERENCES_DOMAIN = "com.github.arubdesu.downtimer"
# A retry "set" is a burst of closely-spaced attempts; between sets we pause for far longer, on
# the theory that a source down for 8 seconds is having a blip and a source down for 2 minutes
# is having an outage that hammering will not fix.
FALLBACK_RETRY_POLICY: Dict[str, Any] = {
    "attempts_per_set": 3,
    "sets": 2,
    "initial_backoff_seconds": 2.0,
    "backoff_multiplier": 2.0,
    "pause_between_sets_seconds": 120.0,
}
MANAGED_PREFERENCES_DIR = "/Library/Managed Preferences"
DEVICE_PREFERENCES_DIR = "/Library/Preferences"
# Everything plistlib.load raises on a file it cannot use, measured under 3.9 and 3.14. Three are
# not ValueErrors: expat's error for truncated XML, LookupError for an unknown encoding, and
# AttributeError from plistlib's own <date> parser - and one escaping a scan fails its whole
# light with a message naming no file. CoreFoundation accepts some files expat refuses, a `--`
# inside a comment among them. AttributeError is why a try around a read contains only the read.
# binary_version is stdlib-only and keeps an equal copy; test_plist_read_errors checks them equal.
PLIST_READ_ERRORS = (OSError, ValueError, xml.parsers.expat.ExpatError, LookupError, AttributeError)


class Light(TypedDict):
    """One indicator square's worth of state, serialized straight into status.json."""

    key: str
    label: str
    passed: bool
    summary: str
    details: List[str]
    # Per-light, because --only exists: after an apple-only pass the run's generated_utc is
    # seconds old while git's verdict can be hours old, and one timestamp for the file cannot
    # say that. Kept untouched by merge_with_previous so it always dates the check
    # that produced the verdict, not the run that copied it.
    checked_utc: str
    # How long this light took. The orchestrator already measured it for its log line; keeping
    # it is what lets anything downstream say "about half a minute" before a re-scan is clicked.
    # 0.0 until run_all_checks stamps it, since make_light is called from inside the check.
    duration_seconds: float
    # Why it is failing, one entry per reason, keyed rather than worded. This is what lets a
    # re-check clear the specific thing it verified instead of retiring the whole verdict.
    failures: List["LightFailure"]
    # What this run could not see because a tool it reads is missing, one entry per tool. Empty
    # when the light saw everything it reads; never a verdict by itself (see CoverageGap).
    coverage: List["CoverageGap"]
    # True on a light the operator switched off (the Git light while `GitLightEnabled` is not
    # true): no verdict, kept or fresh, and never counted in `all_pass`. Absent on every other
    # light. `passed` stays False beside it, so a reader that ignores this key fails closed.
    off: NotRequired[bool]
    # Sources that keep failing, from footprint.json's retry record (footprint_store): each
    # names the source and the age of the result the light kept. Never a reason to fail.
    notices: NotRequired[List["LightNotice"]]
    # What the light could not verify, also in `summary`; kept apart because a snooze rewrites
    # the summary from the reasons (`snoozes.apply`). Light 1's unverified SOFA comparisons.
    caveat: NotRequired[str]


class LightNotice(TypedDict):
    """One flaky source on a light: `source` is its retry label, `text` what the menu shows."""

    source: str
    text: str
    # When the source last answered, or "" when footprint.json holds no answer from it.
    kept_result_utc: str


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def utc_stamp() -> str:
    """RFC3339 UTC, second precision - what both status.json and stdout logging use."""
    return utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")


def age_seconds(stamp: str) -> Optional[float]:
    """How long ago `utc_stamp` wrote this, or None when it did not write it.

    The inverse of the line above, and the reason it is here rather than in the one module that
    needed it first: an artifact's own timestamp is how every reader tells a live figure from
    an abandoned one, and each of them parsing the format again is how one of them ends up
    parsing it differently.
    """
    written = parse_utc_stamp(stamp)
    return None if written is None else (utc_now() - written).total_seconds()


def parse_utc_stamp(stamp: str) -> Optional[datetime.datetime]:
    """The moment a `utc_stamp`-format string names, or None when it names none.

    Apple's store lookup dates a release in the same format (`currentVersionReleaseDate`), so a
    store date and an artifact's own stamp are read by one parser.
    """
    try:
        written = datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return None
    return written.replace(tzinfo=datetime.timezone.utc)


def open_log_file(label: str) -> Optional[str]:
    """Route log() to ~/Library/Logs/Downtimer/<label>.log as well as stdout.

    Returns an error string if the file could not be opened; logging then stays stdout-only
    rather than failing the run, since a missing log is never worth a red light.
    """
    global _log_handle
    directory = os.path.expanduser(os.environ.get(LOG_DIRECTORY_ENV) or LOG_DIRECTORY)
    target = os.path.join(directory, "{}.log".format(label))
    try:
        os.makedirs(directory, exist_ok=True)
        # Single-generation rotation: enough to keep a run's context without unbounded growth.
        if os.path.exists(target) and os.path.getsize(target) > LOG_MAX_BYTES:
            os.replace(target, target + ".1")
        _log_handle = open(target, "a", encoding="utf-8")
    except OSError as log_error:
        _log_handle = None
        return "{}: {}".format(target, log_error)
    return None


def debug_enabled() -> bool:
    """Read per call rather than cached, so a long-running app sees a change without relaunch."""
    return os.environ.get(LOG_LEVEL_ENV, "").strip().lower() == LEVEL_DEBUG


def selected_subsystems() -> Set[str]:
    """Empty means everything; `DOWNTIMER_LOG_SUBSYSTEM=apple,git` narrows to those."""
    raw = os.environ.get(LOG_SUBSYSTEM_ENV, "")
    return {part.strip().lower() for part in raw.split(",") if part.strip()}


def subsystem_of(message: str) -> str:
    """The label before the first `: `, or "" for a line that belongs to the run rather than a
    subsystem. Only the prefix is considered, so a colon inside a detail string cannot make one
    stage look like another subsystem."""
    head = message.split(SUBSYSTEM_SEPARATOR, 1)[0]
    # A prefix with whitespace in it is prose, not a label: "resigning to stale data - ..." has
    # a colon further along and must not be read as a subsystem called "sofa-feed resigning".
    return head.lower() if head and " " not in head else ""


def log_debug(message: str) -> None:
    """Detail below a stage on the control-flow diagram. Silent unless DOWNTIMER_LOG=debug."""
    if debug_enabled():
        log(message)


def log(message: str) -> None:
    """Timestamped line to stdout and, once open_log_file() has run, to the log file too."""
    selected = selected_subsystems()
    subsystem = subsystem_of(message)
    if selected and subsystem and subsystem not in selected:
        return
    line = "{} {}".format(utc_stamp(), message)
    with _log_lock:
        print(line, flush=True)
        if _log_handle is not None:
            try:
                _log_handle.write(line + "\n")
                _log_handle.flush()
            except OSError:
                pass  # a broken log must never interrupt a check


# The value in `run`'s `extra_env` that removes a variable from the child's environment. A NUL,
# which no environment value can contain, so it can never be meant literally.
UNSET_ENV = "\x00"


def run(
    argv: Sequence[str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    cwd: Optional[str] = None,
    stdin_text: Optional[str] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    """Run argv, never raise; returns (returncode, stdout, stderr), rc 124 on timeout.

    `stdin_text` exists for callers handing over a list too long or too quote-prone for argv -
    every path in /Applications, say. It is written and the pipe closed, so a child reading to EOF
    terminates on its own rather than waiting on a writer that never goes away.

    `extra_env` is merged over the inherited environment, for callers that need a child to
    behave non-interactively; a value of `UNSET_ENV` removes that variable instead. Merged
    rather than replacing: a child handed a bare environment loses PATH and the user's own
    configuration, which is a different bug.
    """
    environment = child_environment(extra_env)
    # Every curl reports the body bytes it received on a marked stderr line (transfer_bytes),
    # and a transfer nothing can count is recorded by name: never 0 (rule 2).
    command, sizing = transfer_bytes.instrument(argv)
    unmeasured = transfer_bytes.unmeasured_source(command)
    if unmeasured:
        footprint.note_unmeasured(unmeasured)
    # During a light the footprint watchdog sees every child: with per-child measurement its
    # three limits, without it the wall-time limit alone (footprint.child_plan).
    limits, measure, kept_out = footprint.child_plan(command)
    if kept_out:
        # Answered as a timeout, which every caller already handles as "no answer this run".
        log("footprint: {}: {}".format(footprint.member_key(command), kept_out))
        return 124, "", kept_out
    stdin_bytes = None if stdin_text is None else stdin_text.encode("utf-8")
    if child_usage.stopping():
        # Answered as a timeout, as a kept-out child is: no answer this run.
        return 124, "", "not started, because this process is stopping: " + argv[0]
    if limits is not None and measure:
        code, stdout, stderr = run_measured(command, timeout, limits, cwd, stdin_bytes, environment)
    else:
        # The watchdog's wall limit, when it is shorter than the caller's own timeout, is the
        # deadline: the child's process group is stopped at it (`run_grouped`), and the stop is
        # the watchdog's rather than a caller's timeout.
        wall = limits["wall_seconds"] if limits is not None else 0
        watchdog_first = 0 < wall < timeout
        try:
            completed = run_grouped(
                command, cwd, environment, stdin_bytes, wall if watchdog_first else timeout
            )
        except subprocess.TimeoutExpired:
            if watchdog_first:
                stopped = child_usage.wall_stop(wall, wall)
                footprint.note_stop(command, stopped)
                code, stdout, stderr = watchdog_stopped(command, "", stopped)
            else:
                code, stdout, stderr = (
                    124,
                    "",
                    "timed out after {}s: {}".format(timeout, " ".join(argv)),
                )
        except child_usage.Stopping as refused:
            code, stdout, stderr = 124, "", str(refused)
        except OSError as os_error:
            code, stdout, stderr = 127, "", "could not execute {}: {}".format(argv[0], os_error)
        else:
            code = completed.returncode
            stdout = completed.stdout.decode("utf-8", "replace")
            stderr = completed.stderr.decode("utf-8", "replace")
    if sizing:
        stderr, size = transfer_bytes.take_size(stderr)
        footprint.note_transfer(transfer_bytes.curl_source(command), size)
    return code, stdout, stderr


def child_environment(extra_env: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """The inherited environment with `extra_env` over it, or None (inherit) when it is empty."""
    if not extra_env:
        return None
    environment = dict(os.environ)
    environment.update(extra_env)
    # A variable `extra_env` sets to `UNSET_ENV` is removed rather than set.
    for name in [name for name, value in extra_env.items() if value == UNSET_ENV]:
        environment.pop(name, None)
    return environment


def run_piped(
    first: Sequence[str],
    second: Sequence[str],
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    cwd: Optional[str] = None,
    stdin_text: Optional[str] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> Tuple[int, str, str]:
    """`first | second`, never raises: (first's exit when not 0, else second's; second's stdout;
    both stderrs), rc 124 on timeout.

    For an output too large to hold: `first`'s stdout reaches `second` through an OS pipe and never
    enters this process, so the only output read here is `second`'s. `stdin_text` goes to
    `first`. Each child is in a session of its own and recorded as `run`'s are, and a timeout or an
    exception stops both groups. The footprint watchdog keeps either out as it does for `run`, and
    its wall limit is the deadline when it is shorter than `timeout`. Per-child counters are not
    read for the two, so the watchdog's CPU and memory limits do not apply to them: their CPU and
    peak still count in the light's children totals, which the kernel keeps for every reaped child.
    """
    environment = child_environment(extra_env)
    # A list comprehension: the watchdog's plan for each of the two.
    plans = [footprint.child_plan(command) for command in (first, second)]
    for command, (_, _, kept_out) in zip((first, second), plans):
        if kept_out:
            log("footprint: {}: {}".format(footprint.member_key(command), kept_out))
            return 124, "", kept_out
    limits = plans[0][0]
    wall = limits["wall_seconds"] if limits is not None else 0
    watchdog_first = 0 < wall < timeout
    if child_usage.stopping():
        return 124, "", "not started, because this process is stopping: " + first[0]
    stdin_bytes = None if stdin_text is None else stdin_text.encode("utf-8")
    try:
        producer = child_usage.spawn(first, cwd, environment, stdin_bytes is not None)
    except child_usage.Stopping as refused:
        return 124, "", str(refused)
    except OSError as os_error:
        return 127, "", "could not execute {}: {}".format(first[0], os_error)
    try:
        consumer = child_usage.spawn(second, cwd, environment, False, stdin_from=producer.stdout)
    except BaseException as failed:
        child_usage.stop_and_reap(producer)
        if isinstance(failed, child_usage.Stopping):
            return 124, "", str(failed)
        if isinstance(failed, OSError):
            return 127, "", "could not execute {}: {}".format(second[0], failed)
        raise
    # This process's copy of the read end is closed, so a `second` that exits early ends `first`
    # with SIGPIPE rather than leaving it blocked on a full pipe.
    if producer.stdout is not None:
        producer.stdout.close()
    try:
        return wait_piped(producer, consumer, stdin_bytes, wall if watchdog_first else timeout)
    except subprocess.TimeoutExpired:
        if watchdog_first:
            stopped = child_usage.wall_stop(wall, wall)
            footprint.note_stop(first, stopped)
            return watchdog_stopped(first, "", stopped)
        return (
            124,
            "",
            "timed out after {}s: {} | {}".format(timeout, " ".join(first), " ".join(second)),
        )
    finally:
        child_usage.untrack(producer.pid)
        child_usage.untrack(consumer.pid)


def wait_piped(
    producer: "subprocess.Popen[bytes]",
    consumer: "subprocess.Popen[bytes]",
    stdin_bytes: Optional[bytes],
    timeout: float,
) -> Tuple[int, str, str]:
    """`run_piped`'s wait, from both children's start to their reap. Raises TimeoutExpired once both
    groups are stopped, and stops both on any other exception before it propagates."""
    deadline = time.monotonic() + timeout
    producer_errors: List[bytes] = []
    pipes = [child_usage.drain(producer.stderr, producer_errors)]
    writer = child_usage.feed(producer.stdin, stdin_bytes)
    if writer is not None:
        pipes.append(writer)
    try:
        stdout, stderr = consumer.communicate(timeout=timeout)
        producer.wait(timeout=max(0.0, deadline - time.monotonic()))
    except BaseException:
        for process in (producer, consumer):
            child_usage.stop_and_reap(process)
        raise
    # One grace for both threads: git has exited, so they end at once unless a descendant holds
    # a pipe.
    grace_deadline = time.monotonic() + child_usage.READER_GRACE_SECONDS
    for thread in pipes:
        thread.join(max(0.0, grace_deadline - time.monotonic()))
    if producer.stderr is not None and not pipes[0].is_alive():
        producer.stderr.close()
    code = producer.returncode if producer.returncode != 0 else consumer.returncode
    errors = b"".join(producer_errors) + stderr
    return code, stdout.decode("utf-8", "replace"), errors.decode("utf-8", "replace")


def run_grouped(
    command: Sequence[str],
    cwd: Optional[str],
    environment: Optional[Dict[str, str]],
    stdin_bytes: Optional[bytes],
    timeout: float,
) -> "subprocess.CompletedProcess[bytes]":
    """`subprocess.run` with the child in a session of its own, so a timeout stops everything it
    started: `subprocess.run` kills the child's pid alone, and a timed-out `autopkg` left its `curl`
    and `hdiutil` running. Raises TimeoutExpired after the stop, and OSError as Popen does."""
    # Recorded until reaped, so a signal stopping this process stops the group too.
    process = child_usage.spawn(command, cwd, environment, stdin_bytes is not None)
    try:
        stdout, stderr = process.communicate(stdin_bytes, timeout=timeout)
    except subprocess.TimeoutExpired:
        child_usage.stop(process)
        try:
            # Whatever the group wrote before it stopped; a descendant in a session of its own
            # can hold the pipes open, so the wait for them is bounded.
            process.communicate(timeout=child_usage.READER_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            pass
        # Bounded: a child a SIGKILL does not end is left unreaped, and this still times out.
        child_usage.reap(process)
        raise
    except BaseException:
        # Any other exception out of the wait (OSError, MemoryError, a KeyboardInterrupt with
        # no handler) stops the group too: only untracked, the child ran on.
        child_usage.stop_and_reap(process)
        raise
    finally:
        child_usage.untrack(process.pid)
    return subprocess.CompletedProcess(list(command), process.returncode, stdout, stderr)


def run_measured(
    command: Sequence[str],
    timeout: int,
    limits: child_usage.Limits,
    cwd: Optional[str],
    stdin_bytes: Optional[bytes],
    environment: Optional[Dict[str, str]],
) -> Tuple[int, str, str]:
    """`run`'s answer for a child measured by `child_usage`, its counters handed to `footprint`
    and a watchdog stop logged; a stop answers as a timeout."""
    try:
        measured = child_usage.run_measured(
            command, timeout, limits, cwd=cwd, stdin_bytes=stdin_bytes, env=environment
        )
    except child_usage.Stopping as refused:
        return 124, "", str(refused)
    except OSError as os_error:
        return 127, "", "could not execute {}: {}".format(command[0], os_error)
    footprint.note_child(
        command, measured["usage"], measured["stopped"], measured["measuring_seconds"]
    )
    stdout = measured["stdout"].decode("utf-8", "replace")
    stderr = measured["stderr"].decode("utf-8", "replace")
    if measured["stopped"]:
        return watchdog_stopped(command, stdout, measured["stopped"])
    if measured["timed_out"]:
        return 124, "", "timed out after {}s: {}".format(timeout, " ".join(command))
    return measured["code"], stdout, stderr


def watchdog_stopped(command: Sequence[str], stdout: str, stopped: str) -> Tuple[int, str, str]:
    """A child the watchdog stopped, logged and answered as a timeout (exit 124)."""
    log(
        "footprint: watchdog stopped {}: {}; kept out for {}h".format(
            footprint.member_key(command), stopped, footprint.WATCHDOG_HOLD_SECONDS // 3600
        )
    )
    return 124, stdout, "stopped by the footprint watchdog: " + stopped


# Threads, not processes: every parallel stage here waits on a subprocess or a socket, so the
# GIL is released for the part that takes the time and a process pool would only add pickling and
# interpreter startup. The ceiling is deliberately below the core count - these workers each spawn
# a child of their own, so the real concurrency is double what the number suggests.
PARALLEL_WORKER_CEILING = 6

Item = TypeVar("Item")
Outcome = TypeVar("Outcome")


def in_parallel(
    work: Callable[[Item], Outcome],
    items: Sequence[Item],
    ceiling: int = PARALLEL_WORKER_CEILING,
    on_complete: Optional[Callable[[int, int], None]] = None,
) -> List[Outcome]:
    """`[work(item) for item in items]`, run concurrently, returned in the order given.

    Order is preserved however the threads interleave. Several callers publish their results
    straight into a light's details, and a list that reshuffled run to run would make every diff
    and every comparison with a kept verdict noise. `work` must therefore not mutate shared state;
    each caller passes a function that only reads its item and returns a value.

    An empty sequence never starts a pool, and a single item runs inline, so the cheap cases stay
    free. Exceptions propagate once the pool has drained, as they would sequentially; a
    KeyboardInterrupt or exit cancels the items not started and does not wait for the rest.

    The main thread waits for the items in steps of `child_usage.STOP_POLL_SECONDS`, so a stop
    signal the kernel delivered to a worker thread is handled within one step.

    `on_complete(finished, total)` is called on the main thread as each item finishes, and is
    the one place shared state may be written - which is why it lives here rather than inside a
    caller's `work`. The counter is this loop's own, so no caller has to invent a lock to learn
    how far along a stage is. It is called for the inline cases too, or a one-item stage would
    be the only one that reports nothing.
    """
    if not items:
        return []
    if len(items) == 1:
        outcome = [work(items[0])]
        if on_complete:
            on_complete(1, 1)
        return outcome
    workers = max(1, min(len(items), ceiling, os.cpu_count() or 2))

    def unless_stopping(item: Item) -> Outcome:
        # An item a worker picks up after a stop signal is not started: the handler's grace
        # frees a worker by stopping the running item's child, before the main thread can cancel.
        if child_usage.stopping():
            raise child_usage.Stopping("not started, because this process is stopping")
        return work(item)

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
    try:
        pending = [pool.submit(unless_stopping, item) for item in items]
        waiting = set(pending)
        finished = 0
        while waiting:
            # Bounded, so the main thread is back in Python every `STOP_POLL_SECONDS` and runs
            # a stop signal's handler: the kernel can deliver the signal to a worker thread,
            # and a main thread blocked on a future with no timeout ran the handler only once
            # an item finished, so Control-C waited for the running one.
            done, waiting = concurrent.futures.wait(
                waiting,
                timeout=child_usage.STOP_POLL_SECONDS,
                return_when=concurrent.futures.FIRST_COMPLETED,
            )
            for _ in done:
                finished += 1
                if on_complete:
                    on_complete(finished, len(pending))
        # Drained above, so this raises the first exception in argument order rather than in
        # completion order - the same one `pool.map` would have raised.
        outcomes = [future.result() for future in pending]
    except Exception:
        pool.shutdown()
        raise
    except BaseException:
        # Control-C (KeyboardInterrupt) or an exit: the items not started yet are canceled
        # rather than run while the process is on its way out, and the running ones not waited
        # for; the stop handler has already stopped their children.
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    return outcomes


class LightFailure(TypedDict):
    """One reason a light is failing, as something other than a sentence.

    A light's summary is prose, and prose is where this used to stop: `3 of 89 repos need
    attention` says what happened and nothing can map it back to the rows that caused it. So
    closing the findings left the square failing until a whole light ran again, and a re-check
    could only retire a verdict rather than clear the reason it was failing for.

    `reason` is a stable key, never the wording - the text is free to be reworded without
    breaking anything that matches on it. `category` ties the reason to the findings that would
    close it, and empty means nothing can: a fail-closed reason like "nothing verified" has no
    category and is cleared only by measuring again.
    """

    reason: str
    text: str
    category: str
    count: int


class CoverageGap(TypedDict):
    """One tool a light could not use this run, and what the light therefore did not check.

    A failure says why a light fails; this says what a light did *not look at*, which rule 2
    requires to be stated rather than left to read as current. `tool` is the dependency's name
    in dependencies.py and the stable key the app's call to action is matched on. `unseen` keys
    each check skipped; `unseen_text` names them for a person. `would_add_count` is how many
    items the light would have compared with the tool present, counted this run, or None where
    nothing countable exists (light 1's SOFA verdict is one comparison, not a count).
    `would_add_detail` splits that count by kind, and a kind the run could not count is absent
    from it rather than zero; the app's setup hints read a kind's figure from here, and an absent
    one sends them back to their wording without a number. `would_add_count` is None whenever a
    kind is absent, because the sum of the rest would understate it. `blocks` is whether the
    light failed for it, which only full mode does.
    """

    tool: str
    # `missing` (nothing at its path) or `unusable` (present, refused by its pin or floor).
    tool_state: str
    unseen: List[str]
    unseen_text: str
    text: str
    would_add_count: Optional[int]
    would_add_detail: Dict[str, int]
    blocks: bool


# A gap that is a condition of this run rather than a tool's absence, by its `tool_state`, and the
# words the summary puts in parentheses in place of "<tool> <state>". download_gate.py's reasons.
CONDITION_TEXT: Dict[str, str] = {
    "low_data": "low data connection",
    "low_power": "Low Power Mode",
}


# How a summary names a tool to a person, by its name in dependencies.py; Setup uses the same names.
TOOL_NAMES: Dict[str, str] = {
    "autopkg": "AutoPkg",
    "osqueryi": "osquery",
    "macadmins_extension": "the macadmins osquery extension",
}


def degrades(gap: CoverageGap) -> bool:
    """Whether the light ran without a tool that is not installed, and did not fail for it."""
    return gap.get("tool_state") == "missing" and not gap.get("blocks")


def partly_checked(gaps: Sequence[CoverageGap]) -> str:
    """`Partly checked: AutoPkg missing. `, ahead of a degraded light's summary; "" for any other.

    Every place that writes a light's summary starts it with this, so a square that passes with a
    tool missing never reads as everything checked.
    """
    names = [TOOL_NAMES.get(gap["tool"], gap["tool"]) for gap in gaps if degrades(gap)]
    if not names:
        return ""
    if len(names) > 1:
        names = [", ".join(names[:-1]), names[-1]]
    return "Partly checked: {} missing. ".format(" and ".join(names))


def passing_summary(current: str, unseen: str, gaps: Sequence[CoverageGap]) -> str:
    """A passing light's summary: `current`, then `unseen`, what this run did not check."""
    partly = partly_checked(gaps)
    if not unseen:
        return partly + current
    return partly + current + ("; " if partly else " as far as checked; ") + unseen


def coverage_summary(gaps: List[CoverageGap]) -> str:
    """`not checked: SOFA's release, CVE and beta data for this macOS`.

    Two tools that each prevent the same check, osqueryi and its extension, are one clause. The
    reason follows in parentheses unless it is a tool `partly_checked` names. A condition reads as
    its words: `not checked: third-party recipe checks (low data connection)`.
    """
    reasons_by_clause: Dict[str, List[str]] = {}
    for gap in gaps:
        reasons = reasons_by_clause.setdefault(gap["unseen_text"], [])
        if not degrades(gap):
            state = "{} {}".format(gap["tool"], gap["tool_state"])
            reasons.append(CONDITION_TEXT.get(gap["tool_state"]) or state)
    if not reasons_by_clause:
        return ""
    return "not checked: " + "; ".join(
        clause + (" ({})".format(", ".join(reasons)) if reasons else "")
        for clause, reasons in reasons_by_clause.items()
    )


def plural_category(count: int) -> str:
    """The CLDR plural category of `count` in English: "one" for exactly 1, else "other".

    The one place a count picks a wording. A localization layer replaces this with its locale's
    rules (a language with "few" or "many" adds categories) and looks a message up by key and
    category instead of taking the English forms passed to `plural_form`.
    """
    return "one" if count == 1 else "other"


def plural_form(count: int, singular: str, plural: str = "") -> str:
    """`singular` or `plural` for `count`; `plural` defaults to `singular` plus "s".

    Give `plural` for a noun that does not take an s ("repository", "repositories") and for a
    verb that agrees with the noun before it ("app has", "apps have").
    """
    return singular if plural_category(count) == "one" else (plural or singular + "s")


def counted(count: int, singular: str, plural: str = "") -> str:
    """ "1 app", "0 apps", "2 apps": a count with its noun agreeing."""
    return "{} {}".format(count, plural_form(count, singular, plural))


def failure(reason: str, text: str, category: str = "", count: int = 0) -> LightFailure:
    """One structured reason, so the summary and the accounting come from the same place."""
    return {"reason": reason, "text": text, "category": category, "count": count}


def failure_summary(failures: List[LightFailure]) -> str:
    """The sentence a light shows, built from its reasons rather than kept beside them."""
    return "; ".join(entry["text"] for entry in failures)


def make_light(
    key: str,
    label: str,
    passed: bool,
    summary: str,
    details: List[str],
    failures: Optional[List[LightFailure]] = None,
) -> Light:
    return {
        "key": key,
        "label": label,
        "passed": passed,
        "summary": summary,
        "details": details,
        "checked_utc": utc_stamp(),
        "duration_seconds": 0.0,
        # Empty for a passing light, and for one whose check could not run far enough to say
        # why. A consumer reads this to know *what* would clear the square, so an empty list on
        # a failing light means "nothing here can tell you" rather than "nothing is wrong".
        "failures": list(failures or []),
        "coverage": [],
    }


def failed_light(key: str, label: str, reason: str) -> Light:
    """Fail-closed helper: a check that could not run is a red light, not a silent pass."""
    return make_light(key, label, False, reason, ["Check could not complete: " + reason])


def off_light(key: str, label: str) -> Light:
    """A light the operator switched off. It states no verdict: not the last one it measured,
    which would describe repositories nobody asked about, and not a pass."""
    light = make_light(key, label, False, "off: not checked while the light is turned off", [])
    light["off"] = True
    return light


def lights_all_pass(lights: Sequence[Mapping[str, Any]]) -> bool:
    """`all_pass`: every light that is on passes. No light on is not everything passing."""
    # Comprehension: the lights the operator has not switched off.
    on = [light for light in lights if not light.get("off")]
    return bool(on) and all(bool(light.get("passed")) for light in on)


def version_is_below(found: str, minimum: str) -> bool:
    """Whether `found` is below `minimum`, compared at a common width.

    `version_tuple` alone is not enough for a verdict: `(1, 2) < (1, 2, 0)` is true in Python
    and false in every sense anybody means, so `3.14` read as below a `3.14.0` floor and a
    dependency that satisfies its minimum was reported as failing it. `cli_tools` had already
    learned this and padded before comparing; this is that padding, in the one place both can
    use, so the next caller inherits it instead of rediscovering it.

    Empty on either side is not below: unknown is not a verdict, and callers that care about
    unknown check for it before asking this.
    """
    if not found or not minimum:
        return False
    return version_key(found) < version_key(minimum)


def version_key(version: str) -> Tuple[int, ...]:
    """`version_tuple` with trailing zeros dropped: the key for every ordering of versions.

    Comparing these with `<`, `<=`, `>` or `max` is comparing at a common width, so `1.2` and
    `1.2.0` are equal. Ordering raw `version_tuple`s files an installed `14.5` behind a listed
    `14.5.0`, and a copy at `1.2.0` beside a running `1.2` as a newer one the shell is not using.
    `""` and `"0"` both key to `()`, below every real version, as `version_tuple` ranks them.
    """
    parts = version_tuple(version)
    while parts and parts[-1] == 0:
        parts = parts[:-1]
    return parts


def version_tuple(version: str) -> Tuple[int, ...]:
    """'26.6.2' -> (26, 6, 2); non-numeric trailing junk (beta suffixes) is dropped per-part."""
    parts: List[int] = []
    for chunk in version.strip().split("."):
        digits = ""
        for character in chunk:
            if not character.isdigit():
                break
            digits += character
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def sw_vers() -> Dict[str, str]:
    """Local OS identity: ProductVersion plus BuildVersion, used by every Apple-side comparison."""
    identity: Dict[str, str] = {}
    for key, flag in (("ProductVersion", "-productVersion"), ("BuildVersion", "-buildVersion")):
        code, stdout, _ = run(["/usr/bin/sw_vers", flag], timeout=10)
        identity[key] = stdout.strip() if code == 0 else ""
    return identity


RetryResult = TypeVar("RetryResult")
# Where a resignation hands over the error it gave up on, so a reader can take the error back out
# of the sentence: the recipe-check row names the failure, not the retry arithmetic around it.
RESIGNATION_LAST_ERROR = "; last error: "


def splay_and_wait(maximum_seconds: int, label: str) -> float:
    """Sleep a uniformly random 0..maximum_seconds before doing any work.

    launchd's StartInterval fires on a schedule anchored to load time, so every machine that
    installed this at the same moment would hit the same upstream in the same second. Spreading
    over a window wide enough to cross minute boundaries keeps a fleet from arriving together;
    with the default 600s window two random hosts share a second with p=1/600 and a minute with
    p=1/10. SystemRandom because a seeded PRNG would resynchronize hosts built from one image.
    """
    if maximum_seconds <= 0:
        return 0.0
    delay = random.SystemRandom().uniform(0, maximum_seconds)
    log(
        "{}: splaying {:.1f}s of a {}s window before starting".format(label, delay, maximum_seconds)
    )
    time.sleep(delay)
    return delay


def retry_with_backoff(
    label: str,
    operation: Callable[[], Tuple[Optional[RetryResult], Optional[str]]],
    policy: Dict[str, Any],
    stop_on: Optional[Callable[[str], bool]] = None,
) -> Tuple[Optional[RetryResult], Optional[str]]:
    """Run `operation` until it stops returning an error, in bursts with a long pause between.

    `operation` returns (value, error); a non-None error triggers a retry. Within a set the
    backoff grows geometrically; between sets we wait `pause_between_sets_seconds`. When every
    set is spent the resignation is returned so the caller can resign itself to stale data and
    say so, rather than pretending the check passed.

    `stop_on` names the errors no retry inside this run can fix, and one of those is returned
    as it came, at once and unwrapped, so the caller can recognize it. GitHub's rate limit is the
    case: its window is an hour, and two sets of retries spent four minutes asking again.
    """
    attempts_per_set = max(1, int(policy.get("attempts_per_set", 3)))
    total_sets = max(1, int(policy.get("sets", 2)))
    initial_backoff = float(policy.get("initial_backoff_seconds", 2.0))
    multiplier = float(policy.get("backoff_multiplier", 2.0))
    pause_between_sets = float(policy.get("pause_between_sets_seconds", 120.0))

    started = utc_now()
    last_error = "never attempted"
    attempt_total = 0
    for set_index in range(1, total_sets + 1):
        backoff = initial_backoff
        for attempt_index in range(1, attempts_per_set + 1):
            if child_usage.stopping():
                return stopped_retrying(label, attempt_total, last_error)
            attempt_total += 1
            value, error = operation()
            if error is None:
                if attempt_total > 1:
                    log("{}: succeeded on attempt {}".format(label, attempt_total))
                footprint.note_retry(label, attempt_total, attempt_total - 1, False, last_error)
                return value, None
            last_error = error
            if stop_on is not None and stop_on(error):
                log(
                    "{}: attempt {} failed and will not be retried: {}".format(
                        label, attempt_total, error[:160]
                    )
                )
                footprint.note_retry(label, attempt_total, attempt_total, False, error)
                return None, error
            log(
                "{}: set {}/{} attempt {}/{} failed: {}".format(
                    label, set_index, total_sets, attempt_index, attempts_per_set, error[:160]
                )
            )
            if attempt_index < attempts_per_set:
                if child_usage.pause_unless_stopping(backoff):
                    return stopped_retrying(label, attempt_total, last_error)
                backoff *= multiplier
        if set_index < total_sets:
            log(
                "{}: set {} exhausted, pausing {:.0f}s before the next set".format(
                    label, set_index, pause_between_sets
                )
            )
            if child_usage.pause_unless_stopping(pause_between_sets):
                return stopped_retrying(label, attempt_total, last_error)

    elapsed = (utc_now() - started).total_seconds()
    resignation = "{} unavailable after {} across {} over {:.0f}s{}{}".format(
        label,
        counted(attempt_total, "attempt"),
        counted(total_sets, "set"),
        elapsed,
        RESIGNATION_LAST_ERROR,
        last_error,
    )
    log("{}: resigning to stale data - {}".format(label, resignation))
    footprint.note_retry(label, attempt_total, attempt_total, True, last_error)
    return None, resignation


def stopped_retrying(label: str, attempt_total: int, last_error: str) -> Tuple[None, str]:
    """`retry_with_backoff`'s answer once a stop signal arrived: no attempt after it, and the
    last error, so the light that is ending says why its last answer was not one."""
    resignation = "{} not tried again, because this process is stopping{}{}".format(
        label, RESIGNATION_LAST_ERROR, last_error
    )
    log("{}: {}".format(label, resignation))
    footprint.note_retry(label, attempt_total, attempt_total, True, last_error)
    return None, resignation


def stage_mark() -> float:
    """Start a stage timer. perf_counter, not time(): a clock adjustment mid-check would make a
    wall-clock delta negative, and these numbers exist to be trusted when something is slow.

    The mark also opens a footprint stage: `footprint` keeps the process's counters under it, and
    the `log_stage` that is handed it records the stage's CPU, energy, disk and network."""
    mark = time.perf_counter()
    footprint.open_stage(mark)
    return mark


def log_stage(label: str, mark: float, detail: str = "") -> float:
    """Log a stage's duration and return a fresh mark, so stages chain without a second variable:

        mark = dtcommon.stage_mark()
        ...
        mark = dtcommon.log_stage("apple: catalog fetch", mark, "3 feeds")

    Returns the new mark rather than the elapsed time, because the caller almost always wants to
    keep timing and only the log needs the number.
    """
    now = time.perf_counter()
    footprint.close_stage(label, mark, now)
    footprint.open_stage(now)
    suffix = " ({})".format(detail) if detail else ""
    log("{}: {:.1f}s{}".format(label, now - mark, suffix))
    return now


# How many members of a parallel stage its line names. Enough to tell one long pole from several,
# few enough that a stage of thirty stays one readable line.
SLOWEST_NAMED = 3


def slowest(seconds_by_name: Dict[str, float], count: int = SLOWEST_NAMED) -> str:
    """`slowest A 236.0s, B 227.0s, C 12.0s` for a stage whose members overlap; "" for none.

    A parallel stage's own span is wall clock over overlapping work, so one long pole and several
    evenly slow members log the same total. Each member's own seconds are what tell them apart.
    A member whose time was not measured is left out by the caller rather than passed as 0.0.
    """
    # Longest first, then by name, so a tie reads the same on every run.
    ranked = sorted(seconds_by_name.items(), key=lambda item: (-item[1], item[0]))
    if not ranked:
        return ""
    return "slowest " + ", ".join(
        "{} {:.1f}s".format(name, seconds) for name, seconds in ranked[:count]
    )


def preferences_backend() -> str:
    """Which mechanism will be used, for logging and for the app's Preferences window."""
    return "CFPreferences" if PYOBJC_AVAILABLE else "layered-plist-fallback"


def to_plain_python(value: Any) -> Any:
    """Recursively convert bridged Cocoa containers to plain builtins.

    CFPreferencesCopyAppValue hands back NSArray/NSDictionary/NSNumber proxies. They mostly
    behave like builtins, but json.dump refuses them, so anything heading for status.json or a
    config dict has to be unwrapped here.
    """
    if isinstance(value, bool) or value is None:
        return value
    # Coerce rather than pass through: pyobjc hands back str/int/float *subclasses*
    # (pyobjc_unicode, OC_PythonLong) which serialize fine but are not plain builtins.
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if hasattr(value, "keys"):
        return {str(key): to_plain_python(value[key]) for key in value.keys()}
    if isinstance(value, (list, tuple)) or hasattr(value, "__iter__"):
        return [to_plain_python(item) for item in value]
    return value


def effective_preferences(
    keys: Sequence[str], domain: str = PREFERENCES_DOMAIN
) -> Tuple[Dict[str, Any], Dict[str, str]]:
    """(values, sources) for `keys`, using CFPreferences when pyobjc is importable.

    CFPreferences resolves the whole search order itself, so this is both simpler and more
    correct than reading plists by hand - notably it honors managed preferences the same way
    every other macOS consumer does. `CFPreferencesAppValueIsForced` distinguishes a value that
    a profile is enforcing from one the user set, which is worth surfacing rather than hiding.
    """
    values: Dict[str, Any] = {}
    sources: Dict[str, str] = {}
    if PYOBJC_AVAILABLE:
        for key in keys:
            raw = CFPreferencesCopyAppValue(key, domain)
            if raw is None:
                continue
            values[key] = to_plain_python(raw)
            sources[key] = "managed" if CFPreferencesAppValueIsForced(key, domain) else "user"
        return values, sources

    # Fallback: highest-precedence layer wins, mirroring CFPreferences' own ordering.
    for layer_label, layer_values in preference_layers(keys, domain):
        for key in keys:
            if key in values or key not in layer_values:
                continue
            values[key] = to_plain_python(layer_values[key])
            sources[key] = layer_label
    return values, sources


def preference_layers(
    keys: Sequence[str], domain: str = PREFERENCES_DOMAIN
) -> List[Tuple[str, Dict[str, Any]]]:
    """CFPreferences search order for `domain`, highest precedence first.

    /usr/bin/python3 ships without pyobjc, so CFPreferencesCopyAppValue is unavailable and the
    layers have to be read directly. `defaults export` covers only the user domain and ignores
    managed preferences entirely, which on an MDM-managed Mac is the layer that matters most.
    """
    layers: List[Tuple[str, Dict[str, Any]]] = []
    console_user = current_console_user()
    managed_paths = [
        ("managed-user", os.path.join(MANAGED_PREFERENCES_DIR, console_user, domain + ".plist")),
        ("managed-device", os.path.join(MANAGED_PREFERENCES_DIR, domain + ".plist")),
    ]
    for label, plist_path in managed_paths:
        values = read_plist_file(plist_path)
        if values:
            layers.append((label, values))

    user_values = read_user_domain(domain, keys)
    if user_values:
        layers.append(("user", user_values))

    device_values = read_plist_file(os.path.join(DEVICE_PREFERENCES_DIR, domain + ".plist"))
    if device_values:
        layers.append(("device", device_values))
    return layers


def current_console_user() -> str:
    """Managed user preferences are filed per short name; fall back to the running user."""
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return os.environ.get("USER", "")


def read_plist_file(plist_path: str) -> Dict[str, Any]:
    """Missing or unreadable preference layers are normal and simply contribute nothing."""
    try:
        with open(plist_path, "rb") as plist_handle:
            loaded = plistlib.load(plist_handle)
    except PLIST_READ_ERRORS:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def read_user_domain(domain: str, keys: Sequence[str]) -> Dict[str, Any]:
    """`keys` from the user layer of `domain` - not managed, not device - and nothing else.

    Per key, because a domain this reads can contain a credential in plain text - autopkg's has a
    GitHub token - and a value nobody asked for should never become a Python object a log line
    or a traceback could include. With pyobjc it is CFPreferencesCopyValue for the current user and
    any host: the layer `defaults export` prints, leaving out the same managed values, with no
    spawn. CFPreferences appears to fetch the whole domain into the process on the first read -
    the first key of a domain costs about 0.3 ms and every later one about 5 us - so this narrows
    what Python keeps, not what the process does. Without pyobjc it is `defaults export` rather
    than the plist, because cfprefsd may not have flushed to disk, cut to `keys` before return.
    """
    if PYOBJC_AVAILABLE:
        values: Dict[str, Any] = {}
        for key in keys:
            raw = CFPreferencesCopyValue(
                key, domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost
            )
            if raw is not None:
                values[key] = to_plain_python(raw)
        return values
    code, stdout, _ = run(["/usr/bin/defaults", "export", domain, "-"], timeout=15)
    if code != 0 or not stdout.strip():
        return {}
    try:
        loaded = plistlib.loads(stdout.encode("utf-8"))
    except PLIST_READ_ERRORS:
        return {}
    if not isinstance(loaded, dict):
        return {}
    # A dict comprehension keeping only the keys asked for; the rest of the export is dropped.
    return {key: loaded[key] for key in keys if key in loaded}


if __name__ == "__main__":
    # `sw_vers` and `defaults` run in sessions of their own, so a stop reaches them only from here.
    child_usage.stop_children_on_signals()
    log("dtcommon is a library; sw_vers={}".format(sw_vers()))
    log("preferences backend: {}".format(preferences_backend()))
    # The user layer is read a key at a time, so it answers only for keys named here:
    # `managed_python3 daemon/dtcommon.py StatusPath GitRoots`. The file layers are read whole.
    for layer_label, layer_values in preference_layers(sys.argv[1:]):
        log("  raw layer {}: {}".format(layer_label, counted(len(layer_values), "key")))
    sys.exit(0)
