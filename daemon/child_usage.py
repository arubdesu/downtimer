"""What a process cost, read through libproc, and a child runner that reads it before the reap.

Stdlib only, through `ctypes`, so `dtcommon` can import it without importing anything back.

`proc_pid_rusage(pid, RUSAGE_INFO_V6)` is public (`<libproc.h>`) and answers without root for any
process this user owns: CPU time in Mach ticks, energy in nanojoules (`ri_energy_nj`), the
kernel's billed energy (`ri_billed_energy`, units undocumented, kept raw), disk bytes read and
written, and the lifetime peak physical footprint. It answers for a child that has exited and has
not been reaped, and returns -1 once it has been: `subprocess.run` reaps inside `communicate`, so
it loses the answer. `run_measured` waits with libc's `waitid(WEXITED | WNOWAIT)`, which reports
the exit without reaping (Python on macOS has no `os.waitid`), reads the child, then lets
`Popen.wait` reap it.

A child's counters include its reaped descendants' CPU time but not their energy or disk bytes:
measured 2026-12-14, a 32 MB `dd` write under `sh` left the shell's `ri_diskio_byteswritten` at
0. So a measured `autopkg` counts its own Python's disk and energy, not its `curl`'s.

**The watchdog.** While a measured child runs, the loop that waits for it reads it at a growing
interval (5 ms, doubling to 250 ms) and stops it past any of three limits: CPU seconds, physical
footprint, or seconds alive. A stop is SIGTERM, then SIGKILL after `KILL_GRACE_SECONDS`, the way
osquery's watchdog stops a worker over its limits; the caller keeps the child out for a while
(`footprint.WATCHDOG_HOLD_SECONDS`), as osquery denylists the query that caused it. Output pipes
are drained by daemon threads that are given up on after `READER_GRACE_SECONDS` once the child is
reaped, because a grandchild holding a pipe open must not hang a light.

**Process groups.** Every child starts in a session of its own (`start_new_session`), so it leads
a process group holding everything it starts, and a stop signals that group (`stop`): `autopkg`'s
`curl` and `hdiutil` are stopped with it rather than left running after a timeout. A grandchild
that starts a session of its own is out of reach, as it is of any signal sent here.

A child in a session of its own is also out of reach of a signal meant for the daemon: the app's
re-check ceiling signals the re-check's group, launchd its job, a terminal its foreground group.
So every child group is recorded while its leader is unreaped (`track`, `untrack`), and each entry
point that runs children calls `stop_children_on_signals`: on SIGTERM, SIGINT or SIGHUP the
handler stops every recorded group (`stop_live_groups`), then hands the signal on. SIGKILL cannot
be caught, so a daemon killed outright still leaves its children; the app and launchd send SIGTERM
first.

The handler first sets a stopping flag (`stopping`). From then on `spawn` refuses to start a child
(`Stopping`, which `dtcommon.run` answers as a timeout), and `track` kills a group recorded after
it: a worker thread between its Popen and its `track` when the signal lands. A signal landing
while the main thread is inside `spawn` is held until the child is recorded, then handled, so the
handler never ends the process between a fork and its record. The record's lock is reentrant,
because the handler runs on the main thread between any two bytecodes, including inside `track`.

Seam: everything that measures a child is behind `run_measured` and `process_usage`, so T51 can
replace this module with the Swift helper or a Swift runner without touching a caller.
"""

import contextlib
import ctypes
import os
import resource
import shutil
import signal
import subprocess
import sys
import threading
import time
from typing import IO, Any, Dict, Generator, List, Optional, Sequence, Set, Tuple, TypedDict

RUSAGE_INFO_V6 = 6
# <sys/wait.h>: idtype P_PID, and the options. WNOWAIT leaves the child waitable.
P_PID = 1
WNOHANG = 0x00000001
WEXITED = 0x00000004
WNOWAIT = 0x00000020
# sizeof(siginfo_t) on Darwin, and where si_pid sits in it (after si_signo, si_errno, si_code).
SIGINFO_SIZE = 104
SI_PID_OFFSET = 12
LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
NANOJOULES_PER_JOULE = 1_000_000_000
NANOSECONDS_PER_SECOND = 1_000_000_000
FIRST_POLL_SECONDS = 0.005
LAST_POLL_SECONDS = 0.25
KILL_GRACE_SECONDS = 2.0
READER_GRACE_SECONDS = 5.0
# How long a stop on the daemon's own signal waits for the groups' SIGTERM before SIGKILL: short,
# because the app sends SIGKILL to the daemon 2 seconds after its SIGTERM, and a handler cut off
# by it would leave the groups running.
SIGNAL_STOP_GRACE_SECONDS: float = 0.5
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
# The process group of every child started in a session of its own and not yet reaped.
_live_groups: "set[int]" = set()
# Reentrant: the stop handler takes it on the main thread, which may already hold it.
_live_groups_lock = threading.RLock()
# Set by the stop handler before anything else; never cleared, since the process is ending.
_stop_requested: List[bool] = []
# How deep the main thread is in `spawn`, and the stop signals held until it is out.
_main_spawn_depth: List[int] = [0]
_held_signals: List[int] = []
# Set while a stop handler's cleanup runs, so a second stop signal does not cut it short.
_cleanup_running: List[bool] = []
# Files and folders made for a child and removed by its caller once done (`hold_temporary`),
# which the stop handler removes too, since it ends the process without running a `finally`.
_temporary_paths: Set[str] = set()
# Processes outside every recorded group that the stop handler sends SIGTERM (`hold_process`):
# pid to the name it must still have, so a pid reused since is left alone.
_held_processes: Dict[int, str] = {}
# `proc_name`'s buffer: MAXCOMLEN is 16, and a longer buffer holds the 32-byte p_name.
PROCESS_NAME_BYTES = 64
# Launches under way on threads other than the main one, which the handler waits for.
_spawns_in_flight: List[int] = [0]
_in_flight_lock = threading.Lock()
# How long the handler waits for those launches to be recorded, each then killed by `track`.
# With `SIGNAL_STOP_GRACE_SECONDS`, inside the 2 seconds the app gives a daemon before its
# SIGKILL (`RecheckOutcome.terminationGrace`).
IN_FLIGHT_WAIT_SECONDS = 1.0
# How long `stop` waits for a leader to exit after its SIGKILL before it returns anyway.
SIGKILL_WAIT_SECONDS = 5.0
# How long a caller's reap after `stop` waits (`reap`) before it leaves the child unreaped.
REAP_WAIT_SECONDS = 1.0
# How often a retry's pause (`pause_unless_stopping`) and `dtcommon.in_parallel`'s main thread look
# at the stopping flag.
STOP_POLL_SECONDS = 0.25
# The fields of `struct rusage_info_v6` after ri_uuid, in the SDK header's order (macOS 27.3 SDK,
# <sys/resource.h>). The buffer is the header's size; an older kernel fills a prefix of it.
RUSAGE_V6_FIELDS = (
    "ri_user_time",
    "ri_system_time",
    "ri_pkg_idle_wkups",
    "ri_interrupt_wkups",
    "ri_pageins",
    "ri_wired_size",
    "ri_resident_size",
    "ri_phys_footprint",
    "ri_proc_start_abstime",
    "ri_proc_exit_abstime",
    "ri_child_user_time",
    "ri_child_system_time",
    "ri_child_pkg_idle_wkups",
    "ri_child_interrupt_wkups",
    "ri_child_pageins",
    "ri_child_elapsed_abstime",
    "ri_diskio_bytesread",
    "ri_diskio_byteswritten",
    "ri_cpu_time_qos_default",
    "ri_cpu_time_qos_maintenance",
    "ri_cpu_time_qos_background",
    "ri_cpu_time_qos_utility",
    "ri_cpu_time_qos_legacy",
    "ri_cpu_time_qos_user_initiated",
    "ri_cpu_time_qos_user_interactive",
    "ri_billed_system_time",
    "ri_serviced_system_time",
    "ri_logical_writes",
    "ri_lifetime_max_phys_footprint",
    "ri_instructions",
    "ri_cycles",
    "ri_billed_energy",
    "ri_serviced_energy",
    "ri_interval_max_phys_footprint",
    "ri_runnable_time",
    "ri_flags",
    "ri_user_ptime",
    "ri_system_ptime",
    "ri_pinstructions",
    "ri_pcycles",
    "ri_energy_nj",
    "ri_penergy_nj",
    "ri_secure_time_in_system",
    "ri_secure_ptime_in_system",
    "ri_neural_footprint",
    "ri_lifetime_max_neural_footprint",
    "ri_interval_max_neural_footprint",
    "ri_conclave_footprint",
    "ri_page_wait_time_mach",
    "ri_page_cache_hits",
)


class RusageInfoV6(ctypes.Structure):
    _fields_ = (
        [("ri_uuid", ctypes.c_uint8 * 16)]
        + [(name, ctypes.c_uint64) for name in RUSAGE_V6_FIELDS]
        + [("ri_reserved", ctypes.c_uint64 * 6)]
    )


class MachTimebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


class Usage(TypedDict):
    """One process's counters, in SI units; `billed_energy` is the kernel's raw figure."""

    cpu_seconds: float
    energy_joules: float
    billed_energy: int
    disk_read_bytes: int
    disk_written_bytes: int
    # Lifetime peak physical footprint, and the footprint now (what the watchdog compares).
    peak_memory_bytes: int
    memory_bytes: int
    instructions: int


class Limits(TypedDict):
    """The watchdog's three limits for one measured child; 0 or less turns one off."""

    cpu_seconds: float
    memory_bytes: int
    wall_seconds: float


class MeasuredRun(TypedDict):
    code: int
    stdout: bytes
    stderr: bytes
    # None when libproc did not answer for the exited child.
    usage: Optional[Usage]
    # Why the watchdog stopped it, or "".
    stopped: str
    timed_out: bool
    # Seconds this process spent in waitid and proc_pid_rusage for the child: the runner's cost.
    measuring_seconds: float


_library_lock = threading.Lock()
_library: List[Optional[ctypes.CDLL]] = []
_nanoseconds_per_tick: List[float] = []


def library() -> Optional[ctypes.CDLL]:
    """libSystem, loaded once, or None where it cannot be (never on macOS)."""
    with _library_lock:
        if not _library:
            try:
                loaded: Optional[ctypes.CDLL] = ctypes.CDLL(LIBSYSTEM, use_errno=True)
            except OSError:
                loaded = None
            if loaded is not None:
                loaded.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
                loaded.proc_pid_rusage.restype = ctypes.c_int
                loaded.waitid.argtypes = [
                    ctypes.c_int,
                    ctypes.c_uint,
                    ctypes.c_void_p,
                    ctypes.c_int,
                ]
                loaded.waitid.restype = ctypes.c_int
                loaded.proc_name.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
                loaded.proc_name.restype = ctypes.c_int
                loaded.mach_absolute_time.argtypes = []
                loaded.mach_absolute_time.restype = ctypes.c_uint64
            _library.append(loaded)
        return _library[0]


def nanoseconds_per_tick() -> float:
    """Mach ticks to nanoseconds: 125/3 on Apple silicon, 1 on Intel."""
    if not _nanoseconds_per_tick:
        timebase = MachTimebase()
        libsystem = library()
        ratio = 1.0
        if libsystem is not None and libsystem.mach_timebase_info(ctypes.byref(timebase)) == 0:
            if timebase.denom:
                ratio = timebase.numer / timebase.denom
        _nanoseconds_per_tick.append(ratio)
    return _nanoseconds_per_tick[0]


def process_usage(pid: int) -> Optional[Usage]:
    """`pid`'s counters, or None when libproc does not answer (a reaped or foreign process)."""
    libsystem = library()
    if libsystem is None:
        return None
    info = RusageInfoV6()
    if libsystem.proc_pid_rusage(pid, RUSAGE_INFO_V6, ctypes.byref(info)) != 0:
        return None
    ticks = info.ri_user_time + info.ri_system_time
    return {
        "cpu_seconds": ticks * nanoseconds_per_tick() / NANOSECONDS_PER_SECOND,
        "energy_joules": info.ri_energy_nj / NANOJOULES_PER_JOULE,
        "billed_energy": int(info.ri_billed_energy),
        "disk_read_bytes": int(info.ri_diskio_bytesread),
        "disk_written_bytes": int(info.ri_diskio_byteswritten),
        "peak_memory_bytes": int(info.ri_lifetime_max_phys_footprint),
        "memory_bytes": int(info.ri_phys_footprint),
        "instructions": int(info.ri_instructions),
    }


def process_seconds(pid: int = 0) -> Optional[float]:
    """Seconds since `pid` (this process when 0) started, or None when libproc does not answer.

    `ri_proc_start_abstime` is the Mach absolute time of the process's fork, so for the daemon it
    includes the interpreter's own start and every import before the first line of `main`.
    Checked 2026-12-17: read from a fresh interpreter it gave 0.057s, beside `time -p`'s 0.54s
    for an interpreter that also slept 0.5s.
    """
    libsystem = library()
    if libsystem is None:
        return None
    info = RusageInfoV6()
    if libsystem.proc_pid_rusage(pid or os.getpid(), RUSAGE_INFO_V6, ctypes.byref(info)) != 0:
        return None
    ticks = int(libsystem.mach_absolute_time()) - int(info.ri_proc_start_abstime)
    return max(0.0, ticks * nanoseconds_per_tick() / NANOSECONDS_PER_SECOND)


def self_usage() -> Optional[Usage]:
    """This process's own counters."""
    return process_usage(os.getpid())


def children_cpu() -> Tuple[float, int]:
    """(CPU seconds, largest peak resident bytes) of every child this process has reaped.

    `getrusage(RUSAGE_CHILDREN)`, free and under either interpreter; a child's figure includes
    the descendants it reaped. macOS reports `ru_maxrss` in bytes.
    """
    reaped = resource.getrusage(resource.RUSAGE_CHILDREN)
    return reaped.ru_utime + reaped.ru_stime, int(reaped.ru_maxrss)


def exited_unreaped(pid: int) -> bool:
    """Whether `pid` has exited, leaving it waitable; True on an error, which ends the wait."""
    libsystem = library()
    if libsystem is None:
        return True
    buffer = ctypes.create_string_buffer(SIGINFO_SIZE)
    if libsystem.waitid(P_PID, pid, buffer, WEXITED | WNOHANG | WNOWAIT) != 0:
        return True
    return int.from_bytes(buffer.raw[SI_PID_OFFSET : SI_PID_OFFSET + 4], "little") != 0


def wall_stop(seconds: float, limit: float) -> str:
    """The wall-time limit's stop, worded for the log."""
    return "alive {:.0f}s, over the {:g}s limit".format(seconds, limit)


def over_limit(sample: Optional[Usage], seconds: float, limits: Limits) -> str:
    """Which limit a child is past, worded for the log, or "" when it is within all three."""
    if limits["wall_seconds"] > 0 and seconds > limits["wall_seconds"]:
        return wall_stop(seconds, limits["wall_seconds"])
    if sample is None:
        return ""
    if limits["cpu_seconds"] > 0 and sample["cpu_seconds"] > limits["cpu_seconds"]:
        return "{:.1f} CPU seconds, over the {:g}s limit".format(
            sample["cpu_seconds"], limits["cpu_seconds"]
        )
    if limits["memory_bytes"] > 0 and sample["memory_bytes"] > limits["memory_bytes"]:
        return "{} MB of memory, over the {} MB limit".format(
            sample["memory_bytes"] // (1024 * 1024), limits["memory_bytes"] // (1024 * 1024)
        )
    return ""


def drain(stream: Optional[IO[bytes]], into: List[bytes]) -> threading.Thread:
    """A daemon thread reading `stream` to EOF into `into`."""

    def read_all() -> None:
        if stream is None:
            return
        try:
            into.append(stream.read())
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=read_all, daemon=True)
    thread.start()
    return thread


def feed(stream: Optional[IO[bytes]], data: Optional[bytes]) -> Optional[threading.Thread]:
    """A daemon thread writing `data` to the child's stdin and closing it, as `run` does."""
    if data is None or stream is None:
        return None
    pipe = stream

    def write_all() -> None:
        try:
            pipe.write(data)
        except (OSError, ValueError):
            pass
        try:
            pipe.close()
        except (OSError, ValueError):
            pass

    thread = threading.Thread(target=write_all, daemon=True)
    thread.start()
    return thread


def run_measured(
    argv: Sequence[str],
    timeout: float,
    limits: Limits,
    cwd: Optional[str] = None,
    stdin_bytes: Optional[bytes] = None,
    env: Optional[Dict[str, str]] = None,
) -> MeasuredRun:
    """Run `argv` as `subprocess.run` would, reading its counters before it is reaped.

    `timeout` is the caller's, and answers as `timed_out`; a limit answers as `stopped`. Raises
    OSError as Popen does when the program cannot be started, for the caller to word.
    """
    started = time.monotonic()
    process = spawn(argv, cwd, env, stdin_bytes is not None)
    try:
        return wait_measured(process, started, timeout, limits, stdin_bytes)
    except BaseException:
        # Any exception out of the wait stops the group: only untracked, the child ran on. Its
        # pipes are left to their threads (`drain`, `feed`, which closes stdin): closed under a
        # thread blocked in `read`, the close waited for that read, so on a pipe an escaped
        # descendant holds, Control-C waited for the descendant to exit.
        if process.returncode is None:
            stop(process)
            reap(process)
        raise
    finally:
        untrack(process.pid)


def wait_measured(
    process: "subprocess.Popen[bytes]",
    started: float,
    timeout: float,
    limits: Limits,
    stdin_bytes: Optional[bytes],
) -> MeasuredRun:
    """`run_measured`'s polling loop, from the child's start to its reap."""
    out_chunks: List[bytes] = []
    err_chunks: List[bytes] = []
    readers = [drain(process.stdout, out_chunks), drain(process.stderr, err_chunks)]
    writer = feed(process.stdin, stdin_bytes)
    stopped, timed_out, measuring = "", False, 0.0
    delay = FIRST_POLL_SECONDS
    while True:
        mark = time.perf_counter()
        exited = exited_unreaped(process.pid)
        measuring += time.perf_counter() - mark
        if exited:
            break
        alive = time.monotonic() - started
        if alive > timeout:
            timed_out = True
            stop(process)
            break
        mark = time.perf_counter()
        sample = process_usage(process.pid)
        measuring += time.perf_counter() - mark
        stopped = over_limit(sample, alive, limits)
        if stopped:
            stop(process)
            break
        time.sleep(delay)
        delay = min(delay * 2, LAST_POLL_SECONDS)
    # The timeout also covers reading the output and writing the input: a descendant left in the
    # group holding a pipe is stopped at the deadline, while the unreaped leader still holds the
    # group id.
    pipes = readers + ([writer] if writer else [])
    if not (timed_out or stopped):
        for thread in pipes:
            thread.join(max(0.0, started + timeout - time.monotonic()))
        if any(thread.is_alive() for thread in pipes):
            timed_out = True
            stop(process)
    mark = time.perf_counter()
    usage = process_usage(process.pid)
    measuring += time.perf_counter() - mark
    reaped = reap(process) if (timed_out or stopped) else process.wait()
    # Answered as the SIGKILL it was sent when it did not exit: a stop, timed out or over a limit.
    code = reaped if reaped is not None else -signal.SIGKILL
    # One grace for all of them: joined one after another, each took the whole grace on a pipe
    # an escaped descendant holds, up to three times `READER_GRACE_SECONDS` in all.
    readers_deadline = time.monotonic() + READER_GRACE_SECONDS
    for thread in pipes:
        thread.join(max(0.0, readers_deadline - time.monotonic()))
    # Closed once its reader is done; a reader still blocked on a pipe a descendant holds keeps
    # it, since closing under a read raises in that thread.
    for stream, reader in zip((process.stdout, process.stderr), readers):
        if stream is not None and not reader.is_alive():
            try:
                stream.close()
            except OSError:
                pass
    return {
        "code": code,
        "stdout": b"".join(out_chunks),
        "stderr": b"".join(err_chunks),
        "usage": usage,
        "stopped": stopped,
        "timed_out": timed_out,
        "measuring_seconds": measuring,
    }


def stop(process: "subprocess.Popen[Any]") -> None:
    """SIGTERM to the child's process group, then SIGKILL to the group past the grace, waiting for
    the child's exit without reaping it. The group is the child's own (`start_new_session`), and
    its id cannot be reused while the unreaped child holds it, so the signal reaches nothing else.

    The SIGKILL goes to the group whether or not the leader exited inside the grace: a grandchild
    that ignores SIGTERM outlives a leader that obeys it, and an early return left it running."""
    if not signal_group(process, signal.SIGTERM):
        return
    deadline = time.monotonic() + KILL_GRACE_SECONDS
    while time.monotonic() < deadline and not exited_unreaped(process.pid):
        time.sleep(FIRST_POLL_SECONDS * 4)
    signal_group(process, signal.SIGKILL)
    # Bounded: a leader stuck in the kernel does not exit on SIGKILL. The caller's reap is
    # bounded too (`reap`).
    deadline = time.monotonic() + SIGKILL_WAIT_SECONDS
    while time.monotonic() < deadline and not exited_unreaped(process.pid):
        time.sleep(FIRST_POLL_SECONDS)


def signal_group(process: "subprocess.Popen[Any]", signal_number: int) -> bool:
    """Send `signal_number` to the group `process` leads; False when nothing is left to signal.

    The group is known from the start (`start_new_session` makes the child's pid its group id),
    so it is signaled by that id even after the leader exited, while it is unreaped and holds the
    id. `getpgid` fails on a zombie leader, which is why it is not asked. A group with only a
    zombie left answers EPERM on macOS, which is nothing to signal; ESRCH is no group at all."""
    try:
        os.killpg(process.pid, signal_number)
    except (ProcessLookupError, PermissionError):
        return False
    except OSError:
        try:
            process.send_signal(signal_number)
        except OSError:
            return False
    return True


class Stopping(OSError):
    """A child not started because this process is stopping."""


def stopping() -> bool:
    """Whether a stop signal has reached this process's handler."""
    return bool(_stop_requested)


def pause_unless_stopping(seconds: float) -> bool:
    """Sleep `seconds`, waking within `STOP_POLL_SECONDS` of a stop signal; True when stopping.

    For a retry's pause on a pool worker: Python joins running workers at exit, so a 120-second
    pause held Control-C for as long. A poll, not an Event the handler sets, because the handler
    runs on the main thread between any two bytecodes, and setting an Event there while the main
    thread holds its lock would wait for ever."""
    deadline = time.monotonic() + seconds
    while not _stop_requested:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(remaining, STOP_POLL_SECONDS))
    return True


def spawn(
    argv: Sequence[str],
    cwd: Optional[str],
    env: Optional[Dict[str, str]],
    with_stdin: bool,
    text: bool = False,
    stderr_to_stdout: bool = False,
    stdin_from: Optional[IO[bytes]] = None,
) -> "subprocess.Popen[Any]":
    """Popen in a session of its own, piped, and recorded (`track`). Raises `Stopping` once a stop
    signal arrived, and OSError as Popen does. On the main thread a stop signal arriving inside
    is held until the child is recorded, then handled; on any other the launch is counted in
    flight, and the handler waits for it before the process ends. `text` and
    `stderr_to_stdout` are Popen's `text` and `stderr=STDOUT`. `stdin_from`, another child's
    stdout, is this one's stdin, which `with_stdin` then does not replace (`dtcommon.run_piped`)."""
    on_main = threading.current_thread() is threading.main_thread()
    if on_main:
        _main_spawn_depth[0] += 1
    else:
        with _in_flight_lock:
            _spawns_in_flight[0] += 1
    try:
        if _stop_requested:
            raise Stopping("not started, because this process is stopping: " + argv[0])
        stdin: Any = subprocess.PIPE if with_stdin else None
        if stdin_from is not None:
            stdin = stdin_from
        process = subprocess.Popen(
            list(argv),
            cwd=cwd,
            env=env,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if stderr_to_stdout else subprocess.PIPE,
            text=text,
            start_new_session=True,
        )
        track(process.pid)
        return process
    finally:
        if on_main:
            release_held_signals()
        else:
            with _in_flight_lock:
                _spawns_in_flight[0] -= 1


def release_held_signals() -> None:
    """End one hold on the main thread (`spawn`, `stop_signals_held`); when it was the last, raise
    the first stop signal that arrived during it, so the handler runs now."""
    _main_spawn_depth[0] -= 1
    if not _main_spawn_depth[0] and _held_signals:
        held = _held_signals[0]
        _held_signals.clear()
        signal.raise_signal(held)


@contextlib.contextmanager
def stop_signals_held() -> Generator[None, None, None]:
    """A stop signal arriving inside the block is handled once the block ends, on the main thread,
    where the handler runs. On another thread the block is counted with the launches in flight,
    so the handler waits for it, for at most `IN_FLIGHT_WAIT_SECONDS`, before it ends the process
    (`wait_for_launches_in_flight`). For a commit of more than one file and its rollback: the
    handler ends the process without raising, so neither a `finally` nor an `except` in the block
    would run, and the files would be left half committed."""
    if threading.current_thread() is not threading.main_thread():
        with _in_flight_lock:
            _spawns_in_flight[0] += 1
        try:
            yield
        finally:
            with _in_flight_lock:
                _spawns_in_flight[0] -= 1
        return
    _main_spawn_depth[0] += 1
    try:
        yield
    finally:
        release_held_signals()


def reap(process: "subprocess.Popen[Any]") -> Optional[int]:
    """The child's exit status, waited for at most `REAP_WAIT_SECONDS`; None, logged, when it has
    not exited by then. For the reap after `stop`: a child stuck in uninterruptible I/O (a dead
    network mount) does not exit on SIGKILL, and an unbounded `wait` held a pool worker, and
    the light's run lock, for ever. Such a child is left for `subprocess` to reap later."""
    try:
        return process.wait(timeout=REAP_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        sys.stderr.write("child {} did not exit after SIGKILL; left unreaped\n".format(process.pid))
        return None


def stop_and_reap(process: "subprocess.Popen[Any]") -> None:
    """`stop` its group, reap it (`reap`, bounded), close its pipes and drop its record: for a
    child `spawn` started that is abandoned on a timeout or a broken pipe."""
    try:
        # Once reaped, its pid, and so its group id, can be another process's.
        if process.returncode is None:
            stop(process)
            reap(process)
    finally:
        untrack(process.pid)
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def track(pid: int) -> None:
    """Record a child's group, which its pid names, until `untrack` after its reap. A group
    recorded after a stop signal is killed at once: the handler's list was taken before it."""
    # The flag first, and the SIGKILL without the lock, so a child started while stopping is
    # not left running while this thread waits for the lock the handler may hold.
    if _stop_requested:
        kill_group(pid)
    with _live_groups_lock:
        _live_groups.add(pid)
    if _stop_requested:
        kill_group(pid)


def kill_group(pid: int) -> None:
    """SIGKILL to the group `pid` leads; nothing when it is gone."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


def untrack(pid: int) -> None:
    with _live_groups_lock:
        _live_groups.discard(pid)


def stop_live_groups() -> int:
    """SIGTERM every recorded child group, SIGKILL them all after `SIGNAL_STOP_GRACE_SECONDS`.
    Returns how many groups were signaled. For the daemon's own stop; a group already gone, or
    holding only a zombie, is skipped. The SIGKILL goes to the groups recorded by then too, so one
    started during the grace is not missed."""
    with _live_groups_lock:
        groups = set(_live_groups)
    signaled = 0
    for group in sorted(groups):
        try:
            os.killpg(group, signal.SIGTERM)
            signaled += 1
        except OSError:
            continue
    if signaled:
        time.sleep(SIGNAL_STOP_GRACE_SECONDS)
    with _live_groups_lock:
        groups |= _live_groups
    for group in sorted(groups):
        try:
            os.killpg(group, signal.SIGKILL)
        except OSError:
            continue
    return signaled


# Every handler `stopping_handler` made, so a second install recognizes its own.
_stopping_handlers: List[Any] = []


def stop_children_on_signals() -> None:
    """Install the handler that stops every child group on SIGTERM, SIGINT and SIGHUP, then
    passes the signal to what was there before: Python's KeyboardInterrupt for SIGINT, else the
    default action, which ends the process with that signal. Only the main thread can install a
    handler; from any other this does nothing. Installing twice keeps one handler."""
    if threading.current_thread() is not threading.main_thread():
        return
    for signal_number in STOP_SIGNALS:
        previous = signal.getsignal(signal_number)
        # An ignored signal stays ignored (`nohup`): handling it would set the stopping flag and
        # refuse every later child while the process went on running.
        if previous in _stopping_handlers or previous == signal.SIG_IGN:
            continue
        signal.signal(signal_number, stopping_handler(previous))


def hold_temporary(path: str) -> None:
    """Have the stop handler remove `path`, a file or folder made for a child, if the process is
    stopped before its caller removes it and calls `release_temporary`."""
    if path:
        _temporary_paths.add(path)


def release_temporary(path: str) -> None:
    """`path` is removed, or about to be, by its caller."""
    _temporary_paths.discard(path)


def process_name(pid: int) -> str:
    """The process's name (`proc_name`), or "" when it is gone or libSystem is not loaded yet.
    Reads the library without its lock, since the stop handler calls it on the main thread,
    which may hold that lock."""
    libsystem = _library[0] if _library else None
    if libsystem is None:
        return ""
    buffer = ctypes.create_string_buffer(PROCESS_NAME_BYTES)
    if libsystem.proc_name(pid, buffer, PROCESS_NAME_BYTES) <= 0:
        return ""
    return buffer.value.decode("utf-8", "replace")


def hold_process(pid: int, name: str) -> None:
    """Have the stop handler SIGTERM `pid`, a process outside every recorded group that a child
    left running, while it is still named `name`, until `release_process`."""
    library()
    _held_processes[pid] = name


def release_process(pid: int) -> None:
    """`pid` is stopped, or gone, by its caller's own means."""
    _held_processes.pop(pid, None)


def stop_held_processes() -> int:
    """SIGTERM every held process that still has its name; for the stop handler. Returns how
    many were signaled."""
    signaled = 0
    for pid, name in list(_held_processes.items()):
        if process_name(pid) != name:
            continue
        try:
            os.kill(pid, signal.SIGTERM)
            signaled += 1
        except OSError:
            continue
    return signaled


def remove_temporaries() -> None:
    """Remove every held path; for the stop handler, after the child groups are stopped."""
    for path in list(_temporary_paths):
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            try:
                os.unlink(path)
            except OSError:
                pass
        _temporary_paths.discard(path)


def wait_for_launches_in_flight() -> None:
    """Wait, for at most `IN_FLIGHT_WAIT_SECONDS`, for launches on other threads to be recorded.
    Each is killed by `track`, since the flag is set; ending the process first would leave a
    child forked and never recorded."""
    deadline = time.monotonic() + IN_FLIGHT_WAIT_SECONDS
    while _spawns_in_flight[0] and time.monotonic() < deadline:
        time.sleep(FIRST_POLL_SECONDS)


def stopping_handler(previous: Any) -> Any:
    """A handler that stops the child groups, then does what `previous` would have."""

    def handle(signal_number: int, frame: Any) -> None:
        # First, so a child started from here on is refused or killed (`spawn`, `track`).
        if not _stop_requested:
            _stop_requested.append(True)
        if _cleanup_running:
            # A later stop signal, landing inside the first one's cleanup: the first owns it and
            # ends the process once its SIGKILL is sent. Handled here, it found the record empty
            # once a worker had reaped the leader, and ended the process before that SIGKILL.
            return
        if _main_spawn_depth[0]:
            # The main thread is between a fork and its record, or inside a commit
            # (`stop_signals_held`); raised again once that ends.
            _held_signals.append(signal_number)
            return
        _cleanup_running.append(True)
        try:
            stop_live_groups()
            # Outside every group, so not stopped by it: an ssh master `daemon()`ized itself.
            stop_held_processes()
            wait_for_launches_in_flight()
            # After the groups are stopped, so nothing is still using them: ended by the
            # signal, the process runs no `finally`, and an osquery session's socket folder and
            # autoload file stayed behind on every stopped run.
            remove_temporaries()
        finally:
            _cleanup_running.clear()
        if callable(previous):
            previous(signal_number, frame)
            return
        if previous == signal.SIG_IGN:
            return
        signal.signal(signal_number, signal.SIG_DFL)
        os.kill(os.getpid(), signal_number)

    _stopping_handlers.append(handle)
    return handle
