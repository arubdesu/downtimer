"""Query osquery over Thrift using the bindings vendored into the app bundle.

This replaces driving `osqueryi` over stdin. That approach worked but had three defects: it
slept a fixed 8 seconds hoping extension tables had registered, it parsed CSV split on a
sentinel row because interactive osqueryi has no JSON output, and every query paid the whole
startup cost again because one invocation could answer only one question.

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
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
    socket_path = os.path.join(socket_dir, "em")
    argv = [osqueryi, ALLOW_UNSAFE_FLAG, "--extensions_socket", socket_path]
    autoload_path = ""
    if extensions:
        handle, autoload_path = tempfile.mkstemp(prefix="downtimer-extload-", suffix=".txt")
        with os.fdopen(handle, "w") as autoload:
            autoload.write("\n".join(extensions) + "\n")
        argv.extend(["--extensions_autoload", autoload_path])
    if config_path:
        # Replaces the default --config_path /dev/null below, so ATC declarations are seen.
        argv.extend(["--config_path", config_path])
        argv.extend(flag for flag in OSQUERYI_SPAWN_FLAGS[:-2])
    else:
        argv.extend(OSQUERYI_SPAWN_FLAGS)

    try:
        process = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
    except OSError as spawn_error:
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

    client = _extension_client(path=socket_path)
    started = time.time()
    while time.time() - started < CONNECT_TIMEOUT_SECONDS:
        # Wait for the socket first: ExtensionClient.open() prints its failure and returns
        # normally rather than raising, so a bare open() cannot be trusted as a readiness test.
        if os.path.exists(socket_path):
            try:
                client.open()
                manager = client.extension_manager_client()
                # Only a query that succeeds proves the transport is actually up.
                if manager.query("select 1 as probe").status.code == 0:
                    session["client"] = client
                    session["manager"] = manager
                    break
            except Exception:  # noqa: BLE001 - thrift surfaces transport errors broadly
                pass
        time.sleep(POLL_INTERVAL_SECONDS)
    if session["client"] is None:
        close_session(session)
        return None, "osqueryi extension socket never accepted a connection"

    manager = session["manager"]
    probe = registration_probe(required_tables)
    wanted = len(set(required_tables))
    while time.time() - started < REGISTER_TIMEOUT_SECONDS:
        result = manager.query(probe)
        if result.status.code == 0 and result.response:
            registered = int(result.response[0].get("registered", "0") or "0")
            if registered >= wanted:
                dtcommon.log(
                    "osquery: session ready in {:.1f}s ({}, {})".format(
                        time.time() - started,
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


def query(session: Dict[str, Any], sql: str) -> Tuple[List[Dict[str, str]], Optional[str]]:
    """Run one query on an open session; rows come back already structured."""
    manager = session.get("manager")
    if manager is None:
        return [], "session has no manager client"
    try:
        result = manager.query(sql)
    except Exception as query_error:  # noqa: BLE001 - thrift surfaces transport errors broadly
        return [], "{}: {}".format(type(query_error).__name__, query_error)
    if result.status.code != 0:
        return [], result.status.message or "query failed"
    return [dict(row) for row in result.response], None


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
    if session is not None:
        rows, error = query(session, sql)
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
            process.kill()
            process.wait(timeout=10)
        except Exception:  # noqa: BLE001
            pass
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
