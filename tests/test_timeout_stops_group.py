"""A timed-out child is stopped with everything it started, not by its pid alone.

`subprocess.run` kills the child's pid on a timeout, so a timed-out `autopkg` left its `curl` and
`hdiutil` running into the next light. The fixture is the interpreter running itself: a child that
starts a grandchild, records its pid and outlives any timeout here.
"""

import ast
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, List, Tuple, cast

import child_usage
import dtcommon
import osquery_client

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools"))
import footprint_run  # noqa: E402  pylint: disable=wrong-import-position

# The child: start a grandchild that sleeps, write its pid where the test can read it, sleep.
# The grandchild holds none of the child's pipes, so a reader waiting for them to close cannot
# outwait it and make a pid-only kill look like a group stop.
CHILD = """
import subprocess, sys, time
grandchild = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
with open(sys.argv[1], "w") as handle:
    handle.write(str(grandchild.pid))
time.sleep(60)
"""

# The same child, whose grandchild ignores SIGTERM and records its own pid once it does, so the
# leader exits inside the grace and the grandchild outlives a SIGTERM to the group.
CHILD_IGNORING_TERM = """
import os, subprocess, sys, time
pid_path = sys.argv[1]
subprocess.Popen(
    [sys.executable, "-c", (
        "import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(60)"
    ), pid_path],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
while not os.path.exists(pid_path) or not open(pid_path).read():
    time.sleep(0.02)
time.sleep(60)
"""
# A child that exits at once, leaving a grandchild in its group holding its stdout and stderr.
CHILD_LEAVING_THE_PIPE = """
import subprocess, sys
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(sys.argv[1], "w") as handle:
    handle.write(str(grandchild.pid))
"""
# A child that exits at once, leaving a grandchild in its group holding its stdin unread, with
# its own output elsewhere.
CHILD_LEAVING_STDIN = """
import subprocess, sys
grandchild = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"],
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
)
with open(sys.argv[1], "w") as handle:
    handle.write(str(grandchild.pid))
"""
# A child whose grandchild starts a session of its own and keeps the child's stdout, out of the
# group's reach, as a `setsid` helper would.
CHILD_ESCAPING_WITH_THE_PIPE = """
import subprocess, sys, time
grandchild = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
)
with open(sys.argv[1], "w") as handle:
    handle.write(str(grandchild.pid))
time.sleep(60)
"""

# A daemon-like parent: an entry point that installs the stop handler and runs CHILD through
# `dtcommon.run`, as `resolutions.py --recheck` runs `git`.
DAEMON = """
import sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
child_usage.stop_children_on_signals()
dtcommon.run([sys.executable, "-c", sys.argv[2], sys.argv[3]], timeout=60)
"""

# A daemon-like parent whose Git light opened a shared ssh login: a scripted `ssh` answers for a
# stand-in master, a sleeping process in a session of its own as `daemon()` leaves the real one.
OPENED_A_MASTER = """
import subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import child_usage, ssh_multiplex
child_usage.stop_children_on_signals()
master = subprocess.Popen(
    [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
)
child_usage.library()
ssh_multiplex.MASTER_NAME = child_usage.process_name(master.pid)

def ssh(argv, timeout=0):
    if argv[:2] == ["ssh", "-G"]:
        return 0, "hostname example.invalid\\nport 22\\nuser git\\n", ""
    return 0, "", "Master running (pid={})\\r\\n".format(master.pid)

session = ssh_multiplex.Session(True, sys.argv[2], runner=ssh)
session.ask("git@example.invalid:repo", False, lambda command: "answer")
with open(sys.argv[3], "w") as handle:
    handle.write("{} {}".format(master.pid, session.directory))
time.sleep(60)
"""

# A daemon-like parent that takes the record's lock and is signaled while holding it.
SIGNALED_HOLDING_THE_LOCK = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
import child_usage
child_usage.stop_children_on_signals()
with child_usage._live_groups_lock:
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(10)
"""
# A daemon-like parent whose worker thread starts two children once the stop has begun: one
# raw, recorded after the handler's list was taken, and one through `dtcommon.run`.
CHILDREN_DURING_THE_GRACE = """
import subprocess, sys, threading, time
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
child_usage.SIGNAL_STOP_GRACE_SECONDS = 1.0
child_usage.stop_children_on_signals()
child, raw_pid_path, run_pid_path = sys.argv[2], sys.argv[3], sys.argv[4]

def late() -> None:
    while not child_usage.stopping():
        time.sleep(0.01)
    raw = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True
    )
    with open(raw_pid_path, "w") as handle:
        handle.write(str(raw.pid))
    child_usage.track(raw.pid)
    dtcommon.run([sys.executable, "-c", child, run_pid_path], timeout=60)

threading.Thread(target=late, daemon=True).start()
dtcommon.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=60)
"""
# A daemon-like parent running two items one at a time; the second must not start after SIGINT.
# SIGINT gets Python's own handler first, as an interactive shell starts it: a test run in the
# background inherits it ignored, and the stop handler leaves an ignored signal ignored.
QUEUED_ITEMS = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
signal.signal(signal.SIGINT, signal.default_int_handler)
child_usage.stop_children_on_signals()
directory = sys.argv[2]

def work(item: int) -> int:
    open(os.path.join(directory, "started-{}".format(item)), "w").close()
    return dtcommon.run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=60)[0]

dtcommon.in_parallel(work, [1, 2], ceiling=1)
"""
# QUEUED_ITEMS, with the stop signal blocked on the main thread and open on the workers, so the
# kernel delivers it to a worker, as it may to any thread that does not block it.
QUEUED_ITEMS_SIGNAL_TO_A_WORKER = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
signal.signal(signal.SIGINT, signal.default_int_handler)
child_usage.stop_children_on_signals()
directory = sys.argv[2]
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})

def work(item: int) -> int:
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
    open(os.path.join(directory, "started-{}".format(item)), "w").close()
    return dtcommon.run([sys.executable, "-c", "import time; time.sleep(10)"], timeout=60)[0]

dtcommon.in_parallel(work, [1, 2], ceiling=1)
"""
# A daemon-like parent signaled on its main thread between a child's fork and its record.
SIGNALED_INSIDE_SPAWN = """
import os, signal, subprocess, sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
child_usage.stop_children_on_signals()
real = subprocess.Popen

def forked_then_signaled(*arguments, **keywords):
    process = real(*arguments, **keywords)
    with open(sys.argv[2], "w") as handle:
        handle.write(str(process.pid))
    os.kill(os.getpid(), signal.SIGTERM)
    return process

child_usage.subprocess.Popen = forked_then_signaled
dtcommon.run([sys.executable, "-c", "import time; time.sleep(60)"], timeout=60)
"""
# A stub light: the real handler installed, then a child in a session of its own through
# `dtcommon.run`, whose grandchild records its pid.
# Its handler takes 1 second before its SIGKILL, as a daemon's does while it waits for a launch
# in flight (0.5 plus up to `IN_FLIGHT_WAIT_SECONDS`): longer than the 0.5 seconds a runner that
# kept the default grace would give it, which this light's grandchild then outlived.
STUB_LIGHT = """
import sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
child_usage.SIGNAL_STOP_GRACE_SECONDS = 1.0
child_usage.stop_children_on_signals()
dtcommon.run([sys.executable, "-c", sys.argv[2], sys.argv[3]], timeout=60)
"""
# A daemon-like parent signaled while a worker thread is between a child's fork and its record.
SIGNALED_WHILE_A_WORKER_LAUNCHES = """
import os, signal, subprocess, sys, threading, time
sys.path.insert(0, sys.argv[1])
import child_usage
child_usage.stop_children_on_signals()
real = subprocess.Popen
forked = threading.Event()

def forked_then_slow(*arguments, **keywords):
    process = real(*arguments, **keywords)
    with open(sys.argv[2], "w") as handle:
        handle.write(str(process.pid))
    forked.set()
    time.sleep(0.5)
    return process

child_usage.subprocess.Popen = forked_then_slow
sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
threading.Thread(target=child_usage.spawn, args=(sleeper, None, None, False), daemon=True).start()
forked.wait(10)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(10)
"""
# A parent started under `nohup`: SIGHUP ignored before the handler is installed, then a hangup.
IGNORING_HANGUP = """
import os, signal, sys
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
signal.signal(signal.SIGHUP, signal.SIG_IGN)
child_usage.stop_children_on_signals()
os.kill(os.getpid(), signal.SIGHUP)
sys.exit(dtcommon.run([sys.executable, "-c", "pass"], timeout=30)[0])
"""
# The footprint runner, signaled once its stub light's child has started a grandchild that
# ignores SIGTERM: the light's own handler must get to its SIGKILL before the runner's.
RUNNER_SIGNALED = """
import os, signal, sys, threading, time
sys.path.insert(0, sys.argv[1])
sys.path.insert(0, sys.argv[2])
import footprint_run
footprint_run.stop_lights_on_signals()
light, child, pid_path, directory = sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
footprint_run.light_command = lambda *_: [sys.executable, "-c", light, sys.argv[1], child, pid_path]

def signal_once_started():
    while not (os.path.exists(pid_path) and open(pid_path).read()):
        time.sleep(0.02)
    os.kill(os.getpid(), signal.SIGTERM)

threading.Thread(target=signal_once_started, daemon=True).start()
footprint_run.run_light("apple", directory, directory, sys.executable)
"""
# A daemon-like parent whose worker thread runs CHILD_IGNORING_TERM: on SIGTERM its leader exits
# and is reaped by the worker, while the grandchild ignoring SIGTERM waits for the handler's
# SIGKILL. The main thread wakes often, so the handler runs whichever thread got the signal.
SECOND_SIGNAL_IN_THE_GRACE = """
import sys, threading, time
sys.path.insert(0, sys.argv[1])
import child_usage, dtcommon
child_usage.stop_children_on_signals()
threading.Thread(
    target=dtcommon.run,
    args=([sys.executable, "-c", sys.argv[2], sys.argv[3]],),
    kwargs={"timeout": 60},
    daemon=True,
).start()
while True:
    time.sleep(0.05)
"""
DAEMON_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "daemon")
TOOLS_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "tools")


class GroupCase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-group-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.pid_path = os.path.join(self.directory, "grandchild.pid")

    def grandchild(self) -> int:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if os.path.exists(self.pid_path):
                with open(self.pid_path) as handle:
                    text = handle.read().strip()
                if text:
                    return int(text)
            time.sleep(0.05)
        self.fail("the child never recorded its grandchild")

    def assert_gone(self, pid: int) -> None:
        # Reparented to launchd once its parent stops, which reaps it; give that a moment.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        try:
            os.kill(pid, 9)
        except ProcessLookupError:
            pass
        self.fail("grandchild {} kept running after its parent timed out".format(pid))


class ATimeoutStopsTheGroup(GroupCase):
    def test_run_stops_the_grandchild(self) -> None:
        code, _, stderr = dtcommon.run([sys.executable, "-c", CHILD, self.pid_path], timeout=3)
        self.assertEqual(code, 124, stderr)
        self.assert_gone(self.grandchild())

    def test_run_stops_the_grandchild_of_a_leader_that_exited_holding_its_pipe(self) -> None:
        # `communicate` times out on the pipe with the exited leader not yet reaped, so the
        # group's id is still the leader's and `killpg` reaches the grandchild (review round
        # 10: measured on macOS 27, `returncode` None at the TimeoutExpired).
        started = time.monotonic()
        code, _, stderr = dtcommon.run(
            [sys.executable, "-c", CHILD_LEAVING_THE_PIPE, self.pid_path], timeout=1
        )
        self.assertEqual(code, 124, stderr)
        self.assertLess(time.monotonic() - started, 5)
        self.assert_gone(self.grandchild())

    def test_a_measured_run_is_bounded_while_a_grandchild_holds_its_pipe(self) -> None:
        # The leader exits at once; the timeout still covers reading its output, as
        # `communicate(timeout=)` does for `dtcommon.run`.
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        started = time.monotonic()
        measured = child_usage.run_measured(
            [sys.executable, "-c", CHILD_LEAVING_THE_PIPE, self.pid_path], 1, limits
        )
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(measured["timed_out"])
        self.assert_gone(self.grandchild())

    def test_a_measured_run_is_bounded_while_a_grandchild_holds_its_stdin(self) -> None:
        # More input than a pipe holds, so the writer blocks on a grandchild that never reads.
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        started = time.monotonic()
        measured = child_usage.run_measured(
            [sys.executable, "-c", CHILD_LEAVING_STDIN, self.pid_path],
            1,
            limits,
            stdin_bytes=b"x" * 1_000_000,
        )
        self.assertLess(time.monotonic() - started, 4)
        self.assertTrue(measured["timed_out"])
        self.assert_gone(self.grandchild())

    def test_a_measured_run_stops_the_grandchild(self) -> None:
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        measured = child_usage.run_measured([sys.executable, "-c", CHILD, self.pid_path], 3, limits)
        self.assertTrue(measured["timed_out"])
        self.assert_gone(self.grandchild())

    def test_a_grandchild_ignoring_sigterm_is_killed_after_its_leader_exits(self) -> None:
        code, _, stderr = dtcommon.run(
            [sys.executable, "-c", CHILD_IGNORING_TERM, self.pid_path], timeout=3
        )
        self.assertEqual(code, 124, stderr)
        self.assert_gone(self.grandchild())

    def test_stopping_the_daemon_stops_its_childrens_groups(self) -> None:
        # As `RecheckRunner.stop` does: SIGTERM to the daemon's group, SIGKILL after 2 seconds.
        # The child is in a session of its own, so only the daemon's handler can reach it.
        daemon_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "daemon")
        daemon = subprocess.Popen(
            [sys.executable, "-c", DAEMON, daemon_dir, CHILD, self.pid_path],
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(daemon.wait, 10)
        grandchild = self.grandchild()
        os.killpg(daemon.pid, signal.SIGTERM)
        try:
            daemon.wait(2)
        except subprocess.TimeoutExpired:
            os.killpg(daemon.pid, signal.SIGKILL)
        self.assert_gone(grandchild)

    def test_a_reaped_child_leaves_no_group_recorded(self) -> None:
        dtcommon.run([sys.executable, "-c", "pass"], timeout=30)
        dtcommon.run([sys.executable, "-c", CHILD, self.pid_path], timeout=2)
        self.assertEqual(child_usage._live_groups, set())

    def test_a_child_that_finishes_answers_as_before(self) -> None:
        code, stdout, _ = dtcommon.run([sys.executable, "-c", "print('done')"], timeout=30)
        self.assertEqual((code, stdout.strip()), (0, "done"))

    def test_a_measured_light_over_its_hour_is_stopped_with_its_children(self) -> None:
        logs = os.path.join(self.directory, "logs")
        os.makedirs(logs)
        command = [sys.executable, "-c", CHILD, self.pid_path]
        with (
            unittest.mock.patch.object(footprint_run, "LIGHT_TIMEOUT_SECONDS", 3),
            # A lambda standing in for the `/usr/bin/time` command line, whatever it is given.
            unittest.mock.patch.object(footprint_run, "light_command", lambda *_: command),
        ):
            result = footprint_run.run_light("apple", self.directory, logs, sys.executable)
        self.assertIsNone(result["exit"])
        self.assert_gone(self.grandchild())

    def test_a_stopped_light_stops_the_children_its_daemon_started(self) -> None:
        logs = os.path.join(self.directory, "logs")
        os.makedirs(logs)
        command = [sys.executable, "-c", STUB_LIGHT, DAEMON_DIR, CHILD, self.pid_path]
        with (
            unittest.mock.patch.object(footprint_run, "LIGHT_TIMEOUT_SECONDS", 3),
            # A lambda standing in for the `/usr/bin/time` command line, whatever it is given.
            unittest.mock.patch.object(footprint_run, "light_command", lambda *_: command),
        ):
            result = footprint_run.run_light("apple", self.directory, logs, sys.executable)
        self.assertIsNone(result["exit"])
        self.assert_gone(self.grandchild())

    def test_the_readers_left_on_an_escaped_pipe_share_one_grace(self) -> None:
        # Joined one after another, stdout's and stderr's readers each took the whole grace,
        # and the writer a third, on pipes a grandchild in its own session holds.
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        started = time.monotonic()
        with unittest.mock.patch.object(child_usage, "READER_GRACE_SECONDS", 2.0):
            measured = child_usage.run_measured(
                [sys.executable, "-c", CHILD_ESCAPING_WITH_THE_PIPE, self.pid_path], 1, limits
            )
        elapsed = time.monotonic() - started
        os.kill(self.grandchild(), signal.SIGKILL)
        self.assertTrue(measured["timed_out"])
        # The timeout, the stop of a leader that obeys SIGTERM, and one grace, not two.
        self.assertLess(elapsed, 4.5)

    def test_an_exception_is_not_held_by_an_escaped_pipe(self) -> None:
        # The exception's stop closed stdout while its reader was blocked in `read`, holding
        # the reader's lock, so Control-C waited for the escaped grandchild to exit.
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        real_usage = child_usage.process_usage

        def interrupted(pid: int) -> Any:
            if os.path.exists(self.pid_path) and os.path.getsize(self.pid_path):
                raise KeyboardInterrupt
            return real_usage(pid)

        # Bounds the run with the bug in place: the grandchild is killed after 8 seconds.
        killer = threading.Timer(8, lambda: os.kill(self.grandchild(), signal.SIGKILL))
        started = time.monotonic()
        try:
            with (
                unittest.mock.patch.object(child_usage, "process_usage", interrupted),
                self.assertRaises(KeyboardInterrupt),
            ):
                killer.start()
                child_usage.run_measured(
                    [sys.executable, "-c", CHILD_ESCAPING_WITH_THE_PIPE, self.pid_path], 30, limits
                )
            elapsed = time.monotonic() - started
        finally:
            killer.cancel()
            try:
                os.kill(self.grandchild(), signal.SIGKILL)
            except ProcessLookupError:
                pass
        # The leader's stop: its SIGTERM, obeyed.
        self.assertLess(elapsed, 4)

    def test_a_stopped_light_is_not_held_by_an_escaped_grandchild(self) -> None:
        logs = os.path.join(self.directory, "logs")
        os.makedirs(logs)
        command = [sys.executable, "-c", CHILD_ESCAPING_WITH_THE_PIPE, self.pid_path]
        started = time.monotonic()
        with (
            unittest.mock.patch.object(footprint_run, "LIGHT_TIMEOUT_SECONDS", 2),
            unittest.mock.patch.object(footprint_run, "POST_STOP_READ_SECONDS", 1),
            # A lambda standing in for the `/usr/bin/time` command line, whatever it is given.
            unittest.mock.patch.object(footprint_run, "light_command", lambda *_: command),
        ):
            result = footprint_run.run_light("apple", self.directory, logs, sys.executable)
        elapsed = time.monotonic() - started
        os.kill(self.grandchild(), signal.SIGKILL)
        self.assertIsNone(result["exit"])
        self.assertLess(elapsed, 20)


class TheStopHandlerFitsTheAppsGrace(unittest.TestCase):
    """The app SIGKILLs a daemon `RecheckOutcome.terminationGrace` after its SIGTERM, so the
    handler's worst case, a group that ignores SIGTERM and a launch on another thread that is
    never recorded, ends inside it: past it, the launch in flight escapes the group kill."""

    def test_the_handlers_worst_case_ends_inside_the_apps_grace(self) -> None:
        swift = os.path.join(
            os.path.dirname(DAEMON_DIR), "app", "Sources", "Downtimer", "RecheckOutcome.swift"
        )
        with open(swift) as handle:
            found = re.search(
                r"static let terminationGrace: TimeInterval = ([0-9.]+)", handle.read()
            )
        self.assertIsNotNone(found)
        grace = float(found.group(1)) if found else 0.0
        ignoring = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import signal, time; signal.signal(signal.SIGTERM, "
                "signal.SIG_IGN); print(flush=True); time.sleep(60)",
            ],
            start_new_session=True,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(ignoring.wait)
        self.addCleanup(ignoring.kill)
        if ignoring.stdout:
            ignoring.stdout.readline()
            ignoring.stdout.close()
        passed_on: List[int] = []

        def previous(signal_number: int, frame: Any) -> None:
            passed_on.append(signal_number)

        handle = child_usage.stopping_handler(previous)
        started = time.monotonic()
        with (
            unittest.mock.patch.object(child_usage, "_live_groups", {ignoring.pid}),
            unittest.mock.patch.object(child_usage, "_spawns_in_flight", [1]),
            unittest.mock.patch.object(child_usage, "_stop_requested", []),
        ):
            handle(signal.SIGTERM, None)
        self.assertEqual(passed_on, [signal.SIGTERM])
        self.assertLess(time.monotonic() - started, grace)
        self.assertEqual(ignoring.wait(5), -signal.SIGKILL)

    def test_the_runner_gives_a_light_its_handlers_worst_case(self) -> None:
        # The runner's SIGKILL reaches the light's daemon after the grace its own handler sleeps
        # once `stop_lights_on_signals` ran, and after `LIGHT_STOP_GRACE_SECONDS` on a timeout.
        # The daemon is a process of its own that never calls it, so its worst case is read from
        # a fresh interpreter's defaults.
        with (
            unittest.mock.patch.object(
                child_usage, "SIGNAL_STOP_GRACE_SECONDS", child_usage.SIGNAL_STOP_GRACE_SECONDS
            ),
            unittest.mock.patch.object(child_usage, "stop_children_on_signals", lambda: None),
        ):
            footprint_run.stop_lights_on_signals()
            runner_grace = child_usage.SIGNAL_STOP_GRACE_SECONDS
        daemon = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, sys.argv[1]); import child_usage; "
                "print(child_usage.SIGNAL_STOP_GRACE_SECONDS + child_usage.IN_FLIGHT_WAIT_SECONDS)",
                DAEMON_DIR,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        worst_case = float(daemon.stdout)
        self.assertGreater(runner_grace, worst_case)
        self.assertGreater(footprint_run.LIGHT_STOP_GRACE_SECONDS, worst_case)


class EveryEntryThatStartsChildrenInstallsTheHandler(unittest.TestCase):
    """A child starts in a session of its own, so only the handler reaches it on a stop: the
    preferences diagnostic (`dtcommon.py` run as a script) ran `sw_vers` without it, and a SIGTERM
    left the child running."""

    ENTRIES = {
        "daemon/downtimer.py": "stop_children_on_signals",
        "daemon/resolutions.py": "stop_children_on_signals",
        "daemon/dependencies.py": "stop_children_on_signals",
        "daemon/coverage_report.py": "stop_children_on_signals",
        "daemon/dtcommon.py": "stop_children_on_signals",
        "sidecar/batch_pull.py": "stop_children_on_signals",
        "tools/footprint_run.py": "stop_lights_on_signals",
    }

    def test_the_handler_is_the_first_thing_each_entry_does(self) -> None:
        root = os.path.dirname(DAEMON_DIR)
        for relative, installer in sorted(self.ENTRIES.items()):
            with self.subTest(entry=relative):
                with open(os.path.join(root, relative)) as handle:
                    tree = ast.parse(handle.read())
                # The `if __name__ == "__main__":` blocks at the module's top level.
                blocks = [
                    node
                    for node in tree.body
                    if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test)
                ]
                self.assertEqual(len(blocks), 1)
                first = blocks[0].body[0]
                self.assertIsInstance(first, ast.Expr)
                self.assertTrue(ast.unparse(first).endswith(installer + "()"), ast.unparse(first))


class TheStopHandlerMissesNothing(GroupCase):
    """A stop signal reaches every child, however it lands. Each case runs a daemon-like parent."""

    def parent(self, script: str, *arguments: str) -> "subprocess.Popen[bytes]":
        process = subprocess.Popen(
            [sys.executable, "-c", script, DAEMON_DIR, *arguments],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        # Stopped whatever the test found; a no-op once it exited.
        self.addCleanup(process.kill)
        return process

    def wait_for(self, path: str) -> None:
        deadline = time.monotonic() + 10
        while not os.path.exists(path):
            self.assertLess(time.monotonic(), deadline, "never written: " + path)
            time.sleep(0.02)

    def pid_in(self, path: str) -> int:
        self.wait_for(path)
        deadline = time.monotonic() + 10
        while True:
            with open(path) as handle:
                text = handle.read().strip()
            if text:
                return int(text)
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)

    def test_a_stop_ends_the_ssh_master_and_deletes_its_folder(self) -> None:
        # Under /tmp, as the daemon's is: the socket folder's path has a 45-byte budget.
        parent = tempfile.mkdtemp(prefix="dtssh", dir="/tmp")
        self.addCleanup(shutil.rmtree, parent, True)
        opened = os.path.join(self.directory, "opened")
        daemon = self.parent(OPENED_A_MASTER, parent, opened)
        self.wait_for(opened)
        deadline = time.monotonic() + 10
        while True:
            with open(opened) as handle:
                fields = handle.read().split()
            if len(fields) == 2:
                break
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        master, directory = int(fields[0]), fields[1]
        self.assertTrue(os.path.isdir(directory))
        daemon.send_signal(signal.SIGTERM)
        self.assertEqual(daemon.wait(10), -signal.SIGTERM)
        self.assert_gone(master)
        self.assertFalse(os.path.exists(directory))

    def test_a_held_pid_with_another_name_is_left_alone(self) -> None:
        # The master may have exited and its pid been reused since `ssh -O check` read it.
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        child_usage.hold_process(other.pid, "ssh")
        self.addCleanup(child_usage.release_process, other.pid)
        self.assertEqual(child_usage.stop_held_processes(), 0)
        self.assertIsNone(other.poll())

    def test_a_signal_while_the_record_is_locked_still_ends_the_daemon(self) -> None:
        daemon = self.parent(SIGNALED_HOLDING_THE_LOCK)
        self.assertEqual(daemon.wait(5), -signal.SIGTERM)

    def test_children_started_during_the_grace_are_stopped_or_refused(self) -> None:
        raw_path = os.path.join(self.directory, "raw.pid")
        run_path = os.path.join(self.directory, "run.pid")
        daemon = self.parent(CHILDREN_DURING_THE_GRACE, CHILD, raw_path, run_path)
        time.sleep(1)
        daemon.send_signal(signal.SIGTERM)
        self.assertEqual(daemon.wait(10), -signal.SIGTERM)
        self.assert_gone(self.pid_in(raw_path))
        self.assertFalse(os.path.exists(run_path), "a child was started after the stop")

    def test_a_queued_item_does_not_start_after_control_c(self) -> None:
        daemon = self.parent(QUEUED_ITEMS, self.directory)
        self.wait_for(os.path.join(self.directory, "started-1"))
        time.sleep(0.3)
        started = time.monotonic()
        daemon.send_signal(signal.SIGINT)
        daemon.wait(10)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(os.path.exists(os.path.join(self.directory, "started-2")))

    def test_a_stop_delivered_to_a_worker_thread_is_handled_at_once(self) -> None:
        daemon = self.parent(QUEUED_ITEMS_SIGNAL_TO_A_WORKER, self.directory)
        self.wait_for(os.path.join(self.directory, "started-1"))
        time.sleep(0.3)
        started = time.monotonic()
        daemon.send_signal(signal.SIGINT)
        try:
            daemon.wait(8)
        except subprocess.TimeoutExpired:
            self.fail("the handler waited for the running item to finish")
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(os.path.exists(os.path.join(self.directory, "started-2")))

    def test_a_signal_between_fork_and_record_still_stops_the_child(self) -> None:
        daemon = self.parent(SIGNALED_INSIDE_SPAWN, self.pid_path)
        self.assertEqual(daemon.wait(10), -signal.SIGTERM)
        self.assert_gone(self.pid_in(self.pid_path))

    def test_a_run_asked_for_while_stopping_starts_nothing(self) -> None:
        with unittest.mock.patch.object(child_usage, "_stop_requested", [True]):
            code, _, stderr = dtcommon.run([sys.executable, "-c", CHILD, self.pid_path], timeout=30)
        self.assertEqual(code, 124)
        self.assertIn("stopping", stderr)
        self.assertFalse(os.path.exists(self.pid_path))

    def test_a_second_stop_signal_in_the_grace_does_not_end_the_cleanup_early(self) -> None:
        daemon = self.parent(SECOND_SIGNAL_IN_THE_GRACE, CHILD_IGNORING_TERM, self.pid_path)
        grandchild = self.grandchild()
        daemon.send_signal(signal.SIGTERM)
        time.sleep(0.2)
        daemon.send_signal(signal.SIGHUP)
        self.assertEqual(daemon.wait(10), -signal.SIGTERM, "the first signal's cleanup ends it")
        self.assert_gone(grandchild)

    def test_a_signal_while_a_worker_launches_still_stops_its_child(self) -> None:
        daemon = self.parent(SIGNALED_WHILE_A_WORKER_LAUNCHES, self.pid_path)
        self.assertEqual(daemon.wait(10), -signal.SIGTERM)
        self.assert_gone(self.pid_in(self.pid_path))

    def test_an_ignored_hangup_stays_ignored(self) -> None:
        daemon = self.parent(IGNORING_HANGUP)
        self.assertEqual(daemon.wait(30), 0, "a later run is not refused as stopping")

    def test_a_stopped_runner_lets_its_light_stop_its_children_first(self) -> None:
        runner = self.parent(
            RUNNER_SIGNALED,
            TOOLS_DIR,
            STUB_LIGHT,
            CHILD_IGNORING_TERM,
            self.pid_path,
            self.directory,
        )
        self.assertEqual(runner.wait(15), -signal.SIGTERM)
        self.assert_gone(self.pid_in(self.pid_path))


# A daemon-like parent whose worker thread is inside `stop_signals_held` when the stop arrives,
# as a SOFA fetch on a pool worker is between its body's rename and its sidecar's.
STOPPED_INSIDE_A_WORKERS_HOLD = """
import os, signal, sys, threading, time
sys.path.insert(0, sys.argv[1])
import child_usage
child_usage.stop_children_on_signals()
done_path = sys.argv[2]

def commit():
    with child_usage.stop_signals_held():
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.3)
        with open(done_path, "w") as handle:
            handle.write("both")

threading.Thread(target=commit).start()
time.sleep(10)
"""


class AStopGivesUpOnALeaderThatNeverExits(unittest.TestCase):
    def test_the_wait_after_the_sigkill_is_bounded(self) -> None:
        # A leader stuck in the kernel (uninterruptible I/O) does not exit on SIGKILL; the wait
        # for it polled for ever, and the caller's own bounded wait never ran.
        process = unittest.mock.Mock(pid=999_999)
        finished: List[bool] = []

        def run() -> None:
            child_usage.stop(process)
            finished.append(True)

        with (
            unittest.mock.patch.object(child_usage, "signal_group", lambda *_: True),
            unittest.mock.patch.object(child_usage, "exited_unreaped", lambda pid: False),
            unittest.mock.patch.object(child_usage, "KILL_GRACE_SECONDS", 0.1),
            unittest.mock.patch.object(child_usage, "SIGKILL_WAIT_SECONDS", 0.2),
        ):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(3)
        self.assertEqual(finished, [True])


class StuckChild:
    """A child stuck in uninterruptible I/O: SIGKILLed, it never exits, so an unbounded `wait`
    never returns. `communicate` always times out."""

    def __init__(self) -> None:
        self.pid = 999_999
        self.args = ["stuck"]
        self.returncode: Any = None
        self.stdin: Any = None
        self.stdout: Any = None
        self.stderr: Any = None
        self.forever = threading.Event()

    def wait(self, timeout: Any = None) -> int:
        if timeout is None:
            self.forever.wait()
        else:
            time.sleep(timeout)
        raise subprocess.TimeoutExpired(self.args, timeout)

    def communicate(self, input: Any = None, timeout: Any = None) -> Any:
        time.sleep(timeout or 0)
        raise subprocess.TimeoutExpired(self.args, timeout)


class AReapIsBoundedToo(unittest.TestCase):
    """After `stop`'s bounded wait, every caller's own reap was `wait()` with no timeout, so a
    child a SIGKILL does not end held a pool worker, and the light's run lock, for ever."""

    def finishes(self, call: Any) -> List[Any]:
        outcome: List[Any] = []

        def run() -> None:
            try:
                outcome.append(call())
            except BaseException as raised:  # noqa: BLE001 - the outcome is what is asserted
                outcome.append(raised)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(8)
        self.assertTrue(outcome, "the reap never returned")
        return outcome

    def setUp(self) -> None:
        self.child = StuckChild()
        self.addCleanup(self.child.forever.set)
        quiet = unittest.mock.patch.object(child_usage, "stop", lambda process: None)
        quiet.start()
        self.addCleanup(quiet.stop)

    def test_stop_and_reap(self) -> None:
        self.finishes(lambda: child_usage.stop_and_reap(cast(Any, self.child)))

    def test_a_grouped_run_that_timed_out(self) -> None:
        with unittest.mock.patch.object(child_usage, "spawn", lambda *_, **__: self.child):
            outcome = self.finishes(lambda: dtcommon.run_grouped(["stuck"], None, None, None, 0.01))
        self.assertIsInstance(outcome[0], subprocess.TimeoutExpired)

    def test_a_measured_run_that_timed_out(self) -> None:
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}
        with (
            unittest.mock.patch.object(child_usage, "exited_unreaped", lambda pid: False),
            unittest.mock.patch.object(child_usage, "process_usage", lambda pid: {}),
        ):
            outcome = self.finishes(
                lambda: child_usage.wait_measured(
                    cast(Any, self.child), time.monotonic(), 0, limits, None
                )
            )
        self.assertTrue(outcome[0]["timed_out"])

    def test_the_footprint_runners_stopped_light(self) -> None:
        with (
            unittest.mock.patch.object(footprint_run, "signal_light", lambda *_: None),
            unittest.mock.patch.object(footprint_run, "LIGHT_STOP_GRACE_SECONDS", 0.01),
            unittest.mock.patch.object(footprint_run, "POST_STOP_READ_SECONDS", 0.01),
        ):
            self.finishes(lambda: footprint_run.stop_light(cast(Any, self.child)))

    def test_an_osquery_sessions_close(self) -> None:
        # Its own `wait(timeout=10)` held the light 10 seconds past `stop`'s bounded wait.
        self.finishes(lambda: osquery_client.close_session({"process": self.child}))


class AnyOtherExceptionStopsTheChild(unittest.TestCase):
    """Only a timeout stopped the child: any other exception out of the wait (OSError,
    MemoryError, a KeyboardInterrupt with no handler) dropped its record and left it running."""

    def spawned(self, failing: Any) -> Any:
        started: List[Any] = []
        real = child_usage.spawn

        def spawn(*arguments: Any, **keywords: Any) -> Any:
            process = real(
                [sys.executable, "-c", "import time; time.sleep(30)"], *arguments[1:], **keywords
            )
            self.addCleanup(child_usage.stop_and_reap, process)
            started.append(process)
            failing(process)
            return process

        return started, unittest.mock.patch.object(child_usage, "spawn", spawn)

    def test_a_grouped_run(self) -> None:
        def broken(process: Any) -> None:
            def communicate(*_: Any, **__: Any) -> Any:
                raise MemoryError("fixture")

            process.communicate = communicate

        started, patcher = self.spawned(broken)
        with patcher, self.assertRaises(MemoryError):
            dtcommon.run_grouped(["stuck"], None, None, None, 30)
        self.assertIsNotNone(started[0].returncode, "the child was left running")

    def test_a_measured_run(self) -> None:
        started, patcher = self.spawned(lambda process: None)
        limits: child_usage.Limits = {"cpu_seconds": 0, "memory_bytes": 0, "wall_seconds": 0}

        def broken(*_: Any, **__: Any) -> Any:
            raise OSError("fixture")

        with (
            patcher,
            unittest.mock.patch.object(child_usage, "wait_measured", broken),
            self.assertRaises(OSError),
        ):
            child_usage.run_measured(["stuck"], 30, limits)
        self.assertIsNotNone(started[0].returncode, "the child was left running")

    def test_a_reaped_child_is_not_signaled(self) -> None:
        # Once reaped, the child's pid, and so its group id, can be another process's.
        process = child_usage.spawn([sys.executable, "-c", "pass"], None, None, False)
        process.communicate()
        sent: List[Tuple[int, int]] = []

        def killpg(group: int, signal_number: int) -> None:
            sent.append((group, signal_number))

        with unittest.mock.patch.object(child_usage.os, "killpg", killpg):
            child_usage.stop_and_reap(process)
        self.assertEqual(sent, [])


class WhatAChildIsGivenIsHeldForTheHandler(unittest.TestCase):
    """The stop handler ends the process without running a `finally`, so a temporary file or
    folder made for a child is removed by it only when held (`child_usage.hold_temporary`)."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-held-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.addCleanup(child_usage._temporary_paths.clear)

    def held(self) -> List[str]:
        return sorted(child_usage._temporary_paths)

    def test_the_atc_config(self) -> None:
        import app_usage

        path = app_usage.write_atc_config(os.path.join(self.directory, "usage.db"))
        self.assertIn(path, self.held())
        app_usage.remove_atc_config(path)
        self.assertEqual(self.held(), [])
        self.assertFalse(os.path.exists(path))

    def test_an_atc_config_that_does_not_write_is_removed_and_released(self) -> None:
        import app_usage

        made: List[str] = []
        real = tempfile.mkstemp

        def mkstemp(*arguments: Any, **keywords: Any) -> Tuple[int, str]:
            keywords["dir"] = self.directory
            descriptor, path = real(*arguments, **keywords)
            made.append(path)
            return descriptor, path

        def dump(*_: Any, **__: Any) -> None:
            raise OSError(28, "No space left on device")

        with (
            unittest.mock.patch.object(app_usage.tempfile, "mkstemp", mkstemp),
            unittest.mock.patch.object(app_usage.json, "dump", dump),
            self.assertRaises(OSError),
        ):
            app_usage.write_atc_config(os.path.join(self.directory, "usage.db"))
        self.assertEqual(self.held(), [])
        self.assertFalse(os.path.exists(made[0]))

    def test_an_autopkg_check_report(self) -> None:
        import checks_autopkg

        during: List[List[str]] = []

        def run(argv: Any, **_: Any) -> Tuple[int, str, str]:
            report = next(arg for arg in argv if arg.startswith("--report-plist="))
            during.append([report.split("=", 1)[1]] + self.held())
            return 1, "", "refused"

        with unittest.mock.patch.object(checks_autopkg.dtcommon, "run", run):
            checks_autopkg.run_one_check("Thing.download", "autopkg", [], "")
        self.assertIn(during[0][0], during[0][1:])
        self.assertEqual(self.held(), [])

    def test_a_package_scratch_folder(self) -> None:
        import download_versions

        during: List[List[str]] = []

        def runner(argv: Any, timeout: Any) -> Tuple[int, str, str]:
            during.append([argv[argv.index("-C") + 1]] + self.held())
            return 1, "", "not a xar"

        download_versions.version_in_flat_package("/nonexistent.pkg", "p", "b", runner)
        self.assertIn(during[0][0], during[0][1:])
        self.assertEqual(self.held(), [])

    def test_the_app_store_table_copy(self) -> None:
        import sqlite3

        import checks_apple

        database = os.path.join(self.directory, "storeagent.db")
        with open(database, "w") as handle:
            handle.write("not sqlite")
        during: List[List[str]] = []

        def connect(path: str) -> Any:
            during.append([os.path.dirname(path)] + self.held())
            raise sqlite3.Error("fixture")

        with unittest.mock.patch.object(checks_apple.sqlite3, "connect", connect):
            checks_apple.read_store_offers(database)
        self.assertIn(during[0][0], during[0][1:])
        self.assertEqual(self.held(), [])


class AWorkersHoldIsWaitedFor(unittest.TestCase):
    def test_a_stop_during_a_workers_hold_ends_the_process_after_the_block(self) -> None:
        directory = tempfile.mkdtemp(prefix="dt-hold-")
        self.addCleanup(shutil.rmtree, directory, True)
        done_path = os.path.join(directory, "done")
        process = subprocess.Popen(
            [sys.executable, "-c", STOPPED_INSIDE_A_WORKERS_HOLD, DAEMON_DIR, done_path]
        )
        self.addCleanup(process.kill)
        self.assertEqual(process.wait(15), -signal.SIGTERM)
        self.assertTrue(os.path.exists(done_path), "the handler ended the process mid-block")


class ARecordWhileStopping(unittest.TestCase):
    def test_a_child_recorded_while_stopping_is_killed_before_the_record_is_free(self) -> None:
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
        )
        self.addCleanup(child_usage.untrack, child.pid)
        self.addCleanup(child.kill)
        recorder = threading.Thread(target=child_usage.track, args=(child.pid,), daemon=True)
        with (
            unittest.mock.patch.object(child_usage, "_stop_requested", [True]),
            child_usage._live_groups_lock,
        ):
            # The record is held, as the handler holds it; the child dies all the same.
            recorder.start()
            try:
                child.wait(5)
            except subprocess.TimeoutExpired:
                self.fail("the child waited for the record's lock to be killed")
        recorder.join(5)
        self.assertEqual(child.returncode, -signal.SIGKILL)


class ARetryEndsWhenStopping(unittest.TestCase):
    """A retry pause wakes once the process is stopping, and no attempt starts after it."""

    def retried(self, policy: dict) -> tuple:
        attempts = []

        def attempt() -> tuple:
            attempts.append(time.monotonic())
            return None, "unreachable"

        flag: list = []
        # Set from a timer thread, as the handler sets it while a pool worker waits.
        threading.Timer(0.2, flag.append, (True,)).start()
        started = time.monotonic()
        with unittest.mock.patch.object(child_usage, "_stop_requested", flag):
            _, error = dtcommon.retry_with_backoff("feed", attempt, policy)
        return time.monotonic() - started, len(attempts), error

    def test_the_pause_between_sets_ends_when_stopping(self) -> None:
        policy = {"attempts_per_set": 1, "sets": 2, "pause_between_sets_seconds": 5}
        elapsed, attempts, error = self.retried(policy)
        self.assertLess(elapsed, 2)
        self.assertEqual(attempts, 1)
        self.assertIn("stopping", str(error))

    def test_a_backoff_ends_when_stopping(self) -> None:
        policy = {"attempts_per_set": 3, "sets": 1, "initial_backoff_seconds": 5}
        elapsed, attempts, error = self.retried(policy)
        self.assertLess(elapsed, 2)
        self.assertEqual(attempts, 1)
        self.assertIn("stopping", str(error))


if __name__ == "__main__":
    unittest.main()
