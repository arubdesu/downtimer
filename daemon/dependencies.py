"""Explicit manifest of everything downtimer needs that macOS does not ship.

Nothing here is discovered by guessing at $PATH. Each dependency names one secure default
path, the signing authority it must satisfy, and the preference key that overrides the path,
so a deployment can relocate a tool without anybody editing signed code.

Two deliberate gaps, called out rather than papered over:
  * autopkg installs as an unsigned Python script (its *installer* was signed, the script is
    not), so it gets a version check and no signature pin.
  * the macadmins osquery extension exposes no version flag, so it gets existence plus a
    signature pin and no version check.
"""

import argparse
import contextlib
import json
import os
import re
import stat
import sys
import time
import uuid
from typing import Any, Dict, FrozenSet, List, Optional, Tuple, TypedDict

import artifacts
import child_usage
import dtcommon
import dtconfig
import nvm_mirror

# Team IDs, verified from the shipping binaries rather than transcribed from documentation.
MAC_ADMINS_TEAM_ID = "T4SK8ZXCXG"  # Mac Admins Open Source: managed_python3, osquery extension
OSQUERY_TEAM_ID = "3522FA9PXF"  # OSQUERY A Series of LF Projects, LLC
# The team ID is quoted because codesign's requirement language treats a leading digit as
# the start of a number; osquery's 3522FA9PXF is a syntax error unquoted.
DEVELOPER_ID_REQUIREMENT = 'anchor apple generic and certificate leaf[subject.OU] = "{}"'
APPLE_PLATFORM_REQUIREMENT = "anchor apple"
# Apple's git itself, wherever it was copied to, or the /usr/bin shim that runs it. `anchor
# apple` alone accepts any platform binary - `GitPath` set to /bin/zsh passed it - so the two
# identifiers are named. Measured: the shim (`com.apple.dt.xcode_select.tool-shim-public`),
# Xcode's git and a CLT git repackaged under /opt pass; /bin/zsh and a shell wrapper do not.
GIT_REQUIREMENT = (
    'anchor apple and (identifier "com.apple.git" or '
    'identifier "com.apple.dt.xcode_select.tool-shim-public")'
)
# Apple's git from the Command Line Tools: git's preferred path, and the setup bar's fifth
# milestone (`ToolProbe.commandLineToolsGit`). Root-owned, signed `com.apple.git`, updated in
# place by `softwareupdate`, and never the xcrun shim, so a call costs half what the shim's does.
COMMAND_LINE_TOOLS_GIT = "/Library/Developer/CommandLineTools/usr/bin/git"
# The /usr/bin tools that run the developer directory's copy, and where `xcode-select -s` records
# that directory; DEVELOPER_DIR outranks it, as it does for the shim. python3 for a script whose
# `#!` names it: a switch of the developer directory changes the Python it runs.
XCODE_SHIMS = ("/usr/bin/git", "/usr/bin/python3")
XCODE_SELECT_LINK = "/var/db/xcode_select_link"
# Files beside a tool's real path that are part of what runs, by the dependency's name, not the
# file's, so a launcher installed under another name (`autopkg-stable`) is covered: autopkg's
# version comes from `autopkglib/version.plist`, which an upgrade rewrites with the library.
# The one interpreter a `#!` script may keep a verdict under (`file_fingerprint`): Python, by the
# real file's name, which autopkg's `/usr/local/autopkg/python` resolves to (the framework's
# `Python`). Any other runs a wrapper the fingerprint cannot follow: a denylist of shell names
# missed a perl exec wrapper, `arch -arm64 /bin/sh`, and a link to /bin/sh named otherwise.
PYTHON_INTERPRETER = re.compile(r"python[0-9.]*", re.IGNORECASE)
COMPANION_FILES: Dict[str, Tuple[str, ...]] = {"autopkg": ("autopkglib/version.plist",)}
CODESIGN = "/usr/bin/codesign"
VERSION_PATTERN = re.compile(r"(\d+(?:\.\d+)+)")
MANIFEST_FILENAME = "dependencies.json"
MANIFEST_SCHEMA = 1
# Accepted verdicts kept between runs, each with the file it was taken of (`fingerprint`), so a
# publish with every tool unchanged runs no codesign and no version flag (`measure_all`).
VERDICT_CACHE_FILENAME = "dependency-verdicts.json"
# 3: refusals are kept too (`"accepted": false`), so an older acceptance cannot replace one. An
# older daemon reading them as acceptances is why the schema moved.
VERDICT_CACHE_SCHEMA = 3
# A kept verdict is taken again past this age even when its file is unchanged: an install that
# leaves the binary's inode and mtime as they were, or a signing certificate revoked since.
VERDICT_MAX_AGE_SECONDS = 24 * 60 * 60
# How usage and munki's report say osqueryi stopped them, so light 3 can name what it lost.
OSQUERYI_UNUSABLE = "osqueryi unusable: "
# `--publish` exits, in the order they can happen.
EXIT_BAD_CONFIG = 1
EXIT_LOCK_NOT_TAKEN = 2
EXIT_MANIFEST_NOT_WRITTEN = 3
# (accepted, detail, version read). The version is "" whenever the binary was not executed:
# missing, refused by its signature pin, or a tool with no version flag.
Verdict = Tuple[bool, str, str]


class Dependency(TypedDict):
    """One non-macOS tool: where it lives, who must have signed it, how to override that."""

    name: str
    default_path: str
    # Taken over `default_path` whenever a file exists there and no preference names a path:
    # a fixed path, checked for existence and never resolved, so nothing resolved is saved. ""
    # for a tool with one default.
    preferred_path: str
    preference_key: str
    minimum_version: str
    version_argv: List[str]
    codesign_requirement: str
    provider: str
    required_by: str
    notes: str


# In setup's order (`SetupProgress.Milestone`): the interpreter the daemon runs under, AutoPkg,
# git, whose Command Line Tools AutoPkg's `repo-add` needs, then osquery and the macadmins
# extension, which AutoPkg installs.
DEPENDENCIES: Tuple[Dependency, ...] = (
    {
        "name": "managed_python3",
        "default_path": "/usr/local/bin/managed_python3",
        "preferred_path": "",
        "preference_key": "PythonPath",
        "minimum_version": "3.14.5",
        "version_argv": ["-V"],
        "codesign_requirement": DEVELOPER_ID_REQUIREMENT.format(MAC_ADMINS_TEAM_ID),
        "provider": "MacAdmins Open Source (macadmins/python)",
        "required_by": "the daemon itself",
        "notes": "Independently signed interpreter; the secure default this daemon runs under.",
    },
    {
        "name": "autopkg",
        "default_path": "/usr/local/bin/autopkg",
        "preferred_path": "",
        "preference_key": "AutopkgPath",
        "minimum_version": "3.0.0",
        "version_argv": ["version"],
        "codesign_requirement": "",
        "provider": "autopkg/autopkg",
        "required_by": "thirdparty",
        "notes": (
            "Unsigned script, so version only. The floor is 3.0.0, which upstream has so far "
            "tagged only as the v3.0.0RC4 prerelease - deliberately: the newest non-prerelease "
            "tag is v2.9.0 from February, and we would rather have the intervening fixes than "
            "the word 'stable'. Note the RC reports itself as plain 3.0.0, so this check cannot "
            "tell RC4 from a future final 3.0.0; `autopkg version` is not a build identifier."
        ),
    },
    {
        "name": "git",
        "default_path": "/usr/bin/git",
        "preferred_path": COMMAND_LINE_TOOLS_GIT,
        "preference_key": "GitPath",
        "minimum_version": "2.30.0",
        "version_argv": ["--version"],
        "codesign_requirement": GIT_REQUIREMENT,
        "provider": "Apple Command Line Tools",
        "required_by": "git",
        "notes": (
            "Apple's own git: the Command Line Tools' copy when it exists, which root owns and "
            "softwareupdate updates in place, else the /usr/bin shim, which prompts to install "
            "the tools if absent and costs about as much again as the git it runs. `GitPath` can "
            "name another copy of Apple's git, never a wrapper script."
        ),
    },
    {
        "name": "osqueryi",
        "default_path": "/usr/local/bin/osqueryi",
        "preferred_path": "",
        "preference_key": "OsqueryiPath",
        "minimum_version": "5.0.0",
        "version_argv": ["--version"],
        "codesign_requirement": DEVELOPER_ID_REQUIREMENT.format(OSQUERY_TEAM_ID),
        "provider": "osquery (Linux Foundation)",
        "required_by": "apple",
        "notes": "Host for the macadmins extension's sofa tables.",
    },
    {
        "name": "macadmins_extension",
        "default_path": "/opt/osquery-extensions/macadmins_extension.ext",
        "preferred_path": "",
        "preference_key": "MacadminsExtensionPath",
        "minimum_version": "",
        "version_argv": [],
        "codesign_requirement": DEVELOPER_ID_REQUIREMENT.format(MAC_ADMINS_TEAM_ID),
        "provider": "MacAdmins Open Source (macadmins/osquery-extension)",
        "required_by": "apple",
        "notes": "No version flag exists; existence and signature are the only checks.",
    },
)
DEPENDENCIES_BY_NAME: Dict[str, Dependency] = {item["name"]: item for item in DEPENDENCIES}


class Coverage(TypedDict):
    """What a light does not check without one tool: stable keys, and the words for them."""

    unseen: List[str]
    unseen_text: str


# Every (light, tool) pair a light reads, required or not. Light 3 reads osqueryi without
# requiring it: usage, munki's report and the out-of-scope sweep go through it, and losing it
# has never failed light 3. The macadmins extension is absent for light 3 on purpose: a bare
# osqueryi registers `mdls`, `apps`, `plist` and `processes` (measured 2026-12-12), so without the
# extension light 3 loses a shared session and nothing it reads.
COVERAGE: Dict[Tuple[str, str], Coverage] = {
    ("apple", "osqueryi"): {
        "unseen": ["sofa_release", "sofa_unpatched_cves", "sofa_beta_track"],
        "unseen_text": "SOFA's release, CVE and beta data for this macOS",
    },
    ("apple", "macadmins_extension"): {
        "unseen": ["sofa_release", "sofa_unpatched_cves", "sofa_beta_track"],
        "unseen_text": "SOFA's release, CVE and beta data for this macOS",
    },
    ("thirdparty", "autopkg"): {
        "unseen": [
            "recipe_checks",
            "recipe_setup",
            "cli_tool_upstream",
            "package_upstream",
            "download_recipe_offers",
            "rosetta_recipe_fixes",
        ],
        "unseen_text": "apps, CLI tools and packages against their AutoPkg recipes",
    },
    ("thirdparty", "osqueryi"): {
        "unseen": ["app_usage", "munki_managed", "out_of_scope_apps"],
        "unseen_text": "app usage, munki's managed list and apps outside app_dirs",
    },
}


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description="downtimer dependency preflight")
    # `--verify <name> <path>`: 0 when the candidate would be accepted, 1 when not, and the
    # reason on stdout either way. Exists for the Settings window, and useful by hand.
    parser.add_argument("--verify", nargs="*", metavar="NAME PATH")
    # `--verify-mirror`: the nvm mirror on stdin, never argv, where a process listing shows its
    # token. 0 and "verified: newest ..." when its index answers for this Mac, 1 and the reason
    # otherwise, redacted either way. The Settings window writes NvmNodejsOrgMirror only after 0.
    parser.add_argument("--verify-mirror", action="store_true", help="check an nvm mirror")
    parser.add_argument("--json", action="store_true", help="print the manifest for defaults")
    # The Settings window's re-run after it saves a path: the configured tools, published.
    parser.add_argument("--publish", action="store_true", help="write dependencies.json")
    parser.add_argument("--config", default="", help="config JSON path (with --publish)")
    parser.add_argument("--status", default="", help="status.json path (with --publish)")
    arguments = parser.parse_args(argv)
    if arguments.verify is not None:
        wanted = list(arguments.verify) + ["", ""]
        accepted, why = verify_candidate(wanted[0], wanted[1])
        print(why)
        return 0 if accepted else 1
    if arguments.verify_mirror:
        accepted, why = nvm_mirror.verify(sys.stdin.read().strip())
        print(why)
        return 0 if accepted else 1
    if arguments.json:
        print(json.dumps(manifest_report({}), indent=2, sort_keys=True))
        return 0
    if arguments.publish:
        # The layered loader the daemon uses, so the tools measured are the ones it would run.
        config_path = arguments.config or dtconfig.DEFAULT_CONFIG_PATH
        config_loaded = time.time()
        config, config_error = dtconfig.load_config(config_path)
        if config_error:
            dtcommon.log("FATAL config: " + config_error)
            return EXIT_BAD_CONFIG
        status_path = os.path.expanduser(arguments.status or str(config["status_path"]))
        verdicts = measure_all(config, os.path.dirname(status_path), status_path)
        # Under the lock the daemon publishes in, so a light finishing mid-write cannot put
        # back the manifest from before the path was saved.
        # Refused rather than published unlocked: the window reads a non-zero exit as nothing
        # written, which is true, where an unlocked write could be undone without a trace.
        with artifacts.state_lock(status_path) as lock_error:
            if lock_error:
                dtcommon.log("FATAL state lock not taken, manifest not published: " + lock_error)
                return EXIT_LOCK_NOT_TAKEN
            publish_error = publish_manifest(status_path, config, verdicts, config_loaded)
        if publish_error:
            dtcommon.log("dependency manifest not published: " + publish_error)
            return EXIT_MANIFEST_NOT_WRITTEN
        return 0
    dtcommon.log("dependency preflight")
    for entry in DEPENDENCIES:
        entry_ok, entry_detail = verify_dependency(entry["name"], {})
        dtcommon.log("  [{}] {}".format("ok" if entry_ok else "FAIL", entry_detail))
    return 0


def resolve_path(name: str, config: Dict[str, Any]) -> str:
    """Preference-supplied path if present, else the tool's default on this Mac."""
    override = config.get("tool_paths", {}).get(name, "")
    return os.path.expanduser(str(override)) if override else default_path(name)


def default_path(name: str) -> str:
    """The preferred path when a file exists there, else the declared default. Nothing is run."""
    dependency = DEPENDENCIES_BY_NAME[name]
    preferred = dependency["preferred_path"]
    return preferred if preferred and os.path.exists(preferred) else dependency["default_path"]


# A light's own fresh refusal of a file that is there (`verify_for_light`), with that file's
# fingerprint and when its probe started, taken by the next `measure_all` in this process in
# place of a kept acceptance of the same file, which it also evicts.
_fresh_refusals: Dict[str, Tuple[Verdict, List[Any], float]] = {}


def verify_dependency(name: str, config: Dict[str, Any]) -> Tuple[bool, str]:
    """(ok, human detail). Signature and version are both enforced where they exist."""
    ok, detail, _ = measure_dependency(name, config)
    return ok, detail


def measure_all(
    config: Dict[str, Any], support_dir: str = "", status_path: str = ""
) -> Dict[str, Verdict]:
    """The verdict of every dependency a light that is on reads, for callers that hand it to
    several readers. A tool only a light switched off reads is not run: `/usr/bin/git` with the
    Git light off is the shim that offers to install the Command Line Tools when they are
    absent. Such a tool is absent from the result, so Settings shows it NOT CHECKED, and its kept
    verdict stays on disk for when the light is on again.

    With `support_dir`, an accepted verdict is kept in `VERDICT_CACHE_FILENAME` and reused while
    the file at the tool's path has the same `file_fingerprint` and the
    verdict is younger than `VERDICT_MAX_AGE_SECONDS`, so a publish with nothing changed runs no
    codesign and no version flag. A refusal is kept too, with its probe's start, but never reused:
    the next pass measures the tool again, and an acceptance whose probe started earlier cannot
    replace it (`keep_verdicts`). A light's own refusal of the same file since the last call
    (`verify_for_light`) is taken in place of a kept acceptance, and evicts it.
    """
    off = dtconfig.lights_off(config)
    kept = read_kept_verdicts(support_dir) if support_dir else {}
    now = time.time()
    verdicts: Dict[str, Verdict] = {}
    # This pass's entries, acceptances and refusals; every other tool, a reused verdict's and one
    # measured with nothing to keep included, keeps whatever the file has.
    to_keep: List[Dict[str, Any]] = []
    for dependency in DEPENDENCIES:
        name = dependency["name"]
        if dependency["required_by"] in off:
            continue
        path = resolve_path(name, config)
        fingerprint = file_fingerprint(path, name)
        refused = _fresh_refusals.pop(name, None)
        if refused is not None and fingerprint and refused[1] == fingerprint:
            # Decided, and so evicted from the kept verdicts: the light's own measurement of this
            # same file is newer than any kept acceptance.
            verdicts[name] = refused[0]
            to_keep.append(refusal_entry(name, path, fingerprint, refused[2]))
            continue
        reused = kept_verdict(kept.get(name), dependency, path, fingerprint, now)
        if reused is not None:
            # Not written back: the entry is on disk already, and another pass may have kept a
            # newer one since this read it, which writing the copy read here would replace.
            verdicts[name] = reused[0]
            continue
        # The path fingerprinted, not one resolved again: a preferred file appearing meanwhile
        # had its verdict kept under the fallback's fingerprint.
        # When this probe started, which orders it against another pass's probe of the tool
        # (`keep_verdicts`).
        probe_started = time.time()
        verdict = measure_dependency(name, config, path)
        verdicts[name] = verdict
        # An acceptance of a file that changed during the probe, or of one with no fingerprint,
        # has no entry, and deletes none: a refusal another pass kept meanwhile stays.
        if not verdict[0]:
            # Kept as a refusal, never reused, so an acceptance whose probe started earlier,
            # written after this, cannot stand in for it.
            to_keep.append(refusal_entry(name, path, fingerprint, probe_started))
        # Kept only when the file is the same after the measurement as before it, so the kept
        # verdict is of the file that was measured, not one swapped in between.
        elif fingerprint and file_fingerprint(path, name) == fingerprint:
            to_keep.append(
                {
                    "name": name,
                    "accepted": True,
                    "path": path,
                    "fingerprint": fingerprint,
                    "requirement": dependency["codesign_requirement"],
                    "minimum_version": dependency["minimum_version"],
                    "detail": verdict[1],
                    "version": verdict[2],
                    "measured_epoch": probe_started,
                }
            )
    # Only when this pass has an entry: with every verdict reused there is nothing to merge, and
    # the merge took the state lock's exclusive hold and read the file again on every publish.
    if support_dir and to_keep:
        error = keep_verdicts(support_dir, status_path, to_keep)
        if error:
            # The next pass measures every tool again: slower, never wrong.
            dtcommon.log("dependency verdicts not kept: " + error)
    return verdicts


def keep_verdicts(support_dir: str, status_path: str, to_keep: List[Dict[str, Any]]) -> str:
    """Merge this pass's entries into `VERDICT_CACHE_FILENAME` and write it when it changed.

    Read and written under the state lock (when `status_path` names it), because two lights
    measure at once: one with the Git light off decides nothing about git, and replacing the file
    with its own list dropped the verdict the other had just kept. A tool with an entry in
    `to_keep`, an acceptance or a refusal, takes it unless the file's entry for it is of a probe
    that started later (`newer_entry`): last writer wins let an acceptance whose probe started
    before another pass's refusal of the same file replace that refusal, and the next publish
    reused it without a probe. Every other tool keeps the file's entry: a tool decided with
    nothing to keep deleted it, a newer refusal included. Returns an error."""
    with artifacts.state_lock(status_path) if status_path else contextlib.nullcontext("") as lock:
        if lock:
            return lock
        on_disk = read_verdict_entries(support_dir)
        # The entries on disk, then this pass's, each unless the file's is of a later probe.
        merged = dict(on_disk)
        for entry in to_keep:
            name = str(entry["name"])
            merged[name] = newer_entry(on_disk.get(name), entry)
        ordered = [merged[name] for name in sorted(merged)]
        if ordered == [on_disk[name] for name in sorted(on_disk)]:
            return ""
        return artifacts.publish(
            os.path.join(support_dir, VERDICT_CACHE_FILENAME),
            VERDICT_CACHE_SCHEMA,
            {"verdicts": ordered},
        )


def file_fingerprint(path: str, name: str = "", seen: FrozenSet[str] = frozenset()) -> List[Any]:
    """[real path, device, inode, size, mode, mtime in ns, ctime in ns] of what `path` resolves
    to; [] when it does not stat, which keeps nothing. With the ctime, a rewrite in place that
    restores the size and mtime, or a changed mode, is a new file: the kernel sets the ctime on
    every write and chmod, and nothing can set it back.

    For a shim (`XCODE_SHIMS`), the git it dispatches to is fingerprinted with it, since an
    update of the Command Line Tools or `xcode-select -s` changes that git and not the shim;
    [] when where it dispatches does not read. `name` is the dependency's, which picks its
    companion files (`COMPANION_FILES`); without one, the real path's file name does. A script's
    `#!` interpreter is fingerprinted with it (`shebang_interpreter`), and one that is not known
    here gives [].

    `seen` is the real paths this fingerprint is already inside: a file met again (a script
    naming itself or another that names it as its interpreter, or a developer dir's git that is a
    script run by the shim) gives [], keeping nothing; followed again, it recursed until
    RecursionError and ended the publish before its first status write."""
    try:
        real = os.path.realpath(path)
        status = os.stat(real)
    except (OSError, ValueError):
        # ValueError for a NUL in the path, which a preference read from JSON can hold: raised,
        # it ended the publish before its first status write.
        return []
    if real in seen:
        return []
    seen = seen | {real}
    fingerprint: List[Any] = [
        real,
        status.st_dev,
        status.st_ino,
        status.st_size,
        status.st_mode,
        status.st_mtime_ns,
        status.st_ctime_ns,
    ]
    for companion in COMPANION_FILES.get(name or os.path.basename(real), ()):
        # Beside the real script, so an upgrade that rewrites only the library is seen.
        fingerprint.append(
            file_fingerprint(os.path.join(os.path.dirname(real), companion), "", seen)
        )
    interpreter = shebang_interpreter(real)
    if interpreter is not None:
        # A script runs on its `#!` interpreter (autopkg's `/usr/local/autopkg/python`), so
        # that file is part of what was measured: removed or replaced, a kept acceptance
        # stood while a fresh run failed. One that does not read keeps nothing.
        ran_by = file_fingerprint(interpreter, "", seen) if interpreter else []
        if not ran_by or not PYTHON_INTERPRETER.fullmatch(os.path.basename(ran_by[0])):
            # Anything but Python can be a wrapper that runs whatever its body names, which no
            # fingerprint here covers: its target downgraded, the kept acceptance of the
            # unchanged wrapper stood. A Python script that execs another file has that gap too.
            return []
        fingerprint.append(ran_by)
    if real in XCODE_SHIMS:
        developer_dir = os.environ.get("DEVELOPER_DIR", "")
        if not developer_dir:
            try:
                developer_dir = os.readlink(XCODE_SELECT_LINK)
            except OSError:
                return []
        if developer_dir.endswith(".app"):
            # `DEVELOPER_DIR` may name Xcode itself, as `xcode-select -s` accepts.
            developer_dir = os.path.join(developer_dir, "Contents", "Developer")
        target = os.path.join(developer_dir, "usr", "bin", os.path.basename(real))
        if os.path.realpath(target) in XCODE_SHIMS:
            # A developer dir whose git links back to a shim: fingerprinted, it recursed until
            # RecursionError, before the first status write. Nothing is kept for it.
            return []
        dispatched = file_fingerprint(target, "", seen)
        return fingerprint + dispatched if dispatched else []
    return fingerprint


def shebang_interpreter(path: str) -> Optional[str]:
    """The absolute interpreter a `#!` line names; None for a file without one (a binary), ""
    when it is not known here: `/usr/bin/env`, which looks it up on PATH when the script runs,
    a relative path, or a file that does not read or is not a regular file."""
    try:
        # Without blocking, and only a regular file: opened plainly, a named pipe with no writer
        # at a configured tool path blocked the publish for ever.
        descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except (OSError, ValueError):
        return ""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return ""
        head = os.read(descriptor, 512)
    except OSError:
        return ""
    finally:
        os.close(descriptor)
    if not head.startswith(b"#!"):
        return None
    words = head[2:].split(b"\n", 1)[0].decode("utf-8", "replace").split()
    if not words or not words[0].startswith("/") or os.path.basename(words[0]) == "env":
        return ""
    return words[0]


def refusal_entry(name: str, path: str, fingerprint: List[Any], started: float) -> Dict[str, Any]:
    """A kept refusal: never reused (`read_kept_verdicts` leaves it out), kept so that an
    acceptance whose probe started earlier cannot replace it (`newer_entry`)."""
    return {
        "name": name,
        "accepted": False,
        "path": path,
        "fingerprint": fingerprint,
        "measured_epoch": started,
    }


def newer_entry(on_disk: Optional[Dict[str, Any]], candidate: Dict[str, Any]) -> Dict[str, Any]:
    """Of the file's entry for a tool and this pass's, the one whose probe started later; the
    file's when they started together and it is a refusal, since a refusal is the safe way round.
    An entry with no usable start, or one in the future, is older than any."""

    now = time.time()

    def started(entry: Dict[str, Any]) -> float:
        # A start in the future (kept while the clock ran ahead) is of unknown order: put
        # first, it outranked every later probe once the clock was corrected.
        stamp = entry.get("measured_epoch")
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool) and stamp <= now:
            return float(stamp)
        return float("-inf")

    if on_disk is None:
        return candidate
    if started(on_disk) > started(candidate):
        return on_disk
    if started(on_disk) == started(candidate) and on_disk.get("accepted") is False:
        return on_disk
    return candidate


def read_verdict_entries(support_dir: str) -> Dict[str, Dict[str, Any]]:
    """Every kept entry by tool name, refusals included; empty when the cache is absent or does
    not read."""
    path = os.path.join(support_dir, VERDICT_CACHE_FILENAME)
    entries, _ = artifacts.rows_if_written(path, VERDICT_CACHE_SCHEMA, "verdicts")
    # A dict comprehension: each entry that names a tool, by that name.
    return {str(entry.get("name")): entry for entry in entries if entry.get("name")}


def read_kept_verdicts(support_dir: str) -> Dict[str, Dict[str, Any]]:
    """Each kept acceptance by tool name, the verdicts a pass may reuse; empty when the cache is
    absent or does not read. A kept refusal is never one."""
    # A dict comprehension: the entries kept as accepted.
    return {
        name: entry
        for name, entry in read_verdict_entries(support_dir).items()
        if entry.get("accepted") is True
    }


def kept_verdict(
    entry: Optional[Dict[str, Any]],
    dependency: Dependency,
    path: str,
    fingerprint: List[Any],
    now: float,
) -> Optional[Tuple[Verdict, Dict[str, Any]]]:
    """(the kept verdict, its entry) when `entry` was taken of this same file against the pin and
    floor this code enforces, and is young enough; else None, and the tool is measured again."""
    if entry is None or not fingerprint:
        return None
    measured_epoch = entry.get("measured_epoch")
    if not isinstance(measured_epoch, (int, float)) or not 0 <= now - measured_epoch < (
        VERDICT_MAX_AGE_SECONDS
    ):
        return None
    same = (
        entry.get("path") == path
        and entry.get("fingerprint") == fingerprint
        and entry.get("requirement") == dependency["codesign_requirement"]
        and entry.get("minimum_version") == dependency["minimum_version"]
    )
    if not same:
        return None
    return (True, str(entry.get("detail", "")), str(entry.get("version", ""))), entry


def measure_dependency(name: str, config: Dict[str, Any], path: str = "") -> Verdict:
    """(ok, human detail, version read) of the file at `path`, or at the tool's resolved path.
    The signature pin is evaluated before anything runs: a binary that fails it is never
    executed, not even for its version.
    """
    dependency = DEPENDENCIES_BY_NAME[name]
    path = path or resolve_path(name, config)
    if not os.path.exists(path):
        return False, "{}: missing at {} (from {})".format(name, path, dependency["provider"]), ""

    notes: List[str] = []
    requirement = dependency["codesign_requirement"]
    if requirement:
        signature_ok, signature_detail = verify_signature(path, requirement)
        if not signature_ok:
            return False, "{}: {}".format(name, signature_detail), ""
        notes.append(signature_detail)
    else:
        notes.append("unsigned by design")

    minimum = dependency["minimum_version"]
    found = ""
    if minimum:
        found = read_version(path, dependency["version_argv"])
        if not found:
            return False, "{}: could not read version at {}".format(name, path), ""
        notes.append("version {}".format(found))
        if dtcommon.version_is_below(found, minimum):
            below = "{}: version {} is below the required {}".format(name, found, minimum)
            return False, below, found
    return True, "{}: {} ({})".format(name, path, ", ".join(notes)), found


def verify_signature(path: str, requirement: str) -> Tuple[bool, str]:
    """codesign's own requirement language, so the pin is evaluated by the OS, not by parsing."""
    code, _, stderr = dtcommon.run(
        [CODESIGN, "--verify", "--strict", "-R=" + requirement, path], timeout=60
    )
    if code != 0:
        return False, "signature check failed: {}".format(stderr.strip()[:160] or "unsatisfied")
    return True, "signature pinned"


def read_version(path: str, version_argv: List[str]) -> str:
    code, stdout, stderr = dtcommon.run([path] + version_argv, timeout=60)
    if code != 0:
        return ""
    match = VERSION_PATTERN.search(stdout + stderr)
    return match.group(1) if match else ""


def verify_for_light(
    light_key: str, config: Dict[str, Any]
) -> Tuple[List[str], List[dtcommon.LightFailure]]:
    """(detail lines, failure reasons) for every dependency a given light relies on.

    The reasons are structured like every other light failure, so a light failing because a
    tool is unusable says which category would clear it - and `dependencies` is a category with
    rows, so that answer is a real one rather than a shrug.
    """
    details: List[str] = []
    failures: List[dtcommon.LightFailure] = []
    for dependency in DEPENDENCIES:
        if dependency["required_by"] != light_key:
            continue
        name = dependency["name"]
        path = resolve_path(name, config)
        fingerprint = file_fingerprint(path, name)
        probe_started = time.time()
        verdict = measure_dependency(name, config, path)
        ok, detail = verdict[0], verdict[1]
        if not ok and fingerprint and file_fingerprint(path, name) == fingerprint:
            # For the next `measure_all`: a publish that reused a kept acceptance said the tool
            # passed beside a light that had just failed for it.
            _fresh_refusals[name] = (verdict, fingerprint, probe_started)
        details.append(("dependency ok - " if ok else "DEPENDENCY FAILED - ") + detail)
        if not ok and tool_missing(dependency["name"], config):
            # Its own key, because degraded mode treats absence and refusal differently: a
            # missing tool is something to install, and one present but refused by its pin or
            # floor is something wrong on this Mac that no mode excuses.
            failures.append(dtcommon.failure("dependency_missing", detail, category="dependencies"))
        elif not ok:
            failures.append(
                dtcommon.failure("dependency_unusable", detail, category="dependencies")
            )
    return details, failures


def tool_missing(name: str, config: Dict[str, Any]) -> bool:
    """Nothing at the resolved path: the one test `measure_dependency` makes before anything else.

    A path test only, so asking runs nothing, and the answer agrees with the verdict's first step.
    """
    return not os.path.exists(resolve_path(name, config))


# What the app's setup bar counts (`SetupProgress.Milestone`), in its order, so the daemon calls
# setup complete when the bar is full: the four tools by presence at the path each resolves to,
# the interpreter at `SETUP_PYTHON_MINIMUM` or newer (`ToolProbe.fullPowerPythonMinimum`), and
# the Command Line Tools by their git existing. test_git_light_opt_in compares all three with
# the Swift.
SETUP_TOOLS: Tuple[str, ...] = ("managed_python3", "autopkg", "osqueryi", "macadmins_extension")
SETUP_PYTHON_MINIMUM = (3, 15)


def setup_missing(config: Dict[str, Any]) -> List[str]:
    """What the setup bar would still show empty, in its order; empty once setup is complete.

    Paths only and nothing executed. The interpreter's version is this process's, because the
    daemon runs under the interpreter `PythonPath` names.
    """
    # The setup tools with nothing at their resolved path.
    missing = [name for name in SETUP_TOOLS if tool_missing(name, config)]
    if "managed_python3" not in missing and sys.version_info[:2] < SETUP_PYTHON_MINIMUM:
        missing.insert(0, "managed_python3")
    if not os.path.exists(COMMAND_LINE_TOOLS_GIT):
        # Third on the bar, after AutoPkg and before the two tools AutoPkg installs.
        after = [name for name in missing if name in SETUP_TOOLS[:2]]
        missing.insert(len(after), "Command Line Tools")
    return missing


def degrade_for_light(
    light_key: str, config: Dict[str, Any], failures: List[dtcommon.LightFailure]
) -> Tuple[List[dtcommon.LightFailure], List[dtcommon.CoverageGap], str]:
    """(failures the light keeps, a gap per missing tool, the mode line for its details).

    Every missing tool the light requires gets a gap in either mode, because what was not checked
    is true whatever the light's verdict. Degraded mode drops the `dependency_missing` reasons, so
    the tool's absence no longer fails the light, and a gap is then non-blocking. A tool present
    and refused keeps `dependency_unusable` in both modes.
    """
    degraded, basis = dtconfig.degraded_checks(config)
    mode_line = "check mode: {} ({})".format("degraded" if degraded else "full", basis)
    if not degraded and not any(entry["reason"] == "dependency_missing" for entry in failures):
        # Full mode with nothing missing: no gap to name, and no reason to look at the disk.
        return list(failures), [], mode_line
    # A list comprehension: every tool this light requires that is not on disk.
    missing = [
        dependency["name"]
        for dependency in DEPENDENCIES
        if dependency["required_by"] == light_key and tool_missing(dependency["name"], config)
    ]
    gaps = [coverage_gap(light_key, name, blocks=not degraded) for name in missing]
    kept = (
        [entry for entry in failures if entry["reason"] != "dependency_missing"]
        if degraded
        else list(failures)
    )
    return kept, gaps, mode_line


def coverage_gap(
    light_key: str,
    name: str,
    blocks: bool,
    count: Optional[int] = None,
    detail: Optional[Dict[str, int]] = None,
    unseen: Optional[List[str]] = None,
    tool_state: str = "missing",
) -> dtcommon.CoverageGap:
    """One gap from COVERAGE, its count measured by the light that knows it; `unseen` narrows it
    to the checks this run really skipped."""
    declared = COVERAGE[(light_key, name)]
    # A list comprehension: the declared checks, narrowed to the ones this run skipped.
    skipped = [entry for entry in declared["unseen"] if unseen is None or entry in unseen]
    return {
        "tool": name,
        "tool_state": tool_state,
        "unseen": skipped,
        "unseen_text": declared["unseen_text"],
        "text": "{} is {}, so this light did not check {}".format(
            name, tool_state, declared["unseen_text"]
        ),
        "would_add_count": count,
        "would_add_detail": dict(detail or {}),
        "blocks": blocks,
    }


def running_interpreter_is_approved(config: Dict[str, Any]) -> Tuple[bool, str]:
    """Confirm the interpreter executing this file is the approved one.

    The daemon is scheduled with an explicit interpreter path, so a mismatch means either the
    LaunchAgent was edited or someone is running it by hand. Both are worth reporting loudly,
    but only a *failed* approved interpreter is fatal: an operator deliberately invoking a
    different python is allowed to, and just gets told.
    """
    approved_path = resolve_path("managed_python3", config)
    running = os.path.realpath(sys.executable)
    if running == os.path.realpath(approved_path):
        return True, "interpreter {} is the approved managed_python3".format(running)

    ok, detail = verify_dependency("managed_python3", config)
    if not ok:
        return False, "approved interpreter unusable ({}); running under {}".format(detail, running)
    return True, "running under {} rather than approved {} - allowed, but unmanaged".format(
        running, approved_path
    )


def manifest_report(
    config: Dict[str, Any],
    verdicts: Optional[Dict[str, Verdict]] = None,
    as_of: Optional[float] = None,
) -> Dict[str, Any]:
    """Live state of every dependency, for the Preferences window and preflight.

    The window renders this rather than keeping its own copy of the versions and paths, so the
    numbers a user sees are the ones actually enforced. `verdicts` is a pass's own measurement;
    absent, each tool is measured here. Either way `found_version` is the version the
    verification read, so a binary refused by its pin reports none rather than being run.

    `as_of` is when `config` was loaded, the older of the measurement's two inputs; absent, it
    is now, before anything is measured.
    """
    as_of_epoch = time.time() if as_of is None else as_of
    measured = verdicts if verdicts is not None else measure_all(config)
    tools: List[Dict[str, Any]] = []
    for dependency in DEPENDENCIES:
        name = dependency["name"]
        resolved = resolve_path(name, config)
        # Not measured: only a light that is off reads it (`measure_all`). Unknown, not failing,
        # and `measured` false is what the Settings window reads to say so.
        ok, detail, found_version = measured.get(name) or (False, not_measured_detail(name), "")
        tools.append(
            {
                "name": name,
                "provider": dependency["provider"],
                "required_by": dependency["required_by"],
                "default_path": default_path(name),
                "resolved_path": resolved,
                "path_overridden": resolved != default_path(name),
                "preference_key": dependency["preference_key"],
                "minimum_version": dependency["minimum_version"],
                "found_version": found_version,
                "signature_pinned": bool(dependency["codesign_requirement"]),
                "codesign_requirement": dependency["codesign_requirement"],
                "present": os.path.exists(resolved),
                "ok": ok,
                "measured": name in measured,
                "detail": detail,
                "notes": dependency["notes"],
            }
        )
    return {
        "schema": MANIFEST_SCHEMA,
        "generated_utc": dtcommon.utc_stamp(),
        # generated_utc has whole seconds, so two publications inside one read as the same one.
        "publication_id": uuid.uuid4().hex,
        "as_of_epoch": as_of_epoch,
        "preferences_domain": dtcommon.PREFERENCES_DOMAIN,
        "preferences_backend": dtcommon.preferences_backend(),
        # How many settings the essentials table fixes, and which: the Settings switch counts
        # them and refuses to turn on while a profile forces one, and the controls for a fixed
        # key read the list rather than keeping a copy of the table.
        "essentials_values": len(dtconfig.ESSENTIALS_SETTINGS),
        "essentials_keys": sorted(dtconfig.ESSENTIALS_SETTINGS),
        "tools": tools,
    }


def not_measured_detail(name: str) -> str:
    """Why a tool has no verdict: the light that reads it is off. Only the Git light can be."""
    reader = DEPENDENCIES_BY_NAME[name]["required_by"]
    return "{}: not checked, because the {} light is off".format(name, reader.capitalize())


def publish_manifest(
    status_path: str,
    config: Dict[str, Any],
    verdicts: Optional[Dict[str, Verdict]] = None,
    as_of: Optional[float] = None,
) -> str:
    """Write dependencies.json beside status.json. Returns an error string, empty when it worked.

    The caller holds the state lock; this is the write, not the critical section. Measuring
    happens outside it - codesign and the version flags take seconds - so two writers can finish
    in either order, and one whose configuration was loaded before the manifest on disk's was is
    refused: a daemon run that loaded its config before a Settings save would otherwise put the
    old path back over `--publish`'s. A manifest with no readable `as_of_epoch` refuses nothing.
    """
    manifest_path = os.path.join(os.path.dirname(status_path), MANIFEST_FILENAME)
    report = manifest_report(config, verdicts, as_of)
    held, held_error = artifacts.load(manifest_path, MANIFEST_SCHEMA)
    held_as_of = held.get("as_of_epoch") if not held_error else None
    if isinstance(held_as_of, (int, float)) and held_as_of > report["as_of_epoch"]:
        dtcommon.log(
            "dependency manifest kept: it was measured against a config loaded at {:.3f}, after "
            "this one's {:.3f}".format(held_as_of, report["as_of_epoch"])
        )
        return ""
    return artifacts.publish(manifest_path, MANIFEST_SCHEMA, report)


def verify_candidate(name: str, candidate: str) -> Tuple[bool, str]:
    """(ok, detail) for a path that is *not* configured yet.

    The Settings window needs this: it used to write the preference and then re-run the
    preflight, so a path that failed its signature pin was already live and every scheduled run
    until somebody noticed used it. Verifying a candidate in isolation means the write only
    happens for a path that passed, and the previous working value is never disturbed.

    The candidate is injected into a throwaway config rather than written anywhere, so nothing
    about the machine's configuration changes by asking.
    """
    if name not in DEPENDENCIES_BY_NAME:
        return False, "{}: not a dependency this checks".format(name)
    return verify_dependency(name, {"tool_paths": {name: candidate}})


if __name__ == "__main__":
    # Its children run in sessions of their own, so a stop meant for this process stops them too.
    child_usage.stop_children_on_signals()
    sys.exit(main(sys.argv[1:]))
