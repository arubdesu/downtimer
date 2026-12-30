"""Query osquery over Thrift using the bindings vendored into the app bundle.

This replaces driving `osqueryi` over stdin. That approach worked but had three defects: it
slept a fixed 8 seconds hoping extension tables had registered, it parsed CSV split on a
sentinel row, and every query paid the whole startup cost again because one invocation could
answer only one question.

Here we spawn osqueryi ourselves with a private extensions socket, connect the Thrift client,
and *poll* until the tables answer. Measured on this host that is ~3.8s rather than a blind 8s,
rows come back as dicts, and N queries share one instance.

We spawn rather than use osquery.SpawnInstance because its argv is hardcoded with no way to
pass --extensions_autoload, and without that the sofa tables never load.

Falls back to nothing: callers check available() and keep their subprocess path for
interpreters or checkouts without the vendored bindings.
"""

import json
import os
import signal
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import child_usage
import dtcommon

VENDOR_DIR_ENV = "DOWNTIMER_VENDOR_DIR"
VENDOR_DIRNAME = "vendor"
OSQUERYI_SPAWN_FLAGS = (
    "--disable_database",
    "--disable_watchdog",
    "--disable_logging",
    "--ephemeral",
    "--config_path",
    "/dev/null",
)
# Unsigned extensions (ours) are refused without this; the signed ones do not need it.
ALLOW_UNSAFE_FLAG = "--allow_unsafe"
CONNECT_TIMEOUT_SECONDS = 30.0
# Populated by available() the first time the bindings resolve; None means unavailable.
_extension_client: Optional[Any] = None
REGISTER_TIMEOUT_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 0.1
# What `open_session` answers when a stop signal ended its wait.
STOPPING_ERROR = "not opened, because this process is stopping"
QUERY_STOPPING_ERROR = "not answered, because this process is stopping"
# The longest one query over the session may take. The vendored Thrift socket has no timeout
# (`TSocket._timeout` is None and `ExtensionClient` never sets one), so a stalled extension held
# the light, and its run lock, for ever. Past this the query answers as an error, and the
# session is spent: a late reply would be read as the answer to the next query. The connect and
# registration probes are bounded by what is left of their own windows instead.
QUERY_TIMEOUT_SECONDS = 120.0
# Set on a session whose query went unanswered; its osqueryi is stopped and nothing more is asked.
SPENT_KEY = "spent"
# How long past a query's budget the socket's own timeout ends the worker's read.
SOCKET_GRACE_SECONDS = 1.0
# Whether this process has said that a query's read has no socket timeout (`timed_query`).
_unbounded_read_logged = False


def vendor_dir() -> str:
    """The vendored bindings directory, or "" if there is not one next to us."""
    override = os.environ.get(VENDOR_DIR_ENV, "")
    if override and os.path.isdir(override):
        return override
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = [
        # Inside the app bundle: Contents/Resources/{daemon,vendor}
        os.path.join(os.path.dirname(here), VENDOR_DIRNAME),
        # Running from a checkout: fall back to whatever build.sh last produced, so a dev run
        # exercises the same bindings the shipped daemon will use.
        os.path.join(
            os.path.dirname(here),
            "build",
            "Downtimer.app",
            "Contents",
            "Resources",
            VENDOR_DIRNAME,
        ),
    ]
    for candidate in candidates:
        if os.path.isdir(candidate):
            return candidate
    return ""


def available() -> bool:
    """Whether the Thrift client can be imported, after adding the vendor path."""
    directory = vendor_dir()
    if directory and directory not in sys.path:
        # Bytecode writing stays off: inside the bundle these paths are sealed by
        # CodeResources, and one __pycache__ write invalidates the signature.
        sys.dont_write_bytecode = True
        sys.path.insert(0, directory)
    global _extension_client
    if _extension_client is not None:
        return True
    try:
        # One import site on purpose: the bindings only exist inside a built bundle, so this is
        # the single place that has to be exempted from type checking. `unused-ignore` goes with
        # it, since a venv that happens to have the bindings would otherwise flag the ignore.
        from osquery.extension_client import (  # type: ignore[import-not-found,unused-ignore]
            ExtensionClient,
        )
    except ImportError:
        return False
    _extension_client = ExtensionClient
    return True


def registration_probe(table_names: Sequence[str]) -> str:
    """A query that asks whether tables exist, without caring whether they have data.

    Probing with a real caller query is wrong, and expensively so: a query that legitimately
    errors — `sofa_security_release_info` has no rows for a pre-release build — is
    indistinguishable from a table that has not registered yet, so the poll runs to timeout and
    then falls back. osquery_registry answers the actual question and always succeeds once
    osqueryi is up.
    """
    quoted = ", ".join("'{}'".format(name) for name in table_names)
    return (
        "select count(*) as registered from osquery_registry "
        "where registry = 'table' and name in ({})".format(quoted)
    )


def open_session(
    osqueryi: str,
    extensions: Sequence[str],
    required_tables: Sequence[str],
    config_path: str = "",
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """Spawn osqueryi, connect, and wait until every table in `required_tables` registers.

    `config_path` supplies an osquery config, which is how automatic table construction is
    declared. Passing one lets ATC-backed tables — munki's application_usage, Santa's rules.db,
    pre-commit's db.db — be queried from the same session as everything else, instead of each
    costing its own osqueryi spawn.
    """
    if not available() or _extension_client is None:
        return None, "vendored osquery bindings not importable"

    socket_dir = tempfile.mkdtemp(prefix="downtimer-osq-")
    # Removed by the stop handler too, which ends the process without running a `finally`.
    child_usage.hold_temporary(socket_dir)
    socket_path = os.path.join(socket_dir, "em")
    argv = [osqueryi, ALLOW_UNSAFE_FLAG, "--extensions_socket", socket_path]
    autoload_path = ""
    if extensions:
        try:
            handle, autoload_path = tempfile.mkstemp(prefix="downtimer-extload-", suffix=".txt")
            child_usage.hold_temporary(autoload_path)
            with os.fdopen(handle, "w") as autoload:
                autoload.write("\n".join(extensions) + "\n")
        except OSError as write_error:
            # Raised, the socket folder and the file stayed, held for a stop handler that may
            # never come.
            close_session({"socket_dir": socket_dir, "autoload_path": autoload_path})
            return None, "could not write the extensions autoload file: {}".format(write_error)
        except BaseException:
            close_session({"socket_dir": socket_dir, "autoload_path": autoload_path})
            raise
        argv.extend(["--extensions_autoload", autoload_path])
    if config_path:
        # Replaces the default --config_path /dev/null below, so ATC declarations are seen.
        argv.extend(["--config_path", config_path])
        argv.extend(flag for flag in OSQUERYI_SPAWN_FLAGS[:-2])
    else:
        argv.extend(OSQUERYI_SPAWN_FLAGS)

    try:
        # In a session of its own and recorded, as `dtcommon.run` starts a child, so a stop
        # reaches the extensions osqueryi forks as well as osqueryi.
        process = child_usage.spawn(argv, None, None, True)
    except (child_usage.Stopping, OSError) as spawn_error:
        # The socket folder and the autoload file were made for this osqueryi, and only
        # `close_session` removes them: left, there was one of each per attempt.
        close_session({"socket_dir": socket_dir, "autoload_path": autoload_path})
        if isinstance(spawn_error, child_usage.Stopping):
            return None, str(spawn_error)
        return None, "could not spawn osqueryi: {}".format(spawn_error)

    session: Dict[str, Any] = {
        "process": process,
        "socket_dir": socket_dir,
        "autoload_path": autoload_path,
        "client": None,
    }

    # osqueryi only starts an extension manager when at least one extension actually loads, so
    # with no extensions there is no socket to connect to and never will be. Say so rather than
    # timing out.
    if not extensions:
        close_session(session)
        return None, "no extensions requested, so osqueryi creates no manager socket"

    try:
        client = _extension_client(path=socket_path)
        read_text_tolerantly(client)
    except Exception as client_error:  # noqa: BLE001 - whatever the vendored client raises
        close_session(session)
        return None, "could not create osquery client: {}".format(client_error)
    # Closed on any exception from here: raised past this, osqueryi ran on and the caller lost
    # its fallback to the stdin session.
    try:
        return connect_session(session, client, socket_path, extensions, required_tables)
    except Exception as session_error:  # noqa: BLE001 - a failed session is a fallback, not a crash
        close_session(session)
        return None, "osquery session failed: {}: {}".format(
            type(session_error).__name__, session_error
        )
    except BaseException:
        close_session(session)
        raise


def registered_count(row: Any) -> Optional[int]:
    """The registration probe's count; None for a reply that is not one, which no wait changes."""
    try:
        return int(row.get("registered", "0") or "0")
    except (AttributeError, TypeError, ValueError):
        return None


def read_text_tolerantly(client: Any) -> None:
    """Read a value that is not UTF-8 with U+FFFD in place of each bad byte, where Thrift's own
    `readString` raises. Raised mid-reply, it left the stream at an unknown point, so
    `timed_query` spent the session and the light lost every query after it to one bad value.

    Set on the client's protocol, which its manager shares. A client without the vendored layout
    is left as it is, and a bad value there spends the session as before."""
    protocol = getattr(client, "_protocol", None)
    read_binary = getattr(protocol, "readBinary", None)
    if protocol is None or read_binary is None:
        return

    def read_string() -> str:
        return bytes(read_binary()).decode("utf-8", "replace")

    protocol.readString = read_string


def connect_session(
    session: Dict[str, Any],
    client: Any,
    socket_path: str,
    extensions: Sequence[str],
    required_tables: Sequence[str],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """`open_session` from the connect on: connect within `CONNECT_TIMEOUT_SECONDS`, then wait
    for the tables within `REGISTER_TIMEOUT_SECONDS`. Closes the session on every error it
    returns."""
    started = time.monotonic()
    while time.monotonic() - started < CONNECT_TIMEOUT_SECONDS:
        # A stop signal ends the wait: on a pool worker, the process otherwise waited out the
        # window at exit, since Python joins running workers.
        if child_usage.stopping():
            close_session(session)
            return None, STOPPING_ERROR
        # Wait for the socket first: ExtensionClient.open() prints its failure and returns
        # normally rather than raising, so a bare open() cannot be trusted as a readiness test.
        if os.path.exists(socket_path):
            remaining = CONNECT_TIMEOUT_SECONDS - (time.monotonic() - started)
            try:
                open_within(client, max(remaining, POLL_INTERVAL_SECONDS))
                manager = client.extension_manager_client()
            except Exception:  # noqa: BLE001 - thrift surfaces transport errors broadly
                manager = None
            if manager is not None:
                # Only a query that succeeds proves the transport is actually up. Bounded by
                # what is left of the window: an extension manager that accepts the connection
                # and never answers would otherwise hold the light and its run lock.
                session["client"] = client
                remaining = CONNECT_TIMEOUT_SECONDS - (time.monotonic() - started)
                # Not spent when it raised: the client is closed below and the next pass
                # connects afresh, so no query reads over this stream again. Spent, a manager
                # not quite up yet ended the open where the window is there to wait for it.
                result, probe_error = timed_query(
                    session,
                    manager,
                    "select 1 as probe",
                    max(remaining, POLL_INTERVAL_SECONDS),
                    spend_on_error=False,
                )
                if session.get(SPENT_KEY):
                    close_session(session)
                    return None, "the connection probe got {}".format(probe_error)
                if not probe_error and result.status.code == 0:
                    session["manager"] = manager
                    break
                session["client"] = None
                # Closed, so the next pass connects afresh rather than over the open transport.
                try:
                    client.close()
                except Exception:  # noqa: BLE001 - thrift surfaces transport errors broadly
                    pass
        time.sleep(POLL_INTERVAL_SECONDS)
    if session["client"] is None:
        close_session(session)
        return None, "osqueryi extension socket never accepted a connection"

    manager = session["manager"]
    probe = registration_probe(required_tables)
    wanted = len(set(required_tables))
    while time.monotonic() - started < REGISTER_TIMEOUT_SECONDS:
        if child_usage.stopping():
            close_session(session)
            return None, STOPPING_ERROR
        remaining = REGISTER_TIMEOUT_SECONDS - (time.monotonic() - started)
        result, probe_error = timed_query(
            session, manager, probe, max(remaining, POLL_INTERVAL_SECONDS)
        )
        if session.get(SPENT_KEY):
            close_session(session)
            return None, "the registration probe got {}".format(probe_error)
        if not probe_error and result.status.code == 0 and result.response:
            registered = registered_count(result.response[0])
            if registered is None:
                # Read as 0, it waited out the whole window for an answer that does not change.
                close_session(session)
                return None, "the registration probe answered {!r}, not a count".format(
                    result.response[0]
                )
            if registered >= wanted:
                dtcommon.log(
                    "osquery: session ready in {:.1f}s ({}, {})".format(
                        time.monotonic() - started,
                        dtcommon.counted(len(extensions), "extension"),
                        dtcommon.counted(registered, "table"),
                    )
                )
                return session, None
        time.sleep(POLL_INTERVAL_SECONDS)
    close_session(session)
    return None, "tables {} never registered within {}s".format(
        ", ".join(required_tables), REGISTER_TIMEOUT_SECONDS
    )


def socket_timeout_setter(client: Any) -> Any:
    """The vendored TSocket's `setTimeout` (milliseconds, None for none) under `client`, or None
    for a client without that layout."""
    transport: Any = getattr(client, "_transport", None)
    # TBufferedTransport keeps the TSocket under a name-mangled attribute, in thrift 0.24.0.
    socket: Any = getattr(transport, "_TBufferedTransport__trans", None)
    return getattr(socket, "setTimeout", None)


def open_within(client: Any, seconds: float) -> None:
    """One connect, bounded by `seconds`: the vendored Thrift socket's `connect` has no timeout of
    its own (`TSocket._timeout` is None), so a socket that accepts nothing held the light. The
    timeout is the socket's for the connect only, then taken off again, since a query's read is
    bounded by `timed_query` instead. Raises the transport's error when the connect fails.

    The transport's own `open`, not `ExtensionClient.open`: that one tries again until its
    `timeout` is spent, each try bounded by the socket's timeout, so a 0.31-second budget took
    1.74 seconds. `open_session`'s loop does the trying again, against its deadline. A client
    without the vendored layout opens through its own `open`, unbounded."""
    transport: Any = getattr(client, "_transport", None)
    set_timeout = socket_timeout_setter(client)
    connect = getattr(transport, "open", None)
    if set_timeout is None or connect is None:
        client.open(timeout=seconds, interval=POLL_INTERVAL_SECONDS)
        return
    set_timeout(seconds * 1000)
    try:
        connect()
    finally:
        set_timeout(None)


def query(
    session: Dict[str, Any], sql: str, timeout: Optional[float] = None
) -> Tuple[List[Dict[str, str]], Optional[str]]:
    """Run one query on an open session; rows come back already structured. `timeout` is the
    caller's, `QUERY_TIMEOUT_SECONDS` when None."""
    manager = session.get("manager")
    if manager is None:
        return [], "session has no manager client"
    result, error = timed_query(session, manager, sql, timeout)
    if error:
        return [], error
    if result.status.code != 0:
        return [], result.status.message or "query failed"
    return [dict(row) for row in result.response], None


def timed_query(
    session: Dict[str, Any],
    manager: Any,
    sql: str,
    limit: Optional[float] = None,
    spend_on_error: bool = True,
) -> Tuple[Any, str]:
    """(manager.query's result, "") within `limit` seconds (`QUERY_TIMEOUT_SECONDS` when None),
    else (None, why).

    On a worker thread, so a stop signal is seen while it waits. A query past the limit spends
    the session (`spend_session`): the client is closed and osqueryi stopped, and nothing else is
    asked of it. So does a query whose worker raised, since Thrift raises only for the
    transport, unless `spend_on_error` is False: the connection probe, whose caller closes the
    client and connects afresh within its window. The worker is not waited for; the socket's
    timeout, set for the query, ends its read."""
    outcome: Dict[str, Any] = {}

    def ask() -> None:
        try:
            outcome["result"] = manager.query(sql)
        except Exception as query_error:  # noqa: BLE001 - thrift surfaces transport errors broadly
            outcome["error"] = "{}: {}".format(type(query_error).__name__, query_error)

    seconds = QUERY_TIMEOUT_SECONDS if limit is None else limit
    # The socket's own timeout ends the worker's read by itself a second past the budget:
    # closing the socket does not end a `recv` blocked on it. A second past, so the budget's
    # own check spends the session first, rather than a transport error leaving it in use.
    set_timeout = socket_timeout_setter(session.get("client"))
    if set_timeout is not None:
        set_timeout((seconds + SOCKET_GRACE_SECONDS) * 1000)
    elif session.get("client") is not None:
        # A client without the vendored layout: past the budget, the read ends only when
        # `spend_session`'s SIGKILL of osqueryi's group closes the other end of the socket.
        # Said once, so a worker left reading is not invisible.
        global _unbounded_read_logged
        if not _unbounded_read_logged:
            _unbounded_read_logged = True
            dtcommon.log(
                "osquery: the client has no socket timeout; a query past its budget is ended "
                "by stopping osqueryi"
            )
    worker = threading.Thread(target=ask, name="osquery-query", daemon=True)
    worker.start()
    deadline = time.monotonic() + seconds
    # In steps of `child_usage.STOP_POLL_SECONDS`, as `dtcommon.in_parallel` waits: on a pool
    # worker only the stopping flag reaches this wait, and one long join held it to the budget.
    while worker.is_alive() and not child_usage.stopping():
        left = deadline - time.monotonic()
        if left <= 0:
            break
        worker.join(min(child_usage.STOP_POLL_SECONDS, left))
    if worker.is_alive():
        # Not joined: the session is spent, and the worker is a daemon thread whose read the
        # socket's timeout ends. Joined for 5 seconds more, it held the light past the budget.
        spend_session(session)
        if child_usage.stopping():
            return None, QUERY_STOPPING_ERROR
        return None, "no answer within {:.0f}s; osqueryi is stopped".format(seconds)
    if set_timeout is not None:
        set_timeout(None)
    if "error" in outcome:
        # Spent too: a transport error mid-reply leaves the client's stream at an unknown
        # point, and the next query on it would read the rest of this reply as its own.
        if spend_on_error:
            spend_session(session)
        return None, str(outcome["error"])
    return outcome.get("result"), ""


def spend_session(session: Dict[str, Any]) -> None:
    """Close the client, SIGKILL osqueryi's group, reap it and close its pipes, and remove the
    session's files, so a worker blocked on the socket is let go and nothing of the session
    waits for the light's end: left unreaped, osqueryi sat as a zombie beside its socket folder,
    autoload file and open pipes.

    `close_session` still runs at the caller's end; each of its steps is safe to repeat."""
    session[SPENT_KEY] = True
    session["manager"] = None
    client = session.get("client")
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001 - thrift surfaces transport errors broadly
            pass
    process = session.get("process")
    if process is not None:
        # Its whole group: an extension osqueryi forked shares it and would otherwise run on.
        child_usage.signal_group(process, signal.SIGKILL)
        # Bounded (`child_usage.reap`): a leader stuck in the kernel is logged and left.
        if child_usage.reap(process) is not None:
            child_usage.untrack(process.pid)
        # Its pipes, which otherwise stayed open until `close_session` at the light's end.
        close_pipes(process)
    remove_session_files(session)


def query_or_spawn(
    session: Optional[Dict[str, Any]],
    osqueryi: str,
    sql: str,
    config_path: str = "",
    timeout: int = 60,
) -> Tuple[List[Dict[str, str]], str]:
    """One query over the shared session, or a fresh `osqueryi --json` when there is none.

    The seam callers need in order to treat the session as an optimization rather than a
    dependency. A session only exists when the vendored bindings import *and* an extension is
    loadable - osqueryi starts no extension manager otherwise - so every caller has to work
    without one. Rows come back in the same shape either way: osquery renders every value as a
    string in both transports, so nothing downstream has to know which path ran.

    `config_path` is only used by the spawn path; a session was already given its config when it
    was opened, and passing one here would be silently ignored rather than applied.
    """
    # A spent session falls through to the spawn, as no session does: its osqueryi is stopped.
    if session is not None and not session.get(SPENT_KEY):
        rows, error = query(session, sql, timeout)
        return rows, error or ""
    argv = [osqueryi, "--json"]
    if config_path:
        argv.extend(["--config_path", config_path])
    argv.append(sql)
    code, stdout, stderr = dtcommon.run(argv, timeout=timeout)
    if code != 0:
        return [], (stderr or stdout).strip()[:160]
    try:
        parsed = json.loads(stdout or "[]")
    except ValueError as parse_error:
        return [], "unparseable json: {}".format(parse_error)
    if not isinstance(parsed, list):
        return [], "expected a list of rows, got {}".format(type(parsed).__name__)
    return [row for row in parsed if isinstance(row, dict)], ""


def close_session(session: Optional[Dict[str, Any]]) -> None:
    """Best effort teardown; a failure here must never mask the caller's own result."""
    if not session:
        return
    client = session.get("client")
    if client is not None:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    process = session.get("process")
    if process is not None:
        try:
            # SIGTERM to its group, SIGKILL past the grace, then the reap, bounded as every
            # reap after a stop is (`child_usage.reap`): the extensions it forked are in the
            # group and stop with it. Not for one `spend_session` already reaped: its pid can
            # be another process's by now.
            if process.returncode is None:
                child_usage.stop(process)
                child_usage.reap(process)
        except Exception:  # noqa: BLE001
            pass
        child_usage.untrack(process.pid)
        close_pipes(process)
    remove_session_files(session)


def close_pipes(process: Any) -> None:
    """Close osqueryi's stdin, stdout and stderr pipes; safe to repeat."""
    for stream in (process.stdin, process.stdout, process.stderr):
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def remove_session_files(session: Dict[str, Any]) -> None:
    """The autoload file and the socket folder made for the session; safe to repeat."""
    for held in (session.get("autoload_path"), session.get("socket_dir")):
        if held:
            child_usage.release_temporary(held)
    for path in (session.get("autoload_path"),):
        if path and os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    socket_dir = session.get("socket_dir")
    if socket_dir and os.path.isdir(socket_dir):
        try:
            for entry in os.listdir(socket_dir):
                os.unlink(os.path.join(socket_dir, entry))
            os.rmdir(socket_dir)
        except OSError:
            pass


if __name__ == "__main__":
    dtcommon.log("vendor dir: {}".format(vendor_dir() or "(none)"))
    dtcommon.log("bindings available: {}".format(available()))
