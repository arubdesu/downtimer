"""A query over the osquery session that gets no answer is an error after a bound, not a hang.

The vendored Thrift socket has no timeout, so a stalled extension held the light and its run
lock until something killed the process, and every later run exited "already running". The
manager here is a fake whose query blocks until the test releases it.
"""

import importlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Tuple

import checks_apple
import child_usage
import osquery_client


class Result:
    def __init__(self) -> None:
        self.status = unittest.mock.Mock(code=0, message="")
        self.response = [{"answer": "1"}]


class StalledManager:
    def __init__(self) -> None:
        self.release = threading.Event()

    def query(self, sql: str) -> Result:
        self.release.wait(10)
        return Result()


class AQueryIsBounded(unittest.TestCase):
    def setUp(self) -> None:
        limit = unittest.mock.patch.object(osquery_client, "QUERY_TIMEOUT_SECONDS", 0.2)
        limit.start()
        self.addCleanup(limit.stop)

    def test_a_stalled_query_is_an_error_and_spends_the_session(self) -> None:
        manager = StalledManager()
        self.addCleanup(manager.release.set)
        session: Dict[str, Any] = {"manager": manager}
        rows, error = osquery_client.query(session, "select 1")
        self.assertEqual(rows, [])
        self.assertIn("no answer within", str(error))
        self.assertIsNone(session["manager"], "a late reply must not answer the next query")
        rows, error = osquery_client.query(session, "select 2")
        self.assertEqual((rows, error), ([], "session has no manager client"))

    def test_the_callers_timeout_bounds_a_query_on_the_session(self) -> None:
        manager = StalledManager()
        self.addCleanup(manager.release.set)
        # A client whose close ends the stalled read, as closing the socket does.
        client = unittest.mock.Mock(close=manager.release.set)
        session: Dict[str, Any] = {"manager": manager, "client": client}
        started = time.monotonic()
        with unittest.mock.patch.object(osquery_client, "QUERY_TIMEOUT_SECONDS", 30):
            rows, error = osquery_client.query_or_spawn(session, "osqueryi", "select 1", timeout=1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("no answer within 1s", error)

    def test_a_read_the_close_does_not_end_costs_no_more_than_the_budget(self) -> None:
        # Closing a socket does not end a `recv` blocked on it; joined for 5 seconds more, the
        # light and its run lock waited past the caller's timeout.
        manager = StalledManager()
        self.addCleanup(manager.release.set)
        session: Dict[str, Any] = {"manager": manager, "client": unittest.mock.Mock()}
        started = time.monotonic()
        result, error = osquery_client.timed_query(session, manager, "select 1", 0.3)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertIsNone(result)
        self.assertIn("no answer within", error)

    def test_the_sockets_timeout_is_the_querys_budget(self) -> None:
        # So the worker's read ends by itself at the budget, as `open_within` bounds a connect.
        timeouts: List[Any] = []
        socket = unittest.mock.Mock(setTimeout=timeouts.append)
        transport = unittest.mock.Mock(_TBufferedTransport__trans=socket)
        client = unittest.mock.Mock(_transport=transport)
        manager = StalledManager()
        manager.release.set()
        session: Dict[str, Any] = {"manager": manager, "client": client}
        osquery_client.timed_query(session, manager, "select 1", 2)
        self.assertEqual(timeouts, [(2 + osquery_client.SOCKET_GRACE_SECONDS) * 1000, None])

    def test_a_spent_session_falls_back_to_a_spawn(self) -> None:
        session: Dict[str, Any] = {"manager": None, osquery_client.SPENT_KEY: True}
        spawned = []

        def run(argv: Any, timeout: int = 0) -> Any:
            spawned.append(argv)
            return 0, '[{"answer": "2"}]', ""

        with unittest.mock.patch.object(osquery_client.dtcommon, "run", run):
            rows, error = osquery_client.query_or_spawn(session, "osqueryi", "select 2")
        self.assertEqual((rows, error, len(spawned)), ([{"answer": "2"}], "", 1))

    def test_a_query_that_raised_spends_the_session(self) -> None:
        # A transport error mid-reply leaves the client's stream at an unknown point: the next
        # query on it read the rest of this one's reply as its own.
        class Raising:
            def query(self, sql: str) -> Any:
                raise OSError("timed out")

        session: Dict[str, Any] = {"manager": Raising(), "client": unittest.mock.Mock()}
        rows, error = osquery_client.query(session, "select 1")
        self.assertEqual(rows, [])
        self.assertIn("OSError", str(error))
        self.assertTrue(session.get(osquery_client.SPENT_KEY))
        self.assertIsNone(session["manager"])

    def test_a_client_without_a_socket_timeout_is_logged(self) -> None:
        # Nothing then ends the worker's read but the session's SIGKILL of osqueryi, whose
        # end of the socket closes with it; silent, a stalled worker was invisible.
        manager = StalledManager()
        manager.release.set()
        session: Dict[str, Any] = {"manager": manager, "client": object()}
        with (
            unittest.mock.patch.object(osquery_client, "_unbounded_read_logged", False),
            unittest.mock.patch.object(osquery_client.dtcommon, "log") as log,
        ):
            osquery_client.timed_query(session, manager, "select 1", 1)
            osquery_client.timed_query(session, manager, "select 1", 1)
        lines = [call.args[0] for call in log.call_args_list if "socket timeout" in call.args[0]]
        self.assertEqual(len(lines), 1, log.call_args_list)

    def test_an_answered_query_returns_its_rows(self) -> None:
        manager = StalledManager()
        manager.release.set()
        rows, error = osquery_client.query({"manager": manager}, "select 1")
        self.assertEqual((rows, error), ([{"answer": "1"}], None))


class AValueThatIsNotUTF8IsRead(unittest.TestCase):
    """One bad value in a reply used to raise mid-stream and end the light's osquery session."""

    BAD = b"caf\xe9.app"

    def test_a_bad_byte_becomes_a_replacement_character(self) -> None:
        class Protocol:
            def readBinary(self) -> bytes:  # noqa: N802 - thrift's own name
                return AValueThatIsNotUTF8IsRead.BAD

        client = unittest.mock.Mock(_protocol=Protocol())
        osquery_client.read_text_tolerantly(client)
        self.assertEqual(client._protocol.readString(), "caf\ufffd.app")

    def test_a_client_without_the_vendored_layout_is_left_alone(self) -> None:
        osquery_client.read_text_tolerantly(object())

    @unittest.skipUnless(osquery_client.available(), "the vendored bindings are not built")
    def test_the_vendored_client_reads_the_value_after_a_bad_one(self) -> None:
        # The bundled protocol over a memory buffer: what follows the bad value is read from
        # where it starts, which is what lets the session go on.
        # By name, because the bindings are on the path only once `available()` has put them there.
        TBinaryProtocol = importlib.import_module("thrift.protocol.TBinaryProtocol")
        TTransport = importlib.import_module("thrift.transport.TTransport")

        written = TTransport.TMemoryBuffer()
        writer = TBinaryProtocol.TBinaryProtocol(written)
        writer.writeBinary(self.BAD)
        writer.writeString("Zed.app")
        reader = TBinaryProtocol.TBinaryProtocol(TTransport.TMemoryBuffer(written.getvalue()))
        with self.assertRaises(UnicodeDecodeError):
            TBinaryProtocol.TBinaryProtocol(
                TTransport.TMemoryBuffer(written.getvalue())
            ).readString()
        osquery_client.read_text_tolerantly(unittest.mock.Mock(_protocol=reader))
        self.assertEqual([reader.readString(), reader.readString()], ["caf\ufffd.app", "Zed.app"])


# osqueryi's stand-in: an extension in its group that records its pid, then both wait.
FORKS_AN_EXTENSION = """
import subprocess, sys, time
extension = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(sys.argv[1], "w") as handle:
    handle.write(str(extension.pid))
time.sleep(60)
"""


class StalledClient:
    """An extension client whose socket accepts the connection and whose manager never answers."""

    def __init__(self, path: str) -> None:
        self.manager = StalledManager()
        self.closed = False

    def open(self, timeout: float = 1, interval: float = 0.2) -> None:
        pass

    def extension_manager_client(self) -> StalledManager:
        return self.manager

    def close(self) -> None:
        self.closed = True
        self.manager.release.set()


class TheConnectProbeIsBounded(unittest.TestCase):
    def test_a_manager_that_never_answers_ends_the_session_within_the_window(self) -> None:
        clients = []

        def client(path: str) -> StalledClient:
            made = StalledClient(path)
            clients.append(made)
            return made

        real_exists = os.path.exists
        real_popen = child_usage.subprocess.Popen
        directory = tempfile.mkdtemp(prefix="dt-osquery-")
        self.addCleanup(shutil.rmtree, directory, True)
        extension_pid_path = os.path.join(directory, "extension.pid")
        spawned: List[Any] = []

        def osqueryi(argv: Any, **keywords: Any) -> Any:
            # Stands in for osqueryi: forks an extension in its own group, as osqueryi does.
            process = real_popen(
                [sys.executable, "-c", FORKS_AN_EXTENSION, extension_pid_path], **keywords
            )
            spawned.append(process)
            return process

        started = time.monotonic()
        with (
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", client),
            unittest.mock.patch.object(osquery_client, "CONNECT_TIMEOUT_SECONDS", 0.5),
            unittest.mock.patch.object(child_usage.subprocess, "Popen", osqueryi),
            # The socket osqueryi would make: present, so the probe is reached.
            unittest.mock.patch.object(
                osquery_client.os.path,
                "exists",
                lambda path: path.endswith("/em") or real_exists(path),
            ),
        ):
            session, error = osquery_client.open_session("osqueryi", ["ext"], ["table"])
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNone(session)
        self.assertIn("no answer within", str(error))
        self.assertTrue(clients[0].closed, "the client is closed so the blocked read ends")
        self.assertIsNotNone(spawned[0].poll(), "osqueryi is stopped and reaped")
        assert_gone(self, extension_pid_path)


def assert_gone(case: unittest.TestCase, pid_path: str) -> None:
    """The extension recorded at `pid_path` has started and is gone within 5 seconds."""
    deadline = time.monotonic() + 10
    text = ""
    while not text:
        case.assertLess(time.monotonic(), deadline, "the extension never started")
        if os.path.exists(pid_path):
            with open(pid_path) as handle:
                text = handle.read().strip()
        if not text:
            time.sleep(0.02)
    pid = int(text)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(pid, signal.SIGKILL)
    case.fail("the extension osqueryi forked outlived the session")


class AStopEndsTheSessionWait(unittest.TestCase):
    """A stop signal ends `open_session`'s waits for the socket and the tables, on any thread."""

    def opened_while_stopping(self, socket_appears: bool) -> Tuple[Any, str, float]:
        directory = tempfile.mkdtemp(prefix="dt-osquery-")
        self.addCleanup(shutil.rmtree, directory, True)
        extension_pid_path = os.path.join(directory, "extension.pid")
        real_popen = child_usage.subprocess.Popen
        real_exists = os.path.exists

        def osqueryi(argv: Any, **keywords: Any) -> Any:
            return real_popen(
                [sys.executable, "-c", FORKS_AN_EXTENSION, extension_pid_path], **keywords
            )

        class Answering(StalledClient):
            # Connects and answers the probe at once; the tables never register.
            def __init__(self, path: str) -> None:
                super().__init__(path)
                self.manager.release.set()

        flag: List[bool] = []
        # Set from a timer thread, as the handler sets it while this runs on a pool worker.
        threading.Timer(0.3, flag.append, (True,)).start()
        started = time.monotonic()
        with (
            unittest.mock.patch.object(child_usage, "_stop_requested", flag),
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", Answering),
            unittest.mock.patch.object(osquery_client, "CONNECT_TIMEOUT_SECONDS", 10),
            unittest.mock.patch.object(osquery_client, "REGISTER_TIMEOUT_SECONDS", 10),
            unittest.mock.patch.object(child_usage.subprocess, "Popen", osqueryi),
            unittest.mock.patch.object(
                osquery_client.os.path,
                "exists",
                lambda path: (socket_appears and path.endswith("/em")) or real_exists(path),
            ),
        ):
            session, error = osquery_client.open_session("osqueryi", ["ext"], ["table"])
        elapsed = time.monotonic() - started
        assert_gone(self, extension_pid_path)
        return session, str(error), elapsed

    def test_a_stop_ends_the_wait_for_the_socket(self) -> None:
        session, error, elapsed = self.opened_while_stopping(False)
        self.assertIsNone(session)
        self.assertIn("stopping", error)
        self.assertLess(elapsed, 2)

    def test_a_stop_ends_the_wait_for_the_tables(self) -> None:
        session, error, elapsed = self.opened_while_stopping(True)
        self.assertIsNone(session)
        self.assertIn("stopping", error)
        self.assertLess(elapsed, 2)


# A process whose main thread waits on a query that never answers, with the stop handler in.
WAITS_ON_A_STALLED_QUERY = """
import threading
import child_usage
import osquery_client


class Stalled:
    def query(self, sql):
        threading.Event().wait(30)


child_usage.stop_children_on_signals()
print("ready", flush=True)
osquery_client.timed_query({"manager": None}, Stalled(), "select 1", 5)
"""


class AStopEndsTheWaitForAQuery(unittest.TestCase):
    """The stop handler runs while the main thread waits on a query, not once the query's
    budget is spent: one long join held it for the whole budget."""

    def test_a_stop_signal_is_handled_within_a_poll(self) -> None:
        process = subprocess.Popen(
            [sys.executable, "-c", WAITS_ON_A_STALLED_QUERY], stdout=subprocess.PIPE, text=True
        )
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline() if process.stdout else "", "ready\n")
        time.sleep(0.2)
        signaled = time.monotonic()
        process.send_signal(signal.SIGTERM)
        code = process.wait(10)
        if process.stdout:
            process.stdout.close()
        self.assertEqual(code, -signal.SIGTERM)
        self.assertLess(time.monotonic() - signaled, 1.5)

    def test_a_stop_flag_set_on_another_thread_ends_the_wait(self) -> None:
        # As on a pool worker, where the handler runs on the main thread and only the flag
        # reaches this wait.
        manager = StalledManager()
        self.addCleanup(manager.release.set)
        flag: List[bool] = []
        threading.Timer(0.2, flag.append, (True,)).start()
        session: Dict[str, Any] = {"manager": manager}
        started = time.monotonic()
        with unittest.mock.patch.object(child_usage, "_stop_requested", flag):
            result, error = osquery_client.timed_query(session, manager, "select 1", 5)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertIsNone(result)
        self.assertIn("stopping", error)
        self.assertIsNone(session["manager"])


class AFailedProbeConnectsAfresh(unittest.TestCase):
    def test_the_client_is_closed_before_the_next_connect(self) -> None:
        events: List[str] = []

        class FirstProbeFails:
            def __init__(self, path: str) -> None:
                self.probes = 0

            def open(self, timeout: float = 1, interval: float = 0.2) -> None:
                events.append("open")

            def close(self) -> None:
                events.append("close")

            def extension_manager_client(self) -> "FirstProbeFails":
                return self

            def query(self, sql: str) -> Result:
                answer = Result()
                if sql == "select 1 as probe":
                    self.probes += 1
                    answer.status.code = 1 if self.probes == 1 else 0
                return answer

        real_exists = os.path.exists
        real_popen = subprocess.Popen
        with (
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", FirstProbeFails),
            unittest.mock.patch.object(osquery_client, "REGISTER_TIMEOUT_SECONDS", 0.3),
            unittest.mock.patch.object(
                child_usage.subprocess,
                "Popen",
                lambda argv, **keywords: real_popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"], **keywords
                ),
            ),
            unittest.mock.patch.object(
                osquery_client.os.path,
                "exists",
                lambda path: path.endswith("/em") or real_exists(path),
            ),
        ):
            osquery_client.open_session("osqueryi", ["ext"], ["table"])
        self.assertEqual(events[:3], ["open", "close", "open"])

    def test_a_probe_that_raised_connects_again_within_the_window(self) -> None:
        # A probe's worker that raised spent the session, so a manager not quite up yet ended
        # the whole open where the window was there to wait for it.
        class FirstProbeRaises:
            def __init__(self, path: str) -> None:
                self.probes = 0

            def open(self, timeout: float = 1, interval: float = 0.2) -> None:
                pass

            def close(self) -> None:
                pass

            def extension_manager_client(self) -> "FirstProbeRaises":
                return self

            def query(self, sql: str) -> Result:
                if sql == "select 1 as probe":
                    self.probes += 1
                    if self.probes == 1:
                        raise OSError("connection reset")
                answer = Result()
                answer.status.code = 0
                answer.response = [{"registered": "1"}]
                return answer

        real_exists = os.path.exists
        real_popen = subprocess.Popen
        with (
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", FirstProbeRaises),
            unittest.mock.patch.object(
                child_usage.subprocess,
                "Popen",
                lambda argv, **keywords: real_popen(
                    [sys.executable, "-c", "import time; time.sleep(30)"], **keywords
                ),
            ),
            unittest.mock.patch.object(
                osquery_client.os.path,
                "exists",
                lambda path: path.endswith("/em") or real_exists(path),
            ),
        ):
            session, error = osquery_client.open_session("osqueryi", ["ext"], ["table"])
        osquery_client.close_session(session)
        self.assertIsNone(error)
        self.assertIsNotNone(session)


class RecordingSocket:
    def __init__(self) -> None:
        self.timeouts: List[Any] = []

    def setTimeout(self, milliseconds: Any) -> None:  # noqa: N802 - thrift's own name
        self.timeouts.append(milliseconds)


class HangingTransport:
    """A transport whose connect blocks for the socket's whole timeout, then fails, as one to a
    manager whose listen queue is full does."""

    def __init__(self) -> None:
        self._TBufferedTransport__trans = RecordingSocket()
        self.attempts = 0

    def open(self) -> None:
        self.attempts += 1
        time.sleep(self._TBufferedTransport__trans.timeouts[-1] / 1000)
        raise OSError("timed out")


class RetryingClient:
    """The vendored `ExtensionClient.open`: attempts until `timeout` is spent, `interval` apart."""

    def __init__(self) -> None:
        self._transport = HangingTransport()

    def open(self, timeout: float = 1, interval: float = 0.2) -> bool:
        delay = 0.0
        while delay < timeout:
            try:
                self._transport.open()
                return True
            except OSError:
                pass
            delay += interval
            time.sleep(interval)
        return False


class TheConnectIsBounded(unittest.TestCase):
    def test_the_socket_has_a_timeout_while_it_connects_and_none_after(self) -> None:
        socket = RecordingSocket()
        seen: List[Any] = []
        client = unittest.mock.Mock()
        client._transport._TBufferedTransport__trans = socket
        # A lambda recording the socket's timeout at the moment the connect runs.
        client._transport.open = lambda: seen.append(list(socket.timeouts))
        osquery_client.open_within(client, 2.5)
        self.assertEqual(seen, [[2500.0]])
        self.assertEqual(socket.timeouts, [2500.0, None])

    def test_one_connect_takes_no_more_than_the_time_left(self) -> None:
        client = RetryingClient()
        started = time.monotonic()
        with self.assertRaises(OSError):
            osquery_client.open_within(client, 0.3)
        self.assertLess(time.monotonic() - started, 0.6)
        self.assertEqual(client._transport.attempts, 1)


class TheStdinSessionIsStoppedWithItsGroup(unittest.TestCase):
    def test_a_timed_out_session_stops_osqueryi_and_its_extension(self) -> None:
        directory = tempfile.mkdtemp(prefix="dt-osquery-")
        self.addCleanup(shutil.rmtree, directory, True)
        extension_pid_path = os.path.join(directory, "extension.pid")
        real_popen = subprocess.Popen
        spawned: List[Any] = []

        def osqueryi(argv: Any, **keywords: Any) -> Any:
            # Stands in for osqueryi: forks an extension, as osqueryi does, and answers nothing.
            process = real_popen(
                [sys.executable, "-c", FORKS_AN_EXTENSION, extension_pid_path], **keywords
            )
            spawned.append(process)
            return process

        with (
            unittest.mock.patch.object(checks_apple.dependencies, "resolve_path", lambda n, c: n),
            unittest.mock.patch.object(checks_apple, "OSQUERY_SESSION_TIMEOUT", 1),
            unittest.mock.patch.object(checks_apple, "EXTENSION_REGISTER_SECONDS", 0),
            unittest.mock.patch.object(subprocess, "Popen", osqueryi),
        ):
            stdout, error = checks_apple.run_osquery_session_stdin([("os", "select 1")], {})
        self.assertIsNone(stdout)
        self.assertIn("timed out", str(error))
        self.assertIsNotNone(spawned[0].returncode, "osqueryi is reaped")
        self.assertNotIn(spawned[0].pid, child_usage._live_groups)
        assert_gone(self, extension_pid_path)

    def test_a_batch_larger_than_the_pipe_is_bounded_by_the_timeout(self) -> None:
        # The stand-in never reads stdin, so a plain write of the batch blocked before the
        # session's timeout started.
        directory = tempfile.mkdtemp(prefix="dt-osquery-")
        self.addCleanup(shutil.rmtree, directory, True)
        extension_pid_path = os.path.join(directory, "extension.pid")
        real_popen = subprocess.Popen
        spawned: List[Any] = []

        def osqueryi(argv: Any, **keywords: Any) -> Any:
            process = real_popen(
                [sys.executable, "-c", FORKS_AN_EXTENSION, extension_pid_path], **keywords
            )
            spawned.append(process)
            return process

        answers: List[Tuple[Any, Any]] = []
        batch: List[Tuple[str, str]] = [("os", "select '{}'".format("x" * 300_000))]

        def run() -> None:
            answers.append(checks_apple.run_osquery_session_stdin(batch, {}))

        with (
            unittest.mock.patch.object(checks_apple.dependencies, "resolve_path", lambda n, c: n),
            unittest.mock.patch.object(checks_apple, "OSQUERY_SESSION_TIMEOUT", 0.5),
            unittest.mock.patch.object(checks_apple, "EXTENSION_REGISTER_SECONDS", 0),
            unittest.mock.patch.object(subprocess, "Popen", osqueryi),
        ):
            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            worker.join(5)
        if worker.is_alive():
            for process in spawned:
                os.killpg(process.pid, signal.SIGKILL)
            worker.join(5)
            self.fail("the batch's write blocked past the session's timeout")
        self.assertIsNone(answers[0][0])
        self.assertIn("timed out", str(answers[0][1]))
        assert_gone(self, extension_pid_path)


class ASpentSessionIsReaped(unittest.TestCase):
    def test_osqueryi_is_reaped_and_its_files_go_when_the_session_is_spent(self) -> None:
        # SIGKILLed and left unreaped, osqueryi sat as a zombie, with its socket folder and
        # autoload file, until the light ended.
        directory = tempfile.mkdtemp(prefix="dt-osq-spent-")
        self.addCleanup(shutil.rmtree, directory, True)
        socket_dir = os.path.join(directory, "downtimer-osq-x")
        os.makedirs(socket_dir)
        autoload = os.path.join(directory, "downtimer-extload-x.txt")
        with open(autoload, "w") as handle:
            handle.write("/ext\n")
        process = child_usage.spawn(
            [sys.executable, "-c", "import time; time.sleep(30)"], None, None, True
        )
        self.addCleanup(osquery_client.close_session, {"process": process})
        session: Dict[str, Any] = {
            "process": process,
            "socket_dir": socket_dir,
            "autoload_path": autoload,
            "client": None,
        }
        osquery_client.spend_session(session)
        self.assertIsNotNone(process.returncode, "reaped")
        self.assertEqual(os.listdir(directory), [])
        # Its pipes too, which otherwise stayed open until `close_session` at the light's end.
        streams = [process.stdin, process.stdout, process.stderr]
        self.assertTrue(all(stream is None or stream.closed for stream in streams), streams)


class TheStdinFallbackSeesAStop(unittest.TestCase):
    def test_a_stop_during_the_registration_pause_sends_nothing(self) -> None:
        # A plain 8-second sleep: Control-C took 8.05 seconds to end the process.
        class Waiting:
            pid = 999_998
            stdin = io.StringIO()

            def communicate(self, *_: Any, **__: Any) -> Any:
                raise AssertionError("the batch was sent while stopping")

        stopped: List[Any] = []
        started = time.monotonic()
        with (
            unittest.mock.patch.object(child_usage, "spawn", lambda *_, **__: Waiting()),
            unittest.mock.patch.object(child_usage, "stop_and_reap", stopped.append),
            unittest.mock.patch.object(child_usage, "_stop_requested", True),
        ):
            stdout, error = checks_apple.run_osquery_session_stdin([("s", "select 1")], {})
        self.assertLess(time.monotonic() - started, 1)
        self.assertIsNone(stdout)
        self.assertIn("stopping", str(error))
        self.assertEqual(len(stopped), 1)


# A daemon that installs the stop handler, opens an osquery session under `tempfile.tempdir`
# = argv[2], and gets a SIGTERM just after osqueryi's stand-in starts.
STOPPED_WHILE_OPENING = """
import os, signal, sys, tempfile
sys.path.insert(0, sys.argv[1])
import child_usage, osquery_client
child_usage.stop_children_on_signals()
tempfile.tempdir = sys.argv[2]
real_spawn = child_usage.spawn

def spawn_then_stopped(argv, *rest, **keywords):
    process = real_spawn([sys.executable, "-c", "import time; time.sleep(30)"], *rest, **keywords)
    os.kill(os.getpid(), signal.SIGTERM)
    return process

child_usage.spawn = spawn_then_stopped
osquery_client.available = lambda: True
osquery_client._extension_client = object()
osquery_client.open_session("osqueryi", ["/ext"], ["t"])
"""


class AStopWhileOpeningLeavesNoFiles(unittest.TestCase):
    def test_a_sigterm_after_the_spawn_removes_the_sessions_files(self) -> None:
        # The handler ends the process by the signal, so no `finally` runs: the socket folder
        # and autoload file stayed behind on every stopped run.
        directory = tempfile.mkdtemp(prefix="dt-osq-stopped-")
        self.addCleanup(shutil.rmtree, directory, True)
        daemon = os.path.join(os.path.dirname(os.path.abspath(osquery_client.__file__)))
        result = subprocess.run(
            [sys.executable, "-c", STOPPED_WHILE_OPENING, daemon, directory],
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, -signal.SIGTERM, result.stderr)
        self.assertEqual(os.listdir(directory), [])


class AnExceptionAfterTheSpawnClosesTheSession(unittest.TestCase):
    """An exception after osqueryi started skipped `close_session`: osqueryi ran on, and the
    caller lost its fallback to the stdin session."""

    def open_with(self, client_class: Any) -> Tuple[Any, Any, List[Any]]:
        started: List[Any] = []
        real = child_usage.spawn
        real_exists = os.path.exists

        def spawn(argv: Any, *rest: Any, **keywords: Any) -> Any:
            process = real([sys.executable, "-c", "import time; time.sleep(30)"], *rest, **keywords)
            self.addCleanup(child_usage.stop_and_reap, process)
            started.append(process)
            return process

        with (
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", client_class),
            unittest.mock.patch.object(osquery_client, "REGISTER_TIMEOUT_SECONDS", 0.3),
            unittest.mock.patch.object(child_usage, "spawn", spawn),
            unittest.mock.patch.object(
                osquery_client.os.path,
                "exists",
                lambda path: path.endswith("/em") or real_exists(path),
            ),
        ):
            session, error = osquery_client.open_session("osqueryi", ["ext"], ["table"])
        return session, error, started

    def test_a_client_that_cannot_be_made_is_an_error(self) -> None:
        def refuse(path: str) -> Any:
            raise RuntimeError("no transport")

        session, error, started = self.open_with(refuse)
        self.assertIsNone(session)
        self.assertIn("could not create osquery client", str(error))
        self.assertIsNotNone(started[0].returncode, "osqueryi was left running")

    def test_a_registration_reply_that_is_no_count_is_an_error_at_once(self) -> None:
        # Read as 0, it waited out the whole registration window for a reply no wait changes.
        class Garbled:
            def __init__(self, path: str) -> None:
                pass

            def open(self, timeout: float = 1, interval: float = 0.2) -> None:
                pass

            def close(self) -> None:
                pass

            def extension_manager_client(self) -> "Garbled":
                return self

            def query(self, sql: str) -> Result:
                answer = Result()
                answer.response = [{"registered": "many"}]
                return answer

        session, error, started = self.open_with(Garbled)
        self.assertIsNone(session)
        self.assertIn("registration probe answered", str(error))
        self.assertIsNotNone(started[0].returncode, "osqueryi was left running")


class AFailedSpawnLeavesNoFiles(unittest.TestCase):
    def test_the_socket_folder_and_autoload_file_go_when_osqueryi_does_not_start(self) -> None:
        # Made before the spawn and removed only by `close_session`, which a refused or failed
        # spawn never reached: one folder and one file left per attempt.
        directory = tempfile.mkdtemp(prefix="dt-osq-spawn-")
        self.addCleanup(shutil.rmtree, directory, True)
        for raised in (OSError("no such file"), child_usage.Stopping("stopping")):
            with self.subTest(raised=type(raised).__name__):

                def refuse(*_: Any, raised: BaseException = raised, **__: Any) -> Any:
                    raise raised

                with (
                    unittest.mock.patch.object(tempfile, "tempdir", directory),
                    unittest.mock.patch.object(osquery_client, "available", lambda: True),
                    unittest.mock.patch.object(osquery_client, "_extension_client", object()),
                    unittest.mock.patch.object(child_usage, "spawn", refuse),
                ):
                    session, error = osquery_client.open_session("osqueryi", ["/ext"], ["t"])
                self.assertIsNone(session)
                self.assertTrue(error)
                self.assertEqual(os.listdir(directory), [])

    def test_an_autoload_file_that_does_not_write_leaves_nothing(self) -> None:
        # Raised out of the write, the folder and the file stayed on disk, held for a stop
        # handler that never came.
        directory = tempfile.mkdtemp(prefix="dt-osq-write-")
        self.addCleanup(shutil.rmtree, directory, True)
        self.addCleanup(child_usage._temporary_paths.clear)
        real = os.fdopen

        def full(descriptor: int, *arguments: Any, **keywords: Any) -> Any:
            handle = real(descriptor, *arguments, **keywords)

            def write(_: str) -> int:
                raise OSError(28, "No space left on device")

            handle.write = write
            return handle

        with (
            unittest.mock.patch.object(tempfile, "tempdir", directory),
            unittest.mock.patch.object(osquery_client, "available", lambda: True),
            unittest.mock.patch.object(osquery_client, "_extension_client", object()),
            unittest.mock.patch.object(osquery_client.os, "fdopen", full),
        ):
            session, error = osquery_client.open_session("osqueryi", ["/ext"], ["t"])
        self.assertIsNone(session)
        self.assertIn("No space left", str(error))
        self.assertEqual(os.listdir(directory), [])
        self.assertEqual(child_usage._temporary_paths, set())


if __name__ == "__main__":
    unittest.main()
