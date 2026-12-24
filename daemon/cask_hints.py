"""Homebrew's cask `zap` and `uninstall` paths, kept current by deltas, read as removal hints.

Second in trust order for an app's removal, after munki's pkginfo and before the receipts and
bundle id `app_removal` reads itself (decision *A Homebrew cask's paths are removal hints, used
only for an exact match and kept current by deltas*). Jamf is still not read.

**Fetching, each third-party run, in `refresh`:**

  1. Skipped, the data marked stale with the reason, in Low Power Mode or on a low data connection
     (`download_gate.skip_note`, sized by this module's last transfer), while GitHub's limit
     stands (`github_budget.closed_note`), or when `AutopkgHomebrewCaskHints` is off.
  2. No index yet: the full cask list, `formulae.brew.sh/api/cask.json` (about 20 MB), is fetched
     once and reduced to the index - per cask token, the app names it installs and the bundle ids
     its stanzas name - and the last homebrew-cask commit seen is its casks' `tap_git_head`.
  3. Otherwise one anonymous GitHub call, `repos/Homebrew/homebrew-cask/compare/<sha>...main`,
     lists the `Casks/**.rb` files changed since. A removed cask leaves the index; a changed cask
     matching an installed app, or a new cask named for one, is fetched again from
     `formulae.brew.sh/api/cask/<token>.json` with its ETag, and its index entry and hints
     replaced. The last commit becomes the compare's newest.
  4. The compare lists at most 300 files and 250 commits. Past either, the full list is fetched
     again, at most once every FULL_REFETCH_MIN_SECONDS; inside that the data is stale and the
     commit is not moved, so the next run asks again.
  5. An installed app whose exact cask has no hints yet gets its cask fetched.

Any failure keeps what was stored and records why as `stale`; nothing is guessed. Every fetch is
`/usr/bin/curl` through `dtcommon.run`, which counts its bytes in the footprint.

**The matching rule, in `match`:** a cask is an installed app's when the basename of the bundle
is the name the cask's `app` artifact installs (its `target` when it renames) *and* the bundle id
appears in one of its stanzas: `quit`, a `signal` pair, a `launchctl` label, or a whole path
component of a `trash`, `delete` or `rmdir` path (`org.mozilla.firefox.plist` names
`org.mozilla.firefox`). The cask token alone, a name without the id, or the id without the name
match nothing. Two casks matching one app is ambiguous and neither is used. A cask whose
`variations` replace its artifacts is not used either, because which variation this Mac would
install is not known.
"""

import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import artifacts
import checks_apple
import download_gate
import dtcommon
import github_budget
import github_forks

HINTS_FILENAME = "cask-hints.json"
HINTS_SCHEMA = 1
CASK_REPO = "Homebrew/homebrew-cask"
COMPARE_PATH = "repos/" + CASK_REPO + "/compare/{base}...main"
FULL_LIST_URL = "https://formulae.brew.sh/api/cask.json"
CASK_URL = "https://formulae.brew.sh/api/cask/{token}.json"
# GitHub's compare lists at most this many files and commits; a full page means some are missing.
COMPARE_FILE_CAP = 300
COMPARE_COMMIT_CAP = 250
FULL_REFETCH_MIN_SECONDS = 7 * 24 * 60 * 60
FULL_LIST_MAX_TIME = "180"
FULL_LIST_TIMEOUT = 200
CASK_FILE = re.compile(r"^Casks/(?:[^/]+/)*([^/]+)\.rb$")
HINT_STANZAS = ("uninstall", "zap")
PATH_DIRECTIVES = ("trash", "delete")
ID_PATH_DIRECTIVES = ("trash", "delete", "rmdir")
ID_DIRECTIVES = ("quit", "launchctl")
# What follows a bundle id in a path component named for it.
ID_SUFFIXES = (".plist", ".savedState", ".binarycookies", ".sfl", ".sfl2", ".sfl3", ".sfl4")
# The placeholders Homebrew's API writes for this Mac's own directories.
HOME_PLACEHOLDER = "$HOME"
APPDIR_PLACEHOLDER = "$APPDIR"
APPDIR = "/Applications"

# The states a match reports, each said in the removal note.
MATCHED = "matched"
AMBIGUOUS = "ambiguous"
NO_MATCH = "none"
UNFETCHED = "unfetched"

# (HTTP status, lower-cased headers, body, transport error), as github_forks' fetcher answers.
Fetcher = Callable[[str], github_forks.Response]
# (url, etag) -> (status, etag, body, error), status 304 with an empty body for not modified.
HttpFetcher = Callable[[str, str], Tuple[int, str, str, str]]


def refresh(
    support_dir: str,
    installed: Sequence[Tuple[str, str]],
    enabled: bool,
    github_gate: Optional[github_budget.Gate],
    downloads: Optional[download_gate.Gate],
    github_fetch: Optional[Fetcher] = None,
    http_fetch: Optional[HttpFetcher] = None,
    now: Optional[float] = None,
) -> str:
    """Brings `cask-hints.json` up to date for `installed` [(bundle path, bundle id)].

    Returns the line light 3's details print. Never raises for the network: a failure is stored
    as `stale` beside the data it leaves in place.
    """
    moment = time.time() if now is None else now
    state = load(support_dir)
    state.setdefault("index", {})
    state.setdefault("casks", {})
    skip = skip_reason(state, enabled, github_gate, downloads)
    if skip:
        return finish(support_dir, state, skip, moment)
    ask_github = github_fetch or github_forks.curl_fetch
    ask_http = http_fetch or curl_conditional
    transferred = 0
    if not state.get("last_sha") or not state["index"]:
        error, transferred = full_refresh(
            state, installed, ask_http, ask_github, github_gate, moment
        )
    else:
        error, transferred = delta_refresh(
            state, installed, ask_http, ask_github, github_gate, moment
        )
    if not error:
        error, more = fetch_missing_hints(state, installed, ask_http)
        transferred += more
    state["last_bytes"] = transferred
    return finish(support_dir, state, error, moment)


def load(support_dir: str) -> Dict[str, Any]:
    """The stored hints, or {} when there are none or they cannot be read (logged)."""
    if not support_dir:
        return {}
    document, error = artifacts.load(os.path.join(support_dir, HINTS_FILENAME), HINTS_SCHEMA)
    if error and not error.startswith("no artifact"):
        dtcommon.log("cask hints: " + error)
    return document


def skip_reason(
    state: Dict[str, Any],
    enabled: bool,
    github_gate: Optional[github_budget.Gate],
    downloads: Optional[download_gate.Gate],
) -> str:
    """Why nothing is fetched this run, or "" when the refresh goes ahead."""
    if not enabled:
        return "not fetched: AutopkgHomebrewCaskHints is off"
    last = state.get("last_bytes")
    gate_note = download_gate.skip_note(downloads, last if isinstance(last, int) else None)
    if gate_note:
        download_gate.record_skip(downloads, "cask hints", "Homebrew cask data")
        return gate_note
    return github_budget.closed_note(github_gate)


def full_refresh(
    state: Dict[str, Any],
    installed: Sequence[Tuple[str, str]],
    ask_http: HttpFetcher,
    ask_github: Fetcher,
    github_gate: Optional[github_budget.Gate],
    moment: float,
) -> Tuple[str, int]:
    """The whole cask list, reduced to the index, with hints kept for the installed apps'
    exact casks straight from it. (error, bytes)."""
    status, _, body, error = ask_http(FULL_LIST_URL, "")
    if error or status != 200:
        return error or "{} answered HTTP {}".format(FULL_LIST_URL, status), 0
    try:
        casks = json.loads(body)
    except ValueError as decode_error:
        return "{} was not JSON: {}".format(FULL_LIST_URL, decode_error), len(body)
    if not isinstance(casks, list):
        return "{} was not a list".format(FULL_LIST_URL), len(body)
    index: Dict[str, Any] = {}
    by_token: Dict[str, Dict[str, Any]] = {}
    heads: Set[str] = set()
    for cask in casks:
        if isinstance(cask, dict) and cask.get("token"):
            index[str(cask["token"])] = summarize(cask)
            by_token[str(cask["token"])] = cask
            if cask.get("tap_git_head"):
                heads.add(str(cask["tap_git_head"]))
    head = heads.pop() if len(heads) == 1 else ""
    if not head:
        # The list names no single commit it was built from: ask GitHub for main's.
        payload, error, _ = github_forks.get_json(
            "repos/{}/commits/main".format(CASK_REPO), ask_github
        )
        github_budget.note_refusal(github_gate, refusal_of(error))
        if error or payload is None or not payload.get("sha"):
            return error or "homebrew-cask's main named no commit", len(body)
        head = str(payload["sha"])
    state["index"] = index
    state["casks"] = {}
    for path, identifier in installed:
        found, tokens = match(state, path, identifier)
        if found == MATCHED:
            state["casks"][tokens[0]] = {
                "etag": "",
                "fetched_utc": dtcommon.utc_stamp(),
                "hints": hint_paths(by_token[tokens[0]]),
            }
    state["last_sha"] = head
    state["full_fetched_epoch"] = int(moment)
    dtcommon.log(
        "cask hints: full list, {} at {}".format(dtcommon.counted(len(index), "cask"), head[:12])
    )
    return "", len(body)


def delta_refresh(
    state: Dict[str, Any],
    installed: Sequence[Tuple[str, str]],
    ask_http: HttpFetcher,
    ask_github: Fetcher,
    github_gate: Optional[github_budget.Gate],
    moment: float,
) -> Tuple[str, int]:
    """One compare call and the conditional refetches it calls for. (error, bytes)."""
    path = COMPARE_PATH.format(base=state["last_sha"])
    payload, error, _ = github_forks.get_json(path, ask_github)
    github_budget.note_refusal(github_gate, refusal_of(error))
    if error or payload is None:
        return "compare failed: " + (error or "no answer"), 0
    files = payload.get("files") or []
    commits = payload.get("commits") or []
    total = payload.get("total_commits")
    overflow = (
        len(files) >= COMPARE_FILE_CAP
        or len(commits) >= COMPARE_COMMIT_CAP
        or (isinstance(total, int) and total > len(commits))
    )
    if overflow:
        due = int(state.get("full_fetched_epoch") or 0) + FULL_REFETCH_MIN_SECONDS
        if moment < due:
            return (
                "more changes since {} than one compare lists; the full list is fetched at most "
                "weekly, next after {}".format(state["last_sha"][:12], github_budget.stamp(due))
            ), 0
        return full_refresh(state, installed, ask_http, ask_github, github_gate, moment)
    changed, removed = changed_tokens(files)
    for token in removed:
        state["index"].pop(token, None)
        state["casks"].pop(token, None)
    wanted = relevant_tokens(state["index"], changed, installed)
    transferred = 0
    for token in sorted(wanted):
        error, size = fetch_cask(state, token, ask_http)
        transferred += size
        if error:
            return error, transferred
    if commits and isinstance(commits[-1], dict) and commits[-1].get("sha"):
        state["last_sha"] = str(commits[-1]["sha"])
    dtcommon.log(
        "cask hints: {} since the last commit seen, {} refetched".format(
            dtcommon.counted(len(changed) + len(removed), "changed cask"), len(wanted)
        )
    )
    return "", transferred


def changed_tokens(files: Sequence[Any]) -> Tuple[Set[str], Set[str]]:
    """(changed or added tokens, removed tokens) from a compare's file list; a rename removes the
    old name and changes the new one."""
    changed: Set[str] = set()
    removed: Set[str] = set()
    for entry in files:
        if not isinstance(entry, dict):
            continue
        found = CASK_FILE.match(str(entry.get("filename", "")))
        previous = CASK_FILE.match(str(entry.get("previous_filename") or ""))
        if previous:
            removed.add(previous.group(1))
        if not found:
            continue
        if entry.get("status") == "removed":
            removed.add(found.group(1))
        else:
            changed.add(found.group(1))
    return changed - removed, removed


def relevant_tokens(
    index: Dict[str, Any], changed: Set[str], installed: Sequence[Tuple[str, str]]
) -> Set[str]:
    """The changed casks worth a refetch: one whose stored entry names an installed app's bundle
    name or id, or a new one whose token is an installed app's name lowercased and hyphenated.
    Other changed casks keep their entry, since what a cask installs rarely changes."""
    names = {os.path.basename(path) for path, _ in installed}
    ids = {identifier for _, identifier in installed if identifier}
    tokens = {token_for(os.path.basename(path)) for path, _ in installed}
    wanted: Set[str] = set()
    for token in changed:
        entry = index.get(token)
        if entry is None:
            if token in tokens:
                wanted.add(token)
        elif names & set(entry.get("apps", [])) or ids & set(entry.get("ids", [])):
            wanted.add(token)
    return wanted


def token_for(bundle_name: str) -> str:
    """`Visual Studio Code.app` -> `visual-studio-code`, the form cask tokens take."""
    stem = bundle_name[: -len(".app")] if bundle_name.endswith(".app") else bundle_name
    return "-".join(stem.lower().split())


def fetch_missing_hints(
    state: Dict[str, Any], installed: Sequence[Tuple[str, str]], ask_http: HttpFetcher
) -> Tuple[str, int]:
    """Fetches each installed app's exactly matched cask that has no hints stored yet."""
    transferred = 0
    for path, identifier in installed:
        found, tokens = match(state, path, identifier)
        if found != MATCHED or tokens[0] in state["casks"]:
            continue
        error, size = fetch_cask(state, tokens[0], ask_http)
        transferred += size
        if error:
            return error, transferred
    return "", transferred


def fetch_cask(state: Dict[str, Any], token: str, ask_http: HttpFetcher) -> Tuple[str, int]:
    """One cask's JSON, conditionally on its ETag. A 404 removes it. (error, bytes)."""
    stored = state["casks"].get(token) or {}
    url = CASK_URL.format(token=token)
    status, etag, body, error = ask_http(url, str(stored.get("etag", "")))
    if error:
        return error, 0
    if status == 304 and stored:
        return "", 0
    if status == 404:
        state["index"].pop(token, None)
        state["casks"].pop(token, None)
        return "", len(body)
    if status != 200:
        return "{} answered HTTP {}".format(url, status), len(body)
    try:
        cask = json.loads(body)
    except ValueError as decode_error:
        return "{} was not JSON: {}".format(url, decode_error), len(body)
    if not isinstance(cask, dict):
        return "{} was not an object".format(url), len(body)
    state["index"][token] = summarize(cask)
    state["casks"][token] = {
        "etag": etag,
        "fetched_utc": dtcommon.utc_stamp(),
        "hints": hint_paths(cask),
    }
    return "", len(body)


def finish(support_dir: str, state: Dict[str, Any], error: str, moment: float) -> str:
    """Stores the state with `stale` set or cleared, and returns the details line."""
    if error:
        state["stale"] = error
        state["stale_since_utc"] = state.get("stale_since_utc") or github_budget.stamp(int(moment))
    else:
        state.pop("stale", None)
        state.pop("stale_since_utc", None)
        state["checked_utc"] = github_budget.stamp(int(moment))
    if support_dir:
        publish_error = artifacts.publish(
            os.path.join(support_dir, HINTS_FILENAME), HINTS_SCHEMA, state
        )
        if publish_error:
            dtcommon.log("cask hints: not stored: " + publish_error)
    if error:
        return "  Homebrew cask hints: stale ({}); kept from {}".format(
            error, state.get("checked_utc") or "no earlier fetch"
        )
    return "  Homebrew cask hints: current at homebrew-cask {}, {} indexed".format(
        str(state.get("last_sha", ""))[:12], dtcommon.counted(len(state["index"]), "cask")
    )


def refusal_of(error: str) -> str:
    return error if error.startswith(github_forks.RATE_LIMITED) else ""


# MARK: - What a cask says


def summarize(cask: Dict[str, Any]) -> Dict[str, Any]:
    """The index entry: the app names the cask installs and the bundle ids its stanzas name,
    and whether its variations replace its artifacts."""
    names: List[str] = []
    ids: Set[str] = set()
    for artifact in cask.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        if "app" in artifact:
            names.extend(app_names(artifact))
        for stanza in HINT_STANZAS:
            for directives in artifact.get(stanza) or []:
                if isinstance(directives, dict):
                    ids |= stanza_ids(directives)
    variations = cask.get("variations") or {}
    varies = isinstance(variations, dict) and any(
        isinstance(variation, dict) and "artifacts" in variation
        for variation in variations.values()
    )
    return {"apps": sorted(set(names)), "ids": sorted(ids), "varies": varies}


def app_names(artifact: Dict[str, Any]) -> List[str]:
    """The bundle name an `app` artifact installs: its `target`'s when it renames."""
    values = artifact.get("app") or []
    target = artifact.get("target")
    for value in values:
        if isinstance(value, dict) and value.get("target"):
            target = value["target"]
    if isinstance(target, str) and target:
        return [os.path.basename(target.rstrip("/"))]
    # A list comprehension: each source name's last component.
    return [os.path.basename(str(value).rstrip("/")) for value in values if isinstance(value, str)]


def stanza_ids(directives: Dict[str, Any]) -> Set[str]:
    """Every bundle id one `uninstall` or `zap` stanza names."""
    found: Set[str] = set()
    for directive in ID_DIRECTIVES:
        found.update(strings(directives.get(directive)))
    for pair in directives.get("signal") or []:
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], str):
            found.add(pair[1])
    for directive in ID_PATH_DIRECTIVES:
        for path in strings(directives.get(directive)):
            for component in path.split("/"):
                for suffix in ID_SUFFIXES:
                    if component.endswith(suffix):
                        component = component[: -len(suffix)]
                        break
                if "." in component and not any(mark in component for mark in "*?[ "):
                    found.add(component)
    return found


def hint_paths(cask: Dict[str, Any]) -> List[Dict[str, str]]:
    """[{stanza, directive, path}] for each `trash` and `delete` path in `uninstall` and `zap`."""
    found: List[Dict[str, str]] = []
    for artifact in cask.get("artifacts") or []:
        if not isinstance(artifact, dict):
            continue
        for stanza in HINT_STANZAS:
            for directives in artifact.get(stanza) or []:
                if not isinstance(directives, dict):
                    continue
                for directive in PATH_DIRECTIVES:
                    for path in strings(directives.get(directive)):
                        found.append({"stanza": stanza, "directive": directive, "path": path})
    return found


def strings(value: Any) -> List[str]:
    """A directive's value as a list of strings: Homebrew writes one string or a list."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        # A list comprehension: the list's strings, anything else dropped.
        return [item for item in value if isinstance(item, str)]
    return []


def match(state: Dict[str, Any], path: str, identifier: str) -> Tuple[str, List[str]]:
    """(MATCHED, [token]), (AMBIGUOUS, tokens), (NO_MATCH, []) or (UNFETCHED, []) for one app,
    by the module's matching rule."""
    index = state.get("index") or {}
    if not index:
        return UNFETCHED, []
    name = os.path.basename(path.rstrip("/"))
    # A list comprehension: the casks naming both the bundle's name and its id.
    tokens = sorted(
        token
        for token, entry in index.items()
        if isinstance(entry, dict)
        and name in entry.get("apps", [])
        and identifier in entry.get("ids", [])
    )
    if len(tokens) > 1:
        return AMBIGUOUS, tokens
    if not tokens or index[tokens[0]].get("varies"):
        return NO_MATCH, tokens
    return MATCHED, tokens


def expand(raw: str, home: str) -> str:
    """A cask path made this Mac's: `~` and `$HOME` to the home, `$APPDIR` to /Applications."""
    path = raw.replace(HOME_PLACEHOLDER, home).replace(APPDIR_PLACEHOLDER, APPDIR)
    if path.startswith("~/") or path == "~":
        path = home + path[1:]
    return os.path.normpath(path)


def curl_conditional(url: str, etag: str) -> Tuple[int, str, str, str]:
    """curl `-q`, so a `~/.curlrc` adds nothing, with `If-None-Match` when an ETag is known."""
    argv = [checks_apple.CURL, "-q", "-sS", "-L", "-D", "-", "--max-time", FULL_LIST_MAX_TIME]
    if etag:
        argv.extend(["-H", "If-None-Match: " + etag])
    argv.append(url)
    code, stdout, stderr = dtcommon.run(argv, timeout=FULL_LIST_TIMEOUT)
    if code != 0:
        return 0, "", "", "curl {} for {}: {}".format(code, url, stderr.strip()[:120])
    status, headers, body = checks_apple.split_curl_response(stdout)
    return status, headers.get("etag", etag if status == 304 else ""), body, ""
