"""Reading and writing the JSON the daemon publishes, in one place with one set of rules.

Every light writes something the app or another module reads back: status.json, git-repos.json,
cli-tools.json, recipe-checks.json, the recipe map, the store cache. They were each written by
their own three lines of `open` and `json.dump`, and the lines had drifted apart in two ways
that matter.

**Three of the five wrote in place.** The app watches the support directory and re-reads on
every change, so a reader can arrive between `open` and the last byte; it decodes with `try?`
and shows an empty window when that happens. A torn read is rare, silent, and looks exactly
like "the daemon found nothing", which is the worst way for it to fail. Temp file then
`os.replace` makes the swap atomic, so a reader sees the old file or the new one.

**One reader in eight checked the schema it was handed.** A version number nobody verifies is
decoration: `checks_autopkg` moved its recipe map to schema 2 while every consumer accepted a
v1 file without comment. Refusing an unexpected schema costs one comparison and turns a silent
misread into a stated reason.

The atomic write underneath `publish` is offered on its own as `write_atomically`, for the files
that have no schema - the recreatable caches. Their readers treat a corrupt file as a miss, so a
torn write there costs a refetch rather than a verdict; it is still avoidable, and one writer for
every file means one place where "lands whole or not at all" has to be true.

Not a general JSON library: no partial reads, and `load` only reads artifacts this daemon owns,
which is why the schema is required rather than optional at both ends.
"""

import contextlib
import errno
import fcntl
import glob
import json
import os
import threading
from typing import Any, Dict, Generator, List, Optional, Set, Tuple, Union

import dtcommon

# Explicit rather than whatever the umask makes of it, so a file's mode does not depend on which
# shell or LaunchAgent happened to write it. The mode status.json is given too.
FILE_MODE = 0o644


@contextlib.contextmanager
def state_lock(status_path: str) -> Generator[str, None, None]:
    """Hold the shared lock around a read-modify-write of the published state.

    Atomic replace stops a reader seeing half a file; it does nothing about two writers reading
    the same document and each publishing its own version of it, where the second rename simply
    discards the first writer's work. Everything that reads `status.json` or `resolutions.json`
    and then republishes it belongs in here - the scheduled lights, and the category re-check
    the window triggers, which can land in the middle of one.

    Blocking, because the critical section is a read plus a rename: waiting costs milliseconds
    and is cheaper than any give-up-and-retry scheme. Yields the empty string when the lock was
    taken, or the reason it was not - and in that case the caller still runs, because refusing
    to publish because a lock file could not be opened would cost a verdict to protect against
    a race that may not be happening.
    """
    lock_path = status_path + ".lock"
    handle = -1
    error = ""
    try:
        handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(handle, fcntl.LOCK_EX)
    except OSError as lock_error:
        if handle >= 0:
            os.close(handle)
            handle = -1
        error = "{}: {}".format(lock_path, lock_error)
    try:
        yield error
    finally:
        if handle >= 0:
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            finally:
                os.close(handle)


# Beside status.json, held shared by every daemon process from the end of its start delay until
# its pass ends (`checks_lock`), and taken exclusively by the app for an update's swap.
CHECKS_LOCK_FILENAME = "checks.lock"


@contextlib.contextmanager
def checks_lock(support_dir: str) -> Generator[bool, None, None]:
    """Hold the checks lock shared for the block; yields False when an update's swap holds it.

    A run lock covers one light, and Python imports a module when it is first needed, so a swap
    between two lights, or before the first, would have the run import the rest of the daemon from
    the new build. The app's install takes this lock exclusively, without waiting
    (`UpdateRunLocks` in UpdateStaging.swift), so it waits for every pass that is running. A run
    asleep in its start delay does not hold it: when it wakes in a replaced bundle it stops
    (`downtimer.replaced_since_start`). Shared, so the lights' processes never wait on each other.

    `flock`, non-blocking, for `run_lock`'s reasons. A descriptor Python opens is not inherited by
    a child, so a check's children never hold it past the run. A lock file that cannot be opened
    yields True and the run goes on unlocked, logged, as `run_lock` does. No support directory,
    which only a test's bare config has, likewise.
    """
    if not support_dir:
        yield True
        return
    lock_path = os.path.join(support_dir, CHECKS_LOCK_FILENAME)
    try:
        handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, FILE_MODE)
    except OSError as open_error:
        dtcommon.log("checks lock unavailable, running unlocked: {}".format(open_error))
        yield True
        return
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError as busy:
            if busy.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                dtcommon.log("checks lock unavailable, running unlocked: {}".format(busy))
                yield True
                return
            yield False
            return
        yield True
    finally:
        # Closing the descriptor is what releases a flock.
        os.close(handle)


# One light's run lock, beside status.json. `<light>` is the light's key.
RUN_LOCK_TEMPLATE = "run-{}.lock"
# The run locks this process holds, by lock path, which `holds_run_lock` answers from. flock
# cannot say: a second descriptor this process opens on a lock it holds is refused like anyone's.
HELD_RUN_LOCKS: Set[str] = set()


@contextlib.contextmanager
def run_lock(support_dir: str, light: str) -> Generator[str, None, None]:
    """Hold one light's run lock for as long as the light runs and publishes, or say who does.

    Yields "" when this process holds it, or `pid N, since <stamp>` naming the run that does, in
    which case the caller does nothing for that light. Two runs of one light overlapped on
    2026-10-27, 05:25:46Z to 05:31:44Z and 05:30:52Z to 05:35:54Z: twice the GitHub requests
    against a limit both were already over, and two verdicts racing to land.

    `flock`, non-blocking, never a pid file: the kernel drops the lock when its holder exits or
    is killed, so a run that died cannot hold the light for ever, and nothing has to judge a pid
    stale. The pid and start written inside are for the message alone. The file is opened
    without truncating, so a run that finds it held cannot erase what the holder wrote.

    A lock file that cannot be opened yields "" and the light runs unlocked, logged - the
    reasoning `state_lock` gives: refusing to measure costs a verdict to prevent a race that
    may not be happening. No support directory, which only a test's bare config has, likewise.
    """
    if not support_dir:
        yield ""
        return
    lock_path = os.path.join(support_dir, RUN_LOCK_TEMPLATE.format(light))
    try:
        handle = os.open(lock_path, os.O_CREAT | os.O_RDWR, FILE_MODE)
    except OSError as open_error:
        dtcommon.log("{}: run lock unavailable, running unlocked: {}".format(light, open_error))
        yield ""
        return
    held_here = ""
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as busy:
            if busy.errno not in (errno.EWOULDBLOCK, errno.EAGAIN):
                dtcommon.log("{}: run lock unavailable, running unlocked: {}".format(light, busy))
                yield ""
                return
            yield lock_holder(handle)
            return
        holder = json.dumps({"pid": os.getpid(), "since": dtcommon.utc_stamp()})
        os.ftruncate(handle, 0)
        os.pwrite(handle, holder.encode("utf-8"), 0)
        held_here = os.path.abspath(lock_path)
        HELD_RUN_LOCKS.add(held_here)
        yield ""
    finally:
        # Only the entry this call added: a nested call refused by its own process's lock must
        # not erase the holder's.
        if held_here:
            HELD_RUN_LOCKS.discard(held_here)
        # Closing the descriptor is what releases a flock; nothing else needs undoing.
        os.close(handle)


def holds_run_lock(support_dir: str, light: str) -> bool:
    """Whether this process took `light`'s run lock and holds it now; never for a run unlocked.

    `run_lock` yields "" both when it took the lock and when it could not open the lock file, so
    a caller that must not act unlocked - one that deletes - asks this instead.
    """
    if not support_dir:
        return False
    lock_path = os.path.join(support_dir, RUN_LOCK_TEMPLATE.format(light))
    return os.path.abspath(lock_path) in HELD_RUN_LOCKS


def lock_holder(handle: int) -> str:
    """`pid N, since <stamp>` from a held run lock, or what could not be read of it."""
    try:
        written = json.loads(os.pread(handle, 4096, 0).decode("utf-8") or "{}")
    except (OSError, ValueError):
        written = {}
    if not isinstance(written, dict):
        written = {}
    return "pid {}, since {}".format(
        written.get("pid", "unknown"), written.get("since", "an unrecorded time")
    )


def publish(path: str, schema: int, payload: Dict[str, Any]) -> str:
    """Write one artifact atomically. Returns an error string, empty when it worked.

    `schema` and `generated_utc` are stamped here rather than by each caller, because they were
    the two fields most often left to a literal - five different `"schema": 1` spellings, and
    two artifacts with no timestamp at all. A caller that already set either keeps its own
    value, so a module with a real reason to differ is not overridden.
    """
    document = dict(payload)
    document.setdefault("schema", schema)
    document.setdefault("generated_utc", dtcommon.utc_stamp())
    directory = os.path.dirname(path)
    if directory and not os.path.isdir(directory):
        return "no directory for {}".format(path)
    return write_json_atomically(path, document)


def file_identity(path: str) -> List[int]:
    """[inode, size, mtime in ns] of the file at `path`, [] when it does not stat. For a sidecar
    that describes a body: every `write_atomically` lands a new inode, so a body replaced after
    its sidecar was written no longer matches the identity the sidecar recorded."""
    try:
        found = os.stat(path)
    except OSError:
        return []
    return [found.st_ino, found.st_size, found.st_mtime_ns]


def read_bound_json(path: str) -> Tuple[Any, List[int]]:
    """(the JSON document at `path`, the `file_identity` of the file it was parsed from), from one
    open: the identity is the open file's (`fstat`), so a sidecar compared with it names the bytes
    parsed. A stat by path and then a read by path again could compare one file and parse another
    put there in between. (None, []) when it does not open or parse."""
    try:
        with open(path, "rb") as handle:
            found = os.fstat(handle.fileno())
            document = json.load(handle)
    except (OSError, ValueError):
        return None, []
    return document, [found.st_ino, found.st_size, found.st_mtime_ns]


def write_json_atomically(
    path: str, document: Any, compact: bool = False, landed: Optional[List[int]] = None
) -> str:
    """`write_atomically` for a JSON document. Returns an error string, empty when it worked.

    Serialized before any file is created, so a document that will not encode leaves nothing
    behind and is reported rather than raised: every caller is a light, and a cache that cannot
    be written must cost a log line, not the verdict. `compact` is for the 4 MB recipe index,
    where indenting would roughly double what is written for a file no person reads.
    """
    try:
        if compact:
            serialized = json.dumps(document)
        else:
            serialized = json.dumps(document, indent=2, sort_keys=True) + "\n"
    except (TypeError, ValueError) as encode_error:
        return "could not encode {}: {}".format(path, encode_error)
    return write_atomically(path, serialized, landed=landed)


# What `write_atomically(..., replace=False)` returns when `path` already exists.
ALREADY_EXISTS = "already exists"


def write_atomically(
    path: str,
    content: Union[str, bytes],
    mode: int = FILE_MODE,
    replace: bool = True,
    landed: Optional[List[int]] = None,
) -> str:
    """Replace `path` whole or leave it untouched. Returns an error string, empty when it worked.

    `landed`, when given, is filled with the `file_identity` of the file this call put at
    `path`, taken from its own descriptor before the rename, which keeps the inode, size and
    modification time: a sidecar that stat'ed `path` after the rename could describe a file
    another writer put there in between.

    `replace=False` creates `path` only if nothing is there, and returns `ALREADY_EXISTS`
    otherwise: the temp file is published with `os.link`, which refuses an existing name where
    `os.replace` overwrites it. That is for a file somebody else owns once it exists, such as the
    operator's recipe approvals, created once and never written again.

    A reader sees the old file or all of the new one and nothing in between, because the target
    only ever changes by `os.replace`. Text is written as UTF-8. On any failure the temp file is
    removed and the destination is exactly what it was, which is what lets a body-then-sidecar
    pair stay consistent: a body that did not land leaves the old body beside the old sidecar.
    """
    try:
        data = content.encode("utf-8") if isinstance(content, str) else content
    except UnicodeEncodeError as encode_error:
        return "could not encode {}: {}".format(path, encode_error)
    # Beside the target, never in /tmp: `os.replace` is only atomic within one filesystem, and
    # the support directory and the temp directory are not guaranteed to be the same one.
    #
    # Unique per writer, because a fixed `.tmp` name is only atomic against itself. Three
    # LaunchAgents overlap a few times a day and each publishes the derived artifacts, so two
    # processes could hold the same temp path open at once - one truncating what the other was
    # writing, and whichever renamed second publishing a file the first had half-written. The
    # thread is in the name as well because the lights fan out on threads; the pid stays last,
    # where `sweep_abandoned` reads it.
    temporary = "{}.tmp.{}.{}".format(path, threading.get_ident(), os.getpid())
    replaced = False
    identity: List[int] = []
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        try:
            # os.open's mode passes through the umask; fchmod is what makes `mode` the answer.
            os.fchmod(descriptor, mode)
            # A raw descriptor has no userspace buffer to flush, but os.write may write less
            # than it was given, so the remainder is written until none is left.
            remaining = memoryview(data)
            while remaining:
                written = os.write(descriptor, remaining)
                if written <= 0:
                    raise OSError(errno.EIO, "write made no progress")
                remaining = remaining[written:]
            # Durable before it is visible: nothing else orders the data ahead of the rename, so
            # without this a crash just after it can leave the name on bytes never written out.
            os.fsync(descriptor)
            written_file = os.fstat(descriptor)
            identity = [written_file.st_ino, written_file.st_size, written_file.st_mtime_ns]
        finally:
            os.close(descriptor)
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
        replaced = True
        if landed is not None:
            landed[:] = identity
        if not replace:
            os.unlink(temporary)
    except FileExistsError:
        return ALREADY_EXISTS
    except OSError as write_error:
        if replaced:
            # Linked into place, and only the temp name was left behind: the write landed.
            return ""
        return "could not write {}: {}".format(path, write_error)
    finally:
        # Every failure, not only the OSErrors reported above: a temp file left behind is
        # debris in a directory the operator is told to look in.
        if not replaced:
            try:
                os.unlink(temporary)
            except OSError:
                pass
    return ""


def sweep_abandoned(directory: str) -> int:
    """Remove temp files from writers that died mid-write. Returns how many went.

    A process killed between `open` and `os.replace` leaves a `.tmp.<thread>.<pid>` behind for
    ever. No reader opens a temp name, so this is tidiness rather than correctness, and it runs
    where the daemon already walks the directory.
    Only files whose pid is not a live process, so a concurrent writer's temp file is left
    exactly where it is.
    """
    removed = 0
    for found in glob.glob(os.path.join(directory, "*.json.tmp.*")):
        suffix = found.rsplit(".", 1)[-1]
        if not suffix.isdigit():
            continue
        try:
            os.kill(int(suffix), 0)
        except ProcessLookupError:
            try:
                os.unlink(found)
                removed += 1
            except OSError:
                continue
        except OSError:
            continue  # alive, or not ours to ask about
    return removed


def load(path: str, schema: int) -> Tuple[Dict[str, Any], str]:
    """Read one artifact. Returns (payload, error); the payload is empty when there is an error.

    A missing file is an error rather than an empty document, because "not written yet" and
    "written and empty" are different states and only the caller knows which one is normal for
    it. Every caller here already distinguishes them.
    """
    try:
        with open(path) as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return {}, "no artifact at {}".format(path)
    # RecursionError: a document nested past the decoder's depth, which is no ValueError and
    # ended a pass before its first status write.
    except (OSError, ValueError, RecursionError) as read_error:
        return {}, "could not read {}: {}".format(path, read_error)
    if not isinstance(document, dict):
        return {}, "{} is not an object".format(path)
    found = document.get("schema")
    if found != schema:
        # Refused rather than guessed at. A shape this code does not know is a shape it cannot
        # report on honestly, and reading it anyway is how a v1 file was accepted as a v2 one.
        return {}, "{} is schema {!r}, expected {}".format(path, found, schema)
    return document, ""


def rows_if_written(path: str, schema: int, key: str) -> Tuple[List[Dict[str, Any]], bool]:
    """The list under `key`, and whether there was an artifact to read it from.

    Both halves of the same read, because two callers want different ones. Most want the array
    and treat every failure alike; one has to tell *examined and found nothing* from *never
    ran*, and an empty list is how both of those arrive. The flag is about the artifact, not
    its contents: a valid document with zero rows was written by a scan that looked.
    """
    document, error = load(path, schema)
    if error:
        if not error.startswith("no artifact"):
            dtcommon.log("artifact: " + error)
        return [], False
    found = document.get(key)
    if not isinstance(found, list):
        # A document whose list is missing or the wrong type is not one this code can report
        # on, so it counts as unread rather than as an empty answer.
        return [], False
    if not all(isinstance(entry, dict) for entry in found):
        # `[null]` is no scan that found nothing, so a member that is not an object makes the
        # list unread too; `[]` stays a written, empty answer.
        dtcommon.log("artifact: {} has a `{}` member that is not an object".format(path, key))
        return [], False
    return found, True


def rows(path: str, schema: int, key: str) -> List[Dict[str, Any]]:
    """The list under `key`, or empty for any reason at all.

    The convenience half: most consumers want the array and treat every failure the same way -
    an absent artifact, an unreadable one and one from a future schema all mean "nothing to say
    about this". The reason is logged rather than returned, so a caller reading an artifact it
    does not own is not forced to invent an error path for it.
    """
    return rows_if_written(path, schema, key)[0]


def unhandled(kind: str, seen: List[str], known: Tuple[str, ...]) -> List[str]:
    """Values of an enumerated field that nothing here accounts for, logged once per run.

    The failure this exists for: `recipe-checks.json` has a verdict per override, the
    consumer read `current` to build its reassurance rows, and `update-available` was read by
    nothing at all - so light 3 failed with "2 updates available" and the window had no row to
    show. Nothing was broken in either module; the two simply did not enumerate the same set.

    `pin_reports` had already learned this and declares which statuses it reports and which it
    drops on purpose. This is that pattern, available to every consumer, so silence about a new
    value is a logged line rather than a missing finding.
    """
    strays = sorted({value for value in seen if value and value not in known})
    if strays:
        dtcommon.log(
            "{}: {} nothing handles: {}".format(
                kind, dtcommon.counted(len(strays), "value"), ", ".join(strays)
            )
        )
    return strays


def publish_or_log(path: str, schema: int, payload: Dict[str, Any], what: str) -> None:
    """`publish`, for the callers whose failure mode is a log line rather than a return value.

    Most artifacts are written after the verdict they describe is already decided, so a failure
    to write costs a reassurance row or a cached figure and nothing else. Those callers all had
    the same three lines; this is them.
    """
    error = publish(path, schema, payload)
    if error:
        dtcommon.log("{}: {}".format(what, error))


def previous(path: str, schema: int, key: str, fallback: Optional[List[Any]] = None) -> List[Any]:
    """The list under `key` from a prior run, for mergers that keep state from an earlier run."""
    document, error = load(path, schema)
    if error:
        return list(fallback or [])
    found = document.get(key)
    return found if isinstance(found, list) else list(fallback or [])
