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

Seam: everything that measures a child is behind `run_measured` and `process_usage`, so T51 can
replace this module with the Swift helper or a Swift runner without touching a caller.
"""

import ctypes
import os
import resource
import subprocess
import threading
import time
from typing import IO, Dict, List, Optional, Sequence, Tuple, TypedDict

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
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE if stdin_bytes is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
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
    mark = time.perf_counter()
    usage = process_usage(process.pid)
    measuring += time.perf_counter() - mark
    code = process.wait()
    for thread in readers + ([writer] if writer else []):
        thread.join(READER_GRACE_SECONDS)
    return {
        "code": code,
        "stdout": b"".join(out_chunks),
        "stderr": b"".join(err_chunks),
        "usage": usage,
        "stopped": stopped,
        "timed_out": timed_out,
        "measuring_seconds": measuring,
    }


def stop(process: "subprocess.Popen[bytes]") -> None:
    """SIGTERM, then SIGKILL past the grace, waiting for the exit without reaping it."""
    try:
        process.terminate()
    except OSError:
        return
    deadline = time.monotonic() + KILL_GRACE_SECONDS
    while time.monotonic() < deadline:
        if exited_unreaped(process.pid):
            return
        time.sleep(FIRST_POLL_SECONDS * 4)
    try:
        process.kill()
    except OSError:
        return
    while not exited_unreaped(process.pid):
        time.sleep(FIRST_POLL_SECONDS)
