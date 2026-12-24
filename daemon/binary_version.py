#!/usr/bin/env python3
"""Reading a bare binary's version, with an execution boundary in the middle of the file.

Two readers, and which one a caller may use is a security decision rather than a preference:

- `version_from_buildinfo` opens the file and scans bytes. It runs nothing, so it is safe for
  anything that inspects binaries it did not choose - the osquery extensions enumerate whatever is
  on disk, and a `SELECT` that executes its own findings is arbitrary code execution wearing a
  query's clothes.
- `version_from_flag` executes the binary. Only the daemon uses it, and only against
  `cli_tools.TRACKED_DEFAULT` - a hardcoded list of named tools an operator chose.

Extracted from cli_tools so the extensions can share the byte scan without inheriting the exec
path or a dependency on dtcommon. Stdlib only, deliberately: `osquery-extensions/*.py` add this
directory to sys.path and run under osqueryi, where the daemon's imports are not guaranteed.
"""

import base64
import csv
import datetime
import glob
import hashlib
import os
import plistlib
import re
import stat
import struct
import subprocess
import xml.parsers.expat
from typing import Callable, Dict, List, Optional, Sequence, Tuple

# The first version-shaped token on a line, which covers every format seen so far: `glab 1.92.1
# (fcecef55)`, `gh version 2.93.0`, `ripgrep 15.1.0 (rev ...)`, `jq-1.7.1`, `ffmpeg version 9.0.1`.
VERSION_PATTERN = re.compile(rb"(\d+(?:\.\d+)+)")
GO_BUILDINFO_MAGIC = b"\xff Go buildinf:"
GO_MOD_LINE = re.compile(rb"\nmod\t([^\t\n]+)\t([^\t\n]+)")
# Where Go puts the blob in a Mach-O, so it can be read without reading the rest. Measured on
# 2026-11-04: scanning whole files read 735 MB and reached a 336 MB peak per light 3 run, most of it
# a 312 MB `claude` that has no Go build info at all.
GO_BUILDINFO_SECTION = b"__go_buildinfo"
MACHO_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
LC_SEGMENT_64 = 0x19
CPU_TYPE_ARM64 = 0x0100000C
# Since Go 1.18 the version and module strings sit inline in the section, after the 32-byte
# header, when this bit of its flags byte is set. Older binaries point elsewhere in the file.
GO_BUILDINFO_INLINE_FLAG = 0x2
GO_BUILDINFO_HEADER_SIZE = 32
# Bounds on what a header can make this read: load commands, the section, and a file that is not
# Mach-O at all (a script, or a test's raw blob), which is scanned whole as before.
MAX_LOAD_COMMANDS_BYTES = 4 * 1024 * 1024
MAX_SECTION_BYTES = 16 * 1024 * 1024
MAX_UNSTRUCTURED_SCAN_BYTES = 16 * 1024 * 1024
# What Go writes when a binary was built from a working tree with no tagged version. Found on
# `vault` in ~/bin. Reported verbatim, matching the Go table: "this is a local build" is more
# useful than an empty cell. Keeping it out of a *comparison* is compare_currency's job, not
# this reader's - see release_shaped().
GO_DEVEL_PLACEHOLDER = "(devel)"
VERSION_FLAGS = ("--version", "-version", "version")
VERSION_TIMEOUT = 15
SOURCE_BUILDINFO = "go-buildinfo"
SOURCE_FLAG = "version-flag"
SOURCE_NONE = ""
# Three more readers on the safe side of the boundary. Go build info answers for Go binaries
# only, which on a real machine is a small minority - measured here, 7 of 85 executables on the
# path. These take that to 47 without executing anything.
SOURCE_RECEIPT = "pkg-receipt"
# The same receipt database reached the other way round. `pkgutil --file-info` asks "which
# package owns this path" and is the cheap answer; where it comes back empty the package may
# still claim the file in its bill of materials, which only a sweep of the receipts can see.
SOURCE_RECEIPT_BOM = "pkg-bom"
RECEIPTS_DIRECTORY = "/var/db/receipts"
SOURCE_BUNDLE = "app-bundle"
SOURCE_PATH = "path-token"
# A pip install's own record: the `RECORD` of the distribution that wrote the file, read only when
# the file's sha256 still matches the line, and the version from that distribution's `METADATA`.
SOURCE_DIST_INFO = "dist-info"
PKGUTIL = "/usr/sbin/pkgutil"
APP_SUFFIX = ".app"
# dtcommon.PLIST_READ_ERRORS, restated because this module may not import dtcommon; the comment
# there says why each member is needed, and test_plist_read_errors fails if the two differ.
PLIST_READ_ERRORS = (OSError, ValueError, xml.parsers.expat.ExpatError, LookupError, AttributeError)
# A path component that is a version and nothing else: `2.1.272`, `v26.13.1`. Matched whole, so a
# digit inside a word (`base64`) cannot match.
BARE_PATH_VERSION = re.compile(r"v?(\d+\.\d+(?:\.\d+)*)")
# What follows a name in `examplectl-1.3.2` or `node-v24.18.0-darwin-arm64`; group 1 is the version.
NAMED_PATH_VERSION = r"-v?(\d+\.\d+(?:\.\d+)*)(?:-.*)?"
RECEIPT_PKGID = re.compile(r"(?m)^pkgid:\s*(\S+)")
RECEIPT_VERSION = re.compile(r"(?m)^version:\s*(\S+)")
RECEIPT_INSTALL_TIME = re.compile(r"(?m)^install-time:\s*(\d+)")
# How much newer a binary must be than its receipt before the receipt is treated as
# stale. A minute absorbs the write ordering inside a single pkg install, where the
# payload lands just before the receipt is recorded.
RECEIPT_STALE_SLACK_SECONDS = 60

# (returncode, stdout, stderr), matching dtcommon.run so the daemon can pass its own logging
# runner straight through.
Runner = Callable[..., Tuple[int, str, str]]


def version_from_buildinfo(path: str) -> Tuple[str, str]:
    """(version, module) from a Go binary's buildinfo blob, or ("", "") for anything else.

    The module line is plain text in the blob, so this needs no Go toolchain and - the point - no
    execution of the binary being inspected. Only the blob's own Mach-O section is read
    (`buildinfo_bytes`): a binary without one is not Go and costs a header read, not the file.

    Opened O_NOFOLLOW|O_NONBLOCK and read through the descriptor, matching what the Go extension
    does: a planted symlink cannot redirect the read to something else, a planted FIFO cannot
    hang it, and reading the already-open fd cannot race a swap between the open and the read.
    The walks filter both cases already, so this is the second line rather than the first.
    """
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return "", ""
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            return "", ""
        blob = buildinfo_bytes(descriptor, status.st_size)
    except (OSError, struct.error):
        return "", ""
    finally:
        os.close(descriptor)
    if GO_BUILDINFO_MAGIC not in blob:
        return "", ""
    match = GO_MOD_LINE.search(blob)
    if not match:
        return "", ""
    module = match.group(1).decode("utf-8", "replace")
    raw = match.group(2).decode("utf-8", "replace")
    # Everything is reported as found. A pseudo-version like
    # 0.1.2-0.20260114212452-3805e25add06 is untidy but true - an untagged commit after 0.1.2 -
    # and `(devel)` is a real statement about a local build. Truncating either would invent a
    # release that was never cut.
    return raw.lstrip("v"), module


def buildinfo_bytes(descriptor: int, size: int) -> bytes:
    """The bytes the Go build info is in: its Mach-O section, or the whole of a small non-Mach-O.

    A Mach-O without the section is not Go and yields b"" without being read further. A section
    whose strings are not inline (Go before 1.18) is the one case that still reads the file whole,
    because its module line lives wherever the pointers say.
    """
    header = os.pread(descriptor, 8, 0)
    if len(header) < 8:
        return header
    (magic_be,) = struct.unpack(">I", header[:4])
    (magic_le,) = struct.unpack("<I", header[:4])
    if magic_be in (FAT_MAGIC, FAT_MAGIC_64):
        base = fat_slice_offset(descriptor, magic_be == FAT_MAGIC_64)
        if base < 0:
            return b""
    elif magic_le == MACHO_MAGIC_64:
        base = 0
    else:
        if size > MAX_UNSTRUCTURED_SCAN_BYTES:
            return b""
        return os.pread(descriptor, size, 0)
    section = macho_section(descriptor, base, GO_BUILDINFO_SECTION)
    if not section:
        return b""
    inline = (
        len(section) >= GO_BUILDINFO_HEADER_SIZE
        and section.startswith(GO_BUILDINFO_MAGIC)
        and section[15] & GO_BUILDINFO_INLINE_FLAG
    )
    if inline:
        return section
    return os.pread(descriptor, size, 0)


def fat_slice_offset(descriptor: int, wide: bool) -> int:
    """The file offset of a universal binary's arm64 slice, else its first; -1 when malformed."""
    (count,) = struct.unpack(">I", os.pread(descriptor, 4, 4))
    entry_size = 32 if wide else 20
    table = os.pread(descriptor, entry_size * min(count, 64), 8)
    offsets: List[Tuple[int, int]] = []
    for index in range(len(table) // entry_size):
        entry = table[index * entry_size : (index + 1) * entry_size]
        if wide:
            cputype, _subtype, offset = struct.unpack(">iiQ", entry[:16])
        else:
            cputype, _subtype, offset = struct.unpack(">iiI", entry[:12])
        offsets.append((cputype, offset))
    if not offsets:
        return -1
    preferred = [offset for cputype, offset in offsets if cputype == CPU_TYPE_ARM64]
    return preferred[0] if preferred else offsets[0][1]


def macho_section(descriptor: int, base: int, wanted: bytes) -> bytes:
    """One section's bytes from the 64-bit Mach-O at `base`, or b"" when it has none.

    Reads the 32-byte header, the load commands it declares, and the section: never the rest.
    """
    header = os.pread(descriptor, 32, base)
    magic, _cpu, _subtype, _filetype, ncmds, sizeofcmds = struct.unpack("<IiiIII", header[:24])
    if magic != MACHO_MAGIC_64 or sizeofcmds > MAX_LOAD_COMMANDS_BYTES:
        return b""
    commands = os.pread(descriptor, sizeofcmds, base + 32)
    position = 0
    for _ in range(ncmds):
        if position + 8 > len(commands):
            break
        command, command_size = struct.unpack("<II", commands[position : position + 8])
        if command_size < 8:
            break
        if command == LC_SEGMENT_64:
            (nsects,) = struct.unpack("<I", commands[position + 64 : position + 68])
            for index in range(nsects):
                start = position + 72 + index * 80
                record = commands[start : start + 80]
                if len(record) < 80:
                    break
                if record[:16].rstrip(b"\x00") != wanted:
                    continue
                section_size, section_offset = struct.unpack("<QI", record[40:52])
                if section_size > MAX_SECTION_BYTES:
                    return b""
                return os.pread(descriptor, section_size, base + section_offset)
        position += command_size
    return b""


def release_shaped(version: str) -> bool:
    """Is this a version a comparison can order, or a placeholder wearing a version's slot?

    `(devel)` is the case that forced this: `version_tuple("(devel)")` is `(0,)`, which sorts
    below every real release, so comparing it reported a local build as "behind" forever.
    """
    return any(character.isdigit() for character in version)


def version_from_flag(path: str, runner: Optional[Runner] = None) -> str:
    """The first version-shaped token from `--version`, checking stdout *and* stderr.

    EXECUTES `path`. Callers that enumerate binaries rather than naming them must not use this;
    see the module docstring. `runner` exists so the daemon passes dtcommon.run and keeps its
    logging and timeout handling, while this module itself stays free of that dependency.

    Both streams because `ffmpeg` writes its banner to stderr, and several flags because
    `-version` and a bare `version` subcommand are both common. Stops at the first flag that
    yields something.
    """
    run = runner or _plain_run
    for flag in VERSION_FLAGS:
        code, stdout, stderr = run([path, flag], timeout=VERSION_TIMEOUT)
        del code  # a tool that rejects the flag still often prints its banner
        for stream in (stdout, stderr):
            first_line = stream.strip().split("\n")[0] if stream.strip() else ""
            match = VERSION_PATTERN.search(first_line.encode("utf-8", "replace"))
            if match:
                return match.group(1).decode()
    return ""


def version_from_receipt(path: str, runner: Optional[Runner] = None) -> str:
    """The version of the package that installed this file, or ""; `receipt_for` without the id."""
    version, _ = receipt_for(path, runner)
    return version


def receipt_for(path: str, runner: Optional[Runner] = None) -> Tuple[str, str]:
    """(version, package id) of the package that installed this file, or ("", "").

    The most authoritative source available without running anything: macOS records what each
    pkg placed where, in `/var/db/receipts`, and `pkgutil` maps a path back to that receipt.

    **Resolves the symlink first**, which is load-bearing rather than tidy. Most of what sits in
    `/usr/local/bin` is a symlink into somewhere else, and a receipt covers the real path: asking
    about the link finds nothing. Following it took receipts from 21 to 28 here, and is the
    difference between knowing CodeRabbit is 0.6.5 and knowing nothing about it.

    The package id comes back with the version because a receipt only says which package laid
    the file down, not that the package is the tool's own: a bundle package installing several
    products records its own version against every file in it. Whether the two are the same is
    the caller's question; see `cli_tools.receipt_refusal`.
    """
    run = runner or _plain_run
    target = os.path.realpath(path)
    code, stdout, _ = run([PKGUTIL, "--file-info", target.lstrip("/")], VERSION_TIMEOUT)
    if code != 0:
        return "", ""
    identifier = RECEIPT_PKGID.search(stdout)
    if not identifier:
        return "", ""
    code, stdout, _ = run([PKGUTIL, "--pkg-info", identifier.group(1)], VERSION_TIMEOUT)
    if code != 0:
        return "", ""
    found = RECEIPT_VERSION.search(stdout)
    if not found:
        return "", ""
    # A receipt records what a *pkg* put on disk, not what the software has done since. A
    # self-updating tool rewrites its own binary and records nothing, so the receipt keeps
    # reporting the version it was installed at - measured here, a receipt said CodeRabbit was
    # 0.6.5 while the binary was 0.7.7 and two months newer. Reporting that as "behind upstream"
    # invents work that was already done, so a receipt older than the file it describes is
    # discarded rather than trusted.
    installed = RECEIPT_INSTALL_TIME.search(stdout)
    if installed:
        try:
            if os.path.getmtime(target) > int(installed.group(1)) + RECEIPT_STALE_SLACK_SECONDS:
                return "", ""
        except OSError:
            return "", ""
    return found.group(1), identifier.group(1)


def version_from_bundle(path: str) -> str:
    """`CFBundleShortVersionString` of the enclosing `.app`, for an executable inside one.

    A surprising share of command-line entry points are symlinks into an application bundle -
    `ksdiff` into Kaleidoscope, `zed` into Zed, `dialog` into swiftDialog - and the bundle knows
    its own version. Outermost `.app` wins, matching the rule `partition_bundle` applies: a
    login item nested inside an app is the app's version, not its own.
    """
    components = os.path.realpath(path).split(os.sep)
    for position, component in enumerate(components):
        if component.endswith(APP_SUFFIX):
            plist = os.sep.join(components[: position + 1] + ["Contents", "Info.plist"])
            try:
                with open(plist, "rb") as handle:
                    parsed = plistlib.load(handle)
            except PLIST_READ_ERRORS:
                return ""
            # A plist whose root is not a dict parses fine and has no version to give.
            if not isinstance(parsed, dict):
                return ""
            return str(parsed.get("CFBundleShortVersionString") or "")
    return ""


def version_from_path_token(path: str) -> str:
    """A version embedded in the path or the symlink target, from a component naming this binary.

    The weakest of the four and last for that reason, but it answers where nothing else can:
    a hand-pinned `examplectl-1.3.2`, an unpacked `node-v24.18.0-darwin-arm64`, a version
    manager's `node/v26.13.1` or `Cellar/jq/1.8.1`, a self-updater's `claude/versions/2.1.272`.
    The target is tried before the link, because the target is where a version manager records
    what it actually resolved to.

    A version counts only from a component named for the binary - `<name>-<version>`, or a bare
    version whose parent (skipping one `versions`) is `<name>`. A directory names one program and
    ships several: `npm` 12.2.0 sits in `node-v24.18.0-…/bin` and `pip3` in
    `python@3.14/3.14.5/bin`, and taking the first version anywhere in the path gives each the
    version of the program the directory is named for. Unnamed is unknown, not a guess.
    """
    target = os.path.realpath(path)
    # The link's name and the target's, each with any `-<version>` suffix cut, so a link named
    # `claude` vouches for a target named `2.1.272` and `examplectl-1.3.2` names `examplectl`.
    names = set()
    for basename in (os.path.basename(path), os.path.basename(target)):
        name = re.sub(NAMED_PATH_VERSION + "$", "", basename)
        if name and not BARE_PATH_VERSION.fullmatch(name):
            names.add(name)
    for candidate in (target, path):
        components = candidate.split("/")
        for index, component in enumerate(components):
            for name in names:
                named = re.fullmatch(re.escape(name) + NAMED_PATH_VERSION, component)
                if named:
                    return named.group(1)
            bare = BARE_PATH_VERSION.fullmatch(component)
            if not bare or index == 0:
                continue
            owner = components[index - 1]
            if owner == "versions" and index > 1:
                owner = components[index - 2]
            if owner in names:
                return bare.group(1)
    return ""


# {site-packages directory: {file name: [(absolute path, RECORD hash, dist-info directory)]}}, one
# per caller that reads several files, so each directory's RECORDs are read once.
DistInfoIndex = Dict[str, Dict[str, List[Tuple[str, str, str]]]]
HASH_CHUNK_BYTES = 1024 * 1024


def site_packages_beside(path: str) -> List[str]:
    """The `site-packages` directories of the prefix a file sits in, for the file and its target.

    A script pip installs lands in `<prefix>/bin`, and its distribution's record in
    `<prefix>/lib/python*/site-packages`: a virtualenv's, or a user site such as
    `~/Library/Python/3.10`, where the directory is `lib/python/site-packages`. Both the path as
    given and its resolved target are tried, because `~/bin/pylint` is a link into a user site.
    """
    found: List[str] = []
    for candidate in (path, os.path.realpath(path)):
        prefix = os.path.dirname(os.path.dirname(candidate))
        pattern = os.path.join(glob.escape(prefix), "lib", "python*", "site-packages")
        for site in sorted(glob.glob(pattern)):
            if site not in found:
                found.append(site)
    return found


def dist_info_lines(site: str) -> Dict[str, List[Tuple[str, str, str]]]:
    """Every RECORD line in `site` naming a file outside it, by file name.

    Only lines starting `../` are kept: those are the files written into the prefix's `bin`,
    which is where an entry point or a compiled wheel's binary lands. The rest of a RECORD lists
    the package's own modules, thousands of lines nothing here asks about.
    """
    by_name: Dict[str, List[Tuple[str, str, str]]] = {}
    for record in sorted(glob.glob(os.path.join(glob.escape(site), "*.dist-info", "RECORD"))):
        try:
            with open(record, encoding="utf-8", errors="replace", newline="") as handle:
                rows = list(csv.reader(handle))
        except (OSError, csv.Error):
            continue
        for row in rows:
            if len(row) < 2 or not row[0].startswith("../"):
                continue
            full = os.path.normpath(os.path.join(site, row[0]))
            by_name.setdefault(os.path.basename(full), []).append(
                (full, row[1], os.path.dirname(record))
            )
    return by_name


def record_digest(path: str) -> str:
    """The file's sha256 the way a wheel RECORD writes it, or "" when it cannot be read."""
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return "sha256=" + base64.urlsafe_b64encode(digest.digest()).decode().rstrip("=")


def metadata_fields(dist_info: str) -> Tuple[str, str]:
    """(Name, Version) from a dist-info directory's METADATA headers, or ("", "")."""
    name = version = ""
    try:
        metadata = os.path.join(dist_info, "METADATA")
        with open(metadata, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if not line.strip():
                    break  # the headers end at the first blank line; the description follows
                field, _, value = line.partition(":")
                if field == "Name" and not name:
                    name = value.strip()
                elif field == "Version" and not version:
                    version = value.strip()
    except OSError:
        return "", ""
    return name, version


def version_from_dist_info(path: str, index: Optional[DistInfoIndex] = None) -> Tuple[str, str]:
    """(version, distribution name) of the pip distribution that wrote this file, or ("", "").

    Reads files and runs nothing. The answer stands only while the file's sha256 matches its
    RECORD line, because a RECORD is an artifact of an install, not of the file on disk now:
    `~/bin/pre-commit`'s RECORD in `~/Library/Python/3.10` says 3.6.0 while the shim was
    rewritten by a 4.6.0 install under another Python, and its hash does not match the line. A
    mismatch is unknown, never the recorded version, for the reason a receipt older than its
    file is refused. `index` keeps each directory's RECORD lines across calls.
    """
    target = os.path.realpath(path)
    lines = {} if index is None else index
    for site in site_packages_beside(path):
        if site not in lines:
            lines[site] = dist_info_lines(site)
        for full, recorded, dist_info in lines[site].get(os.path.basename(target), []):
            if os.path.realpath(full) != target:
                continue
            if not recorded or record_digest(target) != recorded:
                continue  # rewritten since that install; another RECORD may still match
            name, version = metadata_fields(dist_info)
            if version:
                return version, name
    return "", ""


def receipt_catalog(directory: str = "") -> Dict[str, Tuple[str, str, float]]:
    """pkgid -> (install prefix, version, install epoch), read straight from the receipt plists.

    No subprocess: 77 plists here in 0.014s, against 2.1s for `pkgutil --pkg-info` on each. The
    prefix matters as much as the version, because a bill of materials lists paths relative to
    it - `com.amazon.aws.cli2` records `aws-cli/aws` under `usr/local`. The install date is what
    says whether the version is still true of the file; see `versions_from_receipt_boms`.

    `directory` empty means `RECEIPTS_DIRECTORY`, read at call time rather than bound as the
    default, so a test that points the constant at a fixture is not silently reading the host.
    """
    catalog: Dict[str, Tuple[str, str, float]] = {}
    pattern = os.path.join(directory or RECEIPTS_DIRECTORY, "*.plist")
    for plist_path in sorted(glob.glob(pattern)):
        try:
            with open(plist_path, "rb") as handle:
                plist = plistlib.load(handle)
        except PLIST_READ_ERRORS:
            continue
        if not isinstance(plist, dict):
            continue
        prefix = "/" + str(plist.get("InstallPrefixPath", "")).strip("/")
        installed = plist.get("InstallDate")
        # plistlib returns a plist date naive and in UTC, and `timestamp()` reads a naive value
        # as local time: in JST that put `com.hashicorp.Packer`'s install nine hours before the
        # 1770877409 `pkgutil --pkg-info` reports, which moves every mtime guard by the offset.
        if isinstance(installed, datetime.datetime) and installed.tzinfo is None:
            installed = installed.replace(tzinfo=datetime.timezone.utc)
        catalog[os.path.basename(plist_path)[: -len(".plist")]] = (
            prefix,
            str(plist.get("PackageVersion", "")),
            installed.timestamp() if isinstance(installed, datetime.datetime) else 0.0,
        )
    return catalog


# How long after a recorded install a file may still be written and count as that install's.
# An hour absorbs a long package run; `coderabbit` here is 70 days past its receipt, which is
# not an install taking a while, it is a program that replaced itself.
RECEIPT_WRITE_GRACE_SECONDS = 3600


def versions_from_receipt_boms(
    paths: Sequence[str], runner: Optional[Runner] = None
) -> Dict[str, str]:
    """{path: version}: `receipts_from_boms` without the package ids."""
    # A dict comprehension keeping each answer's version and dropping its package id.
    return {path: version for path, (version, _) in receipts_from_boms(paths, runner).items()}


def receipts_from_boms(
    paths: Sequence[str], runner: Optional[Runner] = None
) -> Dict[str, Tuple[str, str]]:
    """{path: (version, package id)} for paths a receipt's bill of materials claims.

    ("", "") means no claim.

    Every asked path gets an entry, including the ones nothing owns, because "no receipt claims
    this" is an answer worth caching - without it a caller re-sweeps for the same unanswerable
    tools on every run.

    Why this exists when `pkgutil --file-info` already answers the question: it does not always.
    `com.amazon.aws.cli2` lists `aws-cli/aws` and installs at `usr/local`, so
    `/usr/local/aws-cli/aws` is squarely inside it, and `--file-info` on that path returns no
    package. The bill of materials still says so, and reading it is how `aws` gets a version at
    all without being executed.

    Paths are resolved through symlinks first. `/usr/local/bin/aws` is a link the installer's
    script creates rather than a payload file, so the receipt claims its target and not it.

    The sweep is the expensive part - measured at 3.5s across 139 receipts - so it stops as soon
    as every asked path is answered, and callers are expected to cache the result.
    """
    run = runner or _plain_run
    # Several asked paths can share one real file - `~/bin/cr` is a symlink to
    # `/usr/local/bin/coderabbit` - so this maps one real path to every name that reached it.
    # Keyed the other way round, the second name silently replaced the first and one of the
    # asked paths came back with no entry at all, against the contract two lines below.
    wanted: Dict[str, List[str]] = {}
    for path in paths:
        if path:
            wanted.setdefault(os.path.realpath(path), []).append(path)
    answers: Dict[str, Tuple[str, str]] = {path: ("", "") for path in paths if path}
    if not wanted:
        return answers
    outstanding = set(wanted)
    for pkgid, (prefix, version, installed) in sorted(receipt_catalog().items()):
        if not outstanding:
            break
        # Only receipts whose prefix could contain something still being asked about.
        root = os.path.realpath(prefix).rstrip("/") + "/"
        if not any(real.startswith(root) for real in outstanding):
            continue
        code, stdout, _ = run(["/usr/sbin/pkgutil", "--files", pkgid], 30)
        if code != 0:
            continue
        # The prefix is resolved the same way the asked paths are. Realpath'ing one side only
        # meant any symlinked component broke the match - on macOS a temp directory under
        # `/var` is really `/private/var`, and a receipt installing anywhere similar would have
        # claimed nothing while looking like it worked.
        owned = {
            os.path.realpath(os.path.join(prefix, line.strip()))
            for line in stdout.splitlines()
            if line.strip()
        }
        for real in sorted(outstanding & owned):
            outstanding.discard(real)
            # A receipt records what was *installed*, not what is there now, and the two part
            # company the moment a program updates itself in place. `coderabbit` is the live
            # example: its receipt says 0.6.5, the binary on disk is 0.7.8 and 70 days newer
            # than the install, and taking the receipt at its word reported a current tool as
            # behind. A file no newer than its receipt is still that install's; a newer one is
            # evidence of something the receipt never saw.
            if replaced_since(real, installed):
                continue
            for original in wanted[real]:
                answers[original] = (version, pkgid)
    return answers


def replaced_since(path: str, installed_epoch: float) -> bool:
    """Whether this file has been written since the install that claims it."""
    if installed_epoch <= 0:
        return False  # no date to compare against; the receipt is all there is
    try:
        modified = os.stat(path).st_mtime
    except OSError:
        return False
    return modified > installed_epoch + RECEIPT_WRITE_GRACE_SECONDS


def read_version_without_executing(
    path: str,
    runner: Optional[Runner] = None,
    receipt_reader: Optional[Callable[[str], str]] = None,
) -> Tuple[str, str, str]:
    """(version, how it was read, Go module path), running nothing but `pkgutil`.

    What an enumerating caller wants. Ordered by what each source reads: build info and an app
    bundle read the artifact and are current by construction, a receipt is a record of an
    install that the software may have moved past, and a path token is an inference from a name.
    """
    version, module = version_from_buildinfo(path)
    if version:
        return version, SOURCE_BUILDINFO, module
    # Ordered by what each source reads, not by how often it answers. Build info and a bundle
    # read the artifact itself and are therefore current by construction. A receipt is a record
    # of an install and can be arbitrarily out of date - Kaleidoscope's said 6.3 while the
    # bundle beside it said 7.0.1. A path token is an inference from a name somebody chose.
    for reader, source in (
        (version_from_bundle, SOURCE_BUNDLE),
        # The caller's receipt reader when it has one - the CLI survey caches these answers,
        # since each is a `pkgutil` spawn - else a lambda asking pkgutil directly.
        (receipt_reader or (lambda target: version_from_receipt(target, runner)), SOURCE_RECEIPT),
        (version_from_path_token, SOURCE_PATH),
    ):
        found = reader(path)
        if found:
            return found, source, ""
    return "", SOURCE_NONE, ""


def read_version(
    path: str,
    runner: Optional[Runner] = None,
    receipt_reader: Optional[Callable[[str], str]] = None,
) -> Tuple[str, str, str]:
    """(version, how it was read, Go module path). Everything safe first.

    EXECUTES `path` only when no non-executing source answered, and only for callers that chose
    this function: `read_version_without_executing` is what enumerating callers want.
    `receipt_reader` replaces the receipt source as it does there.
    """
    version, source, module = read_version_without_executing(path, runner, receipt_reader)
    if version:
        return version, source, module
    from_flag = version_from_flag(path, runner)
    if from_flag:
        return from_flag, SOURCE_FLAG, ""
    return "", SOURCE_NONE, ""


def _plain_run(argv: List[str], timeout: int = VERSION_TIMEOUT) -> Tuple[int, str, str]:
    """Fallback runner for callers with no dtcommon. Never raises; a timeout reports rc 124."""
    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return 124, "", "timed out after {}s".format(timeout)
    except OSError as launch_error:
        return 127, "", str(launch_error)
    return completed.returncode, completed.stdout, completed.stderr
