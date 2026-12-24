"""Whether a GitHub fork has fallen behind the project it was forked from, asked of GitHub itself.

The project question in checks_git asks a remote named in `GitProjectRemotes` for its tip, and
that has two blind spots measured on this machine. It needs a local remote naming the project,
which 15 of 16 forks here had and `osquery-extension` - 24 commits behind on GitHub - did not.
And it can only *count* commits it has fetched: an unfetched tip reads "at least 1", where
GitHub's compare said 443 for `autopkg` and 683 for `zentral`.

GitHub answers both without a fetch and without a credential. `repos/{fork}` names the parent
and both default branches; `repos/{fork}/compare/{fork default}...{parent}:{parent default}`
counts the parent's commits the fork lacks (`ahead_by`, read from the parent's side) and the
fork's own (`behind_by`). Both are asked anonymously - curl with `-q`, so a `~/.curlrc` cannot
add a header, and no `Authorization` at all - because a fork's lag is public for a public fork
and a check that spends the operator's token to learn it is a credential use nobody asked for.
A private fork answers 404 anonymously, and that is recorded as unknown, never as level.

The anonymous limit is 60 requests an hour per address, shared with everyone behind the same
egress and with light 3, whose recipe checks ask GitHub too and can fail a light where a fork's
lag cannot. Measured here: a cold cache cost 53 asks in one run (37 parent lookups, 16 compares)
and its refusals then starved light 3's next run of all 7 of its GitHub-backed CLI checks. So:

  cached       a repo's parent for PARENT_TTL_DAYS, jittered per repo by up to two days so a
               week-old cache does not expire in one run; a compare for `GitRemoteTipTTLHours`,
               shortened per fork by up to a quarter so a batch of compares does not expire
               together; a repo GitHub will not show anonymously for a day
  ordered      renew the compares of known forks, then look up repos never seen, then refresh
               expired parents - the order in which each ask changes what the window says
  budgeted     asked in small batches, reading `x-ratelimit-remaining` from every answer, and
               stopping at RESERVE_FOR_LIGHT_THREE rather than at zero
  reset-aware  a refusal or the reserve records GitHub's reset time, and nothing is asked again
               before it - by the light or by a re-check - because the ask would be refused
  carried      a fork whose compare could not be renewed keeps its last measured one, labeled
               with when it was measured; a kept count is never fresh, and never clears a
               re-check

What GitHub compares is the fork's *server* branch, not this checkout. checks_git decides what
that says about the local repo, and says only what follows: the local default branch at the
fork's tip is exactly as far behind the project, and anything else is a fact about the fork.
"""

import hashlib
import json
import os
import re
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, TypedDict

import artifacts
import checks_apple
import cli_tools
import dtcommon

GITHUB_API = "https://api.github.com"
# A GitHub remote in any of the three spellings git accepts for it, credentials in an https URL
# skipped rather than captured: the name is all that is asked about, and nothing here echoes a
# URL back. Owner names are letters, digits and hyphens; repository names add dots and
# underscores, and a trailing `.git` or slash is not part of the name.
GITHUB_REMOTE = re.compile(
    r"^(?:https://(?:[^@/\s]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])"
    r"([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$"
)
FORKS_FILENAME = "github-forks.json"
FORKS_SCHEMA = 1
# Forks do not change parent short of being re-forked or detached, so a week costs nothing in
# accuracy and keeps the 60-an-hour budget for compares, which do move. Each repo's week is moved
# by up to PARENT_TTL_JITTER_HOURS either way, by a hash of its name, so 37 parents looked up in
# one cold run do not all expire in one run a week later.
PARENT_TTL_DAYS = 7
PARENT_TTL_JITTER_HOURS = 48
# A repo GitHub answered 404 for: private, renamed or gone. Asked again daily, not every run.
NOT_VISIBLE_TTL_HOURS = 24
# Left unspent for light 3. Its runs here ask GitHub about 8 times - 7 CLI tools whose `.download`
# recipes resolve through GitHub (AutoPkg-Release, Desktoppr, GitHubCLI, git-lfs, jq, ripgrep,
# Zed) and 1 recipe check (MunkiAdmin) - and those can fail a light where a fork's lag cannot.
# Twice that, so a re-check or a receipt compare in the same hour still finds room.
RESERVE_FOR_LIGHT_THREE = 15
# Asks per batch once GitHub has said how much budget is left; the first ask goes alone to learn it.
BATCH_SIZE = 6
SECONDS_PER_HOUR = 3600
CURL_MAX_TIME = "20"
CURL_TIMEOUT_SECONDS = 30
# Two quick tries for a dropped connection, and no second set: the light is waiting, and a
# fork's lag is worth a line, not a two-minute pause.
RETRY_POLICY: Dict[str, Any] = {
    "attempts_per_set": 2,
    "sets": 1,
    "initial_backoff_seconds": 1.0,
}
# Every state a record's `fork_state` can have. Empty for a remote that is not GitHub's, or a
# recipe repo, which is never asked: `autopkg repo-update` pulls its origin, and those origins
# are the org's own repositories rather than anybody's fork.
STATE_NOT_GITHUB = ""
STATE_ASKED = "asked"  # GitHub compared the fork with its parent, live or inside the TTL
STATE_NOT_A_FORK = "not_a_fork"  # GitHub answered, and this repository has no parent
STATE_NOT_ASKED = "not_asked"  # asking failed: rate limit, 404, network, malformed answer
STATE_OFF = "off"  # `GitAskForkParent` off, or `GitRemoteTipTTLHours` 0
STATE_DECLINED = "declined"  # the repo is in `GitUpstreamSkipRepos`
# Prefixes of the errors no retry inside this run can fix, so `retry_with_backoff` returns them
# at once. The rate limit's text is light 3's, so one refusal reads the same in both places.
RATE_LIMITED = cli_tools.GITHUB_RATE_LIMIT_NOTE
NOT_VISIBLE = "not visible to an anonymous ask (private, renamed or gone)"
FINAL_ERRORS = (RATE_LIMITED, NOT_VISIBLE, "GitHub answered HTTP 4")

# (HTTP status, lower-cased headers, body, transport error); the error is "" when curl ran.
Response = Tuple[int, Dict[str, str], str, str]
Fetcher = Callable[[str], Response]


class ForkAnswer(TypedDict):
    state: str
    fork: str  # owner/name of the repository asked about
    parent: str  # owner/name of its parent, "" when not a fork or not known
    fork_default: str
    parent_default: str
    behind: Optional[int]  # parent commits the fork's default lacks; None when not measured
    ahead: Optional[int]  # the fork's own commits the parent lacks; None when not measured
    fork_tip: str  # the fork's default-branch sha GitHub compared, to measure the checkout against
    age_hours: Optional[float]
    detail: str
    from_cache: bool
    # When the compare behind a kept count was measured; "" for one renewed or fresh this run.
    carried_from_utc: str


def github_repo(remote_url: str) -> str:
    """`owner/name`, lower-cased, for a GitHub remote URL; "" for anything else."""
    match = GITHUB_REMOTE.match(remote_url.strip())
    if not match:
        return ""
    return "{}/{}".format(match.group(1), match.group(2)).lower()


def answer(
    state: str,
    fork: str,
    detail: str = "",
    parent: str = "",
    fork_default: str = "",
    parent_default: str = "",
    behind: Optional[int] = None,
    ahead: Optional[int] = None,
    fork_tip: str = "",
    age_hours: Optional[float] = None,
    from_cache: bool = False,
    carried_from_utc: str = "",
) -> ForkAnswer:
    """A ForkAnswer with nothing measured unless an argument says so: unknown is not zero."""
    return {
        "state": state,
        "fork": fork,
        "parent": parent,
        "fork_default": fork_default,
        "parent_default": parent_default,
        "behind": behind,
        "ahead": ahead,
        "fork_tip": fork_tip,
        "age_hours": age_hours,
        "detail": detail,
        "from_cache": from_cache,
        "carried_from_utc": carried_from_utc,
    }


def load_cache(support_dir: str) -> Dict[str, Dict[str, Any]]:
    """`{"repos": {...}, "compares": {...}, "limit": {...}}`, empty for a missing or foreign file.

    `limit` is the last refusal or reserve stop: GitHub's reset epoch and why asking stopped.

    Entries have their own `checked_epoch` and are aged on read, never re-stamped on save, for
    the reason checks_git's `save_remote_tips` gives: renewing an entry nobody asked about is
    how a TTL becomes unbounded.
    """
    empty: Dict[str, Dict[str, Any]] = {"repos": {}, "compares": {}, "limit": {}}
    if not support_dir:
        return empty
    stored, error = artifacts.load(os.path.join(support_dir, FORKS_FILENAME), FORKS_SCHEMA)
    if error:
        return empty
    repos = stored.get("repos")
    compares = stored.get("compares")
    limit = stored.get("limit")
    return {
        "repos": dict(repos) if isinstance(repos, dict) else {},
        "compares": dict(compares) if isinstance(compares, dict) else {},
        "limit": dict(limit) if isinstance(limit, dict) else {},
    }


def ask_forks(
    forks: Sequence[str],
    cache: Dict[str, Dict[str, Any]],
    ttl_hours: float,
    fetcher: Optional[Fetcher] = None,
) -> Tuple[Dict[str, ForkAnswer], Dict[str, int]]:
    """An answer per `owner/name`, and the tally of how each was reached. Updates `cache`.

    Asked in priority order, under one budget: compares of known forks, then repos never seen
    and the compares of the forks among them, then expired parents. A budget stop leaves the rest
    unasked, and a fork whose compare went unrenewed is answered from its last one, labeled.
    `tally["changed"]` counts cache changes that are not live answers - a 404 or a stop recorded.
    """
    fetch = fetcher or curl_fetch
    now = int(time.time())
    tally = {"live": 0, "cache": 0, "carried": 0, "changed": 0}
    repos, compares = cache["repos"], cache["compares"]
    budget = opening_budget(cache.get("limit") or {}, now)
    names = sorted(set(forks))
    lookup_errors: Dict[str, str] = {}
    compare_errors: Dict[str, str] = {}
    asked_now: Set[str] = set()

    def compare_due(fork: str) -> bool:
        cached = compares.get(fork)
        return not (
            fresh(cached, now, compare_ttl_hours(fork, ttl_hours))
            and isinstance(cached, dict)
            and cached.get("question") == compare_question(repos[fork])
        )

    def compare_all(pending: List[str]) -> None:
        # A list comprehension over the forks whose compare is out of date or asks another question.
        tasks = [(fork, compare_question(repos[fork])) for fork in pending if compare_due(fork)]
        outcomes = asked_in_batches(
            tasks, lambda task: compare_fork(task[0], task[1], fetch), budget
        )
        for (fork, question), outcome in zip(tasks, outcomes):
            if outcome is None:
                compare_errors[fork] = budget["stop"]
                continue
            result, error = outcome
            if result is None:
                compare_errors[fork] = error
                continue
            result["question"] = question
            compares[fork] = result
            compare_errors.pop(fork, None)
            asked_now.add(fork)
            tally["live"] += 1

    def look_up_all(pending: List[str]) -> None:
        outcomes = asked_in_batches(pending, lambda fork: look_up_repo(fork, fetch), budget)
        for fork, outcome in zip(pending, outcomes):
            if outcome is None:
                lookup_errors[fork] = budget["stop"]
                continue
            entry, error = outcome
            if entry is not None:
                repos[fork] = entry
                tally["live"] += 1
            elif error == NOT_VISIBLE:
                # GitHub's answer, kept a day: asking a private repo every run buys nothing.
                repos[fork] = {"checked_epoch": now, "not_visible": True}
                tally["changed"] += 1
            else:
                lookup_errors[fork] = error

    # A list comprehension per priority: known forks, never-seen repos, expired parents.
    compare_all([fork for fork in names if is_fork_entry(repos.get(fork))])
    unseen = [fork for fork in names if not isinstance(repos.get(fork), dict)]
    look_up_all(unseen)
    compare_all([fork for fork in unseen if is_fork_entry(repos.get(fork))])
    expired = [
        fork
        for fork in names
        if fork not in unseen and not fresh(repos.get(fork), now, parent_ttl_hours(fork, repos))
    ]
    look_up_all(expired)
    # A refreshed parent can change the compare's question; those forks are asked again.
    compare_all([fork for fork in expired if is_fork_entry(repos.get(fork))])
    if record_stop(cache, budget, now):
        tally["changed"] += 1

    answers: Dict[str, ForkAnswer] = {}
    for fork in names:
        entry = repos.get(fork)
        if not isinstance(entry, dict):
            answers[fork] = answer(
                STATE_NOT_ASKED, fork, lookup_errors.get(fork) or "no parent recorded"
            )
            continue
        if entry.get("not_visible"):
            answers[fork] = answer(STATE_NOT_ASKED, fork, NOT_VISIBLE)
            continue
        if not entry.get("fork"):
            answers[fork] = answer(STATE_NOT_A_FORK, fork, fork_default=entry.get("default", ""))
            continue
        cached = compares.get(fork)
        same_question = isinstance(cached, dict) and cached.get("question") == compare_question(
            entry
        )
        reason = compare_errors.get(fork, "")
        if fork in asked_now:
            answers[fork] = compared_answer(fork, entry, compares[fork], now, from_cache=False)
        elif same_question and not reason:
            answers[fork] = compared_answer(fork, entry, compares[fork], now, from_cache=True)
            tally["cache"] += 1
        elif same_question and carriable(reason):
            carried = compared_answer(fork, entry, compares[fork], now, from_cache=True)
            carried["carried_from_utc"] = cli_tools.epoch_stamp(
                int(compares[fork].get("checked_epoch", 0))
            )
            carried["detail"] = reason
            answers[fork] = carried
            tally["carried"] += 1
        else:
            answers[fork] = answer(
                STATE_NOT_ASKED,
                fork,
                reason or "no compare recorded",
                parent=entry.get("parent", ""),
                fork_default=entry.get("default", ""),
                parent_default=entry.get("parent_default", ""),
            )
    return answers, tally


def is_fork_entry(entry: Optional[Dict[str, Any]]) -> bool:
    """A cached lookup that names a parent to compare with, however old."""
    return isinstance(entry, dict) and bool(entry.get("fork")) and bool(entry.get("parent"))


def parent_ttl_hours(fork: str, repos: Dict[str, Any]) -> float:
    """How long this repo's lookup stands: a day for a 404, else a week moved by its own jitter.

    The jitter is a hash of the name rather than a random draw, so a repo's window is the same
    every run and a test can name it.
    """
    entry = repos.get(fork)
    if isinstance(entry, dict) and entry.get("not_visible"):
        return float(NOT_VISIBLE_TTL_HOURS)
    spread = 2 * PARENT_TTL_JITTER_HOURS + 1
    offset = int(hashlib.sha256(fork.encode("utf-8")).hexdigest()[:8], 16) % spread
    return float(PARENT_TTL_DAYS * 24 + offset - PARENT_TTL_JITTER_HOURS)


def compare_ttl_hours(fork: str, ttl_hours: float) -> float:
    """This fork's share of `GitRemoteTipTTLHours`, between three quarters of it and all of it.

    cli_tools.upstream_window_for's splay, for the same reason: compares renewed in one run would
    otherwise all expire in one later run, 14 or 15 asks at once. A hash of the name rather than
    a random draw, so a fork's window is the same every run; and it only shortens, so no compare
    is served older than the preference promises.
    """
    digest = hashlib.sha256(fork.encode("utf-8", "replace")).digest()
    share = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
    return ttl_hours * (1 - cli_tools.UPSTREAM_SPLAY_FRACTION * share)


def carriable(reason: str) -> bool:
    """Whether a compare that was not renewed may stand on its last answer.

    Only when GitHub gave no answer this run - a refusal, the reserve, a wait for the reset, a
    dropped connection. A 404 or a malformed answer is GitHub saying something about the
    question itself, and the last count is not evidence against that.
    """
    return bool(reason) and not reason.startswith(
        (NOT_VISIBLE, "GitHub answered HTTP 4", "GitHub's compare")
    )


def opening_budget(limit: Dict[str, Any], now: int) -> Dict[str, Any]:
    """`{"remaining", "reset", "stop", "probed"}` for this run: stopped before a recorded reset."""
    reset = limit.get("reset_epoch")
    if isinstance(reset, int) and reset > now:
        detail = str(limit.get("detail") or RATE_LIMITED)
        return {"remaining": 0, "reset": reset, "stop": detail, "probed": True, "carried": True}
    return {"remaining": None, "reset": 0, "stop": "", "probed": False, "carried": False}


def asked_in_batches(
    tasks: Sequence[Any],
    ask: Callable[[Any], Tuple[Optional[Dict[str, Any]], str, Dict[str, int]]],
    budget: Dict[str, Any],
) -> List[Optional[Tuple[Optional[Dict[str, Any]], str]]]:
    """`ask` over `tasks` in order, a batch at a time, None for each one the budget left unasked.

    The first ask goes alone, because only an answer says how much budget is left; after that a
    batch is never larger than what stands above the reserve. A refusal anywhere in a batch stops
    the rest, and so does `x-ratelimit-remaining` reaching the reserve. Results are merged on
    this thread, so the workers share nothing.
    """
    outcomes: List[Optional[Tuple[Optional[Dict[str, Any]], str]]] = [None] * len(tasks)
    index = 0
    while index < len(tasks) and not budget["stop"]:
        size = BATCH_SIZE if budget["probed"] else 1
        if budget["remaining"] is not None:
            size = min(size, budget["remaining"] - RESERVE_FOR_LIGHT_THREE)
        if size <= 0:
            budget["stop"] = reserve_note(budget)
            break
        batch = list(tasks[index : index + size])
        answered = dtcommon.in_parallel(ask, batch)
        budget["probed"] = True
        for offset, (result, error, limits) in enumerate(answered):
            outcomes[index + offset] = (result, error)
            if "remaining" in limits:
                seen = budget["remaining"]
                budget["remaining"] = (
                    limits["remaining"] if seen is None else min(seen, limits["remaining"])
                )
            if "reset" in limits:
                budget["reset"] = max(budget["reset"], limits["reset"])
            if error.startswith(RATE_LIMITED):
                budget["stop"] = budget["stop"] or error
        index += len(batch)
        if (
            not budget["stop"]
            and budget["remaining"] is not None
            and index < len(tasks)
            and (budget["remaining"] <= RESERVE_FOR_LIGHT_THREE)
        ):
            budget["stop"] = reserve_note(budget)
    return outcomes


def reserve_note(budget: Dict[str, Any]) -> str:
    """Why asking stopped short of zero, with the reset, in the rate limit's own shape."""
    return (
        "GitHub's anonymous budget is down to {}, kept for light 3's recipe checks "
        "(resets {})".format(budget["remaining"], reset_stamp(str(budget["reset"] or "")))
    )


def record_stop(cache: Dict[str, Dict[str, Any]], budget: Dict[str, Any], now: int) -> bool:
    """Write this run's stop into the cache so the next run waits out the reset; True if changed.

    A stop read from the cache is not re-recorded, and a run that asked freely clears an expired
    one, so the file says only what the last run learned.
    """
    if budget["carried"]:
        return False
    if budget["stop"] and isinstance(budget["reset"], int) and budget["reset"] > now:
        cache["limit"] = {"reset_epoch": budget["reset"], "detail": budget["stop"]}
        return True
    if cache.get("limit"):
        cache["limit"] = {}
        return True
    return False


def fresh(entry: Optional[Dict[str, Any]], now: int, ttl_hours: float) -> bool:
    """Whether a cached entry was checked inside the window. No epoch is not fresh."""
    if not isinstance(entry, dict):
        return False
    checked = entry.get("checked_epoch")
    return isinstance(checked, int) and 0 <= now - checked <= ttl_hours * SECONDS_PER_HOUR


Asked = Tuple[Optional[Dict[str, Any]], str, Dict[str, int]]


def look_up_repo(fork: str, fetch: Fetcher) -> Asked:
    """(cache entry, error, limits) for `repos/{fork}`: whether it is a fork, of what, on which
    branches. `limits` is get_json's."""
    payload, error, limits = get_json("repos/" + fork, fetch)
    if payload is None:
        return None, error, limits
    default = payload.get("default_branch")
    parent = payload.get("parent")
    if not isinstance(default, str) or not default:
        return None, "GitHub's answer for {} names no default branch".format(fork), limits
    entry: Dict[str, Any] = {
        "checked_epoch": int(time.time()),
        "fork": bool(payload.get("fork")),
        "default": default,
        "parent": "",
        "parent_default": "",
    }
    if entry["fork"]:
        # A fork whose parent the answer does not describe is not a fork this can compare, and
        # saying "not a fork" about it would be the fallback read as a measurement.
        if (
            not isinstance(parent, dict)
            or not parent.get("full_name")
            or not parent.get("default_branch")
        ):
            return (
                None,
                "GitHub's answer for {} names no parent to compare with".format(fork),
                limits,
            )
        entry["parent"] = str(parent["full_name"]).lower()
        entry["parent_default"] = str(parent["default_branch"])
    return entry, "", limits


def compare_question(entry: Dict[str, Any]) -> str:
    """`<fork default>...<parent owner>:<parent default>`, the compare GitHub is asked."""
    parent_owner = str(entry.get("parent", "")).split("/", 1)[0]
    return "{}...{}:{}".format(entry.get("default", ""), parent_owner, entry.get("parent_default"))


def compare_fork(fork: str, question: str, fetch: Fetcher) -> Asked:
    """(cache entry, error, limits) for one compare. `ahead_by` is the parent's lead: base is the
    fork."""
    # Branch names come from GitHub's own answer, and still go into a URL quoted; `:` and `/`
    # are left alone because the compare syntax uses both.
    path = "repos/{}/compare/{}".format(fork, urllib.parse.quote(question, safe="/:."))
    payload, error, limits = get_json(path, fetch)
    if payload is None:
        return None, error, limits
    parent_lead = payload.get("ahead_by")
    fork_lead = payload.get("behind_by")
    base = payload.get("base_commit")
    tip = base.get("sha") if isinstance(base, dict) else ""
    if not isinstance(parent_lead, int) or not isinstance(fork_lead, int) or not tip:
        return None, "GitHub's compare for {} had no counts".format(fork), limits
    return (
        {
            "checked_epoch": int(time.time()),
            "behind": parent_lead,
            "ahead": fork_lead,
            "fork_tip": str(tip),
        },
        "",
        limits,
    )


def compared_answer(
    fork: str, entry: Dict[str, Any], compared: Dict[str, Any], now: int, from_cache: bool
) -> ForkAnswer:
    """The asked answer from a parent entry and a compare entry."""
    checked = int(compared.get("checked_epoch", now))
    return answer(
        STATE_ASKED,
        fork,
        parent=str(entry.get("parent", "")),
        fork_default=str(entry.get("default", "")),
        parent_default=str(entry.get("parent_default", "")),
        behind=int(compared["behind"]),
        ahead=int(compared["ahead"]),
        fork_tip=str(compared.get("fork_tip", "")),
        age_hours=round(max(0, now - checked) / float(SECONDS_PER_HOUR), 1),
        from_cache=from_cache,
    )


def get_json(path: str, fetch: Fetcher) -> Asked:
    """(object, error, limits) for one GitHub API path, retried for transport errors and not for
    refusals. `limits` has `remaining` and `reset` from the last answer's rate-limit headers,
    each only when GitHub sent it: a missing header is not a budget of zero."""
    limits: Dict[str, int] = {}

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        status, headers, body, transport_error = fetch(GITHUB_API + "/" + path)
        for header, key in (("x-ratelimit-remaining", "remaining"), ("x-ratelimit-reset", "reset")):
            value = str(headers.get(header, "")).strip()
            if value.isdigit():
                limits[key] = int(value)
        if transport_error:
            return None, transport_error
        if status == 200:
            try:
                payload = json_object(body)
            except ValueError as decode_error:
                return None, "GitHub's answer for {} was not JSON: {}".format(path, decode_error)
            return payload, None
        if status == 429 or (
            status == 403
            and (headers.get("x-ratelimit-remaining") == "0" or "rate limit" in body.lower())
        ):
            return None, "{} (resets {})".format(
                RATE_LIMITED, reset_stamp(headers.get("x-ratelimit-reset", ""))
            )
        if status == 404:
            return None, NOT_VISIBLE
        return None, "GitHub answered HTTP {} for {}".format(status, path)

    payload, error = dtcommon.retry_with_backoff(
        "git: GitHub " + path,
        attempt,
        RETRY_POLICY,
        stop_on=lambda message: message.startswith(FINAL_ERRORS),
    )
    return payload, error or "", limits


def json_object(body: str) -> Dict[str, Any]:
    """The body as a JSON object; ValueError for anything else."""
    parsed = json.loads(body)
    if not isinstance(parsed, dict):
        raise ValueError("not an object")
    return parsed


def reset_stamp(epoch_text: str) -> str:
    """GitHub's `x-ratelimit-reset` epoch as a UTC stamp, or "unknown"."""
    if not epoch_text.isdigit():
        return "unknown"
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch_text)))


def curl_fetch(url: str) -> Response:
    """curl, as the feeds use it, so the system proxy and trust store apply.

    `-q` first, because a `~/.curlrc` is read unless it is, and one could add a header - a token
    included - to a request this module promises has none. No `-f`: a 403's body is what
    says whether it was the rate limit.
    """
    code, stdout, stderr = dtcommon.run(
        [
            checks_apple.CURL,
            "-q",
            "-sS",
            "-L",
            "-D",
            "-",
            "--max-time",
            CURL_MAX_TIME,
            "-H",
            "Accept: application/vnd.github+json",
            "-H",
            "X-GitHub-Api-Version: 2022-11-28",
            "-H",
            "User-Agent: downtimer",
            url,
        ],
        timeout=CURL_TIMEOUT_SECONDS,
    )
    if code != 0:
        return 0, {}, "", "curl {} for {}: {}".format(code, url, stderr.strip()[:120])
    status, headers, body = checks_apple.split_curl_response(stdout)
    return status, headers, body, ""


def save_cache(support_dir: str, cache: Dict[str, Dict[str, Any]]) -> None:
    """Best-effort: a cache that cannot be written costs a round trip next pass, not a verdict."""
    if not support_dir:
        return
    error = artifacts.publish(os.path.join(support_dir, FORKS_FILENAME), FORKS_SCHEMA, cache)
    if error:
        dtcommon.log("git: GitHub fork answers not cached: " + error)
