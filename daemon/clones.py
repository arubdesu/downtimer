"""APFS clones of AutoPkg's downloads, and file sizes that count what deleting would free.

Downtimer checks in its own cache, because a `--check` consumes the change it finds (decision
*downtimer keeps its own autopkg cache*), so a product the operator also runs is downloaded into
both caches. Where the two copies are the same file, downtimer's copy is replaced by a
`clonefile(2)` clone of the operator's, so the volume stores the bytes once until either side
changes its copy (decision *A product is cached once*, its paragraph *Downtimer's copy of a
download the operator also has is a clone of it*). AutoPkg's cache is only ever read: the
operator's file is the clone's source, never its destination, and nothing here opens it for
writing.

**The test of sameness.** A candidate is an operator download with a `.info.json` whose file is
the private copy's exact length, whose sidecar names the same ETag (or, failing an ETag on either
side, the same Last-Modified), and whose recorded `file_size`, where either sidecar records one,
is that length. The headers only choose candidates; the bytes decide: the two files are compared
in full before cloning, and the operator file's inode, length and mtime must not change between
that comparison and the clone. So a clone never changes what downtimer's next check reads.

**Sizes.** A clone's `st_size` is the whole file, and so is its original's, so a per-file sum
counts shared bytes twice and a clear that would free nothing is offered for gigabytes.
`freed_bytes` reads `ATTR_CMNEXT_PRIVATESIZE` through `getattrlist(2)`, the bytes no clone or
snapshot shares, and reports the smaller of that and the file's length: a file sharing nothing
reads as its length, as before, and a clone as what deleting it would free. Where the attribute
does not read (another file system, an error) the length is used and the caller says the figure
`SHARED_CAVEAT`: unknown is never 0.

ctypes rather than the Swift helper: the clone happens inside `cache_prune`, under light 3's run
lock and between its own checks of each path, and a helper process per file would add a spawn
and a second process to hold that invariant across. T51 plans to move resource work to Swift;
this module is the one place to replace when it does.
"""

import ctypes
import filecmp
import functools
import json
import os
import secrets
import stat
import struct
from typing import Any, Dict, List, Optional, Tuple, TypedDict

LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
# <sys/clonefile.h>: the source is not followed through a link, and the clone is owned by this
# process's user rather than copying the operator file's owner.
CLONE_NOFOLLOW = 0x0001
CLONE_NOOWNERCOPY = 0x0002
# <sys/attr.h>
FSOPT_NOFOLLOW = 0x00000001
FSOPT_ATTR_CMN_EXTENDED = 0x00000020
ATTR_BIT_MAP_COUNT = 5
ATTR_CMN_RETURNED_ATTRS = 0x80000000
ATTR_CMNEXT_PRIVATESIZE = 0x00000008
# u_int32_t length, attribute_set_t (five u_int32_t) returned, then the off_t private size.
ATTR_REPLY = struct.Struct("=I5Iq")
SHARED_CAVEAT = "may count bytes shared with a clone or snapshot"
INFO_SUFFIX = ".info.json"


class AttrList(ctypes.Structure):
    """`struct attrlist` from <sys/attr.h>."""

    _fields_ = [
        ("bitmapcount", ctypes.c_ushort),
        ("reserved", ctypes.c_uint16),
        ("commonattr", ctypes.c_uint32),
        ("volattr", ctypes.c_uint32),
        ("dirattr", ctypes.c_uint32),
        ("fileattr", ctypes.c_uint32),
        ("forkattr", ctypes.c_uint32),
    ]


@functools.lru_cache(maxsize=1)
def library() -> Optional[ctypes.CDLL]:
    """libSystem with `getattrlist` and `clonefile` typed, or None where it does not load.

    Cached (the decorator) so the library is opened once per process.
    """
    try:
        system = ctypes.CDLL(LIBSYSTEM, use_errno=True)
    except OSError:
        return None
    system.getattrlist.argtypes = [
        ctypes.c_char_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_uint32,
    ]
    system.getattrlist.restype = ctypes.c_int
    system.clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    system.clonefile.restype = ctypes.c_int
    return system


def private_size(path: str) -> Optional[int]:
    """Bytes of `path` no clone or snapshot shares, not through a link; None when unread."""
    system = library()
    if system is None:
        return None
    request = AttrList(ATTR_BIT_MAP_COUNT, 0, ATTR_CMN_RETURNED_ATTRS, 0, 0, 0)
    request.forkattr = ATTR_CMNEXT_PRIVATESIZE
    reply = ctypes.create_string_buffer(ATTR_REPLY.size)
    options = FSOPT_NOFOLLOW | FSOPT_ATTR_CMN_EXTENDED
    answered = system.getattrlist(
        os.fsencode(path), ctypes.byref(request), reply, ATTR_REPLY.size, options
    )
    if answered != 0:
        return None
    length, _, _, _, _, returned_fork, size = ATTR_REPLY.unpack(reply.raw)
    # A file system that does not know the attribute leaves its bit clear in the returned set.
    if length < ATTR_REPLY.size or not returned_fork & ATTR_CMNEXT_PRIVATESIZE or size < 0:
        return None
    return int(size)


def freed_bytes(path: str, status: os.stat_result) -> Tuple[int, bool]:
    """(what deleting `path` would free, whether its private size read).

    The smaller of its length and its private size; its length, and False, where the private size
    does not read, which a caller reports with `SHARED_CAVEAT`.
    """
    private = private_size(path) if stat.S_ISREG(status.st_mode) else None
    if private is None:
        return status.st_size, not stat.S_ISREG(status.st_mode)
    return min(status.st_size, private), True


class Candidate(TypedDict):
    """One download in AutoPkg's own cache, as its sidecar and `lstat` describe it."""

    path: str
    size: int
    device: int
    etag: str
    last_modified: str
    recorded_size: str


def sidecar_identity(sidecar: str) -> Tuple[str, str, str]:
    """(ETag, Last-Modified, recorded file_size) from URLDownloader's `.info.json`; "" each."""
    try:
        with open(sidecar, encoding="utf-8") as handle:
            metadata = json.load(handle)
    except (OSError, ValueError):
        return "", "", ""
    if not isinstance(metadata, dict):
        return "", "", ""
    headers = metadata.get("http_headers")
    # A comprehension: the headers by lower-cased name, since servers vary the case.
    folded = (
        {str(name).lower(): value for name, value in headers.items()}
        if isinstance(headers, dict)
        else {}
    )
    recorded = metadata.get("file_size")
    return (
        str(folded.get("etag") or ""),
        str(folded.get("last-modified") or ""),
        "" if recorded in (None, "") else str(recorded).strip(),
    )


def operator_downloads(operator_root: str) -> Dict[int, List[Candidate]]:
    """AutoPkg's downloads with a sidecar, by length: `<root>/<recipe>/downloads/<file>`.

    Read only, and never through a link: a link at any of the three levels is skipped.
    """
    by_size: Dict[int, List[Candidate]] = {}
    if not operator_root or not os.path.isdir(operator_root) or os.path.islink(operator_root):
        return by_size
    try:
        folders = sorted(os.listdir(operator_root))
    except OSError:
        return by_size
    for folder in folders:
        downloads = os.path.join(operator_root, folder, "downloads")
        if os.path.islink(os.path.join(operator_root, folder)) or os.path.islink(downloads):
            continue
        try:
            names = sorted(os.listdir(downloads))
        except OSError:
            continue
        for name in names:
            path = os.path.join(downloads, name)
            if name.endswith(INFO_SUFFIX) or not os.path.isfile(path + INFO_SUFFIX):
                continue
            try:
                status = os.lstat(path)
            except OSError:
                continue
            if not stat.S_ISREG(status.st_mode) or status.st_size <= 0:
                continue
            etag, last_modified, recorded = sidecar_identity(path + INFO_SUFFIX)
            by_size.setdefault(status.st_size, []).append(
                {
                    "path": path,
                    "size": status.st_size,
                    "device": status.st_dev,
                    "etag": etag,
                    "last_modified": last_modified,
                    "recorded_size": recorded,
                }
            )
    return by_size


def same_headers(private_path: str, size: int, candidate: Candidate) -> bool:
    """Whether the two sidecars name the same download, before any byte is compared."""
    etag, last_modified, recorded = sidecar_identity(private_path + INFO_SUFFIX)
    for recorded_size in (recorded, candidate["recorded_size"]):
        if recorded_size and recorded_size != str(size):
            return False
    if etag and candidate["etag"]:
        return etag == candidate["etag"]
    return bool(last_modified) and last_modified == candidate["last_modified"]


def clone_from_operator(
    private_path: str, status: os.stat_result, by_size: Dict[int, List[Candidate]]
) -> Tuple[int, str]:
    """Replace `private_path` with a clone of the operator's same download.

    Returns (bytes freed, "") for a clone made, (0, "") where there is nothing to clone — no
    candidate, or a copy that already shares its bytes — and (0, why) where a candidate was found
    and not cloned, which the prune names.
    """
    private = private_size(private_path)
    if private is None or private == 0:
        return 0, ""
    # A list comprehension of the candidates whose sidecars name this download.
    matching = [
        candidate
        for candidate in by_size.get(status.st_size, [])
        if same_headers(private_path, status.st_size, candidate)
    ]
    name = os.path.basename(private_path)
    if not matching:
        return 0, ""
    # A list comprehension: those on this volume, the only ones a clone can come from.
    local = [candidate for candidate in matching if candidate["device"] == status.st_dev]
    if not local:
        return 0, "{}: AutoPkg's copy is on another volume".format(name)
    for candidate in local:
        try:
            before = os.lstat(candidate["path"])
            identical = filecmp.cmp(candidate["path"], private_path, shallow=False)
        except OSError as compare_error:
            return 0, "{}: {}".format(name, type(compare_error).__name__)
        if not identical:
            continue
        why = clone_over(candidate["path"], before, private_path, status)
        if why:
            return 0, "{}: {}".format(name, why)
        return min(status.st_size, private), ""
    return 0, "{}: AutoPkg's copy has the same headers and different bytes".format(name)


def clone_over(
    source: str, source_status: os.stat_result, target: str, target_status: os.stat_result
) -> str:
    """Clone `source` beside `target`, with `target`'s mode and dates, and rename it over; why not.

    The clone is made under a `tmp` and eight-character name, which the prune removes as a stale
    temp if a crash leaves one. It replaces `target` only while neither file has changed since
    they were compared. `source` is opened by nothing here but `clonefile`, which reads it.
    """
    system = library()
    if system is None:
        return "libSystem did not load"
    temporary = os.path.join(os.path.dirname(target), "tmp" + secrets.token_hex(4))
    flags = CLONE_NOFOLLOW | CLONE_NOOWNERCOPY
    if system.clonefile(os.fsencode(source), os.fsencode(temporary), flags) != 0:
        return "clonefile: {}".format(os.strerror(ctypes.get_errno()))
    try:
        os.chmod(temporary, stat.S_IMODE(target_status.st_mode))
        os.utime(temporary, ns=(target_status.st_atime_ns, target_status.st_mtime_ns))
        if not unchanged(source, source_status) or not unchanged(target, target_status):
            return "it changed while it was compared; kept"
        if os.lstat(temporary).st_size != target_status.st_size:
            return "the clone is not the download's length; kept"
        os.replace(temporary, target)
    except OSError as clone_error:
        return "{}: {}".format(type(clone_error).__name__, clone_error)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    return ""


def clone_new(source: str, source_status: os.stat_result, target: str) -> str:
    """Clone `source` to `target`, which must not exist yet, keeping its mode and dates; why not.

    The kept copy of a release (`first_seen.keep_copies`): built under a `tmp` name beside
    `target` and renamed into place only while `source` is still the file `source_status`
    described and the clone has its length, so a download replaced mid-clone is never kept under
    the old release's name. `source` is read by `clonefile` and nothing else.
    """
    system = library()
    if system is None:
        return "libSystem did not load"
    if os.path.lexists(target):
        return "{} already exists".format(os.path.basename(target))
    temporary = os.path.join(os.path.dirname(target), "tmp" + secrets.token_hex(4))
    flags = CLONE_NOFOLLOW | CLONE_NOOWNERCOPY
    if system.clonefile(os.fsencode(source), os.fsencode(temporary), flags) != 0:
        return "clonefile: {}".format(os.strerror(ctypes.get_errno()))
    try:
        os.chmod(temporary, stat.S_IMODE(source_status.st_mode))
        os.utime(temporary, ns=(source_status.st_atime_ns, source_status.st_mtime_ns))
        if not unchanged(source, source_status):
            return "it changed while it was cloned; not kept"
        if os.lstat(temporary).st_size != source_status.st_size:
            return "the clone is not the download's length; not kept"
        os.rename(temporary, target)
    except OSError as clone_error:
        return "{}: {}".format(type(clone_error).__name__, clone_error)
    finally:
        if os.path.lexists(temporary):
            os.unlink(temporary)
    return ""


def unchanged(path: str, status: os.stat_result) -> bool:
    """Whether `path` is still the file `status` described: same inode, length and mtime."""
    current = os.lstat(path)
    return (current.st_ino, current.st_size, current.st_mtime_ns) == (
        status.st_ino,
        status.st_size,
        status.st_mtime_ns,
    )


def caveat(unread: int) -> str:
    """The clause a size carries when `unread` files' private size did not read, else ""."""
    if not unread:
        return ""
    return "; the size {} ({} file{} whose private size did not read)".format(
        SHARED_CAVEAT, unread, "" if unread == 1 else "s"
    )


def describe_any(values: List[Any]) -> str:
    """Up to three of `values`, joined, and how many more."""
    shown = ", ".join(str(value) for value in values[:3])
    return shown + (", and {} more".format(len(values) - 3) if len(values) > 3 else "")
