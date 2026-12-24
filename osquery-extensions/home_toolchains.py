#!/usr/bin/env python3
"""osquery extension exposing executables in dot-directories at the root of $HOME, and in the
flat tool directories on $PATH that neither osquery nor the dot-directory walk covers.

The blind spot this fills: osquery's `apps` table walks /Applications and friends, so a CLI or
an .app bundle living in ~/.amp/bin, ~/.local/bin or ~/.codex is invisible to it. Those are
exactly the binaries that self-update on someone else's schedule, are vendored by agent tooling,
and sit on $PATH.

It reports signing identity per binary, which is what makes it useful next to Santa: a Santa
TEAMID rule cannot name an ad-hoc-signed binary at all, and this surfaces which ones those are.

    osqueryi --extension ./home_toolchains.py
    select name, directory, team_id, signed from home_toolchain_binaries where signed = 0;

Classes are mandated here: osquery-python's plugin API is class-based.
"""

import os
import re
import stat
import subprocess
import sys
from typing import Any, Dict, Iterator, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# daemon/ is a sibling of this directory both in the repo and under the bundle's Resources/.
sys.path.insert(
    1, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
)

import vendor_bootstrap  # noqa: E402

vendor_bootstrap.require_osquery()

import osquery  # noqa: E402  # type: ignore[import-untyped]  # no stubs shipped

try:
    import binary_version  # noqa: E402
except ImportError:  # pragma: no cover - only when this file is copied away from daemon/
    binary_version = None  # type: ignore[assignment]

TABLE_NAME = "home_toolchain_binaries"
# Flat directories of installed tooling, scanned in addition to the hidden-home walk. These are
# the gap: `glab` at /usr/local/bin and `gh` at ~/bin are the tools that actually go stale, and
# neither is under a dot-directory. `~`-relative entries are expanded per home.
#
# /usr/bin and /bin are deliberately absent. They are Apple-owned and SIP-protected, contain
# thousands of binaries, and are patched by macOS itself - the same reasoning that makes
# `apple_bundled` a covered state in light 3 rather than a gap.
TOOL_DIRECTORIES = (
    "~/bin",
    "~/.local/bin",
    "/usr/local/bin",
    "/usr/local/sbin",
    "/opt/homebrew/bin",
    "/opt/homebrew/sbin",
    # MacPorts. Present on far fewer machines than Homebrew, and absent here, but a directory
    # that does not exist costs one isdir() and reports nothing.
    "/opt/local/bin",
    "/opt/local/sbin",
)
# Owner reported for a binary in a directory that belongs to nobody. Matches the sentinel the Go
# extension uses in npmroots, pypi and discoverutil, so `where user = 'system'` means the same
# thing in both, and `where user = 'alice'` does not sweep up /usr/local/bin.
SYSTEM_USER = "system"
# Depth 4 reaches ~/.nvm/versions/node/v25.9.0/bin/node without walking whole caches.
MAX_WALK_DEPTH = 5
# Directories that are caches or sources rather than installed tooling. ~/.cache alone contains
# gigabytes of pre-commit checkouts, which would swamp the table and answer nothing.
SKIP_DIRECTORY_NAMES = frozenset(
    {
        "node_modules",
        "site-packages",
        "__pycache__",
        ".git",
        "Cache",
        "Caches",
        "share",
        "man",
        "doc",
        "docs",
        "include",
        "lib",
        "test",
        "tests",
    }
)
SKIP_TOP_LEVEL = frozenset({".cache", ".Trash", ".npm", ".cargo/registry"})
APP_SUFFIX = ".app"
CODESIGN = "/usr/bin/codesign"
CODESIGN_TIMEOUT = 15
TEAM_ID_PATTERN = re.compile(r"TeamIdentifier=([A-Z0-9]{10})")
SIGNING_ID_PATTERN = re.compile(r"^Identifier=(.+)$", re.MULTILINE)
CDHASH_PATTERN = re.compile(r"^CDHash=([a-f0-9]+)$", re.MULTILINE)
AUTHORITY_PATTERN = re.compile(r"^Authority=(.+)$", re.MULTILINE)
ADHOC_PATTERN = re.compile(r"\bflags=0x[0-9a-f]*2\(adhoc\)|Signature=adhoc")


@osquery.register_plugin
class HomeToolchainsPlugin(osquery.TablePlugin):
    """One row per executable or .app bundle, from two walks: hidden directories at the root of
    each home, and the flat tool directories in TOOL_DIRECTORIES. Deduplicated by path."""

    def name(self) -> str:
        return TABLE_NAME

    def columns(self) -> List[Any]:
        return [
            osquery.TableColumn(name="user", type=osquery.STRING),
            osquery.TableColumn(name="home", type=osquery.STRING),
            osquery.TableColumn(name="directory", type=osquery.STRING),
            osquery.TableColumn(name="path", type=osquery.STRING),
            osquery.TableColumn(name="name", type=osquery.STRING),
            osquery.TableColumn(name="kind", type=osquery.STRING),
            # osquery-python exposes only STRING and INTEGER; there is no BIGINT. INTEGER is
            # fine regardless, since SQLite stores integers in up to 8 bytes.
            osquery.TableColumn(name="size", type=osquery.INTEGER),
            osquery.TableColumn(name="mtime", type=osquery.INTEGER),
            osquery.TableColumn(name="signed", type=osquery.INTEGER),
            osquery.TableColumn(name="adhoc", type=osquery.INTEGER),
            osquery.TableColumn(name="team_id", type=osquery.STRING),
            osquery.TableColumn(name="signing_id", type=osquery.STRING),
            osquery.TableColumn(name="cdhash", type=osquery.STRING),
            osquery.TableColumn(name="authority", type=osquery.STRING),
            osquery.TableColumn(name="on_path", type=osquery.INTEGER),
            # Read from Go build info only, never by executing the binary. See read_go_version.
            osquery.TableColumn(name="version", type=osquery.STRING),
            osquery.TableColumn(name="version_source", type=osquery.STRING),
        ]

    def generate(self, context: Any) -> List[Dict[str, str]]:
        path_entries = {item for item in os.environ.get("PATH", "").split(os.pathsep) if item}
        rows: List[Dict[str, str]] = []
        seen: set = set()
        homes = resolve_homes(context)
        for home in homes:
            owner = os.path.basename(home)
            for candidate, kind, top_level in walk_hidden_directories(home):
                if candidate in seen:
                    continue
                seen.add(candidate)
                directory = os.path.join(home, top_level)
                rows.append(describe(candidate, kind, directory, home, owner, path_entries))
        for directory, home, owner in tool_directories(homes):
            for candidate, kind in list_executables(directory):
                if candidate in seen:
                    continue
                seen.add(candidate)
                rows.append(describe(candidate, kind, directory, home, owner, path_entries))
        return rows


def constraint_values(context: Any, column: str) -> List[str]:
    """Read an equality constraint out of the query context, tolerating shape differences."""
    values: List[str] = []
    try:
        constraints = context["constraints"] if isinstance(context, dict) else None
        if not constraints:
            return values
        for constraint in constraints:
            if not isinstance(constraint, dict) or constraint.get("name") != column:
                continue
            for item in constraint.get("list", []) or []:
                expression = item.get("expr") if isinstance(item, dict) else None
                if expression:
                    values.append(str(expression))
    except (TypeError, KeyError, AttributeError):
        return []
    return values


def resolve_homes(context: Any) -> List[str]:
    """The invoking user's home by default; every real home when run as root.

    Running unprivileged only ever sees one home, which is worth knowing when reading results:
    an empty table for another user means "not visible", not "nothing installed".
    """
    requested = constraint_values(context, "user")
    if requested:
        homes = []
        for user in requested:
            try:
                import pwd

                homes.append(pwd.getpwnam(user).pw_dir)
            except (KeyError, ImportError):
                continue
        return [home for home in homes if os.path.isdir(home)]

    if os.geteuid() != 0:
        return [os.path.expanduser("~")]
    users_root = "/Users"
    if not os.path.isdir(users_root):
        return [os.path.expanduser("~")]
    return [
        os.path.join(users_root, entry)
        for entry in sorted(os.listdir(users_root))
        if not entry.startswith(".")
        and entry != "Shared"
        and os.path.isdir(os.path.join(users_root, entry))
    ]


def walk_hidden_directories(home: str) -> Iterator[tuple]:
    """Yield (path, kind, top_level_dotdir) for executables and app bundles."""
    try:
        top_levels = sorted(os.listdir(home))
    except OSError:
        return
    for entry in top_levels:
        if not entry.startswith(".") or entry in SKIP_TOP_LEVEL:
            continue
        top_path = os.path.join(home, entry)
        if not os.path.isdir(top_path) or os.path.islink(top_path):
            continue
        base_depth = top_path.rstrip(os.sep).count(os.sep)
        for current, directories, files in os.walk(top_path, followlinks=False):
            if current.count(os.sep) - base_depth >= MAX_WALK_DEPTH:
                directories[:] = []
                continue
            # .app bundles are reported whole, never descended into.
            for directory in list(directories):
                if directory.endswith(APP_SUFFIX):
                    yield os.path.join(current, directory), "app", entry
                    directories.remove(directory)
            directories[:] = [item for item in directories if item not in SKIP_DIRECTORY_NAMES]
            for filename in files:
                candidate = os.path.join(current, filename)
                if is_executable_file(candidate):
                    yield candidate, "binary", entry


def is_executable_file(path: str) -> bool:
    """Regular, executable, and not a script: scripts are noise, compiled tools are the target."""
    try:
        if os.path.islink(path):
            return False
        info = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & stat.S_IXUSR:
        return False
    return is_macho(path)


def is_macho(path: str) -> bool:
    """Mach-O magic, including the universal (fat) header.

    Filtering to Mach-O keeps shell wrappers and Python entry points out, which is the point:
    those have no signature of their own, so a signing column would be empty and misleading.
    """
    try:
        with open(path, "rb") as handle:
            magic = handle.read(4)
    except OSError:
        return False
    return magic in (
        b"\xcf\xfa\xed\xfe",  # 64-bit little endian
        b"\xce\xfa\xed\xfe",  # 32-bit little endian
        b"\xca\xfe\xba\xbe",  # universal binary
        b"\xbe\xba\xfe\xca",  # universal, byte-swapped
    )


def tool_directories(homes: List[str]) -> Iterator[tuple]:
    """(directory, home, owner) for each TOOL_DIRECTORIES entry that exists.

    A `~`-relative entry is expanded once per home, so a multi-user machine reports each user's
    own ~/bin. An absolute entry is shared: it reports SYSTEM_USER rather than being attributed
    to whichever home happened to be walked first, and an empty home, because inventing one would
    lie about where the file lives.
    """
    for entry in TOOL_DIRECTORIES:
        if entry.startswith("~"):
            for home in homes:
                candidate = os.path.join(home, entry[2:])
                if os.path.isdir(candidate):
                    yield candidate, home, os.path.basename(home)
            continue
        if os.path.isdir(entry):
            yield entry, "", SYSTEM_USER


def list_executables(directory: str) -> Iterator[tuple]:
    """(path, kind) for the executable files directly inside `directory`. Not recursive.

    A tool directory is a flat set of binaries, unlike the nested trees the hidden walk handles -
    `~/.nvm/versions/node/v25.9.0/bin/node` needs depth, `/usr/local/bin` does not.

    Symlinks are **skipped**, not followed, which is what the Go extension does. Following one
    reports the target's signature and version under the link's name, and 15 of the 21 executable
    entries in /usr/local/bin here are symlinks - so following them would have duplicated
    whatever they point at under a second name. It also matters since the hardened read refuses
    symlinks outright: a followed link would land in the table with no version at all.
    """
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return
    for name in entries:
        candidate = os.path.join(directory, name)
        if os.path.islink(candidate):
            continue
        if name.endswith(APP_SUFFIX):
            yield candidate, "app"
            continue
        try:
            info = os.stat(candidate)
        except OSError:
            continue
        if not (stat.S_ISREG(info.st_mode) and info.st_mode & stat.S_IXUSR):
            continue
        if is_macho(candidate):
            yield candidate, "binary"


def read_go_version(path: str) -> tuple:
    """(version, source) from Go build info, or ("", "") for anything that is not a Go binary.

    Build info ONLY. This table enumerates whatever is on disk, so executing what it finds would
    turn a `SELECT` into arbitrary code execution against binaries nobody vetted. `binary_version`
    has an exec fallback and the daemon uses it, but only against a hardcoded list of named tools
    an operator chose - see that module's docstring for the boundary.

    A non-Go binary therefore reports no version, and that is correct rather than incomplete.
    """
    if binary_version is None:
        return "", ""
    version, _module = binary_version.version_from_buildinfo(path)
    return (version, binary_version.SOURCE_BUILDINFO) if version else ("", "")


def describe(
    path: str,
    kind: str,
    directory: str,
    home: str,
    owner: str,
    path_entries: set,
) -> Dict[str, str]:
    try:
        info = os.stat(path)
        size, mtime = str(info.st_size), str(int(info.st_mtime))
    except OSError:
        size, mtime = "0", "0"
    signature = read_signature(path)
    version, source = read_go_version(path)
    return {
        "user": owner,
        "home": home,
        "directory": directory,
        "path": path,
        "name": os.path.basename(path)[: -len(APP_SUFFIX)]
        if kind == "app"
        else os.path.basename(path),
        "kind": kind,
        "size": size,
        "mtime": mtime,
        "version": version,
        "version_source": source,
        "signed": "1" if signature["authority"] else "0",
        "adhoc": signature["adhoc"],
        "team_id": signature["team_id"],
        "signing_id": signature["signing_id"],
        "cdhash": signature["cdhash"],
        "authority": signature["authority"],
        "on_path": "1" if os.path.dirname(path) in path_entries else "0",
    }


def read_signature(path: str) -> Dict[str, str]:
    """codesign output parsed into columns; an unsigned binary yields empty strings, not an error.

    `signed` is derived from having an Authority rather than from the exit code, because an
    ad-hoc signature verifies fine yet has no authority chain - and that distinction is the
    whole reason this column exists.
    """
    empty = {"team_id": "", "signing_id": "", "cdhash": "", "authority": "", "adhoc": "0"}
    try:
        completed = subprocess.run(
            [CODESIGN, "-dvvv", "--verbose=4", path],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=CODESIGN_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return empty
    output = completed.stdout.decode("utf-8", "replace")
    team = TEAM_ID_PATTERN.search(output)
    signing = SIGNING_ID_PATTERN.search(output)
    cdhash = CDHASH_PATTERN.search(output)
    authority = AUTHORITY_PATTERN.search(output)
    return {
        "team_id": team.group(1) if team else "",
        "signing_id": signing.group(1).strip() if signing else "",
        "cdhash": cdhash.group(1) if cdhash else "",
        "authority": authority.group(1).strip() if authority else "",
        "adhoc": "1" if ADHOC_PATTERN.search(output) else "0",
    }


if __name__ == "__main__":
    osquery.start_extension(name="home_toolchains", version="1.0.0")
