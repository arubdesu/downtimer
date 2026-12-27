"""Where each build and tool cache is, asked of the tool only when its binary changes or a week
passes (decision *A build or tool cache is found by asking its tool, at most weekly*).

Go, pip and npm each answer where their cache is: `go env GOCACHE`, `pip cache dir`, `npm config
get cache`. Each answer depends on settings this module cannot read reliably (`GOCACHE`,
`PIP_CACHE_DIR`, `pip.conf`, `.npmrc`), so the tool is asked rather than its default assumed.
Asking runs a binary off the operator's PATH, so it is done only when the binary found first on
that PATH differs from the one last asked (its real path, inode or mtime) or the answer is a
week old, and the answer is kept in `cache-locations.json`. Between asks nothing is executed.

A failed ask leaves that cache's location unknown, with the reason, never a guessed default
(rule 2). A tool not found on the PATH is never asked, and its cache is not looked for.

Bazel and pre-commit are read without running anything, because each tool resolves its own
location from the same files and environment this reads:

  Bazel       `startup --output_user_root=<dir>` in `/etc/bazel.bazelrc` or `~/.bazelrc`, else
              `/private/var/tmp/_bazel_<user>`. Running `bazel info` would start a server, and
              only inside a workspace.
  pre-commit  `PRE_COMMIT_HOME`, else `$XDG_CACHE_HOME/pre-commit`, else `~/.cache/pre-commit`,
              as pre-commit's `store._get_default_directory` reads them.

The environment read is the daemon's own. Under launchd that has none of a shell's exports, so
a `PRE_COMMIT_HOME` or `GOCACHE` set only in `~/.zshrc` is not seen, by this or by the ask.

Temporary, by the operator's decision (2026-12-18): retired once the supply-chain tables and the
file-walking cache reads ship, so no binary that may be untrusted is run for this at all.
"""

import getpass
import os
import shlex
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple, TypedDict

import artifacts
import dtcommon

LOCATIONS_NAME = "cache-locations.json"
LOCATIONS_SCHEMA = 1
# An answer is asked again after this long even when the binary is the same one.
ASK_MAX_AGE_SECONDS = 7 * 24 * 3600
ASK_TIMEOUT_SECONDS = 20
# The tools asked, the names each is looked up by on the PATH in order, and the question.
ASKED_TOOLS: Dict[str, Tuple[Tuple[str, ...], Tuple[str, ...]]] = {
    "go": (("go",), ("env", "GOCACHE")),
    "pip": (("pip3", "pip"), ("cache", "dir")),
    "npm": (("npm",), ("config", "get", "cache")),
}
# Never asked from here: Apple's `/usr/bin/pip3` is an xcode-select shim, and on a Mac without the
# Command Line Tools running it opens their installer. Tested on the directory a binary really
# lives in too, so a link elsewhere on the PATH to the shim is not asked either.
SKIPPED_DIRECTORIES = ("/usr/bin",)
# Pointed elsewhere by tests/host_guard.py, so a test never reads the developer's own caches.
HOME: str = os.path.expanduser("~")
BAZEL_DEFAULT_PARENT: str = "/private/var/tmp"
BAZEL_RC_FILES: Tuple[str, ...] = ("/etc/bazel.bazelrc", "~/.bazelrc")
ENVIRONMENT: Mapping[str, str] = os.environ

Runner = Callable[..., Tuple[int, str, str]]


class Location(TypedDict):
    """Where one tool's cache is, or why that is unknown."""

    tool: str
    # The binary asked, "" when none was found or the tool is never asked.
    binary: str
    # [real path, inode, mtime in ns] of `binary` when it was asked.
    identity: List[Any]
    asked_epoch: int
    # An absolute path, or "" when unknown.
    location: str
    # Why `location` is "", else "".
    error: str
    # Whether this build asked the tool; never stored.
    asked_now: bool


def locations(
    support_dir: str,
    search_path: Sequence[str],
    runner: Runner = dtcommon.run,
    now: Optional[float] = None,
    ask: bool = True,
    ask_tools: Optional[Set[str]] = None,
) -> Dict[str, Location]:
    """Every cache's location: Bazel and pre-commit read, the asked tools from the artifact or
    asked again. `ask` False never executes anything, for a re-check; `ask_tools` limits the
    asking to those tools, the rest keeping their last answer."""
    stamp = time.time() if now is None else now
    stored = stored_locations(support_dir)
    found: Dict[str, Location] = {
        "bazel": bazel_location(),
        "precommit": precommit_location(),
    }
    changed = False
    for tool in ASKED_TOOLS:
        prior = stored.get(tool)
        if not ask or (ask_tools is not None and tool not in ask_tools):
            found[tool] = prior or unknown(tool, "", "not asked yet: the next third-party run asks")
            continue
        found[tool] = asked_location(tool, search_path, prior, runner, stamp)
        changed = changed or found[tool]["asked_now"] or prior is None
    if changed and support_dir:
        # A dict comprehension of the asked tools' records, without the per-build flag.
        records = {
            tool: {key: value for key, value in found[tool].items() if key != "asked_now"}
            for tool in ASKED_TOOLS
        }
        artifacts.publish_or_log(
            os.path.join(support_dir, LOCATIONS_NAME),
            LOCATIONS_SCHEMA,
            {"tools": records},
            "cache locations not published",
        )
    return found


def stored_locations(support_dir: str) -> Dict[str, Location]:
    """The asked tools' last answers, or none when the artifact is absent or another schema."""
    if not support_dir:
        return {}
    document, _ = artifacts.load(os.path.join(support_dir, LOCATIONS_NAME), LOCATIONS_SCHEMA)
    tools = document.get("tools")
    if not isinstance(tools, dict):
        return {}
    stored: Dict[str, Location] = {}
    for tool, record in tools.items():
        if tool in ASKED_TOOLS and isinstance(record, dict):
            stored[tool] = {
                "tool": tool,
                "binary": str(record.get("binary") or ""),
                "identity": list(record.get("identity") or []),
                "asked_epoch": int(record.get("asked_epoch") or 0),
                "location": str(record.get("location") or ""),
                "error": str(record.get("error") or ""),
                "asked_now": False,
            }
    return stored


def asked_location(
    tool: str,
    search_path: Sequence[str],
    prior: Optional[Location],
    runner: Runner,
    now: float,
) -> Location:
    """The prior answer while the binary and the week hold, else a fresh ask."""
    names, question = ASKED_TOOLS[tool]
    binary = first_on_path(names, search_path)
    if not binary:
        where = "the search path was not read" if not search_path else "not on the search path"
        return unknown(tool, "", "{}: {}".format(" or ".join(names), where))
    identity = binary_identity(binary)
    if (
        prior is not None
        and identity
        and prior["binary"] == binary
        and prior["identity"] == identity
        and 0 <= now - prior["asked_epoch"] < ASK_MAX_AGE_SECONDS
    ):
        return prior
    code, stdout, stderr = runner([binary] + list(question), ASK_TIMEOUT_SECONDS)
    answer = stdout.strip().splitlines()[-1].strip() if stdout.strip() else ""
    asked: Location = {
        "tool": tool,
        "binary": binary,
        "identity": identity,
        "asked_epoch": int(now),
        "location": "",
        "error": "",
        "asked_now": True,
    }
    command = shlex.join([binary] + list(question))
    if code != 0:
        asked["error"] = "`{}` exited {}: {}".format(
            command, code, (stderr or stdout).strip()[:160] or "no output"
        )
    elif not os.path.isabs(answer):
        asked["error"] = "`{}` answered {!r}, not a path".format(command, answer[:160])
    else:
        asked["location"] = answer
    dtcommon.log("cache locations: asked {}: {}".format(tool, asked["location"] or asked["error"]))
    return asked


def unknown(tool: str, binary: str, error: str) -> Location:
    return {
        "tool": tool,
        "binary": binary,
        "identity": [],
        "asked_epoch": 0,
        "location": "",
        "error": error,
        "asked_now": False,
    }


def first_on_path(names: Sequence[str], search_path: Sequence[str]) -> str:
    """The first executable named any of `names`, directory by directory as a shell finds it."""
    for directory in search_path:
        if directory.rstrip("/") in SKIPPED_DIRECTORIES:
            continue
        for name in names:
            candidate = os.path.join(directory, name)
            if os.path.dirname(os.path.realpath(candidate)) in SKIPPED_DIRECTORIES:
                continue
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    return ""


def binary_identity(binary: str) -> List[Any]:
    """[real path, inode, mtime in ns] of what `binary` resolves to, or [] when it does not stat.

    The real path because a manager's symlink (`/opt/homebrew/bin/go`) stays put while what it
    points at moves to the new version's directory."""
    real = os.path.realpath(binary)
    try:
        status = os.stat(real)
    except OSError:
        return []
    return [real, status.st_ino, status.st_mtime_ns]


def bazel_location() -> Location:
    """Bazel's output user root, from its rc files' `startup --output_user_root`, else default."""
    configured = ""
    for rc_file in BAZEL_RC_FILES:
        path = rc_file.replace("~", HOME, 1) if rc_file.startswith("~") else rc_file
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                lines = handle.read().splitlines()
        except OSError:
            continue
        # The last setting wins, as Bazel reads rc files in this order and options in order.
        configured = output_user_root(lines) or configured
    if configured:
        root = configured.replace("~", HOME, 1) if configured.startswith("~") else configured
    else:
        root = os.path.join(BAZEL_DEFAULT_PARENT, "_bazel_" + account_name())
    return {
        "tool": "bazel",
        "binary": "",
        "identity": [],
        "asked_epoch": 0,
        "location": root,
        "error": "",
        "asked_now": False,
    }


def output_user_root(lines: Sequence[str]) -> str:
    """The last `startup … --output_user_root=<dir>` (or `--output_user_root <dir>`) in an rc file's
    lines, or "". `startup:<config>` lines apply only with that config, so they are not read."""
    found = ""
    for line in lines:
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not words or words[0] != "startup":
            continue
        for index, word in enumerate(words[1:], start=1):
            if word.startswith("--output_user_root="):
                found = word.split("=", 1)[1]
            elif word == "--output_user_root" and index + 1 < len(words):
                found = words[index + 1]
    return found


def account_name() -> str:
    """The login name Bazel puts in its default root, `_bazel_$USER`."""
    return str(ENVIRONMENT.get("USER") or getpass.getuser())


def precommit_location() -> Location:
    """pre-commit's store, as pre-commit itself resolves it from the environment."""
    configured = str(ENVIRONMENT.get("PRE_COMMIT_HOME") or "")
    if not configured:
        xdg = str(ENVIRONMENT.get("XDG_CACHE_HOME") or "") or os.path.join(HOME, ".cache")
        configured = os.path.join(xdg, "pre-commit")
    return {
        "tool": "precommit",
        "binary": "",
        "identity": [],
        "asked_epoch": 0,
        "location": os.path.expanduser(configured),
        "error": "",
        "asked_now": False,
    }
