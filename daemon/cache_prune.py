#!/usr/bin/env managed_python3
"""Light 3's private autopkg cache, pruned after its checks to what the next check reads.

The cache is downtimer's state, not the operator's (decision *downtimer keeps its own autopkg
cache*), and nothing in autopkg prunes it: each `--check` of a recipe whose download is named for
its version leaves another file beside the last, and every run leaves a receipt. What the next
check reads of a recipe's folder is its newest receipt, as `this_runs_receipt` and
`offer_in_receipt` choose it, and the download plus `.info.json` that receipt names, which
URLDownloader compares the server's headers against. So, per recipe folder, under light 3's run
lock and after every check in the pass has read what it needs (decision *The private cache keeps
what the next check reads, and nothing older*):

- receipts past the newest `RECEIPTS_KEPT` are removed, keeping the newest that names a
  download wherever it falls, because a run of failures names none;
- a download with an `.info.json` sidecar that no kept receipt names and that is older than the
  newest one they name is superseded, and goes with its sidecar;
- URLDownloader's temp files, `tmp` and eight characters with no sidecar, go once idle for an
  hour: curl leaves one behind for every download that fails;
- a directory beside `downloads` and `receipts` is a work directory, which a `--check` never
  makes, and goes.

The newest download itself stays, with two measured exceptions, both for a server that sends an
ETag or Last-Modified and a file downtimer reads no version out of:

- URLDownloaderPython compares the response headers with `.info.json` before reading the body,
  and with DOWNLOAD_MISSING_FILE false it never reads it, so for such a step the binary is
  released and its `.info.json` kept.
- URLDownloader runs curl without `If-None-Match` or `If-Modified-Since` when the file is absent,
  so the whole body comes down again and is reported as a download. With a file present it sends
  both and compares Content-Length with the file's size, so a stand-in works: a sparse file of
  exactly the download's size, holding no data, with `.info.json` kept. A server honoring the
  headers answers 304; one ignoring them sends the body, and autopkg reports unchanged and keeps
  the stand-in; a new release replaces it with the real file. A stand-in is made only where the
  receipt's next step is EndOfCheckPhase, the file is not one `version_in_download` reads, a disk
  image would not be mounted, and the recorded size matches (`stand_in_eligible`).

A download the version memo answers for (`version_memo.covers`) is one no reader of ours opens on
the next check, so the zip, package and mount conditions do not apply to it; the step, next-step,
header and size conditions still do. Such a stand-in's zeros cannot say whether it was a zip, so
each one is listed in `memo-stand-ins.json` at the cache root, and stays only while the memo
still covers it.

Every prune re-checks the stand-ins it finds (`download_versions.is_stand_in`: no allocated
blocks and no data from offset 0) and deletes, keeping `.info.json`, any that a kept receipt no
longer names or that fails a condition, so the next check downloads the real file. The readers
recognize a stand-in and answer unknown rather than read its zeros, and one is never attached.

A folder whose receipts do not list, one of its newest receipts that does not parse, or a path
whose real location is outside the root keeps everything it touches: not looking is not a reason
to delete.
"""

import json
import os
import plistlib
import re
import stat
import tempfile
import time
import zipfile
from typing import (
    AbstractSet,
    Any,
    Callable,
    Dict,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
)

import artifacts
import binary_version
import clones
import download_versions
import dtcommon
import dtconfig
import version_memo

# The offer reader uses this run's receipt; two more leave a person something to compare.
RECEIPTS_KEPT = 3
INFO_SUFFIX = ".info.json"
# tempfile.NamedTemporaryFile's name, which URLDownloader's `create_temp_file` takes in the
# downloads directory and removes only when its download succeeds.
TEMP_NAME = re.compile(r"^tmp[a-z0-9_]{8}$")
# Idle long enough that no download in flight is still writing it; curl gives up on a stalled
# transfer after its 30s speed-time.
STALE_TEMP_SECONDS = 3600
WORK_KEPT = ("downloads", "receipts")
# The one download step that leaves an absent file absent when the server's headers match.
NO_REFETCH_PROCESSOR = "URLDownloaderPython"
# autopkg's `env_bool` reads these as false; a bool False arrives as itself.
FALSE_STRINGS = ("false", "no", "off", "0", "")
# The core download step that sends If-None-Match and If-Modified-Since for a file that exists,
# matched exactly: a shared processor of the same name was not measured.
STAND_IN_PROCESSOR = "URLDownloader"
# A temp file, a superseded download, a released binary, a download replaced by a stand-in, a
# stand-in deleted because something would read it, a receipt, a work directory, and a download
# replaced by a clone of the operator's same file (`clones`).
KINDS = ("temp", "superseded", "released", "stand-in", "withdrawn", "receipt", "work", "clone")
# The stand-ins only the memo vouches for, by real path, beside the recipe folders it lists, so
# deleting the cache deletes both.
STAND_IN_RECORD = "memo-stand-ins.json"
STAND_IN_RECORD_SCHEMA = 1


class Removal(TypedDict):
    path: str
    kind: str
    # What removing it frees (`clones.freed_bytes`), and whether its private size read.
    bytes: int
    exact: bool


class Outcome(TypedDict):
    """One prune: what went, what it freed, what is left, and why anything was not done."""

    removed: int
    freed_bytes: int
    by_kind: Dict[str, int]
    size_bytes: int
    folders: int
    refused: str
    errors: List[str]
    # The withdrawn stand-ins' file names: the next check of each downloads the whole file.
    refetched: List[str]
    # Files counted in `size_bytes` or `freed_bytes` at their length because their private size
    # did not read, so the figure may count bytes a clone or snapshot shares.
    size_unread: int
    # Downloads the operator's AutoPkg cache has the same of and were not cloned, with why.
    not_cloned: List[str]


def prune_after_checks(
    config: Dict[str, Any],
    support_dir: str,
    light: str,
    protected: Callable[[], Sequence[str]],
    operator_cache: Optional[Callable[[], str]] = None,
) -> List[str]:
    """Prune the private cache and return light 3's details lines. Never raises, never fails.

    `protected` names directories never pruned or pruned into: autopkg's own cache and
    `~/Library/AutoPkg`, which are the operator's. It is asked only once the lock is known held,
    because finding autopkg's cache reads its preferences. `operator_cache` is autopkg's own
    cache, read for downloads to clone and asked at the same moment. Refused unless this holds
    `light`'s run lock, so no other check of these recipes is running, and unless that lock
    covers the cache: see `uncovered_cache`.
    """
    started = time.time()
    outcome = empty_outcome()
    root = os.path.expanduser(str(config.get("autopkg", {}).get("cache_dir", "") or ""))
    try:
        uncovered = uncovered_cache(config, support_dir, root)
        if uncovered:
            outcome["refused"] = uncovered
        elif not artifacts.holds_run_lock(support_dir, light):
            outcome["refused"] = "this run does not hold the {} run lock".format(light)
        else:
            memo = version_memo.open_memo(support_dir, version_memo.mode_of(config))
            operator_root = operator_cache() if operator_cache is not None else ""
            outcome = prune(root, protected(), mounts_images(config), started, memo, operator_root)
    except Exception as prune_error:  # noqa: BLE001 - a prune failure never fails the light
        outcome["errors"].append("{}: {}".format(type(prune_error).__name__, prune_error))
    dtcommon.log(
        "autopkg: cache prune {} in {:.1f}s".format(describe(outcome), time.time() - started)
    )
    return ["  private autopkg cache: " + describe(outcome)]


def uncovered_cache(config: Dict[str, Any], support_dir: str, root: str) -> str:
    """Why `support_dir`'s run lock does not cover the cache at `root`, or "" when it does.

    The lock excludes only runs that share its support directory. Every scheduled run shares the
    configured one, so a cache anywhere is covered for them - an operator's `cache_dir` outside
    the support directory included. A `--status` run takes its lock in the scratch directory and
    `cache_dir` does not move with it, so a cache outside that directory is one a scheduled light
    3 may be checking against at this moment: refused, unless the cache is inside the scratch
    directory, where nothing else reads it.
    """
    relocated_from = str(config.get("relocated_from", "") or "")
    if not relocated_from:
        return ""
    scratch = os.path.abspath(support_dir)
    cache = os.path.abspath(root) if root else ""
    if cache and os.path.commonpath([scratch, cache]) == scratch:
        return ""
    return (
        "the cache {} is outside {}, whose run lock this run holds; --status moved the run "
        "from {} and not the cache".format(cache or "(unset)", scratch, relocated_from)
    )


def mounts_images(config: Dict[str, Any]) -> bool:
    return bool(dtconfig.setting(config, "autopkg", "mount_disk_images_for_versions"))


def empty_outcome() -> Outcome:
    return {
        "removed": 0,
        "freed_bytes": 0,
        "by_kind": {kind: 0 for kind in KINDS},
        "size_bytes": 0,
        "folders": 0,
        "refused": "",
        "errors": [],
        "refetched": [],
        "size_unread": 0,
        "not_cloned": [],
    }


def prune(
    root: str,
    protected: Sequence[str],
    mount_on: bool,
    now: float,
    memo: Optional[version_memo.Memo] = None,
    operator_root: str = "",
) -> Outcome:
    """Plan and apply every recipe folder's removals under `root`, then measure what is left.

    `memo` is the version memo as the checks left it, None when it is off or not live-readable.
    `operator_root` is autopkg's own cache: each named download left whole after the removals is
    replaced by a clone of the operator's same file there (`clones.clone_from_operator`).
    """
    outcome = empty_outcome()
    refusal = root_refusal(root, protected)
    if refusal:
        outcome["refused"] = refusal
        return outcome
    root_real = os.path.realpath(root)
    record_path = os.path.join(root_real, STAND_IN_RECORD)
    memo_backed, record_error = recorded_stand_ins(record_path)
    if record_error:
        outcome["errors"].append(record_error)
    still_backed: Set[str] = set()
    # Only a root that is not the private cache and not inside it, which root_refusal already
    # holds for every path in `protected`; read once, never written.
    operator_real = os.path.realpath(operator_root) if operator_root else ""
    by_size = (
        clones.operator_downloads(operator_real)
        if operator_real
        and not inside(operator_real, root_real)
        and not inside(root_real, operator_real)
        else {}
    )
    for folder in recipe_folders(root_real):
        removals, unread, backed, named = plan_folder(
            folder, root_real, mount_on, now, memo, memo_backed
        )
        if unread:
            outcome["errors"].append("{}: {}".format(os.path.basename(folder), unread))
        # A comprehension: the memo-backed stand-ins kept as they are, which no removal touches.
        still_backed.update(backed - {removal["path"] for removal in removals})
        for removal in removals:
            error = remove(removal, root_real)
            if error:
                outcome["errors"].append(error)
                continue
            if removal["path"] in backed and removal["kind"] == "stand-in":
                still_backed.add(removal["path"])
            outcome["removed"] += 1
            outcome["freed_bytes"] += removal["bytes"]
            outcome["size_unread"] += 0 if removal["exact"] else 1
            outcome["by_kind"][removal["kind"]] += 1
            if removal["kind"] == "withdrawn":
                outcome["refetched"].append(os.path.basename(removal["path"]))
        # A comprehension: every path a removal planned, which the clone pass leaves alone.
        planned = {removal["path"] for removal in removals}
        clone_named(folder, root_real, named, planned, by_size, outcome)
    if still_backed or os.path.lexists(record_path):
        error = artifacts.publish(
            record_path, STAND_IN_RECORD_SCHEMA, {"stand_ins": sorted(still_backed)}
        )
        if error:
            outcome["errors"].append("{}: {}".format(STAND_IN_RECORD, error))
    outcome["size_bytes"], outcome["folders"], size_unread = measure(root_real)
    outcome["size_unread"] += size_unread
    return outcome


def clone_named(
    folder: str,
    root_real: str,
    named: Dict[str, Dict[str, Any]],
    planned: Set[str],
    by_size: Dict[int, List[clones.Candidate]],
    outcome: Outcome,
) -> None:
    """Clone each named download no removal touched from the operator's same file, if any.

    A stand-in is left alone: it holds no bytes, and a clone would give its readers the file back
    only for the next prune to make it a stand-in again. A clone is any other file to the next
    prune, so one the stand-in conditions accept becomes a stand-in, which frees nothing more on
    disk and stops depending on the operator's file.
    """
    if not by_size:
        return
    listing = regular_files(os.path.join(folder, "downloads"), root_real)
    for path in sorted(named):
        status = listing.get(path)
        if status is None or path in planned or path + INFO_SUFFIX not in listing:
            continue
        if download_versions.is_stand_in(path):
            continue
        freed, why = clones.clone_from_operator(path, status, by_size)
        if why:
            outcome["not_cloned"].append(why)
        elif freed:
            outcome["removed"] += 1
            outcome["freed_bytes"] += freed
            outcome["by_kind"]["clone"] += 1


def recorded_stand_ins(record_path: str) -> Tuple[Optional[AbstractSet[str]], str]:
    """(the stand-ins only the memo vouches for, why the record did not read, or "").

    None for a record that exists and does not read: every stand-in is then held to the memo,
    so one the memo does not cover is withdrawn rather than left to be read as unknown.
    """
    document, error = artifacts.load(record_path, STAND_IN_RECORD_SCHEMA)
    if error and not error.startswith("no artifact"):
        return None, "{}: {}; every stand-in needs the memo this run".format(STAND_IN_RECORD, error)
    listed = document.get("stand_ins")
    # A comprehension: the listed paths that are text, the only shape this writes.
    return {path for path in listed if isinstance(path, str)} if isinstance(
        listed, list
    ) else set(), ""


def root_refusal(root: str, protected: Sequence[str]) -> str:
    """Why `root` may not be pruned, or "": unset, absent, or overlapping the operator's own."""
    if not root:
        return "AutopkgCacheDir is empty, so the checks ran in autopkg's own cache"
    if not os.path.isdir(root):
        return "{} is not a directory".format(root)
    root_real = os.path.realpath(root)
    for directory in protected:
        if not directory:
            continue
        guarded = os.path.realpath(os.path.expanduser(directory))
        if inside(root_real, guarded) or inside(guarded, root_real):
            return "{} overlaps {}, which is the operator's".format(root, directory)
    return ""


def inside(path: str, root: str) -> bool:
    """Whether real path `path` is `root` or under it; both already resolved by realpath."""
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


def recipe_folders(root_real: str) -> List[str]:
    """Each directory directly under the root, never through a symlink."""
    folders: List[str] = []
    for name in sorted(os.listdir(root_real)):
        folder = os.path.join(root_real, name)
        if os.path.islink(folder) or not os.path.isdir(folder):
            continue
        if inside(os.path.realpath(folder), root_real):
            folders.append(folder)
    return folders


def plan_folder(
    folder: str,
    root_real: str,
    mount_on: bool,
    now: float,
    memo: Optional[version_memo.Memo] = None,
    memo_backed: Optional[AbstractSet[str]] = frozenset(),
) -> Tuple[List[Removal], str, Set[str], Dict[str, Dict[str, Any]]]:
    """(what to remove from one recipe folder, why its downloads were left alone or "", the
    stand-ins, kept or planned, that only the memo vouches for, the downloads kept receipts name
    with their steps)."""
    removals: List[Removal] = []
    receipts, receipts_unread = newest_first(os.path.join(folder, "receipts"))
    kept, named, unread = kept_receipts(receipts)
    unread = receipts_unread or unread
    if not unread:
        removals.extend(entry(path, "receipt") for path in receipts if path not in kept)
    downloads = os.path.join(folder, "downloads")
    listing = regular_files(downloads, root_real)
    removals.extend(stale_temps(listing, now))
    if not unread and named:
        removals.extend(superseded(listing, named))
        removals.extend(released(listing, named, mount_on))
    # A comprehension: the paths already planned, which the stand-in pass leaves to their kind.
    planned = {removal["path"] for removal in removals}
    # An unread folder names nothing, so it vouches for none of its stand-ins: all are withdrawn.
    standing, backed = stand_ins(listing, named, mount_on, planned, memo, memo_backed)
    removals.extend(standing)
    removals.extend(work_directories(folder, root_real))
    return removals, unread, backed, {} if unread else named


def newest_first(receipts_dir: str) -> Tuple[List[str], str]:
    """Every `*.plist` regular file in a receipts directory, newest mtime first, or why not."""
    if not os.path.isdir(receipts_dir):
        return [], ""
    if os.path.islink(receipts_dir):
        return [], "its receipts directory is a symlink"
    dated: List[Tuple[float, str]] = []
    try:
        names = os.listdir(receipts_dir)
    except OSError as list_error:
        return [], "receipts did not list ({})".format(type(list_error).__name__)
    for name in names:
        path = os.path.join(receipts_dir, name)
        try:
            status = os.lstat(path)
        except OSError:
            continue
        if name.endswith(".plist") and stat.S_ISREG(status.st_mode):
            dated.append((status.st_mtime, path))
    # Newest first by mtime, the order `this_runs_receipt` chooses by; the name breaks a tie.
    return [path for _, path in sorted(dated, reverse=True)], ""


def kept_receipts(receipts: List[str]) -> Tuple[Set[str], Dict[str, Dict[str, Any]], str]:
    """(receipts to keep, the downloads they name by real path with the naming step, why unread).

    The newest `RECEIPTS_KEPT`, and the newest that names a download wherever it falls. A
    receipt in that set that does not parse makes the folder's downloads unknowable.
    """
    kept: Set[str] = set()
    named: Dict[str, Dict[str, Any]] = {}
    for position, path in enumerate(receipts):
        if position >= RECEIPTS_KEPT and named:
            break
        steps = read_steps(path)
        if steps is None:
            if position < RECEIPTS_KEPT:
                return kept, {}, "{} did not read".format(os.path.basename(path))
            continue
        found = downloads_named(steps)
        if position < RECEIPTS_KEPT or found:
            kept.add(path)
        for download, step in found.items():
            # The newest kept receipt naming it, whose key `version_memo.covers` reads.
            step["receipt"] = path
            named.setdefault(download, step)
    return kept, named, ""


def read_steps(path: str) -> Optional[List[Any]]:
    try:
        with open(path, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS:
        return None
    return steps if isinstance(steps, list) else None


def downloads_named(steps: List[Any]) -> Dict[str, Dict[str, Any]]:
    """Every `pathname` a step before EndOfCheckPhase output, by real path, with that step.

    A step's `stated` is the release-shaped `version` some step before it output, which is the
    offer `read_offer` falls back on when the file says nothing. Its `next` is the processor of
    the receipt entry right after it, "" when that entry is an error or there is none, and its
    `file_size` the size it output.
    """
    found: Dict[str, Dict[str, Any]] = {}
    stated = ""
    previous: Optional[Dict[str, Any]] = None
    for step in steps:
        if not isinstance(step, dict):
            continue
        if previous is not None:
            previous["next"] = str(step.get("Processor", "") or "")
            previous = None
        if "Processor" not in step:
            continue
        processor = str(step.get("Processor", ""))
        if processor.endswith(download_versions.END_OF_CHECK_PHASE):
            break
        output = step.get("Output")
        if not isinstance(output, dict):
            continue
        version = str(output.get("version", "") or "")
        if version and binary_version.release_shaped(version):
            stated = version
        pathname = str(output.get("pathname", "") or "")
        if pathname:
            previous = {
                "processor": processor,
                "input": step.get("Input") if isinstance(step.get("Input"), dict) else {},
                "stated": stated,
                "next": "",
                "file_size": str(output.get("file_size", "") or ""),
            }
            found[os.path.realpath(pathname)] = previous
    return found


def regular_files(directory: str, root_real: str) -> Dict[str, os.stat_result]:
    """Regular files directly in `directory` by real path; nothing through or of a symlink."""
    if os.path.islink(directory) or not os.path.isdir(directory):
        return {}
    if not inside(os.path.realpath(directory), root_real):
        return {}
    listing: Dict[str, os.stat_result] = {}
    for name in os.listdir(directory):
        path = os.path.join(os.path.realpath(directory), name)
        try:
            status = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISREG(status.st_mode):
            listing[path] = status
    return listing


def entry(path: str, kind: str) -> Removal:
    try:
        return removal_of(path, kind, os.lstat(path))
    except OSError:
        return {"path": path, "kind": kind, "bytes": 0, "exact": False}


def removal_of(path: str, kind: str, status: os.stat_result) -> Removal:
    size, exact = held_bytes(path, status)
    return {"path": path, "kind": kind, "bytes": size, "exact": exact}


def held_bytes(path: str, status: os.stat_result) -> Tuple[int, bool]:
    """(what deleting the file frees, whether that is exact): 0 for a stand-in, which holds none
    of the bytes its size states, else `clones.freed_bytes`, which leaves out what a clone or a
    snapshot shares and is the length, not exact, where the private size does not read."""
    if status.st_blocks == 0 and download_versions.is_stand_in(path):
        return 0, True
    return clones.freed_bytes(path, status)


def stale_temps(listing: Dict[str, os.stat_result], now: float) -> List[Removal]:
    return [
        removal_of(path, "temp", status)
        for path, status in sorted(listing.items())
        if TEMP_NAME.match(os.path.basename(path))
        and path + INFO_SUFFIX not in listing
        and now - status.st_mtime > STALE_TEMP_SECONDS
    ]


def superseded(
    listing: Dict[str, os.stat_result], named: Dict[str, Dict[str, Any]]
) -> List[Removal]:
    """Downloads with a sidecar that no kept receipt names, older than the newest one named.

    A sidecar is URLDownloader's mark, so a file without one is somebody else's and stays. A
    download is the pair, dated by its newer half, and an orphaned sidecar is one too.
    """
    downloads = download_pairs(listing)
    named_dates = [downloads[path] for path in named if path in downloads]
    if not named_dates:
        return []
    newest_named = max(named_dates)
    removals: List[Removal] = []
    for path, dated in sorted(downloads.items()):
        if path in named or dated >= newest_named:
            continue
        for member in (path, path + INFO_SUFFIX):
            if member in listing:
                removals.append(removal_of(member, "superseded", listing[member]))
    return removals


def download_pairs(listing: Dict[str, os.stat_result]) -> Dict[str, float]:
    """Each download that has a sidecar, by its own path, dated by the newer of the two."""
    pairs: Dict[str, float] = {}
    for path, status in listing.items():
        if not path.endswith(INFO_SUFFIX):
            continue
        download = path[: -len(INFO_SUFFIX)]
        partner = listing.get(download)
        pairs[download] = max(status.st_mtime, partner.st_mtime if partner else 0.0)
    return pairs


def released(
    listing: Dict[str, os.stat_result], named: Dict[str, Dict[str, Any]], mount_on: bool
) -> List[Removal]:
    """Named binaries the next check neither re-fetches when absent nor reads a version from.

    A stand-in is never released here: `stand_ins` withdraws it, because its step is not one a
    stand-in is made for.
    """
    return [
        removal_of(path, "released", listing[path])
        for path, step in sorted(named.items())
        if path in listing
        and path + INFO_SUFFIX in listing
        and not download_versions.is_stand_in(path)
        and releasable(path, step, mount_on)
    ]


def releasable(path: str, step: Dict[str, Any], mount_on: bool) -> bool:
    """Whether the download at `path`, named by `step`, may be kept as its `.info.json` alone.

    Four things, each measured in autopkg 3.0.0 or in `read_offer`: the step is
    URLDownloaderPython with DOWNLOAD_MISSING_FILE false, so an unchanged server leaves the file
    absent and unread; the sidecar names an ETag or Last-Modified, so unchanged is decided by the
    server rather than by a length alone; the file is neither a zip nor a flat package, the two
    `version_in_download` reads; and a disk image is read by mounting only with the option on and
    no version stated before it.
    """
    if not str(step.get("processor", "")).endswith(NO_REFETCH_PROCESSOR):
        return False
    inputs = step.get("input") or {}
    refetch = inputs.get("DOWNLOAD_MISSING_FILE", True)
    if refetch is not False and str(refetch).strip().lower() not in FALSE_STRINGS:
        return False
    if not usable_headers(path + INFO_SUFFIX):
        return False
    if read_by_download_versions(path):
        return False
    return not (mount_on and not step.get("stated"))


def usable_headers(sidecar: str) -> bool:
    """Whether URLDownloader's sidecar records an ETag or a Last-Modified the server sent."""
    headers = read_sidecar(sidecar).get("http_headers")
    if not isinstance(headers, dict):
        return False
    # A comprehension: the headers by lower-cased name, since servers vary the case.
    folded = {str(name).lower(): value for name, value in headers.items()}
    return bool(folded.get("etag") or folded.get("last-modified"))


def read_sidecar(sidecar: str) -> Dict[str, Any]:
    """URLDownloader's `.info.json`, or {} when it does not read as an object."""
    try:
        with open(sidecar, "r", encoding="utf-8") as handle:
            metadata = json.load(handle)
    except (OSError, ValueError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def read_by_download_versions(path: str) -> bool:
    """A zip or a xar archive, by content rather than name, as `version_in_download` decides."""
    try:
        with open(path, "rb") as handle:
            magic = handle.read(len(download_versions.XAR_MAGIC))
        return magic == download_versions.XAR_MAGIC or zipfile.is_zipfile(path)
    except OSError:
        # Unreadable here is unreadable to the offer reader too, but keeping it is the safe side.
        return True


def stand_ins(
    listing: Dict[str, os.stat_result],
    named: Dict[str, Dict[str, Any]],
    mount_on: bool,
    planned: Set[str],
    memo: Optional[version_memo.Memo] = None,
    memo_backed: Optional[AbstractSet[str]] = frozenset(),
) -> Tuple[List[Removal], Set[str]]:
    """(named downloads to replace with a stand-in and stand-ins to delete in one folder, the
    stand-ins kept or planned that only the memo vouches for).

    A stand-in stays only while a kept receipt names it and `stand_in_eligible` still holds. One
    `memo_backed` lists (every one, when it is None, the record unread) stays only while the
    memo covers it, because its zeros no longer say whether it was a zip. Any other stand-in is
    withdrawn, so the next check downloads the real file. Paths already `planned` under another
    kind are left to it.
    """
    removals: List[Removal] = []
    backed: Set[str] = set()
    for path, status in sorted(listing.items()):
        if path in planned or path.endswith(INFO_SUFFIX):
            continue
        standing = download_versions.is_stand_in(path)
        step = named.get(path)
        if step is None or path + INFO_SUFFIX not in listing:
            eligible = by_memo = False
        else:
            covered = version_memo.covers(memo, str(step.get("receipt", "")))
            on_own = stand_in_eligible(path, step, mount_on, status.st_size)
            held = standing and (memo_backed is None or path in memo_backed)
            by_memo = covered and stand_in_eligible(path, step, mount_on, status.st_size, True)
            by_memo = by_memo and (held or not on_own)
            eligible = by_memo or (on_own and not held)
        if by_memo:
            backed.add(path)
        if standing and not eligible:
            removals.append({"path": path, "kind": "withdrawn", "bytes": 0, "exact": True})
        elif eligible and not standing:
            removals.append(removal_of(path, "stand-in", status))
    return removals, backed


def stand_in_eligible(
    path: str, step: Dict[str, Any], mount_on: bool, size: int, covered: bool = False
) -> bool:
    """Whether the download at `path`, named by `step`, may be a size-exact sparse stand-in.

    Measured in autopkg 3.0.0: URLDownloader sends the sidecar's ETag and Last-Modified only for
    a file that exists, and compares Content-Length with that file's size. So a stand-in of
    exactly the right size gets a 304 from a server that honors If-None-Match, and from one that
    ignores it the whole body and "unchanged", with the stand-in kept. Each condition keeps the
    stand-in where no step and no reader of ours opens it: the step is core URLDownloader; the
    receipt's next entry is EndOfCheckPhase, so no processor reads the file during `--check`; the
    file is neither a zip nor a flat package; a `.dmg` is mounted only with the option on and no
    version stated before it; the sidecar records an ETag or Last-Modified; and every size
    recorded, in the sidecar and in the receipt, is `size`, with at least one recorded. The zip
    and package test is vacuous for an existing stand-in, whose zeros are neither, and needs no
    more: its content changes only when a new download replaces it, which makes it a real file.
    `covered`, the memo answering for this download, drops the zip, package and mount
    conditions, which exist only because a reader would open the file.
    """
    if str(step.get("processor", "")) != STAND_IN_PROCESSOR:
        return False
    if not str(step.get("next", "")).endswith(download_versions.END_OF_CHECK_PHASE):
        return False
    if not covered and read_by_download_versions(path):
        return False
    if not covered and path.lower().endswith(".dmg") and mount_on and not step.get("stated"):
        return False
    sidecar = path + INFO_SUFFIX
    if not usable_headers(sidecar):
        return False
    recorded = [read_sidecar(sidecar).get("file_size"), step.get("file_size")]
    # A comprehension: the sizes actually recorded, as text, so 16 and "16" compare equal.
    sizes = [str(value).strip() for value in recorded if value not in (None, "")]
    return bool(sizes) and all(value == str(size) for value in sizes)


def make_stand_in(path: str, status: os.stat_result) -> str:
    """Replace the file at `path` with a sparse file of its size, mode and dates; "" or why not.

    Built beside it under a `tmp` and eight-character name, so a leftover from a crash is a stale
    temp the next prune removes, and renamed over the original only once `is_stand_in` proves
    it. A volume that cannot make a sparse file writes the zeros, which would hold the bytes and
    not be recognized as a stand-in, so there the original is kept.
    """
    descriptor, temporary = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        try:
            os.ftruncate(descriptor, status.st_size)
            os.fchmod(descriptor, stat.S_IMODE(status.st_mode))
        finally:
            os.close(descriptor)
        os.utime(temporary, ns=(status.st_atime_ns, status.st_mtime_ns))
        if not download_versions.is_stand_in(temporary):
            return "{}: this volume did not make a sparse file; kept".format(path)
        current = os.lstat(path)
        planned = (status.st_ino, status.st_size, status.st_mtime_ns)
        if (current.st_ino, current.st_size, current.st_mtime_ns) != planned:
            return "{} changed after it was planned; kept".format(path)
        os.replace(temporary, path)
    except OSError as stand_in_error:
        return "{}: {}".format(path, stand_in_error)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    return ""


def work_directories(folder: str, root_real: str) -> List[Removal]:
    removals: List[Removal] = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if name in WORK_KEPT or os.path.islink(path) or not os.path.isdir(path):
            continue
        if inside(os.path.realpath(path), root_real):
            size, unread = tree_bytes(path)
            removals.append({"path": path, "kind": "work", "bytes": size, "exact": not unread})
    return removals


def tree_bytes(path: str) -> Tuple[int, int]:
    """(what deleting every file under `path` frees, files whose private size did not read)."""
    total = unread = 0
    for directory, _, names in os.walk(path):
        for name in names:
            member = os.path.join(directory, name)
            try:
                size, exact = clones.freed_bytes(member, os.lstat(member))
            except OSError:
                continue
            total += size
            unread += 0 if exact else 1
    return total, unread


def remove(removal: Removal, root_real: str) -> str:
    """Delete one planned path, or say why not. Checked again here, at the moment it goes."""
    path = removal["path"]
    try:
        status = os.lstat(path)
        if not inside(os.path.realpath(os.path.dirname(path)), root_real):
            return "{} is outside {}; not removed".format(path, root_real)
        if os.path.realpath(path) == root_real:
            return "{} is the cache root; not removed".format(path)
        if removal["kind"] == "work" and stat.S_ISDIR(status.st_mode):
            remove_tree(path)
        elif not stat.S_ISREG(status.st_mode):
            return "{} is not a regular file; not removed".format(path)
        elif removal["kind"] == "stand-in":
            return make_stand_in(path, status)
        elif removal["kind"] == "withdrawn" and not download_versions.is_stand_in(path):
            return "{} is no longer a stand-in; not removed".format(path)
        else:
            os.unlink(path)
    except OSError as remove_error:
        return "{}: {}".format(path, remove_error)
    return ""


def remove_tree(top: str) -> None:
    """Remove a directory bottom-up; a symlink inside is unlinked, never followed."""
    for directory, subdirectories, names in os.walk(top, topdown=False):
        for name in names + subdirectories:
            path = os.path.join(directory, name)
            if os.path.islink(path) or not os.path.isdir(path):
                os.unlink(path)
            else:
                os.rmdir(path)
    os.rmdir(top)


def measure(root_real: str) -> Tuple[int, int, int]:
    """(bytes under the root, recipe folders in it, files whose private size did not read), by
    lstat, through no symlink.

    A stand-in counts as 0, the bytes it holds, not the size it states, and a clone as the bytes
    only it holds (`held_bytes`).
    """
    total = unread = 0
    for directory, _, names in os.walk(root_real):
        for name in names:
            path = os.path.join(directory, name)
            try:
                size, exact = held_bytes(path, os.lstat(path))
            except OSError:
                continue
            total += size
            unread += 0 if exact else 1
    return total, len(recipe_folders(root_real)), unread


def describe(outcome: Outcome) -> str:
    """One line for the log and the light's details; the refusal or the errors, when any."""
    if outcome["refused"]:
        return "not pruned: " + outcome["refused"]
    counted = ", ".join(
        "{} {}".format(count, kind) for kind, count in outcome["by_kind"].items() if count
    )
    line = "{} in {}; this run freed {} ({}{})".format(
        size_text(outcome["size_bytes"]),
        dtcommon.counted(outcome["folders"], "recipe folder"),
        size_text(outcome["freed_bytes"]),
        dtcommon.counted(outcome["removed"], "item"),
        ": " + counted if counted else "",
    )
    line += clones.caveat(outcome["size_unread"])
    if outcome["not_cloned"]:
        line += "; {} not cloned from AutoPkg's cache: {}".format(
            len(outcome["not_cloned"]), clones.describe_any(outcome["not_cloned"])
        )
    if outcome["refetched"]:
        names = outcome["refetched"]
        line += "; the next check downloads {} in full again: {}".format(
            len(names), ", ".join(names[:3]) + (", and more" if len(names) > 3 else "")
        )
    if outcome["errors"]:
        errors = outcome["errors"]
        line += "; {} not pruned: {}".format(len(errors), "; ".join(errors[:3]))
    return line


def size_text(count: int) -> str:
    """Decimal units, as Finder shows sizes."""
    for unit, scale in (("GB", 10**9), ("MB", 10**6), ("KB", 10**3)):
        if count >= scale:
            return "{:.1f} {}".format(count / scale, unit)
    return "{} bytes".format(count)
