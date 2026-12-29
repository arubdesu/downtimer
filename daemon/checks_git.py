"""Light 2: every repo under the configured roots sits on its default branch, at HEAD, clean.

A repo passes only when all four hold: not detached, on the remote's default branch, a clean
working tree (tracked changes and untracked files both count), and level with its upstream.
Directories that are not git repos are reported but never fail the light.

Optionally - off by default - this light also reads the toolchain pin reports written by the
AutoPkg auditors in arubdesu-recipes: Terraform provider locks against the provider registry,
and pre-commit hook revs against GitHub. Those pins are part of the same "is this working tree
in a state I would commit from" question the branch checks ask, which is why they live here
rather than in a fourth square.

The reads are offline by construction. autopkg does the network and the token spending on its
own schedule and leaves JSON behind; this only ever opens a local file. A report that is missing,
old or partial is reported as exactly that - "nobody ran the audit" is a different claim from
"your pins are stale" - and fails the light under its own reason only while the recipe that
refreshes it resolves, since only then is there a command that closes it.
"""

import errno
import functools
import glob
import hashlib
import json
import os
import re
import stat
import threading
import time
import urllib.parse
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
    NotRequired,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
    TypeVar,
)

import agent_sessions
import artifacts
import dependencies
import dtcommon
import dtconfig
import github_forks
import hook_tools
import pin_reports
import repo_caches
import ssh_multiplex
import toolchain_scope
from resolution_model import (
    autopkg_repo_names,
    shell_argument,
    shell_command,
)

LIGHT_KEY = "git"
LIGHT_LABEL = "Git repos"
# The label states what was actually checked, so enabling pin reports changes it rather than
# leaving the menubar claiming a narrower check than the one that ran.
LIGHT_LABEL_WITH_PINS = "Git repos + toolchain pins"
# Every category a repo with problems can be filed under, so `repos_need_attention` names them
# all: `resolve_duplicate_recipe_repos` takes a duplicate checkout ahead of `resolve_git_repos`,
# and a reason naming only the second fails the light over rows filed under the first. Named whether
# or not a duplicate offends, as `apps_not_ready` names both of its halves; a reason clears only
# when every category it names has no blocking row left.
REPO_CATEGORIES = "git-repos,duplicate-recipe-repos"
# What a git call or an ask returns, carried through `with_ssh_command` and `ssh_session_call`.
Result = TypeVar("Result")
GIT_TIMEOUT = 30
# The shape of git-repos.json, checked by every reader rather than trusted. 2 since a record's
# `removal_command` and walk read every submodule, retired git dir and worktree: the app copies
# a saved command, and one a schema 1 build wrote could delete work only there, so neither
# the app nor `reference_clone_candidates` reads a schema 1 file.
GIT_RECORDS_SCHEMA = 2
# Remediation classes. The point of splitting them is that the fix differs wildly in risk:
# a pushed topic branch is safe to switch, unpushed commits must be pushed first or work is
# lost, and a dirty tree needs a human to look at what the changes actually are.
CLASS_CLEAN = "clean"
# Neither origin/HEAD nor origin/main or origin/master names the remote's default branch.
NO_DEFAULT_BRANCH_PROBLEM = "no default branch resolvable"
CLASS_PUSHED_TOPIC = "pushed_topic_branch"
# Off default, and whether the branch has commits nobody else has could not be established:
# no upstream to compare against and no `origin/<default>` ref to fall back on. Its own class
# because the honest thing to say about it is "unknown", and the safe-to-switch copy on
# CLASS_PUSHED_TOPIC would be asserting a clean bill nothing measured.
CLASS_UNMEASURED_TOPIC = "unmeasured_topic_branch"
CLASS_UNPUSHED = "unpushed_commits"
CLASS_DIRTY = "dirty_tree"
CLASS_BEHIND = "behind_upstream"
# Level with the remote its branch tracks, and behind the project that remote was forked from:
# a fork's `origin` answers "level" for as long as nobody pushes the project's commits to it.
# After every local class and `behind_upstream`, because the closer remedy wins; advisory unless
# the checkout is executed, as `behind_upstream` is.
CLASS_PROJECT_BEHIND = "fork_behind_project"
# Nothing measured is wrong and nothing measured says it is current: the upstream was not asked.
# Not clean, because clean is how a re-check spells cleared, and a repo nobody asked about must
# not clear a "behind" finding; never a problem, because unknown neither fails nor passes.
CLASS_UPSTREAM_UNKNOWN = "upstream_unknown"
# Nothing local is wrong, and the operator named this repo in GitUpstreamSkipRepos, so its
# upstream was never asked. Not clean for the same reason as unknown, and not unknown either:
# that class is a row asking somebody to look, and this repo's upstream is unknown by choice.
CLASS_UPSTREAM_DECLINED = "upstream_declined"
# Directory names whose working copy is run directly, so a stale checkout is stale behavior.
# Empty by default: the tool cannot tell a repo that is executed from one that is merely read,
# and guessing wrong in either direction is worse than asking.
EXECUTED_REPOS_DEFAULT: Tuple[str, ...] = ()
CLASS_RECIPE_REPO = "autopkg_recipe_repo"
CLASS_OTHER = "other"
# Repos under this root are managed by `autopkg repo-update`, not by hand, so drift there means
# something different: not somebody's work in progress but a tool that has not run.
RECIPE_REPO_MARKER = "AutoPkg/RecipeRepos"
# The two recipe-repo problems that come from upstream, a remote tip or the fetch age standing in
# for one, as opposed to a local edit. `resolvers_git.REPO_UPDATE_FIXES` matches the same words.
RECIPE_BEHIND_PROBLEM = "behind remote"
RECIPE_UNFETCHED_PROBLEM = "not fetched"
# Age proxy for recipe-repo staleness. `behind` cannot answer this: it compares against
# remote-tracking refs that only move when something fetches, and the git light does not fetch,
# so an untouched repo reports `behind: 0` forever. What we can measure without the network is
# when anyone last checked. Files in fetch-recency order; a fresh clone has no FETCH_HEAD, and
# a clone is current by definition, so falling back to the reflog is right rather than lenient.
FETCH_RECENCY_FILES = ("FETCH_HEAD", "logs/HEAD", "HEAD")
# How a `.git` file names the repository directory of a linked worktree or a submodule.
GITDIR_PREFIX = "gitdir:"
# `git ls-remote` asks a remote what one ref points at and transfers no objects, so a repo can be
# compared against its upstream for one round trip instead of a clone-sized fetch. That is the
# difference between knowing a repo is behind and knowing only what its last fetch saw: of 99
# repos measured here, 22 were behind and 19 of those reported `behind: 0`, every miss a repo
# nothing had asked. One cache for every repo, each entry recording the question it answers.
# Not `recipe-repo-remotes.json`, which listed recipe repos only and is no longer read: its 33
# entries cost one cold round of asks, against which the first pass asks every other repo anyway.
REMOTE_TIPS_FILENAME = "remote-tips.json"
# A repo's project question is cached under its own key, beside the one its upstream question
# uses, which is the bare path: a walked path is absolute, so nothing it names starts with this.
PROJECT_TIP_KEY_PREFIX = "project:"
# Which reflog-only commits a remote has as a copy, by `patch_match_key`: the answer depends only
# on the commits and the remote-tracking tips, which rarely change between runs, and finding it
# again runs `git log -p` over every one of them (2,970 commits and 188 MB of patch text for one
# checkout measured here). Keyed by content, not by repo, so a linked worktree, whose `--reflog`
# set is its main checkout's, reuses the main checkout's answer within the same run.
PATCH_MATCHES_FILENAME = "reflog-patch-matches.json"
PATCH_MATCHES_SCHEMA = 1
LS_REMOTE_TIMEOUT = 20
# How long a remote tip is trusted. The window, not the agent interval, decides how often the
# network cost is paid: recipe repos move on the order of a day, and the git agent runs every
# 90 minutes, so re-asking every pass would buy nothing for 16x the round trips.
REMOTE_TIP_TTL_HOURS_DEFAULT = 12
# Scheduled runs ask every repo's upstream unless `GitAskUpstream` is off. On, because a checkout
# that is silently behind is the larger risk than a hostile repo config, and the second is what
# the allowlist, the ssh override and the pre-flight below exist for. Off stops non-recipe repos
# only: recipe repos stay under `GitRemoteTipTTLHours` alone, as decision 18 put them.
ASK_UPSTREAM_DEFAULT = True
# Remote names that mean "the project this checkout is a fork of", `GitProjectRemotes`, first
# match wins. Only names somebody chose: `upstream` is the convention GitHub's fork docs teach,
# and of 99 repos measured here 13 had one, while `wip` and `fork` were each one repo's own
# arrangement and say nothing about which remote is the project.
PROJECT_REMOTES_DEFAULT: Tuple[str, ...] = ("upstream",)
# The project question is always the remote's HEAD: its default branch, whatever it is named.
PROJECT_REF = "HEAD"
# What being behind the project adds to `problems` for an executed repo, as `<n> behind project
# <remote>`. Matched by `classify_repo`, so a repo whose only problem is this one is filed here.
PROJECT_BEHIND_PROBLEM = "behind project"
# What a `git status` that exits non-zero adds to `problems`. A tree nobody could read is not a
# clean one, and git's own error - a torn index, a permission - is what names the fix.
STATUS_UNREAD_PROBLEM = "git status failed, so uncommitted changes are unknown"
# What `behind` rests on, recorded per repo as `upstream_state`. Only `asked` is believed: a
# remote-tracking ref is exactly as old as the last fetch, and reading its zero as "level" is the
# fallback-read-as-measurement that `upstream_divergence`'s docstring already forbids.
UPSTREAM_ASKED = "asked"  # a live tip compared: ls-remote inside the TTL, or this pass's fetch
UPSTREAM_STALE = "stale"  # policy declined to ask, so only the remote-tracking ref stands in
UPSTREAM_NOT_ASKED = "not_asked"  # asking failed, the pre-flight refused it, or had no target
UPSTREAM_DECLINED = "declined"  # the repo is in `GitUpstreamSkipRepos`, so it is never asked
# Why a repo's upstream was not asked, as keys a consumer can match; `upstream_skip_detail`
# has the prose.
SKIP_NOT_A_REPO = "not_a_repository"
SKIP_UNCHECKED = "unchecked_by_you"
# The detail for SKIP_UNCHECKED, word for word, because the app names the same place.
UNCHECKED_DETAIL = "skipped by GitUpstreamSkipRepos"
# Light 2's details line for a repo `GitIgnoreRepos` names, which nothing inspects.
PARKED_DETAIL = "parked (GitIgnoreRepos)"
SKIP_TTL_ZERO = "remote_tip_ttl_zero"
SKIP_ASK_OFF = "ask_upstream_off"
SKIP_DETACHED = "detached_head"
SKIP_NO_UPSTREAM = "no_upstream"
SKIP_UNSAFE_VALUE = "unsafe_config_value"
SKIP_NO_REMOTE = "no_remote"
SKIP_REMOTE_HELPER = "remote_helper"
SKIP_PROTOCOL = "protocol_not_allowed"
SKIP_ASK_FAILED = "ask_failed"
SKIP_REF_MISSING = "ref_not_on_remote"
SKIP_COMPARE_FAILED = "compare_failed"
SKIP_NOT_INSPECTED = "not_inspected"
# The two a setting decided, which is what separates `stale` from `not_asked`.
POLICY_SKIPS = (SKIP_TTL_ZERO, SKIP_ASK_OFF)
# The one the operator decided for a single repo, which is `declined` rather than `stale`: no
# tracking ref stands in for an answer nobody wanted, and no fetch age does either.
DECLINED_SKIPS = (SKIP_UNCHECKED,)
# Skips that are the pre-flight declining a repo's config. Their rows hand over the config that
# caused them, never `ls-remote`: pasted into a shell, that runs without this daemon's allowlist.
PREFLIGHT_SKIPS = (SKIP_UNSAFE_VALUE, SKIP_REMOTE_HELPER, SKIP_PROTOCOL)
# Every key the pre-flight and the target read, in one `--get-regexp` that executes nothing.
PREFLIGHT_CONFIG_PATTERN = (
    r"^(core\.sshcommand|core\.askpass|credential\.(.*\.)?helper"
    r"|remote\..*\.(url|uploadpack|vcs)|url\..*\.insteadof|branch\..*\.(remote|merge))$"
)
# Every key the inspection reads from a repo's config, in one `--get-regexp` per repo: the
# identity commits would be made with, which remote the branch pushes to, and the remote names
# that say whether a repo whose question was never framed has a project remote. Without
# `--show-scope`, because nothing here is judged by who wrote it.
LOCAL_CONFIG_PATTERN = r"^(user\.email|remote\..*\.url|branch\..*\.remote)$"
# A remote's URL key, as `git config` lowercases the section and key: multi-valued.
REMOTE_URL_KEY = re.compile(r"^remote\..*\.url$")
# Config written by the repository itself. `command` is this daemon's own `-c`, and `global` and
# `system` are the operator's: neither is a checkout handing git something to run.
REPO_SCOPES = ("local", "worktree")
# The operator's own scopes, whose credential helpers and askPass a repo in
# `GitOverrideRepoHelpers` keeps: replayed in this order after the reset, as git would read them.
OPERATOR_SCOPES = ("system", "global")
# Said on a row whose ask or fetch ran without the repo's own login helpers, so a failure
# names the setting that made it.
HELPERS_OVERRIDDEN_NOTE = "with this repo's credential helpers overridden (GitOverrideRepoHelpers)"
# `<helper>::<address>` hands the remote to git-remote-<helper>; `scheme://` names a transport,
# and an unknown scheme is a helper by that name. Both are how git itself reads a URL.
HELPER_URL = re.compile(r"^([A-Za-z0-9][A-Za-z0-9+.-]*)::")
SCHEME_URL = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*)://")
SSH_SCHEMES = ("ssh", "git+ssh", "ssh+git")
# A tip comes off the network, and goes back to git as a revision: hex only, so nothing a server
# says can be read as an option.
HEX_SHA = re.compile(r"[0-9a-f]{4,64}")
# git's stderr can contain a URL, and a URL can contain a token. `URL_START` is a remote URL's
# start, `[<helper>::]<scheme>://`, the only place `redact_remote_url` reads a URL from;
# `URL_IN_TEXT` is a URL anywhere in free text, up to whitespace or a quote.
URL_START = re.compile(r"^((?:[A-Za-z0-9][A-Za-z0-9+.-]*::)?([A-Za-z][A-Za-z0-9+.-]*)://)")
URL_IN_TEXT = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"]+")
SECONDS_PER_DAY = 86400
# Uncommitted changes touched inside this window are work in progress, not rot: reported, never
# a failure. Seven days spans a weekend plus a couple of days of not getting back to something,
# which is the shape of ordinary interruption rather than abandonment. Decision
# *Recent uncommitted work is not rot*.
DIRTY_GRACE_DAYS_DEFAULT = 7
# Where a repo's newest activity was read, recorded as `work_source`; the third is
# `agent_sessions.SOURCE`. The phrases are what a row says after "worked on today".
WORK_SOURCE_DIRTY = "dirty"
WORK_SOURCE_COMMIT = "commit"
WORK_SOURCE_PHRASES = {
    WORK_SOURCE_DIRTY: "uncommitted changes",
    WORK_SOURCE_COMMIT: "commit",
    agent_sessions.SOURCE: "agent session",
}
# Porcelain v2's `<sub>` field is four characters: `N...` for an ordinary path, or `S<c><m><u>`
# for a submodule, where `c` is `C` when the recorded commit changed, `m` is `M` when its
# contents are modified, and `u` is `U` when it has untracked files. Only the first means
# *this* repository has a tracked change; the other two are somebody else's repository being
# untidy inside ours.
SUBMODULE_FIELD_PREFIX = "S"
SUBMODULE_COMMIT_CHANGED = "C"
# Where porcelain v2 puts the path in each kind of changed entry: `1` ordinary, `2` renamed or
# copied (one more field, the score), `u` unmerged (three stages of modes and hashes). The path
# is the last field and may contain spaces, so it is split off as the remainder.
STATUS_PATH_FIELD = {"1": 8, "2": 9, "u": 10}
# `status --branch` names an unborn branch in `branch.head` and marks it in `branch.oid`;
# `rev-parse --abbrev-ref HEAD` fails there, and the inspection reads both the same way.
STATUS_UNBORN_OID = "(initial)"
STATUS_DETACHED_HEAD = "(detached)"
# What a row says of a branch with no commit yet (`unborn_record`), alone when its tree is
# empty, which is nothing to lose and no problem.
UNBORN_PHRASE = "no commits yet"
UNBORN_EMPTY = UNBORN_PHRASE + ", empty"
# `tree_status`'s answer: the branch, `upstream_divergence`'s (behind, ahead, note) or None for
# a `branch.ab` line it could not read, (dirty paths, days since the newest), and how many
# untracked paths it left out as a tracked file's case twin (`case_twins`).
TreeStatus = Tuple[Optional[str], Optional[Tuple[int, int, Optional[str]]], Tuple[int, int], int]
# How long since your own last commit before a checkout stops being a working repository. A
# year rather than a month: seasonal work on a repo is still work, and what sits on the other
# side of this line is only ever a suggestion about disk.
OWN_COMMIT_STALE_DAYS_DEFAULT = 365
# Returned by `days_since_own_commit` when the identity has authored nothing here. A sentinel
# rather than None, because "never" is evidence and "could not tell" is not.
NEVER_COMMITTED = -1
# `local_work`: the one thing that matters most before somebody deletes a checkout, so the
# precedence is what deleting would lose first and least recoverably. Matched by the app.
LOCAL_WORK_UNPUSHED = "unpushed commits"
LOCAL_WORK_STASH = "stash"
LOCAL_WORK_UNCOMMITTED = "uncommitted changes"
LOCAL_WORK_UNKNOWN = "unknown"
LOCAL_WORK_NONE = "none"
# What a checkout with nothing of its own holds when the submodule walk found something inside
# a submodule: what `rm -rf` would delete, as surely as the parent's own uncommitted changes.
LOCAL_WORK_SUBMODULES = "work in submodules"
# `local_work` -> (`status_label`, the git arguments that show what deleting the checkout would
# lose). One look per value rather than every look chained, so the button says what it is for.
# `none` has nothing to show; an empty command is how the app knows to hide the button. HEAD is
# in the commit look so a detached HEAD's commits, which are on no branch, show too. Commits a
# reset or a deleted branch left reachable only from a reflog are appended per repo by
# `local_work_commands`: `--reflog` would also list what a remote's force push left behind.
LOCAL_WORK_LOOKS: Dict[str, Tuple[str, str]] = {
    LOCAL_WORK_UNPUSHED: (
        "See the commits no remote has",
        "log --oneline --branches HEAD --not --remotes",
    ),
    LOCAL_WORK_STASH: ("See the stash", "stash list"),
    LOCAL_WORK_UNCOMMITTED: ("See the uncommitted changes", "status --short"),
    LOCAL_WORK_UNKNOWN: ("Look by hand", "status --short --branch"),
    # No look: `submodule foreach` shows nothing for an embedded repository, a retired or
    # deinitialized submodule, or a commit only a reflog reaches, and the detail names each.
    LOCAL_WORK_SUBMODULES: ("", ""),
    LOCAL_WORK_NONE: ("", ""),
}
# Leads a linked worktree's detail, because its commands are not a clone's, and because its
# `local_work` leaves out the shared repository's branches and stash, which a reader of the main
# checkout's record sees counted there.
WORKTREE_DETAIL = (
    "a linked worktree of {}: its branches and stash stay there when it is removed, and its"
    " uncommitted changes and commits only its own HEAD reaches do not"
)
# A reflog selector dated before any entry, which git answers with the value the ref had before
# its first entry: what a clone set a remote-tracking ref to, and in no `log -g` line. `@{<n>}`
# past the last entry names the same value, but is fatal for a reflog that began at nothing.
BEFORE_ANY_REFLOG_ENTRY = "@{1970-01-02 00:00:00 +0000}"
# The newest remote commits a reflog-only commit's patch is compared with. A rebased copy is
# among the commits the rebase pulled, so it is recent. The patch text goes from `git log -p` to
# `git patch-id` through a pipe and never enters this process (`git_piped`): 4250 remote commits
# since a commit 2000 behind munki's master were 34 MB and 1.2s, the newest 1000 0.45s.
PATCH_COMPARISON_LIMIT = 1000
# Said on every repo, because "none" beside `rm -rf` would otherwise be read as covering them.
IGNORED_FILES_NOTE = "ignored files (like .env) are not checked"
FETCH_TIMEOUT = 90
FALLBACK_DEFAULT_BRANCHES = ("main", "master")
# What one step of the directory walk found. The walk is planned first and inspected second so
# the ~5 git subprocesses each repo costs can overlap; the plan is what fixes the reporting order
# up front, so the details read the same however the threads finish.
ENTRY_MISSING_ROOT = "missing_root"
ENTRY_ROOT = "root"
ENTRY_NON_GIT = "non_git"
ENTRY_IGNORED = "ignored"
ENTRY_REPO = "repo"
# A configured root that is not a folder on this Mac: walked past, said, and never a failure.
MISSING_ROOT_DETAIL = "not found, so not walked (Settings → Setup edits the list)"


class PatchMatches(TypedDict):
    """`reflog-patch-matches.json` as read (`known`) and this run's answers (`used`), each a
    `patch_match_key` to the sorted commits a remote has a copy of. Only `used` is saved, so the
    file holds the answers the last run asked for and no more."""

    known: Dict[str, List[str]]
    used: Dict[str, List[str]]


class WalkEntry(TypedDict):
    """One directory the walk classified. `name` is what the details call it, path is on disk."""

    kind: str
    name: str
    path: str


class RepoOutcome(TypedDict):
    """One repo's inspection, complete in itself.

    Nothing is accumulated while the walk runs: a worker returns everything the tally needs and
    the aggregation happens afterwards, on one thread, in plan order.
    """

    path: str
    name: str
    problems: List[str]
    description: str
    record: Dict[str, Any]
    seconds: float


class RemoteAnswer(TypedDict):
    """What asking one remote one question produced, or why nothing was asked.

    `remote` and `ref` are the question, `sha` the answer, and a skip reason is always stated
    rather than left as an absence a reader has to interpret.
    """

    remote: str
    ref: str
    sha: str
    asked_epoch: int
    from_cache: bool
    skip_reason: str
    skip_detail: str
    warnings: List[str]


class UpstreamAnswer(RemoteAnswer):
    """One repo's answers: its branch's own upstream, and `project`, the project it was forked from.

    Every repo walked gets one. `project` with neither a remote nor a reason is a repo with no
    project question; no remote beside a reason is a question a setting or the skip list stopped
    before the config was read, and the inspection reads the remote names locally to say whether
    there was a project to leave unasked.
    """

    project: RemoteAnswer


def remote_tip_ttl_hours(config: Dict[str, Any]) -> float:
    """Hours a cached remote tip stays trusted. 0 disables every `ls-remote`, not `fetch_first`."""
    return float(config.get("git", {}).get("remote_tip_ttl_hours", REMOTE_TIP_TTL_HOURS_DEFAULT))


def ask_upstream_enabled(config: Dict[str, Any]) -> bool:
    """Whether a scheduled run may ask a non-recipe repo's upstream. `GitAskUpstream`."""
    return bool(config.get("git", {}).get("ask_upstream", ASK_UPSTREAM_DEFAULT))


def project_remotes(config: Dict[str, Any]) -> List[str]:
    """`GitProjectRemotes`, in order. A bare string is one name, and a blank entry is dropped."""
    configured = config.get("git", {}).get("project_remotes", list(PROJECT_REMOTES_DEFAULT))
    entries = [configured] if isinstance(configured, str) else configured
    if not isinstance(entries, (list, tuple)):
        return []
    # A list comprehension over the configured names, keeping order and dropping blanks.
    return [entry.strip() for entry in entries if isinstance(entry, str) and entry.strip()]


def normalized_repo_path(path: str) -> str:
    """One spelling of a path, so the skip list and the walk agree on which repo is meant.

    `realpath` because a root can be reached through a symlink and the app writes whichever
    spelling the record had; the trailing separator goes because a pasted path has one.
    """
    resolved = os.path.realpath(os.path.expanduser(path))
    return resolved.rstrip(os.sep) or os.sep


def is_checkout(path: str) -> bool:
    """Whether `path` contains `.git`, whichever kind: a clone has a directory there, and a linked
    worktree a one-line file naming its gitdir. Testing for the directory alone filed every
    linked worktree as not a repository, so nothing about it was ever read."""
    return os.path.exists(os.path.join(path, ".git"))


def upstream_skip_repos(config: Dict[str, Any]) -> Set[str]:
    """`GitUpstreamSkipRepos`, normalized."""
    return repo_path_setting(config, "upstream_skip_repos")


def override_helper_repos(config: Dict[str, Any]) -> Set[str]:
    """`GitOverrideRepoHelpers`, normalized: repos asked without their own credential helpers.

    Stored as exceptions, so a repo nobody named keeps today's behavior and its own helper runs.
    """
    return repo_path_setting(config, "override_repo_helpers")


def repo_path_setting(config: Dict[str, Any], key: str) -> Set[str]:
    """A `git` list of repo paths, normalized. A bare string is one path, and an empty entry is
    dropped: `realpath("")` is the working directory, which no setting names."""
    configured = config.get("git", {}).get(key, [])
    entries = [configured] if isinstance(configured, str) else configured
    if not isinstance(entries, (list, tuple)):
        return set()
    # A set comprehension over the configured strings, skipping blanks and anything else.
    return {
        normalized_repo_path(entry) for entry in entries if isinstance(entry, str) and entry.strip()
    }


def unanswered(
    reason: str,
    detail: str,
    remote: str = "",
    ref: str = "",
    warnings: Optional[List[str]] = None,
) -> RemoteAnswer:
    """One question's answer that is a reason: nothing was asked, or asking produced no tip."""
    return {
        "remote": remote,
        "ref": ref,
        "sha": "",
        "asked_epoch": 0,
        "from_cache": False,
        "skip_reason": reason,
        "skip_detail": detail,
        "warnings": list(warnings or []),
    }


def unasked(
    reason: str,
    detail: str,
    remote: str = "",
    ref: str = "",
    warnings: Optional[List[str]] = None,
    project: Optional[RemoteAnswer] = None,
) -> UpstreamAnswer:
    """A repo's answer that is a reason. Without `project`, the project question was stopped
    by the same reason before it was framed."""
    return with_project(
        unanswered(reason, detail, remote, ref, warnings), project or unanswered(reason, detail)
    )


def with_project(own: RemoteAnswer, project: RemoteAnswer) -> UpstreamAnswer:
    """The repo's answer: its own upstream's fields, and the project's answer beside them."""
    return {
        "remote": own["remote"],
        "ref": own["ref"],
        "sha": own["sha"],
        "asked_epoch": own["asked_epoch"],
        "from_cache": own["from_cache"],
        "skip_reason": own["skip_reason"],
        "skip_detail": own["skip_detail"],
        "warnings": own["warnings"],
        "project": project,
    }


def answer_warnings(answer: UpstreamAnswer) -> List[str]:
    """Both questions' pre-flight warnings, each once: the repo-wide ones come back from both."""
    # A list comprehension keeping the project's warnings that its own upstream did not raise.
    project_only = [
        warning for warning in answer["project"]["warnings"] if warning not in answer["warnings"]
    ]
    return list(answer["warnings"]) + project_only


def upstream_answers(
    repo_paths: List[str],
    git_path: str,
    support_dir: str,
    config: Dict[str, Any],
    override_path: str = "",
    ssh_session: Optional[ssh_multiplex.Session] = None,
) -> Dict[str, UpstreamAnswer]:
    """One answer per repo: the settings decide who may be asked, then those are asked.

    Recipe repos are asked whatever `GitAskUpstream` says, because decision 18 put them under
    `GitRemoteTipTTLHours` alone and the fallback they have reports a clock. `override_path` is
    the one repo a `--recheck ... --path` names, asked even with the preference off: one repo
    somebody chose is a different risk from a sweep. A TTL of 0 still stops it, since that
    setting disables `ls-remote` outright. A path with no checkout is answered without spawning git.

    `GitUpstreamSkipRepos` outranks all of that, `override_path` and recipe repos included. It is
    the operator's answer for that one repo, so a re-check of it is the same repo and the same
    answer, and a click on *Re-check This* must not use credentials somebody switched off.

    The project question (`GitProjectRemotes`) is the same policy's: a repo asked here has its
    project asked beside its upstream, and every reason above stops both.

    `GitOverrideRepoHelpers` changes how a repo is asked, never whether: its asks run with only
    the operator's credential helpers, so one that needed its own reads not asked, with git's
    reason, rather than level.

    `ssh_session` is a light run's: its asks over ssh share one login per host, except those of a
    repo in `GitOverrideRepoHelpers`. A re-check passes none, since one repo has nothing to share.
    """
    ttl_hours = remote_tip_ttl_hours(config)
    asking = ask_upstream_enabled(config)
    skipped = upstream_skip_repos(config)
    answers: Dict[str, UpstreamAnswer] = {}
    askable: List[str] = []
    for repo_path in repo_paths:
        if not is_checkout(repo_path):
            answers[repo_path] = unasked(SKIP_NOT_A_REPO, "no checkout at this path")
        elif skipped and normalized_repo_path(repo_path) in skipped:
            answers[repo_path] = unasked(SKIP_UNCHECKED, UNCHECKED_DETAIL)
        elif ttl_hours <= 0:
            answers[repo_path] = unasked(SKIP_TTL_ZERO, "GitRemoteTipTTLHours is 0")
        elif asking or RECIPE_REPO_MARKER in repo_path or repo_path == override_path:
            askable.append(repo_path)
        else:
            answers[repo_path] = unasked(SKIP_ASK_OFF, "GitAskUpstream is off")
    remotes = project_remotes(config)
    overridden = override_helper_repos(config)
    # A partial only with a session, so a stand-in for the resolver without one still answers.
    resolve = (
        functools.partial(resolve_remote_tips, ssh_session=ssh_session)
        if ssh_session is not None
        else resolve_remote_tips
    )
    answers.update(resolve(askable, git_path, support_dir, ttl_hours, remotes, overridden))
    return answers


def resolve_remote_tips(
    repo_paths: List[str],
    git_path: str,
    support_dir: str,
    ttl_hours: float,
    project_remote_names: Sequence[str] = (),
    overridden: Optional[Set[str]] = None,
    ssh_session: Optional[ssh_multiplex.Session] = None,
) -> Dict[str, UpstreamAnswer]:
    """Cached tips where the cache has the same question, topped up by asking the rest.

    The question is worked out for every repo, cached or not. It costs config reads that execute
    nothing; it is what says whether a cached entry still answers it, since a branch switched
    after the ask is a different question; and the pre-flight's warnings belong on the row
    whether or not this pass spent a round trip. A repo with a project remote has two questions,
    each cached under its own key and each reused only for the question it answered.
    """
    if ttl_hours <= 0 or not repo_paths:
        return {}
    cached = load_remote_tips(support_dir, ttl_hours)

    def answer(repo_path: str) -> Tuple[str, UpstreamAnswer]:
        return repo_path, ask_one_upstream(
            repo_path,
            git_path,
            cached.get(repo_path),
            cached.get(PROJECT_TIP_KEY_PREFIX + repo_path),
            project_remote_names,
            normalized_repo_path(repo_path) in (overridden or set()),
            ssh_session,
        )

    answers = dict(dtcommon.in_parallel(answer, repo_paths))
    # Only what was asked this pass goes back in, each at the epoch it was asked; an entry nobody
    # re-asked keeps its own.
    fresh: Dict[str, Tuple[str, int, str]] = {}
    for path, found in answers.items():
        questions: List[Tuple[str, RemoteAnswer]] = [
            (path, found),
            (PROJECT_TIP_KEY_PREFIX + path, found["project"]),
        ]
        for key, asked in questions:
            if asked["sha"] and not asked["from_cache"]:
                fresh[key] = (
                    asked["sha"],
                    asked["asked_epoch"],
                    "{} {}".format(asked["remote"], asked["ref"]),
                )
    if fresh:
        cached.update(fresh)
        save_remote_tips(support_dir, cached)
    return answers


def load_remote_tips(support_dir: str, ttl_hours: float) -> Dict[str, Tuple[str, int, str]]:
    """Cached tips still inside the window: repo path -> (sha, when asked, the question asked).

    The timestamp comes back out with the sha because it has to go back in unchanged. Per-entry
    expiry is the whole point of the cache - a repo asked about ten minutes ago must not have
    its age reset by another repo being asked now - and re-stamping on save quietly undid it.
    The question, `<remote> <ref>`, is compared before an answer is reused; an entry without
    one is skipped rather than guessed at.
    """
    if not support_dir:
        # Joined onto "", the file name is relative, and the cache read would be whatever the
        # working directory happens to contain.
        return {}
    try:
        with open(os.path.join(support_dir, REMOTE_TIPS_FILENAME)) as handle:
            stored = json.load(handle)
    except (OSError, ValueError):
        return {}
    now = int(time.time())
    fresh: Dict[str, Tuple[str, int, str]] = {}
    for repo_path, entry in (stored.get("tips") or {}).items():
        if not isinstance(entry, dict) or not entry.get("sha") or not entry.get("question"):
            continue
        checked = entry.get("checked_epoch")
        if isinstance(checked, int) and now - checked <= ttl_hours * 3600:
            fresh[str(repo_path)] = (str(entry["sha"]), checked, str(entry["question"]))
    return fresh


def ask_one_upstream(
    repo_path: str,
    git_path: str,
    cached: Optional[Tuple[str, int, str]],
    cached_project: Optional[Tuple[str, int, str]] = None,
    project_remote_names: Sequence[str] = (),
    override_helpers: bool = False,
    ssh_session: Optional[ssh_multiplex.Session] = None,
) -> UpstreamAnswer:
    """Both questions for one repo, framed from one config read, each pre-flighted and then
    answered from the cache or the remote.

    `override_helpers` is the repo's `GitOverrideRepoHelpers` entry: both asks then run with
    `helper_override_arguments`, built from the same config read.
    """
    needs_entries = bool(project_remote_names) or override_helpers
    entries = remote_config(repo_path, git_path) if needs_entries else None
    overrides = helper_override_arguments(entries or []) if override_helpers else []
    remote, ref, reason, detail, warnings = upstream_question(
        repo_path, git_path, entries, override_helpers
    )
    project_remote, project_reason, project_detail, project_warnings = project_question(
        repo_path,
        git_path,
        entries or [],
        remote,
        reason,
        project_remote_names,
        override_helpers,
    )
    return with_project(
        ask_remote(
            repo_path,
            git_path,
            remote,
            ref,
            reason,
            detail,
            warnings,
            cached,
            overrides,
            ssh_session,
        ),
        ask_remote(
            repo_path,
            git_path,
            project_remote,
            PROJECT_REF if project_remote else "",
            project_reason,
            project_detail,
            project_warnings,
            cached_project,
            overrides,
            ssh_session,
        ),
    )


def ask_remote(
    repo_path: str,
    git_path: str,
    remote: str,
    ref: str,
    reason: str,
    detail: str,
    warnings: List[str],
    cached: Optional[Tuple[str, int, str]],
    overrides: Sequence[str] = (),
    ssh_session: Optional[ssh_multiplex.Session] = None,
) -> RemoteAnswer:
    """One framed question: its skip reason, the cache when it has this question, or the remote.

    No remote and no reason is a repo with no such question, which is answered as exactly that.
    `overrides` is `helper_override_arguments`'s, for a repo in `GitOverrideRepoHelpers`.
    `ssh_session` is a light run's, through which an ask over ssh shares its host's login.
    """
    if reason or not remote:
        return unanswered(reason, detail, remote, ref, warnings)
    if cached and cached[2] == "{} {}".format(remote, ref):
        return {
            "remote": remote,
            "ref": ref,
            "sha": cached[0],
            "asked_epoch": cached[1],
            "from_cache": True,
            "skip_reason": "",
            "skip_detail": "",
            "warnings": warnings,
        }
    asked_at = int(time.time())
    if ssh_session is None:
        sha, reason, detail = query_remote_tip(repo_path, git_path, remote, ref, overrides)
    else:
        sha, reason, detail = ssh_session_call(
            ssh_session,
            repo_path,
            git_path,
            remote,
            bool(overrides),
            # A lambda: the ask itself, run with whichever ssh command the session hands it.
            lambda command: with_ssh_command(query_remote_tip, command)(
                repo_path, git_path, remote, ref, overrides
            ),
        )
    if not sha:
        return unanswered(reason, detail, remote, ref, warnings)
    return {
        "remote": remote,
        "ref": ref,
        "sha": sha,
        "asked_epoch": asked_at,
        "from_cache": False,
        "skip_reason": "",
        "skip_detail": "",
        "warnings": warnings,
    }


def with_ssh_command(function: Callable[..., Result], command: str) -> Callable[..., Result]:
    """`function` with `ssh_command=command` bound, or as it is for "", the default command.

    Bound only when set, so a stand-in for `git` or `query_remote_tip` written before the session
    existed answers an ask made without one exactly as before.
    """
    return functools.partial(function, ssh_command=command) if command else function


def ssh_session_call(
    ssh_session: ssh_multiplex.Session,
    repo_path: str,
    git_path: str,
    remote: str,
    own_login: bool,
    call: Callable[[str], Result],
) -> Result:
    """`call` through the session when `remote`'s URL is ssh, else with "", the default command.

    The URL is read again with `git remote get-url`, which applies `url.*.insteadOf` as the ask
    will, and executes nothing. `own_login` is the repo's `GitOverrideRepoHelpers` entry.
    """
    code, stdout, _ = git(repo_path, ["remote", "get-url", "--", remote], git_path)
    url = stdout.strip() if code == 0 else ""
    if url and url_transport(url) == (False, "ssh"):
        return ssh_session.ask(url, own_login, call)
    # Empty is `git()`'s own `SSH_COMMAND`, so the ask is exactly the one made without a session.
    return call("")


def upstream_question(
    repo_path: str,
    git_path: str,
    entries: Optional[List[Tuple[str, str, str]]] = None,
    override_helpers: bool = False,
) -> Tuple[str, str, str, str, List[str]]:
    """(remote, ref, skip reason, its detail, warnings), from reads that execute nothing.

    `entries` is `remote_config`'s, read here when the caller has not already read it.
    `override_helpers` changes only what the warnings say will run.
    """
    if entries is None:
        entries = remote_config(repo_path, git_path)
    remote, ref, reason, detail = upstream_target(repo_path, git_path, entries)
    if reason:
        return remote, ref, reason, detail, []
    reason, detail, warnings = preflight(repo_path, git_path, remote, entries, override_helpers)
    return remote, ref, reason, detail, warnings


def remote_config(repo_path: str, git_path: str) -> List[Tuple[str, str, str]]:
    """(scope, key, value) for every key the questions and the pre-flight read.

    One `--get-regexp` serves the target, the project and the pre-flight of each. `-z` because a
    key can contain spaces - a `url.<base>.insteadOf` base is any string - so neither a space nor a
    newline can be trusted to separate it from its value.
    """
    code, stdout, _ = git(
        repo_path,
        ["config", "-z", "--show-scope", "--get-regexp", PREFLIGHT_CONFIG_PATTERN],
        git_path,
    )
    entries: List[Tuple[str, str, str]] = []
    # `scope NUL key LF value NUL`, repeated; exit 1 only means nothing matched.
    tokens = stdout.split("\0") if code == 0 else []
    for index in range(0, len(tokens) - 1, 2):
        key, _, value = tokens[index + 1].partition("\n")
        entries.append((tokens[index], key, value))
    return entries


def project_question(
    repo_path: str,
    git_path: str,
    entries: List[Tuple[str, str, str]],
    own_remote: str,
    own_reason: str,
    project_remote_names: Sequence[str],
    override_helpers: bool = False,
) -> Tuple[str, str, str, List[str]]:
    """(remote, skip reason, detail, warnings) for the project question, or all empty for none.

    The project is the first remote in `GitProjectRemotes` order the repo has. It is asked
    `<remote> HEAD`, the project's default branch, and goes through the same pre-flight as the
    branch's own upstream, since its URL is the same repository's config handing git a transport.
    A project that is the branch's own `@{u}` remote is already being asked, so it is no second
    question; a recipe repo has none, because `autopkg repo-update` pulls its origin and nothing
    else. A detached HEAD keeps the name and asks nothing: nothing is compared past it.
    """
    if not project_remote_names or RECIPE_REPO_MARKER in repo_path:
        return "", "", "", []
    remote = project_remote_name(entries, own_remote, project_remote_names)
    if not remote:
        return "", "", "", []
    if own_reason == SKIP_DETACHED:
        return remote, SKIP_DETACHED, "detached HEAD, so nothing to compare the project with", []
    if remote.startswith("-"):
        return remote, SKIP_UNSAFE_VALUE, "the project remote's name reads as an option", []
    reason, detail, warnings = preflight(repo_path, git_path, remote, entries, override_helpers)
    return remote, reason, detail, warnings


def project_remote_name(
    entries: List[Tuple[str, str, str]], own_remote: str, project_remote_names: Sequence[str]
) -> str:
    """The first listed remote this config defines, unless it is the branch's own remote."""
    # A set comprehension over `remote.<name>.url` keys, giving each name; a name can contain dots.
    defined = {
        key[len("remote.") : -len(".url")]
        for _, key, _ in entries
        if key.startswith("remote.") and key.endswith(".url")
    }
    # A list comprehension over the preference, in its order, keeping the remotes defined here.
    listed = [name for name in project_remote_names if name in defined]
    if not listed or listed[0] == own_remote:
        return ""
    return listed[0]


def upstream_target(
    repo_path: str, git_path: str, entries: List[Tuple[str, str, str]]
) -> Tuple[str, str, str, str]:
    """(remote, ref, skip reason, detail): what to ask, which is the branch's own upstream.

    The remote's HEAD is the wrong question for a topic branch, and for a fork whose branch
    tracks a remote other than origin, so a repo is asked about exactly the ref `@{u}` names.
    Recipe repos keep asking `origin HEAD`: `autopkg repo-update` pulls the remote's default,
    so that is the question their staleness is about.

    Both values come off the repository's own config and go to git as arguments, so a remote
    that reads as an option or a merge ref outside `refs/` is declined rather than passed on.
    """
    if RECIPE_REPO_MARKER in repo_path:
        return "origin", "HEAD", "", ""
    code, stdout, _ = git(repo_path, ["symbolic-ref", "--quiet", "--short", "HEAD"], git_path)
    branch = stdout.strip() if code == 0 else ""
    if not branch:
        return "", "", SKIP_DETACHED, "detached HEAD, so there is no branch upstream to ask about"
    # git lists the scopes lowest first and the last value wins, as it does for git itself.
    values = {key: value for _, key, value in entries}
    remote = values.get("branch.{}.remote".format(branch), "")
    ref = values.get("branch.{}.merge".format(branch), "")
    if not remote or not ref or remote == ".":
        return "", "", SKIP_NO_UPSTREAM, "{} has no remote upstream to ask".format(branch)
    if remote.startswith("-") or not ref.startswith("refs/"):
        return (
            "",
            "",
            SKIP_UNSAFE_VALUE,
            ("branch.{}.remote and .merge do not name a remote and a ref".format(branch)),
        )
    # git also takes a URL there, credential and all, which would be stored as the remote's
    # name and echoed by every note that names it: only a configured remote's name goes on.
    prefix = "remote.{}.".format(remote)
    if not any(key.startswith(prefix) for key in values):
        return (
            "",
            "",
            SKIP_NO_UPSTREAM,
            "branch.{}.remote is not a configured remote, so it is not asked".format(branch),
        )
    return remote, ref, "", ""


def preflight(
    repo_path: str,
    git_path: str,
    remote: str,
    entries: List[Tuple[str, str, str]],
    override_helpers: bool = False,
) -> Tuple[str, str, List[str]]:
    """(skip reason, detail, warnings) for one repo's config, before anything is asked.

    Its job is explaining, not preventing. The allowlist in `git()` already refuses every remote
    helper and every transport but https and ssh - measured on git 2.54, a helper on PATH runs by
    default and does not run under the list - and its `-c core.sshCommand` already outranks a
    repo-local one, which otherwise executes on any ssh remote. Without this, a refused repo
    would read as an ordinary failure; with it, the row names the config that caused it.

    `git remote get-url` applies `url.*.insteadOf` and stops there, so a benign URL rewritten
    into a helper is seen the way git would see it, where reading `remote.origin.url` sees only
    the benign half. Nothing a repo's config says is echoed back but key names: a URL can contain
    a token and an `insteadOf` base can be a command line.

    A repo-local credential helper or askPass is warned about either way: for a repo the
    operator left unsafe it runs if the remote asks to log in, and for one in
    `GitOverrideRepoHelpers` the row says it was overridden, which is why a log-in can fail.
    """
    warnings: List[str] = []
    raw_url = ""
    vcs = ""
    credential_helper_warned = False
    # What happens to a repo's own login helpers, which the operator decides per repo.
    fate = (
        "overridden for the ask (GitOverrideRepoHelpers)"
        if override_helpers
        else "it runs if the remote asks to log in"
    )
    for scope, key, value in entries:
        if key == "core.sshcommand" and scope in REPO_SCOPES:
            warnings.append("repo config sets core.sshCommand; overridden for every git call here")
        # Both execute when an https remote asks for credentials, measured against a loopback
        # server answering 401: a repo-local `credential.helper` (or `credential.<url>.helper`)
        # ran, and so did a repo-local `core.askPass` with GIT_TERMINAL_PROMPT=0 set. Overridden
        # only for a repo in `GitOverrideRepoHelpers`, by `helper_override_arguments`; otherwise
        # the ask goes ahead and the row says what will run.
        elif key == "core.askpass" and scope in REPO_SCOPES:
            warnings.append("repo config sets core.askPass; " + fate)
        elif (
            key.startswith("credential.")
            and key.endswith(".helper")
            and scope in REPO_SCOPES
            and not credential_helper_warned
        ):
            credential_helper_warned = True
            warnings.append("repo config sets a credential helper; " + fate)
        elif key == "remote.{}.uploadpack".format(remote) and scope in REPO_SCOPES:
            warnings.append(
                "repo config sets remote.{}.uploadpack; overridden for the ask".format(remote)
            )
        elif key == "remote.{}.url".format(remote) and not raw_url:
            raw_url = value
        elif key == "remote.{}.vcs".format(remote):
            vcs = value
    code, stdout, _ = git(repo_path, ["remote", "get-url", "--", remote], git_path)
    effective = stdout.strip() if code == 0 else ""
    if not effective:
        return SKIP_NO_REMOTE, "no URL for a remote named {}".format(remote), warnings
    if vcs:
        return (
            SKIP_REMOTE_HELPER,
            ("remote.{}.vcs hands the remote to a remote helper".format(remote)),
            warnings,
        )
    via = " after a url.*.insteadOf rewrite" if raw_url and raw_url != effective else ""
    helper, protocol = url_transport(effective)
    if helper:
        return (
            SKIP_REMOTE_HELPER,
            ("its URL{} hands the remote to the {} remote helper".format(via, protocol)),
            warnings,
        )
    if protocol not in ALLOWED_PROTOCOLS:
        return (
            SKIP_PROTOCOL,
            ("its URL{} uses {}, which is not in the protocol allowlist".format(via, protocol)),
            warnings,
        )
    return "", "", warnings


def helper_override_arguments(entries: List[Tuple[str, str, str]]) -> List[str]:
    """`-c` pairs that leave a repo's asks only the operator's credential helpers and askPass.

    `entries` is `remote_config`'s. git keeps one helper list for every matching
    `credential.helper` and `credential.<url>.helper` and an empty value clears it, so one empty
    `-c`, which git reads after every file, drops the repo's own helpers, URL-scoped ones
    included; the system and global entries are then replayed in git's order, empty values too.
    Measured on git 2.54 against a loopback server answering 401: with these, a repo-local
    helper, URL-scoped helper and askPass did not run, and the global ones still did. An empty
    `core.askPass` is how git spells none, and stops it falling back to `SSH_ASKPASS`.

    A key containing `=` cannot be passed as `-c`, which splits at the first one, so such an
    operator helper is not replayed; the ask then fails and says the helpers were overridden.
    """
    arguments = ["-c", "credential.helper="]
    askpass = ""
    for scope, key, value in entries:
        if scope not in OPERATOR_SCOPES:
            continue
        if key.startswith("credential.") and key.endswith(".helper") and "=" not in key:
            arguments += ["-c", "{}={}".format(key, value)]
        elif key == "core.askpass":
            askpass = value
    return arguments + ["-c", "core.askPass=" + askpass]


def url_transport(url: str) -> Tuple[bool, str]:
    """(whether a remote helper takes the URL, the protocol name the allowlist knows it by).

    Read the way git reads one: `<helper>::` first, then `scheme://`, then scp-like `host:path`
    with no slash before the colon, and anything else is a local path.
    """
    helper = HELPER_URL.match(url)
    if helper:
        return True, helper.group(1)
    scheme = SCHEME_URL.match(url)
    if scheme:
        name = scheme.group(1).lower()
        return False, "ssh" if name in SSH_SCHEMES else name
    colon = url.find(":")
    slash = url.find("/")
    if colon > 0 and (slash < 0 or colon < slash):
        return False, "ssh"
    return False, "file"


def query_remote_tip(
    repo_path: str,
    git_path: str,
    remote: str = "origin",
    ref: str = "HEAD",
    overrides: Sequence[str] = (),
    ssh_command: str = "",
) -> Tuple[str, str, str]:
    """(sha, skip reason, detail): what `ref` points at on `remote`, or why there is no answer.

    No sha on any failure, deliberately: an unreachable remote means *unknown*, and reporting
    unknown as "behind" would put a finding on somebody's screen for being on a plane.

    `--` because the remote name is the repository's own config and must not be read as an
    option. `--upload-pack` because a repo-local `remote.<name>.uploadpack` names the command
    the far end runs, and only the command line outranks it: `-c` adds a second value and git
    uses the first (measured: "more than one uploadpack given, using the first").

    `overrides` is `helper_override_arguments`'s, and a failure under it says so, because a
    repo that relied on its own helper fails here for that reason alone. `ssh_command` is a
    shared ask's, from `ssh_multiplex.Session`; empty is `git()`'s own `SSH_COMMAND`.
    """
    code, stdout, stderr = with_ssh_command(git, ssh_command)(
        repo_path,
        ["ls-remote", "--upload-pack=git-upload-pack", "--", remote, ref],
        git_path,
        LS_REMOTE_TIMEOUT,
        overrides=overrides,
    )
    if code != 0:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        first = remote_note(lines[0] if lines else "", repo_path, git_path, remote)[:160]
        exited = "ls-remote exited {}".format(code)
        if overrides:
            exited += " " + HELPERS_OVERRIDDEN_NOTE
        return "", SKIP_ASK_FAILED, "{}: {}".format(exited, first or "no output")
    # A pattern matches the tail of a ref, so `refs/heads/main` also matches anything ending in
    # it; only the exact name answers the question.
    for line in stdout.splitlines():
        sha, _, name = line.partition("\t")
        if name.strip() == ref and HEX_SHA.fullmatch(sha.strip()):
            return sha.strip(), "", ""
    return "", SKIP_REF_MISSING, "{} answered without {}".format(remote, ref)


def save_remote_tips(support_dir: str, tips: Dict[str, Tuple[str, int, str]]) -> None:
    """Successes only, each keeping the epoch it was actually fetched at.

    A repo whose remote was unreachable keeps whatever it had rather than caching an empty
    answer that would suppress the next attempt. Stamping every entry with *now* on the way out
    is what made a 12-hour TTL unbounded: one expired repo triggers a save, and the save renews
    the other 32. A tip renewed without being asked is the worst kind of stale, because it is
    compared against a local HEAD that `autopkg repo-update` has since moved - so the repo the
    operator just updated is the one reported as behind its remote.
    """
    if not support_dir:
        return
    payload = {
        "generated_utc": dtcommon.utc_stamp(),
        "tips": {
            path: {"sha": sha, "checked_epoch": checked, "question": question}
            for path, (sha, checked, question) in tips.items()
            if sha
        },
    }
    # Atomic like every artifact, and best-effort: a cache that cannot be saved costs a round
    # trip next pass, never a verdict.
    tips_path = os.path.join(support_dir, REMOTE_TIPS_FILENAME)
    write_error = artifacts.write_json_atomically(tips_path, payload)
    if write_error:
        dtcommon.log("git: remote tips not cached: " + write_error)


def recipe_repo_max_age_days(config: Dict[str, Any]) -> int:
    """Days before an unfetched recipe repo is worth mentioning. 0 disables the check."""
    return int(config.get("git", {}).get("recipe_repo_max_age_days", 2))


def check_git(config: Dict[str, Any]) -> dtcommon.Light:
    """Entry point called from main(); walks each root one directory deep.

    The run's ssh asks share one login per host (`GitSSHMultiplex`), and every master the run
    opened is closed, and its socket folder deleted, however the run ends: an exception included.
    """
    ssh_session = ssh_multiplex.Session(bool(dtconfig.setting(config, "git", "ssh_multiplex")))
    try:
        return check_git_in_session(config, ssh_session)
    finally:
        ssh_session.close()
        dtcommon.log("git: ssh: " + ssh_session.summary())


def check_git_in_session(
    config: Dict[str, Any], ssh_session: ssh_multiplex.Session
) -> dtcommon.Light:
    """The Git light's run, its asks over ssh made through `ssh_session`."""
    git_config = config.get("git", {})
    roots = list(git_config.get("roots", []))
    ignore_repos = git_config.get("ignore_repos", [])
    fetch_first = bool(git_config.get("fetch_first", False))
    git_path = dependencies.resolve_path("git", config)
    max_age = recipe_repo_max_age_days(config)
    dirty_grace_days = int(git_config.get("dirty_grace_days", DIRTY_GRACE_DAYS_DEFAULT))
    own_remotes = [str(entry) for entry in git_config.get("own_remotes", [])]
    reference_floor_bytes = (
        int(dtconfig.setting(config, "git", "reference_clone_floor_mb")) * 1024 * 1024
    )
    own_commit_stale_days = int(
        git_config.get("own_commit_stale_days", OWN_COMMIT_STALE_DAYS_DEFAULT)
    )
    # Repos whose checkout is executed rather than read or built from, so being behind upstream
    # is stale behavior rather than untidiness. Matched on directory name only.
    executed_repos = {str(name).lower() for name in git_config.get("executed_repos", [])}
    if fetch_first:
        dtcommon.log(
            "git: GitFetchFirst is ON - will run `git fetch --prune` per repo, which uses your "
            "git credentials for network access and deletes stale remote-tracking refs"
        )
    mark = dtcommon.stage_mark()
    details, dependency_failures = dependencies.verify_for_light(LIGHT_KEY, config)
    mark = dtcommon.log_stage("git: dependencies", mark)
    if dependency_failures:
        return dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            False,
            dtcommon.failure_summary(dependency_failures),
            details,
            dependency_failures,
        )
    del dependency_failures  # consumed above; a failure already returned
    plan = plan_repo_walk(roots, ignore_repos)
    repo_entries = [entry for entry in plan if entry["kind"] == ENTRY_REPO]
    repo_paths = [str(entry["path"]) for entry in repo_entries]
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    answers = upstream_answers(repo_paths, git_path, support_dir, config, ssh_session=ssh_session)
    remotes = project_remotes(config)
    overridden = override_helper_repos(config)
    # Tallied per question: "upstream" is every repo's own, "project" only those framed, since a
    # repo a setting stopped was never read for whether it has a project remote at all.
    asked_live = {"upstream": 0, "project": 0}
    from_cache = {"upstream": 0, "project": 0}
    not_asked: Dict[str, Dict[str, int]] = {"upstream": {}, "project": {}}
    for repo_path, found in answers.items():
        questions: List[Tuple[str, RemoteAnswer]] = [("upstream", found)]
        if found["project"]["remote"]:
            questions.append(("project", found["project"]))
        for kind, asked in questions:
            if asked["from_cache"]:
                from_cache[kind] += 1
            elif asked["sha"]:
                asked_live[kind] += 1
            else:
                reasons = not_asked[kind]
                reasons[asked["skip_reason"]] = reasons.get(asked["skip_reason"], 0) + 1
            if asked["skip_reason"] in PREFLIGHT_SKIPS:
                dtcommon.log(
                    "git: {}: {} not asked: {}".format(
                        os.path.basename(repo_path),
                        "upstream" if kind == "upstream" else "project " + asked["remote"],
                        asked["skip_detail"],
                    )
                )
        # Logged per repo, because each one is a config somebody should look at, and there are
        # normally none of them at all.
        for warning in answer_warnings(found):
            dtcommon.log("git: {}: {}".format(os.path.basename(repo_path), warning))
    # Each skip reason with its count, so an offline pass reads as one line rather than 99. A
    # comprehension per question over its reasons, sorted so the line reads the same each run.
    skipped = {
        kind: ", ".join("{} {}".format(count, reason) for reason, count in sorted(counts.items()))
        for kind, counts in not_asked.items()
    }
    framed_projects = (
        asked_live["project"] + from_cache["project"] + sum(not_asked["project"].values())
    )
    mark = dtcommon.log_stage(
        "git: upstream",
        mark,
        "{}, {} asked live, {} from cache, not asked: {}; {} among them, {} asked live, {} "
        "from cache, not asked: {}".format(
            dtcommon.counted(len(repo_paths), "repo"),
            asked_live["upstream"],
            from_cache["upstream"],
            skipped["upstream"] or "none",
            dtcommon.counted(framed_projects, "project remote"),
            asked_live["project"],
            from_cache["project"],
            skipped["project"] or "none",
        ),
    )
    # Read once for every repo: one listing per project directory and the first lines of each
    # transcript, 78 files in 5ms here. None is "could not read", which forgives nothing.
    sessions = agent_sessions.launch_dirs(agent_sessions.CLAUDE_PROJECTS_DIR)
    mark = dtcommon.log_stage(
        "git: agent sessions",
        mark,
        "{} launch directories".format(len(sessions))
        if sessions is not None
        else "{} not readable, so no session counts as activity".format(
            agent_sessions.CLAUDE_PROJECTS_DIR
        ),
    )

    # One budget for every submodule walk this run makes, shared by the threads inspecting repos
    # at once, so the walks together end within LIGHT_WALK_SECONDS; a checkout the budget could
    # not finish names that and is offered no removal.
    walk_budget = WalkBudget(LIGHT_WALK_LAUNCHES, LIGHT_WALK_SECONDS)
    # Shared by the threads inspecting repos at once: each writes only the keys it computed, and a
    # dict's single assignment is atomic under the GIL, so two threads at worst compute one twice.
    patch_matches = load_patch_matches(support_dir)

    def inspect_entry(entry: WalkEntry) -> RepoOutcome:
        """A pure function of one repo: reads only that entry, shares nothing with its siblings.

        The five-odd git spawns inside are sequential by nature - each answers a question the
        next one's arguments depend on - so the fan-out is across repos, never within one.
        """
        repo_mark = dtcommon.stage_mark()
        problems, description, record = inspect_repo(
            entry["path"],
            fetch_first,
            git_path,
            max_age,
            dirty_grace_days,
            entry["name"].lower() in executed_repos,
            answers.get(entry["path"]),
            own_remotes,
            reference_floor_bytes,
            own_commit_stale_days,
            remotes,
            sessions,
            normalized_repo_path(entry["path"]) in overridden,
            ssh_session,
            walk_budget=walk_budget,
            patch_matches=patch_matches,
        )
        return {
            "path": entry["path"],
            "name": entry["name"],
            "problems": problems,
            "description": description,
            "record": record,
            "seconds": dtcommon.stage_mark() - repo_mark,
        }

    outcomes = dtcommon.in_parallel(inspect_entry, repo_entries)
    save_patch_matches(support_dir, patch_matches)
    # Slowest single repo, kept alongside the total. A per-repo average hides the case that
    # actually matters: one repo with a slow network fetch dominating an otherwise quick sweep.
    slowest_repo = ""
    slowest_seconds = 0.0
    worked_seconds = 0.0
    for outcome in outcomes:
        worked_seconds += outcome["seconds"]
        if outcome["seconds"] > slowest_seconds:
            slowest_repo, slowest_seconds = outcome["name"], outcome["seconds"]
    # Logged before the fork question rather than after it, so each stage's span is its own:
    # logged after, the walk read 0.0s and the GitHub asks were charged the walk's time.
    # The span is wall clock over overlapping repos, so the git work it covers is spelled out
    # beside it: the span is smaller than the sum by however much the fan out won, and reading
    # either as the other would misattribute the next slow run.
    mark = dtcommon.log_stage(
        "git: repo walk",
        mark,
        "{} concurrently, {:.1f}s of git work, slowest {} at {:.1f}s".format(
            dtcommon.counted(len(repo_entries), "repo"),
            worked_seconds,
            slowest_repo or "none",
            slowest_seconds,
        ),
    )
    # GitHub's answer about each fork, after the walk because the walk is what reads each repo's
    # remote. It can only add a measured lag, so the records it touches are classified again and
    # their problems and description re-read from the record.
    fork_line = annotate_forks([outcome["record"] for outcome in outcomes], config, git_path)
    for outcome in outcomes:
        outcome["problems"] = outcome["record"].get("problems", outcome["problems"])
        outcome["description"] = outcome["record"].get("description", outcome["description"])
    mark = dtcommon.log_stage("git: GitHub forks", mark, fork_line)
    outcome_by_path = {outcome["path"]: outcome for outcome in outcomes}
    # autopkg's repo names, read only when a problem could be a duplicate's, as the duplicate
    # resolver reads them; unreadable is no names, so every problem counts and is filed under
    # git-repos, where it blocks.
    autopkg_names = (
        autopkg_repo_names() if any(outcome["problems"] for outcome in outcomes) else set()
    )
    offenders: List[str] = []
    # Recorded with their problems, filed under the non-blocking duplicate row, and not counted.
    uncounted_duplicates: List[str] = []
    # Said in the details and the passing summary, never a failure: a folder that is not there
    # holds no repository to judge, and a clean Mac without the folder is not at fault. Decision
    # *A setup state may take a shape other than a square*, amended 2026-12-26.
    missing_roots: List[str] = []
    records: List[Dict[str, Any]] = []
    inspected = len(repo_entries)
    skipped_non_git = 0
    # Parked by `GitIgnoreRepos`: listed by name and path, never inspected and never counted.
    parked_records: List[Dict[str, Any]] = []
    for entry in plan:
        if entry["kind"] == ENTRY_MISSING_ROOT:
            details.append("{}: {}".format(entry["name"], MISSING_ROOT_DETAIL))
            missing_roots.append(entry["name"])
        elif entry["kind"] == ENTRY_ROOT:
            details.append("--- {} ---".format(entry["path"]))
        elif entry["kind"] == ENTRY_NON_GIT:
            skipped_non_git += 1
            details.append("  {}: not a git repo (skipped)".format(entry["name"]))
        elif entry["kind"] == ENTRY_IGNORED:
            details.append("  {}: {}".format(entry["name"], PARKED_DETAIL))
            parked_records.append({"name": entry["name"], "path": entry["path"]})
        else:
            outcome = outcome_by_path[entry["path"]]
            records.append(outcome["record"])
            details.append("  {}: {}".format(entry["name"], outcome["description"]))
            if counts_toward_light(outcome["record"], autopkg_names):
                offenders.append("{} ({})".format(entry["name"], ", ".join(outcome["problems"])))
            elif outcome["problems"]:
                uncounted_duplicates.append(entry["name"])

    dtcommon.log(
        "git: inspected {}, skipped {}, {}, {} uncounted".format(
            dtcommon.counted(inspected, "repo"),
            dtcommon.counted(skipped_non_git, "non-git dir"),
            dtcommon.counted(len(offenders), "offender"),
            dtcommon.counted(len(uncounted_duplicates), "duplicate"),
        )
    )
    by_class: Dict[str, int] = {}
    for record in records:
        if record["remediation_class"] != CLASS_CLEAN:
            by_class[record["remediation_class"]] = by_class.get(record["remediation_class"], 0) + 1
    if by_class:
        details.append(
            "By remediation class: "
            + ", ".join("{} {}".format(count, name) for name, count in sorted(by_class.items()))
        )
    publish_records(config, records, parked_records)
    dtcommon.log_stage("git: publish records", mark, dtcommon.counted(len(records), "record"))
    details.append(
        "Totals: {} inspected, {} clean, {} offending, {} non-git{}{}".format(
            inspected,
            inspected - len(offenders) - len(uncounted_duplicates),
            len(offenders),
            skipped_non_git,
            ", " + dtcommon.counted(len(uncounted_duplicates), "reproducible duplicate")
            if uncounted_duplicates
            else "",
            ", {} parked".format(len(parked_records)) if parked_records else "",
        )
    )
    if uncounted_duplicates:
        # Not clean and not offending: their problems are recorded, and the duplicate row, which
        # never blocks, is where the window files them.
        details.append(
            "{} of autopkg's recipe repos not counted: {}".format(
                dtcommon.counted(len(uncounted_duplicates), "reproducible duplicate"),
                ", ".join(uncounted_duplicates),
            )
        )
    # Said beside the totals, because "clean" there means nothing measured is wrong, and only
    # the asked repos were measured against their upstream at all.
    by_state = {UPSTREAM_ASKED: 0, UPSTREAM_STALE: 0, UPSTREAM_NOT_ASKED: 0, UPSTREAM_DECLINED: 0}
    # The same four states over the repos with a project remote, for the project question.
    by_project_state = dict.fromkeys(by_state, 0)
    unknown_upstream = 0
    for record in records:
        state = str(record.get("upstream_state", UPSTREAM_NOT_ASKED))
        by_state[state] = by_state.get(state, 0) + 1
        project_state = str(record.get("project_state", UPSTREAM_NOT_ASKED))
        if record.get("project_remote"):
            by_project_state[project_state] = by_project_state.get(project_state, 0) + 1
        # Unknown when either question went unanswered: a fork level with its own remote is not
        # level with anything else until its project has been asked too.
        if state != UPSTREAM_DECLINED and (
            state != UPSTREAM_ASKED
            or (record.get("project_remote") and project_state != UPSTREAM_ASKED)
        ):
            unknown_upstream += 1
    # Unchecked repos are counted apart from unknown: both are unmeasured, but only unknown is
    # something to look into, and the operator made the other choice on purpose.
    declined = by_state[UPSTREAM_DECLINED]
    details.append(
        "Upstream: {} asked, {} stale, {} not asked{}".format(
            by_state[UPSTREAM_ASKED],
            by_state[UPSTREAM_STALE],
            by_state[UPSTREAM_NOT_ASKED],
            ", {} {}".format(declined, UNCHECKED_DETAIL) if declined else "",
        )
    )
    if sum(by_project_state.values()):
        details.append(
            "Project remotes: {} asked, {} stale, {} not asked{}".format(
                by_project_state[UPSTREAM_ASKED],
                by_project_state[UPSTREAM_STALE],
                by_project_state[UPSTREAM_NOT_ASKED],
                ", {} {}".format(by_project_state[UPSTREAM_DECLINED], UNCHECKED_DETAIL)
                if by_project_state[UPSTREAM_DECLINED]
                else "",
            )
        )

    details.append(fork_line)

    # Neither fails the light: both categories are quiet (decision *Pre-commit and Terraform
    # findings never fail a light, and a repo is checked only when ticked*).
    pins_enabled, pin_details, pin_fragment = inspect_toolchain_pins(config)
    details.extend(pin_details)
    hook_details, hook_fragment = inspect_hook_tools(config, support_dir)
    details.extend(hook_details)
    pin_fragment = ", ".join(fragment for fragment in (pin_fragment, hook_fragment) if fragment)
    label = LIGHT_LABEL_WITH_PINS if pins_enabled else LIGHT_LABEL
    if offenders:
        # Not "off default/HEAD" any more: since decision 11 that phrase describes a state
        # this count deliberately excludes, and naming the classes says what to go and do.
        failures: List[dtcommon.LightFailure] = [
            dtcommon.failure(
                "repos_need_attention",
                "{} of {} repos need attention".format(len(offenders), inspected),
                category=REPO_CATEGORIES,
                count=len(offenders),
            )
        ]
        return dtcommon.make_light(
            LIGHT_KEY, label, False, dtcommon.failure_summary(failures), details, failures
        )
    summary = "{} repos clean".format(inspected)
    if unknown_upstream:
        # A passing light over repos nobody asked about says so, rather than letting "clean" be
        # read as "level"; the unknown neither failed the light nor earned the pass.
        summary += ", {} with upstream unknown".format(unknown_upstream)
    if declined:
        # Said for the same reason, and in its own words: "clean" here covers repos whose
        # upstream nothing measured, by the operator's choice rather than for want of an answer.
        summary += ", {} with upstream skipped".format(declined)
    if pin_fragment:
        summary += ", " + pin_fragment
    if missing_roots:
        # Last, after what was judged: a folder that is not there is a note about the list in
        # Settings → Setup, not about any repository.
        summary += ", " + missing_roots_fragment(missing_roots)
    return dtcommon.make_light(LIGHT_KEY, label, True, summary, details)


def missing_roots_fragment(missing_roots: List[str]) -> str:
    """The passing summary's note for the configured roots that are not folders on this Mac."""
    return "{} not found: {}".format(
        dtcommon.counted(len(missing_roots), "location"), ", ".join(missing_roots)
    )


def parked_matcher(ignore_repos: Any) -> Callable[[str], bool]:
    """Whether a repo path is parked by `GitIgnoreRepos`, which names repos two ways.

    An entry containing a `/` or starting with `~` is a path, matched against the repo's resolved
    path, so two repos of one folder name in different roots stay distinct - the Repositories tab
    writes paths. Any other entry is a folder name, matched case-insensitively on the last
    component, which is how the setting was written before the tab could. A bare string is one
    entry, as `GitUpstreamSkipRepos` reads it: iterated, `defaults write -string` would park
    every repo whose name is one of its characters.
    """
    entries = [ignore_repos] if isinstance(ignore_repos, str) else ignore_repos
    if not isinstance(entries, (list, tuple)):
        entries = []
    names: Set[str] = set()
    paths: Set[str] = set()
    for entry in entries:
        # Trimmed, as the Swift tab trims it, so the two agree on what an entry parks; a path
        # with leading or trailing whitespace is unsupported on both sides. Decision: *The
        # Settings window writes only what the daemon can verify before it is written*.
        text = entry.strip() if isinstance(entry, str) else ""
        if not text:
            continue
        if "/" in text or text.startswith("~"):
            paths.add(os.path.realpath(os.path.expanduser(text)))
        else:
            names.add(text.lower())

    def parked(repo_path: str) -> bool:
        if os.path.basename(repo_path.rstrip("/")).lower() in names:
            return True
        return bool(paths) and os.path.realpath(repo_path) in paths

    return parked


def plan_repo_walk(roots: List[str], ignore_repos: Any) -> List[WalkEntry]:
    """Every root's immediate children, classified, in the order the details will report them.

    Stat work only, and deliberately separate from inspection: fixing the order once here is what
    lets the git calls afterwards finish in whatever order they like without the light's details
    - or git-repos.json, or the offender list - reshuffling between runs.
    """
    is_parked = parked_matcher(ignore_repos)
    plan: List[WalkEntry] = []
    for root in roots:
        expanded_root = os.path.expanduser(root)
        if not os.path.isdir(expanded_root):
            plan.append({"kind": ENTRY_MISSING_ROOT, "name": root, "path": expanded_root})
            continue
        plan.append({"kind": ENTRY_ROOT, "name": root, "path": expanded_root})
        for entry_name in sorted(os.listdir(expanded_root)):
            repo_path = os.path.join(expanded_root, entry_name)
            if not os.path.isdir(repo_path) or entry_name.startswith("."):
                continue
            # Non-git wins over ignored, as it did when this was one loop: a directory that is
            # not a repo is reported as that whether or not somebody also listed it.
            if not is_checkout(repo_path):
                kind = ENTRY_NON_GIT
            elif is_parked(repo_path):
                kind = ENTRY_IGNORED
            else:
                kind = ENTRY_REPO
            plan.append({"kind": kind, "name": entry_name, "path": repo_path})
    return plan


def holds_local_work(record: Dict[str, Any]) -> bool:
    """Whether a checkout has anything its remote cannot give back, unknown included."""
    return str(record.get("local_work", LOCAL_WORK_UNKNOWN)) != LOCAL_WORK_NONE


def reproducible_duplicate(record: Dict[str, Any], autopkg_names: Set[str]) -> bool:
    """A second checkout of a recipe repo autopkg has its own copy of, with nothing local.

    The split `resolve_duplicate_recipe_repos` files its two rows by, and the one this light
    counts by, so the safely-reproducible row and the light cannot disagree about a checkout.
    autopkg's own copy, under `com.github.autopkg.*`, is never its own duplicate.
    """
    return (
        str(record.get("name", "")) in autopkg_names
        and not record.get("is_recipe_repo")
        and not holds_local_work(record)
    )


def counts_toward_light(record: Dict[str, Any], autopkg_names: Set[str]) -> bool:
    """Whether a repo's problems fail light 2: the per-repo answer the light and rows share.

    A reproducible duplicate's problems - a pushed topic branch on a development clone, most
    often - are recorded and do not count. Its row is "checked out twice, safely reproducible",
    which never blocks, and nothing in the window closes an off-default finding on a copy whose
    remedy is to delete it. A duplicate with work no remote has still counts, under its row.
    """
    return bool(record.get("problems")) and not reproducible_duplicate(record, autopkg_names)


def publish_records(
    config: Dict[str, Any],
    records: List[Dict[str, Any]],
    parked: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Write git-repos.json beside status.json, matching how the other artifacts are published.

    Parked repos go under their own key, `parked`, as name and path alone: nothing was inspected,
    so a record claiming a state would claim something unmeasured, and keeping them out of
    `repos` keeps them out of every reader that counts findings. The Repositories tab reads both,
    so a parked repo stays listed and can be ticked again.

    Best effort: a failure to publish must not cost the light its verdict.
    """
    status_path = os.path.expanduser(str(config.get("status_path", "")))
    if not status_path:
        return
    target = os.path.join(os.path.dirname(status_path), "git-repos.json")
    # Each *Remove from disk* line takes the checkout's Bazel output base and pre-commit config
    # with it, chained in one command (repo_caches).
    repo_caches.chain_removals(records, status_path)
    # Parked ones too: the tab's topic switches filter every row it lists.
    toolchain_scope.annotate_topics(config, records + (parked or []))
    artifacts.publish_or_log(
        target,
        GIT_RECORDS_SCHEMA,
        {"repos": records, "parked": parked or []},
        "git: records not published",
    )


def fetch_age_days(repo_path: str) -> Optional[int]:
    """Whole days since anything last fetched or cloned this repo, or None if undeterminable.

    Deliberately a proxy, not a truth: it answers "when did anyone last look upstream", which is
    the question a human can act on, rather than "has upstream moved", which needs a network
    round trip this check refuses to make.
    """
    newest = last_fetch_epoch(repo_path)
    if newest is None:
        return None
    return max(0, int((time.time() - newest) // SECONDS_PER_DAY))


def last_fetch_epoch(repo_path: str) -> Optional[float]:
    """When anything last fetched or cloned this repo, or None. The age of its tracking refs."""
    newest: Optional[float] = None
    for relative in FETCH_RECENCY_FILES:
        candidate = os.path.join(own_git_dir(repo_path), relative)
        try:
            stamp = os.path.getmtime(candidate)
        except OSError:
            continue
        if newest is None or stamp > newest:
            newest = stamp
        # FETCH_HEAD is the most precise signal; stop as soon as it exists.
        if relative == "FETCH_HEAD":
            break
    return newest


def own_git_dir(repo_path: str) -> str:
    """The directory containing this checkout's own HEAD and FETCH_HEAD, read without running git.

    `.git` itself for a clone. For a linked worktree `.git` is a file, `gitdir: <path>`, and
    both files are per worktree, written under that path rather than the main checkout's
    `.git`. Anything unreadable falls back to `.git`, where the reads find nothing: no date.
    """
    dot_git = os.path.join(repo_path, ".git")
    if not os.path.isfile(dot_git):
        return dot_git
    try:
        with open(dot_git) as handle:
            first = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return dot_git
    if not first.startswith(GITDIR_PREFIX):
        return dot_git
    # A relative gitdir is relative to the worktree, which `join` leaves an absolute one alone.
    return os.path.join(repo_path, first[len(GITDIR_PREFIX) :].strip())


def advisory_findings(record: Dict[str, Any]) -> bool:
    """Whether a repo has something true about it that deliberately failed no light.

    Without this, forgiving a finding would also delete it: `classify_repo` short-circuits to
    `clean` on an empty problem list, so a repo whose branch and unpushed commits were forgiven
    for being live work would vanish from the window entirely rather than appearing as optional.
    Reported-but-not-a-fault has to survive classification to be reported at all.
    """
    if not record.get("work_is_recent"):
        return False
    return bool(
        record.get("off_default")
        # A default branch nothing resolved is forgiven too (`tree_findings`).
        or not record.get("default_branch")
        or record.get("tracking_note")
        or int(record.get("ahead", 0) or 0) > 0
        or int(record.get("unmerged_commits", 0) or 0) > 0
        # Dirt forgiven for being live work still belongs in the window as optional: without
        # this the repo classifies as clean and the row disappears rather than softening.
        or int(record.get("dirty_count", 0) or 0) > 0
    )


def classify_repo(record: Dict[str, Any]) -> str:
    """Which remediation class a repo falls into. Order is by irreversibility, not by severity.

    Unpushed commits come first, ahead of dirty. An earlier version had that backwards, reasoning
    that uncommitted changes are what a human looks at first — but a repo can be both, and
    putting dirty first hid a repo whose commits existed nowhere else behind its dirty flag.
    That is the one thing this split exists to surface, so it cannot be masked: a dirty tree can
    be inspected at leisure, while unpushed commits are lost if the disk is.

    `also_unpushed` on the record keeps the overlap visible for repos that are both.

    Dirt inside the grace window is skipped here entirely, so a repo whose only recent change
    is uncommitted work falls through to whatever else is true of it - or to clean.

    `behind` is believed only beside `upstream_state == asked`, and a record without the field
    is not asked: unknown is not zero. A repo whose upstream nobody asked is never `clean`,
    which is how a re-check spells cleared, and never `behind_upstream` on a stale number.

    A repo GitUpstreamSkipRepos names (`declined`) with nothing local to report is
    `upstream_declined` instead: never clean, for the same reason, and not `upstream_unknown`,
    whose row asks somebody to look at a question the operator chose not to have asked. That
    includes a recipe repo, which would otherwise be clean on the strength of a remote tip or a
    fetch age, both of them answers about upstream. Anything local still decides the class as it
    would for any repo: the opt-out covers the upstream question and nothing else.

    A branch with no commit yet and an empty tree is `clean`: there is nothing on it to lose,
    and no upstream question it could answer.

    A repo with a project remote has two upstream answers, and clean needs both: a fork whose own
    upstream was asked and level and whose project was not is `upstream_unknown`. Behind the
    project comes after every local class and after `behind_upstream`, because the closer remedy
    wins, and ahead of unknown, because it was measured. Past the local classes it is filed only
    when nothing else unexplained is left - a default branch the comparison could use, an
    upstream on it, and no problem but its own - so `other` is never hidden behind it.
    """
    upstream_known = record.get("upstream_state") == UPSTREAM_ASKED
    declined = record.get("upstream_state") == UPSTREAM_DECLINED
    has_project = bool(record.get("project_remote"))
    project_asked = has_project and record.get("project_state") == UPSTREAM_ASKED
    # GitHub's count stands in where the project question has no exact one of its own: no
    # project remote, a floor, or a project nobody could ask. A live exact count wins.
    project_exact = project_asked and not record.get("project_behind_is_floor")
    project_behind = (project_asked and int(record.get("project_behind") or 0) > 0) or (
        not project_exact and fork_local_behind(record)
    )
    # Either measurement of "exists nowhere else", as below. A recipe repo with one is somebody's
    # own work on one disk, and `repo-update` pulls without pushing, so it is filed as any repo.
    # A dirty one is too: `repo-update` leaves modified files as they are, so its command would
    # close nothing. Recency never forgives dirt in a recipe repo, so any count is a finding.
    unpushed = int(record.get("ahead") or 0) > 0 or int(record.get("unmerged_commits") or 0) > 0
    recipe_dirty = int(record.get("dirty_count") or 0) > 0
    if record.get("unborn") and not record["problems"] and not recipe_dirty:
        # A `git init` with nothing in it yet has nothing to lose and no upstream to ask.
        return CLASS_CLEAN
    if record["is_recipe_repo"] and not unpushed and not recipe_dirty:
        if record["problems"]:
            return CLASS_RECIPE_REPO
        return CLASS_UPSTREAM_DECLINED if declined else CLASS_CLEAN
    if not record["problems"] and not advisory_findings(record):
        # Advisory-only findings still deserve a class, or the resolution window has nothing to
        # group them under - but they contributed no problem, so the light stays green.
        if record.get("behind_is_advisory") and upstream_known:
            return CLASS_BEHIND
        if declined:
            return CLASS_UPSTREAM_DECLINED
        if project_behind:
            return CLASS_PROJECT_BEHIND
        if upstream_known and (project_asked or not has_project):
            return CLASS_CLEAN
        return CLASS_UPSTREAM_UNKNOWN
    # Either measurement of "exists nowhere else" puts the repo here: ahead of an upstream, or
    # with commits the remote's default has never seen. The second is the no-upstream case,
    # where `ahead` is 0 for want of anything to subtract from.
    if unpushed:
        return CLASS_UNPUSHED
    # Recent changes do not decide the class. They contributed no problem, so something else is why
    # this repo is here, and filing it as "uncommitted changes" would hand back `git status`
    # for changes the operator made this week while hiding the branch or upstream that is the
    # actual finding. `also_dirty` keeps the overlap visible either way.
    if record["dirty_count"] > 0 and not record.get("dirty_is_recent"):
        return CLASS_DIRTY
    if record["off_default"]:
        # Nothing to compare against means nothing to promise. Saying "safe to switch" here
        # would be the same error as reporting an unmeasured version as current.
        if record.get("tracking_note") and not record.get("unmerged_measured"):
            return CLASS_UNMEASURED_TOPIC
        return CLASS_PUSHED_TOPIC
    if record["behind"] > 0 and upstream_known:
        return CLASS_BEHIND
    if (
        project_behind
        and record.get("default_branch")
        and not record.get("tracking_note")
        and all(PROJECT_BEHIND_PROBLEM in str(problem) for problem in record["problems"])
    ):
        return CLASS_PROJECT_BEHIND
    return CLASS_OTHER


def holds_upstream_finding(record: Dict[str, Any]) -> bool:
    """Whether a recorded repo had a finding only its upstream can clear.

    The question a re-check that could not ask upstream has to answer before letting a repo go:
    a dirty tree since committed is closed whatever the remote says, while a repo filed as behind
    - or as unknown - is closed only by asking.

    A recipe repo has one when it was filed for its remote tip or its fetch age, both answers
    about upstream, rather than for an edit. A declined repo has none, and needs no branch of
    its own to say so: it is never classed behind or unknown, never asked, and never given a
    recipe problem from upstream, because its upstream is not a question anybody wants answered.

    Behind the project is the same kind of finding: only asking the project again clears it,
    and that includes a count GitHub gave for the fork the local default branch sits at.
    """
    if record.get("remediation_class") in (
        CLASS_BEHIND,
        CLASS_UPSTREAM_UNKNOWN,
        CLASS_PROJECT_BEHIND,
    ):
        return True
    if fork_local_behind(record):
        return True
    if record.get("project_state") == UPSTREAM_ASKED and int(record.get("project_behind") or 0):
        return True
    if record.get("is_recipe_repo") and any(
        str(problem).startswith((RECIPE_BEHIND_PROBLEM, RECIPE_UNFETCHED_PROBLEM))
        for problem in record.get("problems") or []
    ):
        return True
    return record.get("upstream_state") == UPSTREAM_ASKED and int(record.get("behind") or 0) > 0


def inspect_repo(
    repo_path: str,
    fetch_first: bool,
    git_path: str,
    max_age: int = 0,
    dirty_grace_days: int = DIRTY_GRACE_DAYS_DEFAULT,
    executed: bool = False,
    upstream: Optional[UpstreamAnswer] = None,
    own_remotes: Optional[List[str]] = None,
    reference_floor_bytes: int = 0,
    own_commit_stale_days: int = OWN_COMMIT_STALE_DAYS_DEFAULT,
    project_remote_names: Sequence[str] = PROJECT_REMOTES_DEFAULT,
    sessions: Optional[Mapping[str, float]] = None,
    override_helpers: bool = False,
    ssh_session: Optional[ssh_multiplex.Session] = None,
    walk_submodules: bool = True,
    walk_budget: Optional["WalkBudget"] = None,
    patch_matches: Optional[PatchMatches] = None,
) -> Tuple[List[str], str, Dict[str, Any]]:
    """Returns (problems, human description, structured record).

    `walk_submodules` is the light's: a Re-check passes False, so it runs no submodule walk,
    whose answer only the light's record keeps (`submodule_removal`, `checkout_ownership`).
    `walk_budget` is the light run's, shared by every walk it makes; None gives each walk its own.
    `patch_matches` is the light run's too (`patches_a_remote_has`); None compares every time.

    The record exists so consumers classify on facts rather than re-parsing the description.
    resolutions.py used to regex the prose, which broke the moment the wording changed.

    `upstream` is what asking this repo's upstream produced; None means nothing was handed in,
    which is recorded as not asked rather than as level. Its `project` is the project question,
    compared here with the local default branch.

    `sessions` is `agent_sessions.launch_dirs`'s answer, read once per run: None or empty adds
    no activity, because a record that could not be read says nothing about the repo.

    `override_helpers` is the repo's `GitOverrideRepoHelpers` entry, which `GitFetchFirst`'s
    fetch honors the way the asks do. `ssh_session` is a light run's, which the fetch shares a
    login through when its remote is ssh: the upstream's remote, or `origin` as `git fetch`
    falls back to it.

    The stages are separate helpers so a change to one policy cannot quietly alter another:
    `work_activity` (is somebody working here), `tree_findings` (branch and dirty state),
    `divergence_findings` (against the upstream), `project_findings`, `recipe_staleness` and
    `checkout_ownership`; this function sequences them and builds the record.
    """
    answer = upstream or unasked(SKIP_NOT_INSPECTED, "no upstream answer reached the inspection")
    # Named in GitUpstreamSkipRepos: upstream is not asked by any route, fetch included.
    declined = answer["skip_reason"] in DECLINED_SKIPS
    if fetch_first and not declined:
        # Network egress using whatever credentials git is configured with, and --prune deletes
        # stale remote-tracking refs, so this both talks to remotes and mutates local refs.
        # Off by default, logged loudly when on, and never implied by any other setting.
        overrides = (
            helper_override_arguments(remote_config(repo_path, git_path))
            if override_helpers
            else []
        )
        # `--upload-pack` for the reason `query_remote_tip` gives: a repo-local
        # `remote.<name>.uploadpack` names a command, and only the command line outranks it.

        # The remote `git fetch` with no argument fetches: the answer's, else the branch's own,
        # else origin (`fetch_remote`). Both the shared login and the note's redaction are for
        # that remote; a note about another one's URL kept the fetched URL's path token. Named
        # on the command line, so `fetch.all` or a submodule's remotes add no other URL to what
        # git says; with no remote read, git picks and the note keeps only the exit status.
        fetched, unfetchable = (
            (answer["remote"], "") if answer["remote"] else fetch_remote(repo_path, git_path)
        )
        if unfetchable:
            return stopped_record(
                repo_path,
                git_path,
                answer,
                project_remote_names,
                "fetch not run",
                unfetchable,
                (SKIP_NO_UPSTREAM, unfetchable),
                (SKIP_NO_UPSTREAM, unfetchable),
                patch_matches,
            )

        def fetch(command: str) -> Tuple[int, str, str]:
            return with_ssh_command(git, command)(
                repo_path,
                ["fetch", "--quiet", "--prune", "--upload-pack=git-upload-pack"]
                + (["--no-recurse-submodules", "--", fetched] if fetched else []),
                git_path,
                FETCH_TIMEOUT,
                overrides=overrides,
            )

        # `.` is this repository: nothing to fetch, and the inspection goes on.
        fetch_code, _, fetch_stderr = (
            (0, "", "")
            if fetched == LOCAL_BRANCH_REMOTE
            else ssh_session_call(
                ssh_session,
                repo_path,
                git_path,
                fetched or "origin",
                override_helpers,
                fetch,
            )
            if ssh_session is not None
            else fetch("")
        )
        if fetch_code != 0:
            failed_how = "fetch failed " + HELPERS_OVERRIDDEN_NOTE if overrides else "fetch failed"
            # With the remote unknown, git's words could name any URL, so only the exit status.
            said = (
                remote_note(fetch_stderr, repo_path, git_path, fetched)
                if fetched
                else "exit {}, which remote could not be read".format(fetch_code)
            )
            note = failed_how + ": " + said[:80]
            return stopped_record(
                repo_path,
                git_path,
                answer,
                project_remote_names,
                "fetch failed",
                note,
                (SKIP_ASK_FAILED, note),
                (SKIP_ASK_FAILED, note),
                patch_matches,
            )

    status_said: List[str] = []
    tree = tree_status(repo_path, git_path, status_said)
    divergence: Optional[Tuple[int, int, Optional[str]]] = None
    if tree is None:
        # A torn index fails `status` while HEAD and its upstream still read, so those are
        # asked on their own and only the tree is unknown.
        branch = current_branch(repo_path, git_path)
        dirty: Tuple[int, int] = (-1, -1)
        twin_count = 0
    else:
        branch, divergence, dirty, twin_count = tree
    is_recipe_repo = RECIPE_REPO_MARKER in repo_path
    unborn = unborn_branch(repo_path, git_path) if branch is None else None
    if unborn is not None:
        # No commit yet, as right after `git init`: no HEAD to be detached from, and nothing
        # but the tree to lose. Decision *Recent uncommitted work is not rot*.
        unborn_activity = work_activity(
            repo_path, git_path, sessions, dirty_grace_days, is_recipe_repo, dirty
        )
        return unborn_record(
            repo_path,
            git_path,
            answer,
            project_remote_names,
            (unborn, status_said[0] if status_said else ""),
            unborn_activity,
            dirty_grace_days,
            patch_matches,
        )
    if branch is None:
        # A detached HEAD's own commits are on no branch, so `--branches` cannot see them and
        # the tree was not read: unknown unless a branch or a stash says otherwise.
        return stopped_record(
            repo_path,
            git_path,
            answer,
            project_remote_names,
            "detached HEAD",
            "detached HEAD",
            (SKIP_DETACHED, "detached HEAD, so nothing to compare"),
            (SKIP_DETACHED, "detached HEAD, so nothing to compare the project with"),
            patch_matches,
        )

    default_branch = default_branch_name(repo_path, git_path)
    activity = work_activity(repo_path, git_path, sessions, dirty_grace_days, is_recipe_repo, dirty)
    work_is_recent = activity["work_is_recent"]
    local = tree_findings(branch, default_branch, activity)
    problems = local["problems"]
    descriptions = local["descriptions"]
    if twin_count:
        # Said, never a problem: `git status` in the checkout reads it clean.
        descriptions.append(CASE_TWINS_NOTE.format(dtcommon.counted(twin_count, "path")))
    if status_said and status_said[0] and STATUS_UNREAD_PROBLEM in descriptions:
        # The problem stays the constant every reader matches; the row says why.
        descriptions[descriptions.index(STATUS_UNREAD_PROBLEM)] = "{} (git said: {})".format(
            STATUS_UNREAD_PROBLEM, status_said[0][:200]
        )

    behind, ahead, tracking_note = divergence or upstream_divergence(repo_path, git_path)
    # `fetch_first` reaching here means this pass's own fetch succeeded.
    state, behind, behind_is_floor, upstream_age, skip_reason, skip_detail = settle_upstream(
        repo_path, git_path, answer, behind, tracking_note, fetch_first
    )
    believed = state == UPSTREAM_ASKED
    judged = divergence_findings(
        repo_path,
        git_path,
        default_branch,
        (behind, ahead, tracking_note, behind_is_floor),
        believed,
        executed,
        work_is_recent,
    )
    problems.extend(judged["problems"])
    descriptions.extend(judged["descriptions"])
    unmerged = judged["unmerged"]
    if not believed and skip_reason != SKIP_NO_UPSTREAM:
        descriptions.append(
            "upstream {}: {}".format(
                "stale" if state == UPSTREAM_STALE else "not asked", skip_detail
            )
        )
    local_config = read_local_config(repo_path, git_path)
    project = project_fields(
        repo_path,
        git_path,
        answer,
        branch,
        default_branch,
        project_remote_names,
        local_config=local_config,
    )
    project_found = project_findings(project, answer, executed)
    problems.extend(project_found["problems"])
    descriptions.extend(project_found["descriptions"])

    if work_is_recent:
        descriptions.append(
            "worked on {}d ago ({}), so its findings are advisory".format(
                activity["work_age_days"],
                WORK_SOURCE_PHRASES.get(activity["work_source"], activity["work_source"]),
            )
        )
    if not problems:
        descriptions.append("clean @ HEAD")
    # Recorded for every repo, not only recipe repos. Where the upstream was not asked, `behind`
    # is the remote-tracking ref's, which moves only when something fetches, so the number is
    # exactly as old as the last fetch - and calling a repo "level" on the strength of a
    # two-year-old fetch states as measured something nobody measured. Only recipe repos turn
    # the age into a *problem*, because those are supposed to be kept current by `autopkg
    # repo-update`; for everything else an untouched project is not a fault, it just cannot
    # support the claim.
    age = fetch_age_days(repo_path)
    if is_recipe_repo:
        staleness = recipe_staleness(repo_path, git_path, answer, max_age, age, declined)
        problems.extend(staleness["problems"])
        descriptions.extend(staleness["descriptions"])
    ownership = checkout_ownership(
        repo_path,
        git_path,
        branch,
        local_config,
        own_remotes or [],
        own_commit_stale_days,
        reference_floor_bytes,
        walk_submodules,
        walk_budget,
    )
    descriptions.extend(ownership["descriptions"])
    dirty_count = activity["dirty_count"]
    dirty_age_days = activity["dirty_age_days"]
    record: Dict[str, Any] = {
        "fetch_age_days": age,
        "remote_url": ownership["remote_url"],
        # The remote's URL had a user name or token in it, left out of `remote_url`.
        "remote_credential": ownership["remote_credential"],
        "remote_rewrite_local": ownership["remote_rewrite_local"],
        "remote_github": ownership["remote_github"],
        # Days since your own last commit here; -1 for never, absent for unknown.
        "own_commit_age_days": ownership["own_commit_age_days"],
        "own_remote": ownership["own_remote"],
        # No commit of yours within `own_commit_stale_days`; None when unknown.
        "own_work_cold": ownership["own_work_cold"],
        "pack_bytes": ownership["pack_bytes"],
        "submodule_history": ownership["submodule_history"],
        "shallow": ownership["shallow"],
        "reference_clone": ownership["reference_clone"],
        **(
            {
                "submodule_local_work": ownership["submodule_local_work"],
                "submodule_walked_utc": ownership.get("submodule_walked_utc", ""),
            }
            if "submodule_local_work" in ownership
            else {}
        ),
        "name": os.path.basename(repo_path.rstrip(os.sep)),
        "path": repo_path,
        "branch": branch,
        "default_branch": default_branch or "",
        "off_default": bool(default_branch and branch != default_branch),
        "dirty_count": max(0, dirty_count),
        "dirty_age_days": dirty_age_days,
        "dirty_is_recent": bool(0 <= dirty_age_days < dirty_grace_days)
        and dirty_count > 0
        and not is_recipe_repo,
        "commit_age_days": activity["commit_age_days"],
        "session_age_days": activity["session_age_days"],
        "work_age_days": activity["work_age_days"],
        # Which of the three ages `work_age_days` is: "dirty", "commit" or "agent-session".
        "work_source": activity["work_source"],
        "work_is_recent": work_is_recent,
        "behind": behind,
        # The tip is not on this disk, so `behind` is at least this and the count waits for a
        # fetch to bring the objects.
        "behind_is_floor": behind_is_floor,
        "behind_is_advisory": behind > 0 and not executed and believed,
        "upstream_state": state,
        # Hours since the remote answered when asked, else since the tracking ref was fetched.
        "upstream_age_hours": upstream_age,
        "upstream_skip_reason": skip_reason,
        "upstream_skip_detail": skip_detail,
        "upstream_warnings": answer_warnings(answer),
        "upstream_remote": answer["remote"],
        "upstream_ref": answer["ref"],
        # The project question's fields, or `project_remote: ""` alone for a repo with none.
        **project,
        "runs_from_checkout": executed,
        "ahead": ahead,
        # Commits the remote's default does not have, for a branch with no upstream, and whether
        # that was measurable at all. Kept apart from `ahead` because they answer against
        # different refs and only one of them was ever compared to an upstream.
        "unmerged_commits": unmerged,
        "unmerged_measured": judged["unmerged_measured"],
        "tracking_note": tracking_note or "",
        "is_recipe_repo": is_recipe_repo,
        "problems": problems,
        "description": ", ".join(descriptions),
        # The raw count, where `dirty_count` above floors a failed read at 0: unknown is not
        # none, and `local_work` is what somebody reads before removing the checkout.
        **local_work_fields(
            repo_path,
            git_path,
            ahead,
            unmerged,
            dirty_count if dirty_count >= 0 else None,
            walk_submodules,
            (ownership["submodule_local_work"],) if "submodule_local_work" in ownership else None,
            walk_budget,
            patch_matches,
            twin_count,
        ),
    }
    record["remediation_class"] = classify_repo(record)
    # A repo can be dirty *and* unpushed. The class names only the most irreversible problem,
    # so the other flags stay readable rather than being implied by the class alone.
    record["also_dirty"] = record["dirty_count"] > 0
    record["also_unpushed"] = record["ahead"] > 0 or unmerged > 0
    return problems, record["description"], record


def stopped_record(
    repo_path: str,
    git_path: str,
    answer: UpstreamAnswer,
    project_remote_names: Sequence[str],
    problem: str,
    note: str,
    upstream_stop: Tuple[str, str],
    project_stop: Tuple[str, str],
    patch_matches: Optional[PatchMatches] = None,
) -> Tuple[List[str], str, Dict[str, Any]]:
    """`inspect_repo`'s answer for a repo it could not read past: a failed fetch or no branch.

    `note` is both the description and the tracking note; the two stops are the skip reason and
    detail recorded for the upstream and the project question.
    """
    record: Dict[str, Any] = {
        "name": os.path.basename(repo_path.rstrip(os.sep)),
        "path": repo_path,
        "branch": "",
        "default_branch": "",
        "off_default": False,
        "dirty_count": 0,
        "behind": 0,
        "ahead": 0,
        "tracking_note": note,
        "is_recipe_repo": RECIPE_REPO_MARKER in repo_path,
        "problems": [problem],
        "description": note,
        "remediation_class": CLASS_OTHER,
        **unexamined_upstream(answer, upstream_stop[0], upstream_stop[1]),
        **project_fields(repo_path, git_path, answer, "", None, project_remote_names, project_stop),
        # Nothing about HEAD or the tree was read, so only the branch-wide reads count.
        **local_work_fields(repo_path, git_path, None, None, None, patch_matches=patch_matches),
    }
    return [problem], note, record


def unborn_branch(repo_path: str, git_path: str) -> Optional[str]:
    """The branch HEAD names when it has no commit yet, as right after `git init`, else None.

    A detached HEAD fails `symbolic-ref`, and a branch with a commit passes `rev-parse`, so only
    an unborn branch answers both ways.
    """
    code, stdout, _ = git(repo_path, ["symbolic-ref", "--quiet", "--short", "HEAD"], git_path)
    if code != 0 or not stdout.strip():
        return None
    verify_code, _, _ = git(repo_path, ["rev-parse", "--quiet", "--verify", "HEAD"], git_path)
    return stdout.strip() if verify_code != 0 else None


def unborn_record(
    repo_path: str,
    git_path: str,
    answer: UpstreamAnswer,
    project_remote_names: Sequence[str],
    unborn: Tuple[str, str],
    activity: "WorkActivity",
    dirty_grace_days: int,
    patch_matches: Optional[PatchMatches] = None,
) -> Tuple[List[str], str, Dict[str, Any]]:
    """`inspect_repo`'s answer for a branch with no commit yet; `unborn` is (branch, git said).

    Its tree is all it has, so its tree decides: none is not a problem, and files nobody has
    committed are uncommitted work, advisory while recent and a fault once the grace has passed
    (decision *Recent uncommitted work is not rot*). Their age is the newest file's mtime,
    since there is no commit to date.
    """
    branch, status_said = unborn
    dirty_count = activity["dirty_count"]
    dirty_age_days = activity["dirty_age_days"]
    work_is_recent = activity["work_is_recent"]
    problems: List[str] = []
    if dirty_count < 0:
        finding = STATUS_UNREAD_PROBLEM + (
            " (git said: {})".format(status_said[:200]) if status_said else ""
        )
        problems.append(STATUS_UNREAD_PROBLEM)
    elif dirty_count == 0:
        finding = UNBORN_EMPTY
    else:
        finding = "{}, {} never committed".format(
            UNBORN_PHRASE, dtcommon.counted(dirty_count, "path")
        )
        if not work_is_recent:
            problems.append(finding)
    description = "on {}, {}".format(branch, finding)
    if dirty_count > 0 and work_is_recent:
        description += ", touched {}d ago, so advisory".format(dirty_age_days)
    stop = (SKIP_NO_UPSTREAM, UNBORN_PHRASE + ", so nothing to compare")
    _, _, record = stopped_record(
        repo_path, git_path, answer, project_remote_names, finding, finding, stop, stop
    )
    is_recipe_repo = record["is_recipe_repo"]
    record.update(
        {
            "branch": branch,
            "unborn": True,
            "dirty_count": max(0, dirty_count),
            "dirty_age_days": dirty_age_days,
            "dirty_is_recent": bool(0 <= dirty_age_days < dirty_grace_days)
            and dirty_count > 0
            and not is_recipe_repo,
            "commit_age_days": None,
            "session_age_days": activity["session_age_days"],
            "work_age_days": activity["work_age_days"],
            "work_source": activity["work_source"],
            "work_is_recent": work_is_recent,
            "unmerged_commits": 0,
            "unmerged_measured": False,
            "problems": problems,
            "description": description,
            # The tree was read this time, so what it holds counts toward removing the checkout.
            **local_work_fields(
                repo_path,
                git_path,
                0,
                0,
                dirty_count if dirty_count >= 0 else None,
                patch_matches=patch_matches,
            ),
        }
    )
    record["remediation_class"] = classify_repo(record)
    record["also_dirty"] = record["dirty_count"] > 0
    record["also_unpushed"] = False
    return problems, description, record


class WorkActivity(TypedDict):
    """The newest evidence that somebody works in a repo, and whether it makes findings advisory.

    `dirty_count` is -1 where the tree could not be read. `work_source` names which age
    `work_age_days` is: "dirty", "commit" or "agent-session", or "" when there is none.
    """

    dirty_count: int
    dirty_age_days: int
    commit_age_days: Optional[int]
    session_age_days: Optional[int]
    work_age_days: Optional[int]
    work_source: str
    work_is_recent: bool


def work_activity(
    repo_path: str,
    git_path: str,
    sessions: Optional[Mapping[str, float]],
    dirty_grace_days: int,
    is_recipe_repo: bool,
    dirty: Tuple[int, int],
) -> WorkActivity:
    """Decision *Recent uncommitted work is not rot*, widened from uncommitted changes to the repo.

    Measured before anything decides whether a finding is a fault. A branch somebody is working
    in has its findings *reported* and none of them counted as faults: being on a topic branch,
    having no upstream yet and having commits nobody else has are all descriptions of work in
    progress, and a light that fails while somebody works is one they learn to ignore.

    `dirty` is `tree_status`'s (count, age in days) for the tree, -1s when unread.
    """
    dirty_count, dirty_age_days = dirty
    commit_age_days = head_commit_age_days(repo_path, git_path)
    # A coding agent session launched here is somebody working here, with no edit or commit yet.
    session_epoch = agent_sessions.newest_session(sessions, repo_path)
    session_age_days = (
        max(0, int((time.time() - session_epoch) // SECONDS_PER_DAY))
        if session_epoch is not None
        else None
    )
    # The newest evidence of activity wins, so a clean tree committed to this morning counts as
    # live even with no dirty file to stat. `min` over ages is `max` over dates; a tie goes to
    # the source listed first, the one in the repository itself.
    # A list comprehension of the (age, source) pairs that were measured.
    sourced_ages = [
        (age, source)
        for age, source in (
            (dirty_age_days if dirty_count > 0 else None, WORK_SOURCE_DIRTY),
            (commit_age_days, WORK_SOURCE_COMMIT),
            (session_age_days, agent_sessions.SOURCE),
        )
        if age is not None and age >= 0
    ]
    # `min` on the age alone, so the tie keeps the list's order rather than the source's name.
    work_age_days, work_source = (
        min(sourced_ages, key=lambda pair: pair[0]) if sourced_ages else (None, "")
    )
    # Recipe repos are `autopkg repo-update`'s to keep current, so a recent commit or edit there
    # is not somebody working - the one case where recency explains nothing. Gating on the raw
    # age forgave a fresh unpushed commit in one, which then classified clean.
    work_is_recent = (
        work_age_days is not None and work_age_days < dirty_grace_days and not is_recipe_repo
    )
    return {
        "dirty_count": dirty_count,
        "dirty_age_days": dirty_age_days,
        "commit_age_days": commit_age_days,
        "session_age_days": session_age_days,
        "work_age_days": work_age_days,
        "work_source": work_source,
        "work_is_recent": work_is_recent,
    }


class Findings(TypedDict):
    """One stage's problems (faults that fail the light) and descriptions (what is reported)."""

    problems: List[str]
    descriptions: List[str]


def tree_findings(branch: str, default_branch: Optional[str], activity: WorkActivity) -> Findings:
    """The branch HEAD is on and the state of the working tree; reads nothing."""
    work_is_recent = activity["work_is_recent"]
    dirty_count = activity["dirty_count"]
    problems: List[str] = []
    descriptions: List[str] = ["on {}".format(branch)]
    if default_branch is None:
        # Forgiven while somebody works here, as the branch findings below are: a new local
        # repo with no remote has no remote default to resolve, and on a VM on 2026-12-27 this
        # one problem failed the square for a repo whose row called its findings advisory.
        if not work_is_recent:
            problems.append(NO_DEFAULT_BRANCH_PROBLEM)
        descriptions.append("default branch unknown")
    elif branch != default_branch:
        if not work_is_recent:
            problems.append("on {} not {}".format(branch, default_branch))
        descriptions.append("default is {}".format(default_branch))

    if dirty_count > 0:
        # Reported but not a fault while somebody is working in here. `work_is_recent` is the
        # test rather than the age of the changes themselves, because decision
        # *Recent uncommitted work is not rot* is about the repo: this one had a commit 6 days
        # into a 7-day window and a newest changed file 7 days old, so the two rules disagreed
        # about one repository and the stricter one won.
        if work_is_recent:
            descriptions.append(
                "{} dirty, touched {}d ago".format(dirty_count, activity["dirty_age_days"])
            )
        else:
            problems.append(dtcommon.counted(dirty_count, "dirty path"))
            descriptions.append("{} dirty".format(dirty_count))
    elif dirty_count < 0:
        # Not forgiven as live work: nobody is mid-task in a tree git cannot read, and without
        # this the repo fell through to `clean @ HEAD` and a re-check's cleared.
        problems.append(STATUS_UNREAD_PROBLEM)
        descriptions.append(STATUS_UNREAD_PROBLEM)
    return {"problems": problems, "descriptions": descriptions}


class Divergence(Findings):
    """`divergence_findings`' answer: for a branch with no upstream, `unmerged` counts commits
    the remote's default does not have, and `unmerged_measured` says whether that was measurable.
    """

    unmerged: int
    unmerged_measured: bool


def divergence_findings(
    repo_path: str,
    git_path: str,
    default_branch: Optional[str],
    settled: Tuple[int, int, Optional[str], bool],
    believed: bool,
    executed: bool,
    work_is_recent: bool,
) -> Divergence:
    """The branch against its upstream, from `settled`: (behind, ahead, tracking note, floor).

    A branch with no upstream (a tracking note) is compared with the remote's default instead.
    """
    behind, ahead, tracking_note, behind_is_floor = settled
    problems: List[str] = []
    descriptions: List[str] = []
    unmerged = 0
    unmerged_measured = False
    if tracking_note:
        if not work_is_recent:
            problems.append(tracking_note)
        descriptions.append(tracking_note)
        # No upstream means `ahead` is unknown, not zero. Fall back to the remote's default
        # branch, which needs no upstream and no network, so the branch is not reported as the
        # safest class in the window on the strength of a number nobody measured.
        unmerged, unmerged_measured = commits_off_remote_default(
            repo_path, git_path, default_branch or ""
        )
        if unmerged > 0:
            if not work_is_recent:
                problems.append(
                    "{} not on origin/{}".format(
                        dtcommon.counted(unmerged, "commit"), default_branch
                    )
                )
            descriptions.append(dtcommon.counted(unmerged, "commit") + " the remote has never seen")
        elif unmerged_measured:
            descriptions.append("nothing origin/{} does not have".format(default_branch))
        else:
            descriptions.append("nothing to compare against, so unpushed work is unknown")
    else:
        # Being behind upstream only fails the light for a repo whose working copy is *run* -
        # a tfenv or an asdf plugin, where stale checked-out code is stale behavior. For a repo
        # that is only ever read or built from, "somebody pushed since you last pulled" is
        # hygiene, not a fault, and it belongs in resolutions rather than in a red light. And
        # only when the upstream was asked: a number as old as the last fetch fails nothing.
        if behind > 0 and executed and believed:
            problems.append("{} behind".format(behind))
        if ahead > 0 and not work_is_recent:
            problems.append("{} ahead".format(ahead))
        if behind or ahead:
            descriptions.append(
                "{}{} behind / {} ahead{}".format(
                    "at least " if behind_is_floor else "",
                    behind,
                    ahead,
                    "" if believed else ", as of the last fetch",
                )
            )
        if behind > 0 and believed and not executed:
            descriptions.append("behind is advisory; this repo is not run from its checkout")
    return {
        "problems": problems,
        "descriptions": descriptions,
        "unmerged": unmerged,
        "unmerged_measured": unmerged_measured,
    }


def project_findings(
    project: Mapping[str, Any], answer: UpstreamAnswer, executed: bool
) -> Findings:
    """The local default branch against the project, from `project_fields`; reads nothing."""
    problems: List[str] = []
    descriptions: List[str] = []
    project_behind = int(project.get("project_behind") or 0)
    if project.get("project_state") == UPSTREAM_ASKED and project_behind > 0:
        # Advisory for the same reason `behind` is: only a checkout something runs from is
        # running the project's old code.
        if executed:
            problems.append(
                "{} {} {}".format(project_behind, PROJECT_BEHIND_PROBLEM, project["project_remote"])
            )
        descriptions.append(
            "{}{} behind project {}{}".format(
                "at least " if project["project_behind_is_floor"] else "",
                project_behind,
                project["project_remote"],
                "" if executed else ", advisory; this repo is not run from its checkout",
            )
        )
    elif project.get("project_state") == UPSTREAM_NOT_ASKED:
        # A setting or the skip list stops both questions and is already said once above.
        descriptions.append(
            "project {} not asked: {}".format(
                project["project_remote"], project["project_skip_detail"]
            )
        )
    for warning in answer_warnings(answer):
        descriptions.append("warning: " + warning)
    return {"problems": problems, "descriptions": descriptions}


def recipe_staleness(
    repo_path: str,
    git_path: str,
    answer: UpstreamAnswer,
    max_age: int,
    age: Optional[int],
    declined: bool,
) -> Findings:
    """A recipe repo against its remote's tip, or by its fetch age when the tip is not known."""
    problems: List[str] = []
    descriptions: List[str] = []
    remote_tip = answer["sha"]
    if remote_tip:
        # The real question. A HEAD differing from the remote's is behind unless it already
        # contains the remote's tip: a commit of somebody's own on top is unpushed work,
        # counted as `ahead`, and `repo-update` pulls rather than pushes. A tip this disk
        # has not fetched is not an ancestor of anything here, so it reads as behind.
        tip_code, local_sha, _ = git(repo_path, ["rev-parse", "HEAD"], git_path)
        local_sha = local_sha.strip()
        contains_code, _, _ = (
            git(repo_path, ["merge-base", "--is-ancestor", remote_tip, "HEAD"], git_path)
            if tip_code == 0 and local_sha and local_sha != remote_tip
            else (1, "", "")
        )
        if tip_code == 0 and local_sha and local_sha != remote_tip and contains_code != 0:
            problems.append(RECIPE_BEHIND_PROBLEM)
            descriptions.append(
                "behind its remote ({} -> {})".format(local_sha[:8], remote_tip[:8])
            )
    elif max_age > 0 and age is not None and age > max_age and not declined:
        # Only when the remote could not be reached, or the comparison is switched off.
        # Fetch age is a fact about a clock rather than about the repo: it fires on every
        # recipe repo at once because `repo-update` moves them together, and it keeps
        # firing after upstream has published nothing at all. Never for a repo named in
        # GitUpstreamSkipRepos: the age stands in for asking upstream, which was switched off.
        problems.append("{} in {}d".format(RECIPE_UNFETCHED_PROBLEM, age))
        descriptions.append("last fetched {}d ago, remote unreachable".format(age))
    return {"problems": problems, "descriptions": descriptions}


class CheckoutOwnership(TypedDict):
    """Whether a checkout is the operator's, and whether it is bigger than any use they have
    for it. `own_commit_age_days` is -1 for never and None for unknown. `own_work_cold` is True
    when there is no commit of yours here within `own_commit_stale_days`, and None when that is
    unknown. `descriptions` names a reference clone; neither question is ever a problem."""

    remote_url: str
    # Whether `remote_url` had a credential in it, which `redact_remote_url` removed.
    remote_credential: bool
    # Whether git expands `remote_url` by an `insteadOf` rule kept in the checkout itself, which
    # a clone pasted elsewhere does not see (`rewrite_is_local`): its clone is withheld.
    remote_rewrite_local: bool
    # The GitHub repo the remote names, `owner/name`, or "".
    remote_github: str
    own_remote: bool
    own_commit_age_days: Optional[int]
    own_work_cold: Optional[bool]
    pack_bytes: int
    submodule_history: bool
    shallow: bool
    reference_clone: bool
    # `submodule_local_work`'s answer for an already-shallow reference checkout with submodule
    # history, the one kind whose row hands over the in-place removal; None for one it could
    # not read, absent for every other checkout, which is never walked.
    submodule_local_work: NotRequired[Optional[List[str]]]
    # When that walk started: the resolver hands its command over only while this is recent and
    # no later Git light ran without walking again (`resolvers_git.stored_walk_withheld`).
    submodule_walked_utc: NotRequired[str]
    descriptions: List[str]


def checkout_ownership(
    repo_path: str,
    git_path: str,
    branch: str,
    local_config: Dict[str, str],
    own_remotes: List[str],
    own_commit_stale_days: int,
    reference_floor_bytes: int,
    walk_submodules: bool = True,
    walk_budget: Optional["WalkBudget"] = None,
) -> CheckoutOwnership:
    """Two local questions, neither ever a problem: a full clone of somebody else's project is a
    suggestion about disk rather than drift, and nothing here can establish push access offline.
    """
    # Redacted before anything else reads it: the record is written to git-repos.json and the
    # URL handed over in a `git clone`, neither of which may contain a token.
    # `GitOwnRemotes` is matched against the URL as read, in memory only, since a fragment
    # such as `alice@github.com/alice` names a user the redaction removes.
    read_url, effective_url = tracked_remote_url(repo_path, git_path, branch, local_config)
    remote_url, remote_credential = redact_remote_url(read_url)
    # Only when git rewrote it: one more read, on the rare checkout with a rule that applies.
    # And only when a credential was removed: one more, since the URL handed over is then not
    # the one git read, and a rule of the operator's own that matches it alone would send the
    # clone to another host; it must reach the read URL's destination, credential removed.
    rewrite_local = bool(
        read_url
        and effective_url
        and (
            (effective_url != read_url and rewrite_is_local(git_path, read_url, effective_url))
            or (remote_credential and redacted_goes_elsewhere(git_path, remote_url, effective_url))
        )
    )
    mine_by_remote = any(fragment and fragment in read_url for fragment in own_remotes)
    # `owner/name` only, which holds no token: a GitHub shorthand rewritten by insteadOf is a
    # GitHub repo only in the URL git uses.
    remote_github = github_forks.github_repo(read_url) or github_forks.github_repo(effective_url)
    own_commit_age = days_since_own_commit(repo_path, git_path, local_config)
    # Nothing of yours for a year, or nothing at all. Unknown stays out: no identity configured
    # is not evidence that a repository is somebody else's.
    cold_for_me = own_commit_age is not None and (
        own_commit_age == NEVER_COMMITTED or own_commit_age >= own_commit_stale_days
    )
    packs = pack_bytes(repo_path)
    submodule_history = submodule_history_present(repo_path)
    shallow = shallow_checkout(repo_path)
    bulky = larger_than_needed(packs, reference_floor_bytes, submodule_history, shallow)
    reference_clone = bool(cold_for_me and not mine_by_remote and bulky)
    descriptions = (
        [
            "reference checkout, {}MB of packs{}{}".format(
                packs // (1024 * 1024),
                ", already shallow" if shallow else "",
                " with submodule history" if submodule_history else "",
            )
        ]
        if reference_clone
        else []
    )
    ownership: CheckoutOwnership = {
        "remote_url": remote_url,
        "remote_credential": remote_credential,
        "remote_rewrite_local": rewrite_local,
        "remote_github": remote_github,
        "own_remote": mine_by_remote,
        "own_commit_age_days": own_commit_age,
        # Unknown stays None rather than False: `resolvers_git.checkout_purpose` reads False as
        # "you commit here", which no identity cannot say.
        "own_work_cold": None if own_commit_age is None else cold_for_me,
        "pack_bytes": packs,
        "submodule_history": submodule_history,
        "shallow": shallow,
        "reference_clone": reference_clone,
        "descriptions": descriptions,
    }
    if reference_clone and shallow and submodule_history and walk_submodules:
        # Walked here, once per light run, rather than on every report build: the row reads it
        # from the record, and only its Re-check walks again.
        ownership["submodule_walked_utc"] = dtcommon.utc_stamp()
        ownership["submodule_local_work"] = submodule_local_work(repo_path, git_path, walk_budget)
    return ownership


def larger_than_needed(
    packs: int, floor_bytes: int, submodule_history: bool, shallow: bool
) -> bool:
    """Whether migrating this checkout would reclaim anything: the size half of a reference
    clone, shared by the light and `resolvers_git.reference_clone_candidates` so they agree.

    Either arm is enough: a clone over the floor is worth mentioning whatever its shape, and
    initialized submodule history is worth mentioning whatever its size, because that is the
    arrangement where the ratio goes wrong fastest. Requiring both missed a large clone with
    no submodules entirely - a kernel tree would have stayed silent at any size.

    Except that a shallow checkout with no submodule history has nothing left to drop: depth 1
    is as small as a clone gets, and the one smaller arrangement, a blob-filtered clone, is the
    decision *Partial clone (`--filter=blob:none`) - rejected*. Its packs are the tree at one
    commit, so the floor arm would otherwise list the clone the row's own advice produced.
    """
    if shallow and not submodule_history:
        return False
    return bool(submodule_history or (floor_bytes and packs >= floor_bytes))


def annotate_forks(
    records: List[Dict[str, Any]],
    config: Dict[str, Any],
    git_path: str,
    fetcher: Optional[github_forks.Fetcher] = None,
) -> str:
    """Asks GitHub about every repo whose remote is a GitHub repository, and records the answer.

    Returns the light's one line about it. Recipe repos are not asked: `autopkg repo-update`
    pulls their origin, which is the org's repository rather than anybody's fork. A repo in
    `GitUpstreamSkipRepos` is not asked either - its upstream is a question the operator chose
    not to have answered, and a fork's parent is the same question one remote further away.
    `GitRemoteTipTTLHours` 0 stops it with every other remote ask.
    """
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    skip = upstream_skip_repos(config)
    enabled = bool(dtconfig.setting(config, "git", "ask_fork_parent"))
    ttl_hours = remote_tip_ttl_hours(config)
    pending: Dict[str, str] = {}
    settled: Dict[str, github_forks.ForkAnswer] = {}
    for record in records:
        path = str(record.get("path", ""))
        fork = (
            ""
            if record.get("is_recipe_repo")
            else str(record.get("remote_github", ""))
            or github_forks.github_repo(str(record.get("remote_url", "")))
        )
        if not fork:
            settled[path] = github_forks.answer(github_forks.STATE_NOT_GITHUB, "")
        elif normalized_repo_path(path) in skip:
            settled[path] = github_forks.answer(github_forks.STATE_DECLINED, fork, UNCHECKED_DETAIL)
        elif not enabled:
            settled[path] = github_forks.answer(
                github_forks.STATE_OFF, fork, "GitAskForkParent is off"
            )
        elif ttl_hours <= 0:
            settled[path] = github_forks.answer(
                github_forks.STATE_OFF, fork, "GitRemoteTipTTLHours is 0, so no remote is asked"
            )
        else:
            pending[path] = fork
    cache: Dict[str, Dict[str, Any]] = {"repos": {}, "compares": {}, "limit": {}}
    if pending:
        cache = github_forks.load_cache(support_dir)
    answers, tally = github_forks.ask_forks(list(pending.values()), cache, ttl_hours, fetcher)
    if tally["live"] or tally["changed"]:
        github_forks.save_cache(support_dir, cache)
    for path, fork in pending.items():
        settled[path] = answers[fork]
    for record in records:
        apply_fork_answer(record, settled[str(record.get("path", ""))], git_path)
    # Counted per repository rather than per checkout: two clones of one fork are one question.
    forks = [found for found in answers.values() if found["parent"]]
    behind = [found for found in forks if int(found["behind"] or 0) > 0]
    unanswered: Dict[str, int] = {}
    for found in answers.values():
        if found["state"] == github_forks.STATE_NOT_ASKED:
            # The reason without the rate limit's reset time, so one limit is one count.
            reason = found["detail"].split(" (resets", 1)[0]
            unanswered[reason] = unanswered.get(reason, 0) + 1
    stopped: Dict[str, int] = {}
    for found in settled.values():
        if found["state"] in (github_forks.STATE_OFF, github_forks.STATE_DECLINED):
            stopped[found["detail"]] = stopped.get(found["detail"], 0) + 1
    # Each reason with its count, sorted so the line reads the same each run.
    unanswered_text = ", ".join(
        "{} {}".format(count, reason) for reason, count in sorted(unanswered.items())
    )
    stopped_text = "".join(
        "; {} not asked: {}".format(count, reason) for reason, count in sorted(stopped.items())
    )
    return (
        "GitHub forks: {} asked, {} live, {} from cache, {} kept from an earlier compare; "
        "{}, {} behind their parent; not answered: {}{}".format(
            dtcommon.counted(len(answers), "repo"),
            dtcommon.counted(tally["live"], "answer"),
            tally["cache"],
            tally["carried"],
            dtcommon.counted(len(forks), "fork"),
            len(behind),
            unanswered_text or "none",
            stopped_text,
        )
    )


def apply_fork_answer(
    record: Dict[str, Any], found: github_forks.ForkAnswer, git_path: str
) -> None:
    """The record's `fork_*` fields, and what they change about its problems, prose and class.

    GitHub compared the fork's server branch, so the checkout is judged by it before anything is
    said about the checkout: the local default branch at exactly the fork's tip
    (`fork_local_level`) is behind the parent by exactly GitHub's count, and that replaces a
    project count that was only a floor. Anywhere else, the lag is the fork's - a topic branch
    pushed to a stale fork, say - and is said as the fork's. Only a checkout something runs
    from turns it into a problem, as for every other way of being behind.
    """
    path = str(record.get("path", ""))
    record.update(
        {
            "fork_state": found["state"],
            "fork_repo": found["fork"],
            "fork_parent": found["parent"],
            "fork_default": found["fork_default"],
            "fork_parent_default": found["parent_default"],
            "fork_behind": found["behind"],
            "fork_ahead": found["ahead"],
            "fork_age_hours": found["age_hours"],
            "fork_skip_detail": found["detail"],
            "fork_carried_from_utc": found["carried_from_utc"],
            "fork_local_level": False,
        }
    )
    added: List[str] = []
    if found["state"] == github_forks.STATE_ASKED and found["fork_default"] and found["fork_tip"]:
        code, local_sha, _ = git(
            path,
            ["rev-parse", "--verify", "--quiet", "refs/heads/" + found["fork_default"]],
            git_path,
        )
        record["fork_local_level"] = code == 0 and local_sha.strip() == found["fork_tip"]
    behind = int(found["behind"] or 0)
    if found["state"] == github_forks.STATE_ASKED and behind > 0:
        executed = bool(record.get("runs_from_checkout"))
        if record["fork_local_level"]:
            project_url = ""
            if record.get("project_remote"):
                code, stdout, _ = git(
                    path, ["remote", "get-url", str(record["project_remote"])], git_path
                )
                project_url = stdout.strip() if code == 0 else ""
            if (
                record.get("project_state") == UPSTREAM_ASKED
                and record.get("project_behind_is_floor")
                and github_forks.github_repo(project_url) == found["parent"]
            ):
                # The same project, counted exactly where the local read could only say "at
                # least": GitHub has the objects this disk has not fetched.
                record["project_behind"] = behind
                record["project_behind_is_floor"] = False
                record["project_counted_by_github"] = True
            if executed and not any(
                PROJECT_BEHIND_PROBLEM in str(problem) for problem in record["problems"]
            ):
                record["problems"].append(
                    "{} {} {}".format(behind, PROJECT_BEHIND_PROBLEM, found["parent"])
                )
            added.append(
                "local {} at the fork's tip, so {} behind {} (counted by GitHub){}".format(
                    found["fork_default"],
                    behind,
                    found["parent"],
                    "" if executed else ", advisory; this repo is not run from its checkout",
                )
            )
        else:
            added.append(
                "fork {} on GitHub {} behind {}".format(found["fork"], behind, found["parent"])
            )
    elif found["state"] == github_forks.STATE_NOT_ASKED:
        added.append("GitHub fork check not answered: {}".format(found["detail"]))
    if found["carried_from_utc"] and added:
        # A count kept from an earlier compare is never presented as this run's.
        added.append(
            "GitHub's count as of {}, not renewed: {}".format(
                found["carried_from_utc"], found["detail"]
            )
        )
    if added:
        parts = [part for part in str(record.get("description", "")).split(", ") if part]
        # Kept last, where inspect_repo puts it, and dropped if this added a problem.
        clean = bool(parts) and parts[-1] == "clean @ HEAD"
        if clean:
            parts.pop()
        tail = ["clean @ HEAD"] if clean and not record["problems"] else []
        record["description"] = ", ".join(parts + added + tail)
    # Only an answer GitHub gave can change the class; every other state adds nothing it reads.
    if found["state"] == github_forks.STATE_ASKED:
        record["remediation_class"] = classify_repo(record)


def fork_local_behind(record: Dict[str, Any]) -> bool:
    """Whether GitHub measured the local default branch behind the parent: the branch at the
    fork's tip, and the fork behind."""
    return bool(
        record.get("fork_state") == github_forks.STATE_ASKED
        and record.get("fork_local_level")
        and int(record.get("fork_behind") or 0) > 0
    )


def unexamined_upstream(answer: UpstreamAnswer, reason: str, detail: str) -> Dict[str, Any]:
    """The upstream fields for a record that stopped before any comparison could run.

    A repo in GitUpstreamSkipRepos keeps its own reason: it would not have been asked whatever
    stopped it.
    """
    declined = answer["skip_reason"] in DECLINED_SKIPS
    return {
        "behind_is_floor": False,
        "upstream_state": UPSTREAM_DECLINED if declined else UPSTREAM_NOT_ASKED,
        "upstream_age_hours": None,
        "upstream_skip_reason": answer["skip_reason"] if declined else reason,
        "upstream_skip_detail": answer["skip_detail"] if declined else detail,
        "upstream_warnings": answer_warnings(answer),
        "upstream_remote": answer["remote"],
        "upstream_ref": answer["ref"],
    }


def project_fields(
    repo_path: str,
    git_path: str,
    answer: UpstreamAnswer,
    branch: str,
    default_branch: Optional[str],
    project_remote_names: Sequence[str],
    stopped: Optional[Tuple[str, str]] = None,
    local_config: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """The record's `project_*` fields: the project's tip against the local default branch.

    `project_remote: ""` alone for a repo with no project question, so nothing else about it
    changes. Otherwise the state is the upstream's vocabulary: `asked` beside a comparison,
    `stale` where a setting stopped it, `declined` for the skip list, and `not_asked` for every
    failure. `project_behind` is None wherever it was not measured: unknown is not zero.

    The comparison is with `refs/heads/<default>` rather than HEAD, because the project's default
    branch is what a topic branch would be cut from; HEAD only where the default is unknown. A
    default with no local branch is not compared at all, since a tip absent from this disk would
    otherwise be counted as that missing branch being behind. `stopped` is an inspection that
    ended before any comparison, recorded as its reason unless the repo was declined.
    `local_config` is `read_local_config`'s, read here when the caller has not already read it.
    """
    project = answer["project"]
    remote = project["remote"]
    if not remote and project["skip_reason"] and RECIPE_REPO_MARKER not in repo_path:
        # Never framed, so whether there is a project to leave unasked comes from a local read
        # that frames nothing and asks nobody.
        if local_config is None and project_remote_names:
            local_config = read_local_config(repo_path, git_path)
        remote = local_project_remote(local_config or {}, branch, project_remote_names)
    if not remote:
        return {"project_remote": ""}
    fields: Dict[str, Any] = {
        "project_remote": remote,
        "project_state": UPSTREAM_NOT_ASKED,
        "project_behind": None,
        "project_behind_is_floor": False,
        "project_age_hours": None,
        "project_skip_reason": project["skip_reason"],
        "project_skip_detail": project["skip_detail"],
    }
    if project["skip_reason"] in DECLINED_SKIPS:
        return dict(fields, project_state=UPSTREAM_DECLINED)
    if stopped:
        return dict(fields, project_skip_reason=stopped[0], project_skip_detail=stopped[1])
    if not project["sha"]:
        if project["skip_reason"] in POLICY_SKIPS:
            return dict(fields, project_state=UPSTREAM_STALE)
        return fields
    against = "HEAD"
    if default_branch:
        against = "refs/heads/" + default_branch
        exists, _, _ = git(repo_path, ["show-ref", "--verify", "--quiet", against], git_path)
        if exists != 0:
            return dict(
                fields,
                project_skip_reason=SKIP_COMPARE_FAILED,
                project_skip_detail="no local {} branch to compare with the project's tip".format(
                    default_branch
                ),
            )
    compared = compare_with_tip(repo_path, git_path, project["sha"], against)
    if compared is None:
        return dict(
            fields,
            project_skip_reason=SKIP_COMPARE_FAILED,
            project_skip_detail="{} answered {} and it could not be compared with {}".format(
                remote, project["sha"][:8], against
            ),
        )
    behind, floor = compared
    return dict(
        fields,
        project_state=UPSTREAM_ASKED,
        project_behind=behind,
        project_behind_is_floor=floor,
        project_age_hours=round(max(0.0, time.time() - project["asked_epoch"]) / 3600.0, 1),
    )


def read_local_config(repo_path: str, git_path: str) -> Dict[str, str]:
    """`LOCAL_CONFIG_PATTERN`'s keys and their effective values, the last one winning as in git.

    Empty both when nothing matched (exit 1) and when the read failed, which is what each
    `git config --get` this replaces answered too: no identity, no branch remote, no remote names.
    Every consumer treats an absent key as unknown rather than as a value.
    """
    code, stdout, _ = git(
        repo_path, ["config", "-z", "--get-regexp", LOCAL_CONFIG_PATTERN], git_path
    )
    values: Dict[str, str] = {}
    # `key LF value NUL`, repeated; a later scope's value replaces an earlier one's, except a
    # remote's URL, which is multi-valued: git fetches from the first and pushes to every one,
    # so the first is the remote a clone of it reads.
    for token in stdout.split("\0") if code == 0 else []:
        key, _, value = token.partition("\n")
        if key and REMOTE_URL_KEY.match(key):
            values.setdefault(key, value)
        elif key:
            values[key] = value
    return values


def local_project_remote(
    local_config: Dict[str, str], branch: str, project_remote_names: Sequence[str]
) -> str:
    """The project remote of a repo whose question was never framed, from its config alone."""
    if not project_remote_names:
        return ""
    # A list comprehension in `remote_config`'s (scope, key, value) shape, scope unread here.
    entries = [("", key, value) for key, value in local_config.items()]
    own_remote = local_config.get("branch.{}.remote".format(branch), "") if branch else ""
    return project_remote_name(entries, own_remote, project_remote_names)


def local_work_fields(
    repo_path: str,
    git_path: str,
    ahead: Optional[int],
    unmerged: Optional[int],
    dirty_count: Optional[int],
    walk_submodules: bool = False,
    walked: Optional[Tuple[Optional[List[str]]]] = None,
    walk_budget: Optional["WalkBudget"] = None,
    patch_matches: Optional[PatchMatches] = None,
    twin_count: int = 0,
) -> Dict[str, Any]:
    """What a checkout has that exists nowhere else, and the commands the app hands over.

    For the Repositories table, where the question is whether deleting a checkout loses anything.
    The two reads are local refs only, so they are as old as the last fetch, like `ahead`. None
    is a read that failed or never ran, and decides `unknown` unless something was found anyway.

    A linked worktree shares its branches, stash and reflogs with the checkout it belongs to,
    and `git worktree remove` keeps all of them, so they are recorded but decide nothing here:
    counted, a clean worktree read as having the main checkout's stash. What removing it loses
    is its own uncommitted changes and the commits only its HEAD reaches.

    `rm -rf` on a checkout with submodule history deletes every submodule's working tree and
    `.git/modules`, where an ignored file, a skip-worktree edit or a commit inside a submodule is
    invisible to the parent's status. So it is handed over only when `submodule_local_work`
    found nothing (`submodule_removal`): walked here when `walk_submodules` (the Git light, not a
    Re-check) and the checkout has no local work of its own, or taken from `walked`, the
    one-element tuple of a walk `checkout_ownership` already ran. Which checkouts have such
    history is `index_marks`'s, not `submodule_history_present`'s. A checkout with
    nothing of its own whose removal that withholds reads `LOCAL_WORK_SUBMODULES` when the walk
    found something and `unknown` otherwise, so the duplicate-recipe row, the light and every
    other reader of `local_work` take it as work, not as safely reproducible.

    `twin_count` is `tree_status`'s case twins, which `dirty_count` leaves out: named, and the
    removal withheld (`CASE_TWINS_NOTE`).
    """
    worktree_of = linked_worktree_of(repo_path, git_path)
    # Once for the checkout: every read below takes the same shared refs.
    refs_unread = refs_unreadable(common_git_dir(repo_path))
    branch_commits = local_branch_commits(repo_path, git_path, refs_unread)
    stash = stash_present(repo_path, git_path)
    reflog, reflog_tips = reflog_only_commits(
        repo_path, git_path, stash, refs_unread=refs_unread, patch_matches=patch_matches
    )
    head_commits: Optional[int] = 0
    if worktree_of:
        head_commits, reflog_tips = reflog_only_commits(
            repo_path, git_path, stash, "HEAD", refs_unread, patch_matches
        )
        local_work, detail = local_work_summary(0, 0, 0, False, dirty_count, 0, head_commits)
    else:
        local_work, detail = local_work_summary(
            ahead, unmerged, branch_commits, stash, dirty_count, reflog
        )
    removable = True
    withheld: List[str] = []
    marks = index_marks(repo_path, git_path) if worktree_of is not None else (False, False, "")
    if marks is None:
        withheld.append("whether submodules or hidden paths are listed could not be read")
    elif marks[1]:
        withheld.append("paths marked skip-worktree or assume-unchanged")
    if marks and marks[0] and worktree_of:
        # `git worktree remove` empties a submodule folder that was never initialized, whatever
        # was put in it, and refuses only an initialized one: a linked worktree is not walked.
        withheld.append("submodules listed, whose folders git worktree remove would empty unread")
    # The checkout's own paused merge, rebase, cherry-pick, revert or bisect: its autostash is
    # the only copy of an edit, and `rm -rf` deletes it with the rest.
    paused = state_phrase(own_git_dir(repo_path)) if worktree_of is not None else ""
    if paused:
        withheld.append(paused)
    # A linked worktree's index, HEAD and paused autostash live in `.git/worktrees/<name>`,
    # which `rm -rf` of this checkout deletes and nothing read here looks at.
    linked = worktree_phrase(own_git_dir(repo_path)) if worktree_of == "" else ""
    if linked:
        withheld.append(linked + LINKED_WORKTREES_LOOK)
    # `tree_status`'s case twins: not counted as uncommitted, and a removal reads names exactly
    # (`CASE_EXACT_READ`), so it withholds rather than trust the volume's folding.
    if twin_count:
        withheld.append(CASE_TWINS_NOTE.format(dtcommon.counted(twin_count, "path")))
    for phrase in withheld:
        removable = False
        detail.insert(len(detail) - 1, phrase)
        if local_work == LOCAL_WORK_NONE:
            local_work = LOCAL_WORK_UNKNOWN
    # Walked only when nothing above already withholds the removal, which the walk could not
    # give back: a walk is up to hundreds of launches.
    if removable and marks and marks[0] and worktree_of == "":
        removable, said, found = submodule_removal(
            repo_path, git_path, local_work, walk_submodules, walked, walk_budget, marks[2]
        )
        detail.insert(len(detail) - 1, said)
        if not removable and local_work == LOCAL_WORK_NONE:
            local_work = LOCAL_WORK_SUBMODULES if found else LOCAL_WORK_UNKNOWN
    if worktree_of:
        detail.insert(0, WORKTREE_DETAIL.format(worktree_of))
    elif worktree_of is None:
        detail.insert(len(detail) - 1, "whether this is a linked worktree could not be read")
        if local_work == LOCAL_WORK_NONE:
            local_work = LOCAL_WORK_UNKNOWN
    return {
        "worktree_of": worktree_of,
        "local_branch_commits": branch_commits,
        "reflog_commits": reflog,
        "head_only_commits": head_commits,
        "stash_present": stash,
        "nested_worktrees": nested_worktrees(repo_path),
        "local_work": local_work,
        "local_work_detail": detail,
        **local_work_commands(
            repo_path, local_work, worktree_of if removable else None, reflog_tips
        ),
    }


def submodule_removal(
    repo_path: str,
    git_path: str,
    local_work: str,
    walk_submodules: bool,
    walked: Optional[Tuple[Optional[List[str]]]],
    walk_budget: Optional["WalkBudget"] = None,
    listing: Optional[str] = None,
) -> Tuple[bool, str, bool]:
    """(whether the removal command may be handed over, the detail line saying why, whether a
    walk found something) for a checkout with submodule history.

    A linked worktree's `git worktree remove` leaves `.git/modules` with the main checkout, so
    it is unaffected. Otherwise only a walk that found nothing hands `rm -rf` over. The walk
    runs only for a checkout with no local work of its own, the one where *Remove from disk* is
    the next step, so the light walks no checkout somebody is working in; one with local work
    is looked at first, and the next light run walks it once it has none.
    """
    if walked is not None:
        found = walked[0]
    elif not walk_submodules:
        return (
            False,
            "submodules are read only by the Git light, so Remove from disk waits for it",
            False,
        )
    elif local_work != LOCAL_WORK_NONE:
        return (
            False,
            "submodules are read once the checkout has no local work of its own, "
            "so Remove from disk waits for that",
            False,
        )
    else:
        found = submodule_local_work(repo_path, git_path, walk_budget, listing)
    if found == []:
        return True, "every submodule was read on its own and holds nothing only here", False
    if found is None:
        return False, "submodules could not be read, so Remove from disk is not offered", False
    # The walk's own entry is `.`; named by its phrase alone, since it is no submodule.
    shown = "; ".join(
        entry[len(". (") : -1] if entry.startswith(". (") else entry for entry in found
    )
    known = holds_known_work(found)
    if known:
        lead = "submodules hold work"
    elif any(entry.startswith(". (") for entry in found):
        lead = "the submodule walk did not finish"
    else:
        lead = "not every submodule could be read"
    return False, lead + ", so Remove from disk is not offered: " + shown, known


# A phrase the walk writes when it could not read something, rather than when it found work: a
# failed read, the depth limit, or the budget (`WalkBudget.spent_phrase`, which holds a comma).
UNREAD_WALK_PHRASE = re.compile(
    r"the walk stopped at its budget of [^)]*?before every submodule was read"
    r"|[^,()]*could not be read|submodules nested deeper than were read"
    # A retired git dir's folder with files in it: nothing read their status, so what they are
    # is unknown rather than work.
    r"|files in its work tree, which no listed submodule reads"
)


def holds_known_work(found: Sequence[str]) -> bool:
    """Whether a walk's findings name anything other than what it could not read: only then is
    a checkout's `local_work` `work in submodules` rather than `unknown`."""
    for entry in found:
        # The last ` (`: a folder's name may hold one, and no phrase does.
        _, _, phrases = entry.rpartition(" (")
        if re.search(r"\w", UNREAD_WALK_PHRASE.sub("", phrases.rstrip(")"))):
            return True
    return False


def linked_worktree_of(repo_path: str, git_path: str) -> Optional[str]:
    """The checkout a linked worktree belongs to, "" for any other checkout, None if unreadable.

    Only a `.git` file costs a git call. A linked worktree's git dir is under the shared one's
    `worktrees/`, so the two differ; a submodule's `.git` file names a git dir that is its own.
    The checkout is the shared git dir's parent when that is `.git`, else the git dir itself,
    which is a bare repository's.
    """
    if not os.path.isfile(os.path.join(repo_path, ".git")):
        return ""
    code, stdout, _ = git(
        repo_path,
        ["rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
        git_path,
    )
    lines = stdout.splitlines()
    if code != 0 or len(lines) != 2:
        return None
    own, shared = (os.path.normpath(line.strip()) for line in lines)
    if own == shared:
        return ""
    return os.path.dirname(shared) if os.path.basename(shared) == ".git" else shared


def local_branch_commits(
    repo_path: str, git_path: str, refs_unread: Optional[bool] = None
) -> Optional[int]:
    """Commits on any local branch that no remote-tracking ref has, or None when unreadable.

    Wider than `ahead`, which compares one branch with one upstream: this sees every branch,
    including ones that never had an upstream, and a repo with no remote counts every commit.
    `refs_unread` is `refs_unreadable` of the shared git dir when the caller read it already.
    """
    if refs_unreadable(common_git_dir(repo_path)) if refs_unread is None else refs_unread:
        return None
    code, stdout, _ = git(
        repo_path, ["rev-list", "--count", "--branches", "--not", "--remotes"], git_path
    )
    counted = stdout.strip()
    return int(counted) if code == 0 and counted.isdigit() else None


def reflog_only_commits(
    repo_path: str,
    git_path: str,
    stash: Optional[bool],
    reaching: str = "--reflog",
    refs_unread: Optional[bool] = None,
    patch_matches: Optional[PatchMatches] = None,
) -> Tuple[Optional[int], List[str]]:
    """Commits only a local reflog reaches and no remote has, and their tips; None if unread.

    What a `git reset` or a deleted branch leaves behind: on no branch, so `--branches` cannot
    see it, and lost with the checkout like any unpushed commit. `--reflog` also walks every
    remote-tracking ref's reflog, where a fetch of a force-pushed branch leaves the old tip, and
    `refs/stash`'s, which is reported as a stash. Every commit either reflog ever pointed at is
    excluded with its ancestry, and so is a commit whose patch a remote has, such as the original
    `pull --rebase` replaced. An unread stash leaves the two inseparable, so the count is unknown.
    `reaching` "HEAD" counts a linked worktree's own instead, which is what removing it loses:
    its HEAD, every commit its own reflogs name (`worktree_reflog_commits`) and its
    `refs/worktree/*`, all deleted with `.git/worktrees/<name>`, with the same exclusions. Two
    git calls, three more and two pipes of two if any counts, one more on an answer
    `patch_matches` already has (`patches_a_remote_has`).
    """
    if refs_unread is None:
        refs_unread = refs_unreadable(common_git_dir(repo_path))
    if stash is None or refs_unread:
        return None, []
    own: List[str] = []
    if reaching == "HEAD":
        listed = worktree_reflog_commits(own_git_dir(repo_path))
        if listed is None:
            return None, []
        own = listed
    walked = ["--remotes"] + (["refs/stash"] if stash else [])
    code, stdout, _ = git(
        repo_path, ["log", "--walk-reflogs", "--format=%gD%x09%H"] + walked, git_path
    )
    if code != 0:
        return None, []
    excluded: Set[str] = set()
    for line in stdout.splitlines():
        selector, _, commit = line.partition("\t")
        ref = selector.rpartition("@{")[0]
        if ref == "refs/stash" or ref.startswith("refs/remotes/"):
            excluded.update(("^" + commit, "^" + ref + BEFORE_ANY_REFLOG_ENTRY))
    # On stdin: a busy remote's reflogs name thousands of commits. Stdin has its own `^`, which
    # the `--not` in argv does not flip.
    positives = [reaching, "--glob=refs/worktree/*"] if reaching == "HEAD" else [reaching]
    code, stdout, _ = git(
        repo_path,
        ["rev-list", "--parents", "--ignore-missing", "--stdin"]
        + positives
        + ["--not", "--branches", "--remotes"],
        git_path,
        # The worktree's reflog commits ahead of the exclusions: `--not` in argv does not flip
        # stdin, where each exclusion carries its own `^`.
        stdin_text="".join(entry + "\n" for entry in own + sorted(excluded)),
    )
    if code != 0:
        return None, []
    # A dict comprehension: each counted commit to its parents, from `--parents`' one line each.
    parents = {line.split()[0]: line.split()[1:] for line in stdout.splitlines() if line.strip()}
    for commit in patches_a_remote_has(repo_path, git_path, list(parents), patch_matches):
        parents.pop(commit, None)
    # A set comprehension: every parent of a commit still counted, so the rest are the tips.
    inner = {parent for listed in parents.values() for parent in listed}
    return len(parents), sorted(commit for commit in parents if commit not in inner)


def worktree_reflog_commits(git_dir: str) -> Optional[List[str]]:
    """Every commit a linked worktree's own reflogs name, old and new side of each entry, read
    as text with no launch; [] when it has none, None when one does not read or a refs or logs
    file under the worktree's git dir does not open (`refs_unreadable`). Every file under
    `<git dir>/logs/`, not only `logs/HEAD`: with `core.logAllRefUpdates=always` a
    `refs/worktree/*` ref keeps its reflog at `logs/refs/worktree/`, deleted with the worktree
    too. `--reflog` from a worktree is not this: it walks every worktree's reflogs and the
    shared ones."""
    if refs_unreadable(git_dir):
        return None
    logs = os.path.join(git_dir, "logs")
    if not os.path.isdir(logs):
        return []
    walk_failed: List[OSError] = []
    lines: List[str] = []
    for folder, _, files in os.walk(logs, onerror=walk_failed.append):
        for name in sorted(files):
            try:
                with open(os.path.join(folder, name), "rb") as handle:
                    lines.extend(handle.read().decode("utf-8", "replace").splitlines())
            except FileNotFoundError:
                continue  # pruned between the listing and the read
            except OSError:
                return None
    if walk_failed:
        return None
    commits: List[str] = []
    for line in lines:
        fields = line.split(" ", 2)
        commits.extend(
            field
            for field in fields[:2]
            if re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", field) and field.strip("0")
        )
    return list(dict.fromkeys(commits))


def patches_a_remote_has(
    repo_path: str,
    git_path: str,
    commits: List[str],
    patch_matches: Optional[PatchMatches] = None,
) -> Set[str]:
    """Which of `commits` a remote has as another commit with the same patch.

    By `git patch-id --stable` over a `log -p` of the commits and one of every remote commit since
    the ancestor they all share; an older remote commit is in every one's history, so it is no
    copy of any. Not the commits' own parents: a rebased copy is often the parent of the next
    commit made. A merge or an empty commit has no patch, so it never matches; neither does a
    commit whose content changed, or whose copy is older than the newest PATCH_COMPARISON_LIMIT
    remote commits. With no shared ancestor or a failed read nothing matches and the commits stay
    counted: they are reachable only from a reflog, which is measured, and being elsewhere is
    not. With `patch_matches`, an answer kept under the same `patch_match_key` is reused and no
    `log -p` runs; a new answer is kept, a failed one is not.
    """
    if not commits:
        return set()
    key = patch_match_key(repo_path, git_path, commits) if patch_matches is not None else ""
    if key and patch_matches is not None:
        # This run's answer before the file's: the same in content, and the one saved.
        remembered = patch_matches["used"].get(key, patch_matches["known"].get(key))
        if remembered is not None:
            patch_matches["used"][key] = remembered
            return set(remembered)
    matched = compare_patches(repo_path, git_path, commits)
    if matched is None:
        return set()
    if key and patch_matches is not None:
        patch_matches["used"][key] = sorted(matched)
    return matched


def patch_match_key(repo_path: str, git_path: str, commits: List[str]) -> str:
    """SHA-256 of everything `compare_patches`' answer depends on: the commits, every
    remote-tracking ref with its tip, and PATCH_COMPARISON_LIMIT. Commits are immutable, so the
    same three give the same answer; "" when the tips do not read. One git call."""
    code, stdout, _ = git(
        repo_path, ["for-each-ref", "--format=%(objectname) %(refname)", "refs/remotes"], git_path
    )
    if code != 0:
        return ""
    hashed = hashlib.sha256("limit {}\n".format(PATCH_COMPARISON_LIMIT).encode("utf-8"))
    for commit in sorted(set(commits)):
        hashed.update("commit {}\n".format(commit).encode("utf-8"))
    for line in sorted(stdout.splitlines()):
        hashed.update("remote {}\n".format(line).encode("utf-8"))
    return hashed.hexdigest()


def compare_patches(repo_path: str, git_path: str, commits: List[str]) -> Optional[Set[str]]:
    """`patches_a_remote_has`'s comparison, None when a read failed or no ancestor is shared.

    Each `log -p` is piped into its own `patch-id --stable` (`git_piped`), which prints one
    `<patch id> <commit>` line per commit with a patch, so only those lines, about 82 bytes per
    commit, enter this process. Two patch-id runs answer as one over both would: each patch's id
    is its own. Five git launches.
    """
    code, stdout, _ = git(repo_path, ["merge-base", "--octopus", "--all"] + commits, git_path)
    bases = stdout.split()
    if code != 0 or not bases:
        return None
    # Formatting is fixed rather than configured: both sides come from one process each, but a
    # colored or textconv'd diff is not a patch `patch-id` can read.
    shown = ["log", "-p", "--no-merges", "--no-color", "--no-ext-diff", "--no-textconv"]
    shown += ["--format=commit %H", "--stdin"]
    # Two reads, so every commit that is not one of `commits` is one a remote has: walked from
    # the commits, the log would also reach what only a remote's reflog records.
    code, remote_ids, _ = git_piped(
        repo_path,
        shown + ["--remotes", "--max-count={}".format(PATCH_COMPARISON_LIMIT)],
        PATCH_ID,
        git_path,
        stdin_text="".join("^" + base + "\n" for base in bases),
    )
    if code != 0:
        return None
    code, own_ids, _ = git_piped(
        repo_path,
        shown + ["--no-walk"],
        PATCH_ID,
        git_path,
        stdin_text="".join(commit + "\n" for commit in commits),
    )
    if code != 0:
        return None
    by_patch: Dict[str, Set[str]] = {}
    for line in (remote_ids + own_ids).splitlines():
        patch, _, commit = line.partition(" ")
        by_patch.setdefault(patch, set()).add(commit.strip())
    counted = set(commits)
    # A set comprehension: a counted commit sharing its patch with a commit that is not counted.
    return {
        commit for sharing in by_patch.values() if sharing - counted for commit in sharing & counted
    }


def load_patch_matches(support_dir: str) -> PatchMatches:
    """`reflog-patch-matches.json`'s answers as `known`, with nothing `used` yet. A file that is
    missing, does not parse, or has another schema is no answers; an entry whose key is not a
    SHA-256 or whose commits are not a list of hex ids is skipped, and is found again."""
    known: Dict[str, List[str]] = {}
    stored: Any = {}
    if support_dir:
        try:
            with open(os.path.join(support_dir, PATCH_MATCHES_FILENAME)) as handle:
                stored = json.load(handle)
        except (OSError, ValueError):
            stored = {}
    entries: Any = {}
    if isinstance(stored, dict) and stored.get("schema") == PATCH_MATCHES_SCHEMA:
        entries = stored.get("matches")
    for key, matched in (entries if isinstance(entries, dict) else {}).items():
        if not re.fullmatch(r"[0-9a-f]{64}", str(key)) or not isinstance(matched, list):
            continue
        # A generator expression: every commit is a string git could have printed as an id.
        if all(isinstance(commit, str) and HEX_SHA.fullmatch(commit) for commit in matched):
            known[str(key)] = matched
    return {"known": known, "used": {}}


def save_patch_matches(support_dir: str, patch_matches: PatchMatches) -> None:
    """This run's answers alone, written only when they differ from the file's, so the file is
    as large as the last run's answers and an unchanged run writes nothing. Atomic like every
    artifact, and best-effort: a cache that cannot be saved costs the comparison next run."""
    if not support_dir or patch_matches["used"] == patch_matches["known"]:
        return
    payload = {
        "schema": PATCH_MATCHES_SCHEMA,
        "generated_utc": dtcommon.utc_stamp(),
        "matches": patch_matches["used"],
    }
    matches_path = os.path.join(support_dir, PATCH_MATCHES_FILENAME)
    write_error = artifacts.write_json_atomically(matches_path, payload)
    if write_error:
        dtcommon.log("git: reflog patch matches not cached: " + write_error)


def stash_present(repo_path: str, git_path: str) -> Optional[bool]:
    """Whether `refs/stash` exists. Exit 1 with nothing printed is the only "no" git gives."""
    code, stdout, stderr = git(
        repo_path, ["rev-parse", "--verify", "--quiet", "refs/stash"], git_path
    )
    if code == 0:
        return True
    if code == 1 and not stdout.strip() and not stderr.strip():
        return False
    return None


def local_work_summary(
    ahead: Optional[int],
    unmerged: Optional[int],
    branch_commits: Optional[int],
    stash: Optional[bool],
    dirty_count: Optional[int],
    reflog_commits: Optional[int] = 0,
    head_commits: Optional[int] = 0,
) -> Tuple[str, List[str]]:
    """(`local_work`, `local_work_detail`): the worst thing found, then everything found.

    Commits first, because a stash or a dirty tree is visible to anybody who opens the checkout
    and a commit on a branch nobody pushed is not. Unknown comes after every finding and before
    none: a read that failed is the one way to arrive at "none" without having looked.

    What a submodule holds is not here: `tree_status` reads no submodule's work tree, and
    `submodule_removal`, from the walk, decides `LOCAL_WORK_SUBMODULES`.
    """
    detail: List[str] = []
    if branch_commits:
        detail.append(
            dtcommon.counted(branch_commits, "commit") + " on local branches no remote has"
        )
    if ahead:
        detail.append(dtcommon.counted(ahead, "commit") + " ahead of upstream")
    if unmerged:
        detail.append(
            dtcommon.counted(unmerged, "commit") + " the remote's default branch does not have"
        )
    if reflog_commits:
        detail.append(
            dtcommon.counted(reflog_commits, "commit") + " reachable only from the reflog"
        )
    if head_commits:
        detail.append(
            dtcommon.counted(head_commits, "commit") + " only this worktree's HEAD reaches"
        )
    if stash:
        detail.append("a stash")
    if dirty_count:
        detail.append(dtcommon.counted(dirty_count, "uncommitted file"))
    # A list comprehension naming each read that came back None, in the order they are taken.
    unread = [
        label
        for label, value in (
            ("local branch commits could not be read", branch_commits),
            ("whether there is a stash could not be read", stash),
            ("commits only a reflog reaches could not be read", reflog_commits),
            ("commits only this worktree's HEAD reaches could not be read", head_commits),
            ("uncommitted changes could not be read", dirty_count),
        )
        if value is None
    ]
    if ahead is None or unmerged is None:
        unread.append("commits on HEAD were not compared with a remote")
    detail.extend(unread)
    detail.append(IGNORED_FILES_NOTE)
    counts = (ahead, unmerged, branch_commits, reflog_commits, head_commits)
    if any((count or 0) > 0 for count in counts):
        return LOCAL_WORK_UNPUSHED, detail
    if stash:
        return LOCAL_WORK_STASH, detail
    if (dirty_count or 0) > 0:
        return LOCAL_WORK_UNCOMMITTED, detail
    if unread:
        return LOCAL_WORK_UNKNOWN, detail
    return LOCAL_WORK_NONE, detail


def local_work_commands(
    repo_path: str,
    local_work: str,
    worktree_of: Optional[str] = "",
    reflog_tips: Sequence[str] = (),
) -> Dict[str, str]:
    """The look-before-you-delete line matched to `local_work`, its label, and the delete line.

    Handed over, never run. Inline quoting at every argument is deliberate: the AST test that
    checks every rendered command reads the call, and a quoted local would read as unquoted.

    A linked worktree is removed with `git worktree remove`, never `rm -rf`: git refuses while it
    has uncommitted changes, and removes the main checkout's record of it, which `rm -rf`
    leaves behind as a worktree git still lists. It runs from inside the worktree it removes.
    A `worktree_of` of None is a `.git` file nobody could resolve, so which of the two removes
    it is unknown, and no removal command is handed over: `rm -rf` on a linked worktree is the
    wrong one, and the app says none was offered.

    `reflog_tips` are the newest of the commits only a reflog reaches, appended after a second
    `--not` that makes them positive again, so the commit look lists what `reflog_commits`
    counts and not the remote-tracking reflogs `--reflog` would.
    """
    return {
        "status_label": LOCAL_WORK_LOOKS[local_work][0],
        "status_command": (
            shell_command(
                "git -C",
                shell_argument(repo_path),
                LOCAL_WORK_LOOKS[local_work][1],
                # A list comprehension: one quoted argument per tip, after a `--not` that
                # reverses the look's own.
                *(
                    ["--not"] + [shell_argument(tip) for tip in reflog_tips]
                    if reflog_tips and local_work == LOCAL_WORK_UNPUSHED
                    else []
                ),
            )
            if LOCAL_WORK_LOOKS[local_work][1]
            else ""
        ),
        # A chained conditional: a linked worktree, an ordinary checkout, or unknown.
        "removal_command": (
            shell_command(
                "git -C",
                shell_argument(repo_path),
                "worktree remove",
                shell_argument(repo_path),
            )
            if worktree_of
            else shell_command("rm -rf", shell_argument(repo_path))
            if worktree_of is not None
            else ""
        ),
    }


def settle_upstream(
    repo_path: str,
    git_path: str,
    answer: UpstreamAnswer,
    tracking_behind: int,
    tracking_note: Optional[str],
    fetched: bool,
) -> Tuple[str, int, bool, Optional[float], str, str]:
    """(state, behind, whether behind is a floor, age in hours, skip reason, its detail).

    `behind` keeps the tracking ref's number in every state; only `asked` makes it believable.
    Asked takes whichever of the remote's answer and the tracking ref is newer: a cached tip can
    be older than a fetch somebody ran since, and a ref the remote has since rewound past is
    older than the answer that says so. Taking the larger of the two reported a repo behind by
    a commit its upstream no longer has, whenever the ref was the stale one.

    Declined comes first, ahead of "nothing to ask": a repo GitUpstreamSkipRepos names is
    reported as the operator's choice whatever else is true of its branch, and has no age,
    because no answer of any vintage stands in for it.
    """
    if answer["skip_reason"] in DECLINED_SKIPS:
        return (
            UPSTREAM_DECLINED,
            tracking_behind,
            False,
            None,
            answer["skip_reason"],
            answer["skip_detail"],
        )
    now = time.time()
    if answer["sha"]:
        compared = compare_with_tip(repo_path, git_path, answer["sha"])
        if compared is None:
            return (
                UPSTREAM_NOT_ASKED,
                tracking_behind,
                False,
                None,
                SKIP_COMPARE_FAILED,
                (
                    "the remote answered {} and it could not be compared with HEAD".format(
                        answer["sha"][:8]
                    )
                ),
            )
        live_behind, floor = compared
        asked_hours = round(max(0.0, now - answer["asked_epoch"]) / 3600.0, 1)
        # The tracking ref's own reflog, not FETCH_HEAD: a fetch of any remote or refspec writes
        # FETCH_HEAD, and only this ref moving says the compared answer was refreshed. Whole
        # seconds, as the answer is stamped, so an update in the same second leaves the ask's
        # answer standing.
        ref_updated = tracking_ref_updated_epoch(repo_path, git_path) if not tracking_note else None
        if ref_updated is not None and ref_updated > answer["asked_epoch"]:
            # Counted again here, after the update was read: the count handed in was taken
            # before it, so it may predate the fetch that makes the ref the newer answer.
            recounted, _, recount_note = upstream_divergence(repo_path, git_path)
            if recount_note is None:
                fetched_hours = round(max(0.0, now - ref_updated) / 3600.0, 1)
                return UPSTREAM_ASKED, recounted, False, fetched_hours, "", ""
        return UPSTREAM_ASKED, live_behind, floor, asked_hours, "", ""
    fetched_at = last_fetch_epoch(repo_path)
    fetch_hours = None if fetched_at is None else round(max(0.0, now - fetched_at) / 3600.0, 1)
    if fetched and not tracking_note:
        # This pass's own `git fetch` moved the tracking ref, so the ref is a live answer.
        return UPSTREAM_ASKED, tracking_behind, False, fetch_hours, "", ""
    if tracking_note and answer["skip_reason"] not in PREFLIGHT_SKIPS:
        # Nothing to ask whatever the settings say. A refusal of the repo's own config still
        # outranks this, since that is the reason somebody needs to read.
        return UPSTREAM_NOT_ASKED, tracking_behind, False, None, SKIP_NO_UPSTREAM, tracking_note
    state = UPSTREAM_STALE if answer["skip_reason"] in POLICY_SKIPS else UPSTREAM_NOT_ASKED
    return state, tracking_behind, False, fetch_hours, answer["skip_reason"], answer["skip_detail"]


# The first word of a reflog subject written by something that asked the remote.
FETCH_REFLOG_ACTIONS = ("fetch", "pull")


def tracking_ref_updated_epoch(repo_path: str, git_path: str) -> Optional[int]:
    """When a fetch last moved the branch's upstream ref, from its reflog, or None.

    `%gd` under `--date=unix` renders the selector as `<ref>@{<epoch>}`; `%gs` is the subject.
    Only a fetch's entry says the ref has what the remote answered: `fetch[ <args>]: ...` for
    `git fetch` and `git remote update`, `pull[ <args>]: ...` for `git pull`, read off real git.
    `git update-ref` moves the ref with no subject or the operator's own, and taking it as a
    fetch replaced a measured behind with the count against wherever it was pointed. A clone
    writes no entry for its remote-tracking refs and a fetch that found nothing new writes none
    either, so None is common, and it means nothing proves the ref newer than the remote's answer.
    """
    code, stdout, _ = git(
        repo_path,
        ["log", "-g", "-1", "--date=unix", "--format=%gd%x09%gs", "@{u}", "--"],
        git_path,
    )
    selector, _, subject = stdout.strip().partition("\t")
    if code != 0 or not selector.endswith("}") or "@{" not in selector:
        return None
    if subject.split(":", 1)[0].split(" ", 1)[0] not in FETCH_REFLOG_ACTIONS:
        return None
    stamp = selector[selector.rindex("@{") + 2 : -1]
    return int(stamp) if stamp.isdigit() else None


def compare_with_tip(
    repo_path: str, git_path: str, tip: str, against: str = "HEAD"
) -> Optional[Tuple[int, bool]]:
    """(commits the tip has that `against` lacks, whether that is a floor), or None if unmeasurable.

    The tip missing from this disk is the measured case - it is how 19 repos read `behind: 0`
    while behind - and it settles the direction without a count: upstream has something that
    is not here, so at least one commit, and the number stays a floor until a fetch brings the
    objects to count. Present, ancestry gives the count, and `ahead` stays the tracking ref's,
    which a push moves on this disk while a cached tip would still predate it.
    """
    present, _, _ = git(repo_path, ["cat-file", "-e", tip + "^{commit}"], git_path)
    if present != 0:
        return 1, True
    code, stdout, _ = git(
        repo_path, ["rev-list", "--left-right", "--count", tip + "..." + against], git_path
    )
    parts = stdout.split()
    if code != 0 or len(parts) != 2 or not parts[0].isdigit():
        return None
    return int(parts[0]), False


# Git must never ask this daemon a question. It runs from a LaunchAgent with no terminal, and
# `ls-remote` against a repo whose credentials are not cached would otherwise sit on a prompt
# until the timeout - or, over SSH, raise a passphrase dialog nobody asked for. Refusing the
# prompt turns that into a fast failure, and an unreachable remote is already handled: it means
# *unknown*, never "behind".
#
# Nor take a lock it can do without: `status` refreshes the index and writes it back under
# `index.lock` when it can, and a background one holding that lock made the person's own
# `git commit` fail (`GIT_OPTIONAL_LOCKS=0`, measured).
NON_INTERACTIVE_GIT = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
# git's tracing variables, removed from every child's environment by `hardened_command`; any
# other `GIT_TRACE*` inherited is removed too.
TRACE_VARIABLES = (
    "GIT_TRACE",
    "GIT_TRACE2",
    "GIT_TRACE2_EVENT",
    "GIT_TRACE2_PERF",
    "GIT_TRACE_CURL",
    "GIT_TRACE_PACKET",
    "GIT_CURL_VERBOSE",
)
# What ssh git may run, for every call: batch mode, so a missing key fails rather than prompting,
# and this exact command, so a repo-local `core.sshCommand` - which executes on any ssh remote,
# measured, and is invisible to anything that only reads URLs - never runs.
# A run of the light shares one login per host on top of it (`ssh_multiplex`); this is the
# command every other git call, and every ask that does not share, runs.
SSH_COMMAND = ssh_multiplex.SSH_COMMAND
# The transports git may use for anything run here. Every remote measured on this Mac on
# 2026-12-14 was one of the two: 87 https and 21 ssh, of 108. An allowlist git enforces beats a
# denylist kept here: `file`, plain `git`, and every remote helper, by `<helper>::` URL or
# `remote.<name>.vcs`, are refused before they start.
# Measured on git 2.54: only `ext` is refused out of the box, and any other helper on PATH runs.
# Tests that need a local bare remote widen this to include `file` by patching it.
ALLOWED_PROTOCOLS: Tuple[str, ...] = ("https", "ssh")


def git(
    repo_path: str,
    arguments: List[str],
    git_path: str,
    timeout: int = GIT_TIMEOUT,
    stdin_text: Optional[str] = None,
    overrides: Sequence[str] = (),
    ssh_command: str = "",
) -> Tuple[int, str, str]:
    """Every git this module runs, hardened the same way whatever it is asked to do.

    Both settings travel twice, as `-c` and in the environment, because each channel outranks
    the other for one of them. `GIT_SSH_COMMAND` outranks `core.sshCommand`, and `-c` outranks
    a repo-local value, so either alone holds against the repo; together a caller cannot drop
    one by forgetting it. `GIT_ALLOW_PROTOCOL` outranks `protocol.*` config in both directions
    (measured), so an inherited one would widen a `-c`-only allowlist - it is overwritten here.

    `overrides` is more `-c` pairs after the hardening: `helper_override_arguments`'s, for the
    asks and fetches of a repo in `GitOverrideRepoHelpers`. `ssh_command` is `SSH_COMMAND` or, for
    an ask sharing its host's login, `ssh_multiplex.Session.shared_command`'s, which starts with it;
    empty is `SSH_COMMAND`, read at call time.
    """
    argv, environment = hardened_command(arguments, git_path, overrides, ssh_command)
    return dtcommon.run(
        argv,
        timeout=timeout,
        cwd=repo_path,
        stdin_text=stdin_text,
        extra_env=environment,
    )


# What `git_piped`'s second git runs for `compare_patches`.
PATCH_ID = ["patch-id", "--stable"]


def git_piped(
    repo_path: str,
    first_arguments: List[str],
    second_arguments: List[str],
    git_path: str,
    timeout: int = GIT_TIMEOUT,
    stdin_text: Optional[str] = None,
) -> Tuple[int, str, str]:
    """`git <first> | git <second>`, each hardened as `git` hardens one, for a first output too
    large to hold: it reaches the second through a pipe and never this process
    (`dtcommon.run_piped`). One environment serves both, since neither is a subcommand that may
    fetch (`LAZY_FETCH_SUBCOMMANDS`)."""
    first, environment = hardened_command(first_arguments, git_path)
    second, _ = hardened_command(second_arguments, git_path)
    return dtcommon.run_piped(
        first, second, timeout=timeout, cwd=repo_path, stdin_text=stdin_text, extra_env=environment
    )


# Trace2's three targets, each of which a config file can also set.
TRACE2_TARGETS = ("GIT_TRACE2", "GIT_TRACE2_EVENT", "GIT_TRACE2_PERF")


def hardened_command(
    arguments: List[str], git_path: str, overrides: Sequence[str] = (), ssh_command: str = ""
) -> Tuple[List[str], Dict[str, str]]:
    """(argv, environment) for `git`, hardened as `git` describes; run from the repo's directory.

    Apart from `git` for `sidecar/batch_pull.py`, whose pulls run through its own injectable
    runner with exactly this hardening: no prompt, ssh in batch mode, https and ssh only.
    """
    ssh_command = ssh_command or SSH_COMMAND
    # `core.fsmonitor=false`: a repo-local `core.fsmonitor` names a program, and every status
    # ran it (measured on git 2.54, where `-c` outranks the repo's value).
    hardening = [
        "-c",
        "core.sshCommand=" + ssh_command,
        "-c",
        "protocol.allow=never",
        "-c",
        "core.fsmonitor=false",
    ]
    for protocol in ALLOWED_PROTOCOLS:
        hardening += ["-c", "protocol.{}.allow=always".format(protocol)]
    hardening += list(overrides)
    environment = dict(NON_INTERACTIVE_GIT)
    # Inherited tracing writes the request, credential included, to stderr or a file, and
    # stderr is stored and logged here: every one is removed for the child.
    for name in TRACE_VARIABLES + tuple(
        name for name in os.environ if name.startswith("GIT_TRACE")
    ):
        environment[name] = dtcommon.UNSET_ENV
    # Trace2 also reads its targets from the operator's global and system config
    # (`trace2.eventTarget` and the rest), which an unset variable leaves on; "0" set here
    # turns each off, since git reads the variable before that config.
    for name in TRACE2_TARGETS:
        environment[name] = "0"
    environment["GIT_SSH_COMMAND"] = ssh_command
    environment["GIT_ALLOW_PROTOCOL"] = ":".join(ALLOWED_PROTOCOLS)
    # A partial clone fetches a missing object whenever a read needs one, `status`'s rename
    # detection included, and git names the remote's URL, rewritten and token included, on
    # stderr (a reviewer's reproduction). Only what is meant to reach a remote may.
    if subcommand(arguments) not in LAZY_FETCH_SUBCOMMANDS:
        environment["GIT_NO_LAZY_FETCH"] = "1"
    return [git_path] + hardening + arguments, environment


# The git commands that may fetch a partial clone's missing objects: a pull checks out what it
# fetched, which needs them. Every other call here only reads.
LAZY_FETCH_SUBCOMMANDS = ("fetch", "pull", "clone")


def subcommand(arguments: Sequence[str]) -> str:
    """The git command in `arguments`: the first word after any `-c <pair>`, `-C <dir>` and options
    given before it, such as `--git-dir=<dir>`; "" for none."""
    words = iter(arguments)
    for word in words:
        if word in ("-c", "-C"):
            next(words, "")
        elif not word.startswith("-"):
            return word
    return ""


def status_entries(
    stdout: str, headers: Optional[Dict[str, str]] = None
) -> List[Tuple[str, str, str, str]]:
    """(kind, `<XY>`, `<sub>`, path) for each changed entry of `git status --porcelain=v2 -z`.

    `kind` is `1`, `2` or `u`, or `?` for an untracked path and `!` for an ignored one, whose
    `<XY>` and `<sub>` are "".
    `<XY>` is the index letter then the worktree letter, `.` for unchanged. The `# `
    header lines go into `headers` when it is given. A path may contain spaces, so it is the
    remainder after the fields `STATUS_PATH_FIELD` counts.
    """
    found: List[Tuple[str, str, str, str]] = []
    entries = iter(stdout.split("\0"))
    for entry in entries:
        kind = entry[:1]
        if entry.startswith("# "):
            if headers is not None:
                name, _, value = entry[2:].partition(" ")
                headers[name] = value
        elif kind in ("?", "!"):
            found.append((kind, "", "", entry[2:]))
        elif kind in STATUS_PATH_FIELD:
            fields = entry.split(" ", STATUS_PATH_FIELD[kind])
            if kind == "2":
                # `-z` gives a rename's original path a record of its own; the destination,
                # what exists on disk, is the one in this entry.
                next(entries, "")
            if len(fields) <= STATUS_PATH_FIELD[kind]:
                continue
            found.append((kind, fields[1], fields[2], fields[STATUS_PATH_FIELD[kind]]))
    return found


def submodule_pointer_unchanged(kind: str, changed: str, submodule: str) -> bool:
    """Whether an entry is a submodule whose recorded commit this repository has not changed:
    nothing staged (`<XY>` starts with `.`), a work tree side of `.` or `M`, and no `C`. Its
    content can still differ, which git reports as `.M` with `S.M.` or `S..U` when asked, and
    which is the submodule's business and the walk's (`submodule_local_work`); a staged pointer
    (`M. S...`), an added submodule (`A. S...`), a moved one (`SC..`), a deleted folder (`.D`)
    or a file or link in its place (`.T`) is this repository's own change."""
    return (
        kind == "1"
        and changed[:1] == "."
        and changed[1:2] in SUBMODULE_UNCHANGED_WORKTREE
        and submodule.startswith(SUBMODULE_FIELD_PREFIX)
        and submodule[1:2] != SUBMODULE_COMMIT_CHANGED
    )


# The work tree letters `submodule_pointer_unchanged` allows: nothing, or content (`M`).
SUBMODULE_UNCHANGED_WORKTREE = (".", "M")


# `git status` stderr lines measured on git 2.54 to come with every entry printed and exit 0: a
# checkout whose untracked cache git turns off where it was moved or copied to, and an optional
# index extension (uppercase first letter) this git skips. Matched whole and in English only, so
# a localized or reworded one reads as unread.
COMPLETE_STATUS_WARNINGS = (
    re.compile(r"warning: untracked cache is disabled on this system or location"),
    re.compile(r"ignoring [A-Z][^ ]{3} extension"),
)


def status_complaint(stderr: str) -> str:
    """The first line of a `git status`'s stderr that `COMPLETE_STATUS_WARNINGS` does not
    match, every URL in it replaced by `<a URL>`; "" when every line matches or there is none.
    Not `without_userinfo`: a URL an `insteadOf` rule rewrote can hold a token in its path,
    which no redaction finds, and the line is stored in a description."""
    for line in stderr.splitlines():
        line = line.strip()
        if line and not any(warning.fullmatch(line) for warning in COMPLETE_STATUS_WARNINGS):
            return URL_IN_TEXT.sub("<a URL>", line)
    return ""


def omitted_content(stderr: str) -> bool:
    """Whether a `git status` that exited 0 said anything on stderr beyond the warnings
    measured to leave its answer whole (`status_complaint`). git warns when it leaves part of
    the tree out: `warning: could not open directory '<path>/': Permission denied`. Any other
    words count, since git prints them in the operator's language. An unreadable global ignore
    file (`warning: unable to access '<HOME>/.config/git/ignore'`) counts too: what it would
    ignore then reads as untracked, which hides nothing, but whatever else git could not open
    is not known, and the row names the line so it can be fixed. Not for `log -g` or
    `rev-list`, which warn about a reflog that is merely short; `refs_unreadable` opens their
    files instead."""
    return bool(status_complaint(stderr))


def refs_unreadable(git_dir: str, budget: Optional["WalkBudget"] = None) -> bool:
    """Whether anything under `git_dir`'s `refs`, `logs` or `reftable`, or its `packed-refs`,
    does not open: a folder that does not list or a file that does not open. `rev-list --all`
    and `--branches` pass over a refs folder, ref file or reftable table they cannot open with no
    word and exit 0, so a branch in it reads as no branch; `--reflog` and `log -g` do the same
    for a reflog, with at most a warning. Each file is opened and closed, nothing read. A linked
    folder is followed, as git follows it, each real folder once. With `budget`, a spent one
    stops the scan, checked at each folder and every `REFS_SCAN_CLOCK_FILES` files, and answers
    unread, since what is left was not opened. Anything but a regular file is unread
    (`open_as_file`)."""
    unopened: List[OSError] = []
    seen: Set[str] = set()
    opened = 0
    for name in ("refs", "logs", "reftable"):
        for folder, folders, files in os.walk(
            os.path.join(git_dir, name), onerror=unopened.append, followlinks=True
        ):
            if budget is not None and budget.expired():
                return True
            real = os.path.realpath(folder)
            if real in seen:
                folders[:] = []
                continue
            seen.add(real)
            for file_name in files:
                opened += 1
                if budget is not None and opened % REFS_SCAN_CLOCK_FILES == 0 and budget.expired():
                    return True
                try:
                    open_as_file(os.path.join(folder, file_name))
                except OSError as error:
                    unopened.append(error)
    try:
        open_as_file(os.path.join(git_dir, "packed-refs"))
    except OSError as error:
        unopened.append(error)
    return any(not isinstance(error, FileNotFoundError) for error in unopened)


def open_as_file(path: str) -> None:
    """Open and close `path` without blocking, raising OSError unless it is a regular file
    (`open_regular_file`)."""
    os.close(open_regular_file(path))


def open_regular_file(path: str) -> int:
    """A descriptor for `path`, opened without blocking, raising OSError unless it is a regular
    file; the caller closes it.

    `O_NONBLOCK` because a blocking open of a named pipe waits for a writer, past any budget and
    on the main checkout's scan, which has none; a pipe, socket or device is no ref git reads,
    so it is unread rather than passed over."""
    handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", path)
    except BaseException:
        os.close(handle)
        raise
    return handle


# How many files `refs_unreadable` opens between two reads of the budget's clock: a folder of
# 12,000 loose refs ran 43 ms on a 15 ms budget when the clock was read only per folder.
REFS_SCAN_CLOCK_FILES = 256


# `dtcommon.run`'s exit code for a child it stopped at its timeout.
STATUS_TIMEOUT_CODE = 124
# What a row says when `tree_status` timed out. Every status here runs with
# `GIT_OPTIONAL_LOCKS=0`, so it never writes back the index it refreshed: a tree restored or
# copied, whose every file's stat data changed, is read in full again on every run (0.50 s
# against 0.04 s on 20,000 files), until a git that may write the index runs there once.
STATUS_TIMED_OUT = (
    "it did not finish in {}s; if this checkout was restored or copied, run git status in it "
    "once so git records its files again".format(GIT_TIMEOUT)
)


def tree_status(
    repo_path: str, git_path: str, said: Optional[List[str]] = None
) -> Optional[TreeStatus]:
    """(branch, (behind, ahead, note), (dirty paths, days since the newest)) from
    one `git status`, or None when it exits non-zero and nothing it says can be believed.

    One launch answers what `current_branch`, `upstream_divergence` and a status call did
    apart, and the submodule question with them. The branch is None for a detached HEAD and for
    an unborn branch, both as `current_branch` reads them. Divergence follows
    `upstream_divergence`: `branch.ab` is printed only when the upstream resolves, so a branch
    with none, or one whose upstream ref is gone, gets `no upstream` and zeros nobody measured.
    `status.aheadBehind=false` hides the counts only from non-porcelain formats, which a test
    pins against real git; a `branch.ab` line that still cannot be read is None, and the caller
    asks `upstream_divergence` instead.

    Porcelain v2, not v1: v1 renders every submodule change as ` M`, identical in shape to a
    modified file, because the lowercase `m` and `?` codes are a `--short` nicety. v2's `<sub>`
    field says it outright, and **a dirty submodule is not a dirty repository**: `S.M.` means
    the parent's index has exactly the commit it always had and `git checkout <path>` there
    updates nothing, so such an entry is no dirty path. With `--ignore-submodules=dirty` git
    prints no submodule's content at all, so the third part of the answer that once counted it
    is gone: what a submodule holds is the walk's. `-z` so a path is never C-quoted.

    The age is the heuristic that keeps work in progress from reading as rot, measured from the
    dirty paths themselves rather than the repo directory, which build output and `.git` churn
    would keep fresh. Decision *Recent uncommitted work is not rot*. An untracked path that is a
    tracked file under another case is no dirty path, and is counted apart (`case_twins`). Nor is
    an untracked folder that contains only this checkout's own linked worktrees
    (`worktree_folders`), whose work is read as theirs and named beside `local_work`.

    When it returns None, `said` gets what git said (`status_complaint`), "" for nothing.
    """
    code, stdout, stderr = git(
        repo_path,
        [
            # This folder as the work tree, whatever `core.worktree` names (`own_work_tree`).
            *own_work_tree(repo_path),
            "status",
            "--porcelain=v2",
            "--branch",
            # Pointers only, whatever `ignore` a submodule or `diff.ignoreSubmodules` sets: the
            # command line outranks both, and `dirty` reads no submodule's work tree, which
            # `none` did for every submodule on every inspection. What a submodule holds is read
            # by `submodule_local_work`, where a removal depends on it.
            "--ignore-submodules=dirty",
            "--untracked-files=normal",
            "-z",
        ],
        git_path,
    )
    if code != 0 or omitted_content(stderr):
        if said is not None:
            said.append(
                STATUS_TIMED_OUT if code == STATUS_TIMEOUT_CODE else status_complaint(stderr)
            )
        return None
    headers: Dict[str, str] = {}
    dirty: List[str] = []
    untracked: List[str] = []
    for kind, changed, submodule, path in status_entries(stdout, headers):
        if submodule_pointer_unchanged(kind, changed, submodule):
            continue
        dirty.append(path)
        if kind == "?":
            untracked.append(path)
    twins = case_twins(repo_path, git_path, untracked)
    left_out = twins | worktree_folders(repo_path, git_path, untracked)
    # A list comprehension of the dirty paths neither function above explains.
    dirty = [path for path in dirty if path not in left_out]
    head = headers.get("branch.head", "")
    unborn = headers.get("branch.oid") == STATUS_UNBORN_OID
    branch = None if unborn or head in ("", "HEAD", STATUS_DETACHED_HEAD) else head
    divergence: Optional[Tuple[int, int, Optional[str]]] = (0, 0, "no upstream")
    if "branch.ab" in headers:
        # `+<ahead> -<behind>`; a list comprehension of the two counts with their sign removed.
        digits = [count[1:] for count in headers["branch.ab"].split() if count[:1] in "+-"]
        readable = len(digits) == 2 and all(digit.isdigit() for digit in digits)
        divergence = (int(digits[1]), int(digits[0]), None) if readable else None
    newest = 0.0
    for path in dirty:
        try:
            newest = max(newest, os.stat(os.path.join(repo_path, path)).st_mtime)
        except OSError:
            continue  # deleted, or a directory entry git names but stat cannot follow
    if not dirty or newest <= 0:
        return branch, divergence, (len(dirty), -1), len(twins)
    age = max(0, int((time.time() - newest) // SECONDS_PER_DAY))
    return branch, divergence, (len(dirty), age), len(twins)


def linked_worktrees(repo_path: str) -> List[str]:
    """The folders of the checkout's linked worktrees that are still on disk, as real paths, from
    `.git/worktrees/<name>/gitdir`; empty for a linked worktree itself, and when the list does
    not read. No git launch."""
    registry = os.path.join(own_git_dir(repo_path), "worktrees")
    try:
        names = sorted(os.listdir(registry))
    except OSError:
        return []
    folders: List[str] = []
    for name in names:
        try:
            with open(os.path.join(registry, name, "gitdir")) as handle:
                git_file = handle.read().strip()
        except (OSError, UnicodeDecodeError):
            continue
        # Relative to the folder it is in when `worktree.useRelativePaths` wrote it.
        git_file = os.path.join(registry, name, git_file)
        if os.path.exists(git_file):
            folders.append(os.path.realpath(os.path.dirname(git_file)))
    return folders


def nested_worktrees(repo_path: str) -> List[str]:
    """The linked worktrees inside the checkout's own folder, relative to it, as an agent's
    `.claude/worktrees/<name>` is. Removing the checkout deletes them with it."""
    root = os.path.realpath(repo_path)
    # A list comprehension of the worktree folders under the checkout.
    return [
        os.path.relpath(folder, root)
        for folder in linked_worktrees(repo_path)
        if folder.startswith(root + os.sep)
    ]


def worktree_folders(repo_path: str, git_path: str, untracked: List[str]) -> Set[str]:
    """The untracked folders of `tree_status` in which every untracked thing is one of the
    checkout's own linked worktrees.

    `git status` names such a folder whole, as `?? .claude/`, and committing or discarding it is
    the wrong answer to it: the worktree's changes are on its own branch. A file beside the
    worktree, or a repository that is not this checkout's worktree, still counts. One
    `ls-files --others` per folder, and only for one a worktree is in.
    """
    nested = nested_worktrees(repo_path)
    folders: Set[str] = set()
    for entry in untracked:
        # git ends an untracked folder's name with a slash, and a worktree's own with one too.
        if not entry.endswith("/") or not any((path + "/").startswith(entry) for path in nested):
            continue
        code, stdout, _ = git(
            repo_path,
            own_work_tree(repo_path)
            + ["ls-files", "--others", "--exclude-standard", "-z", "--", ":(literal)" + entry],
            git_path,
        )
        names = [name for name in stdout.split("\0") if name]
        if code == 0 and names and all(name.rstrip("/") in nested for name in names):
            folders.add(entry)
    return folders


def case_twins(repo_path: str, git_path: str, untracked: List[str]) -> Set[str]:
    """The untracked entries of `tree_status` that are a tracked file under a name differing
    only in case, on a case-insensitive volume; an empty set on a case-sensitive one.

    `CASE_EXACT_READ` lists such a name as untracked, where git with the repo's own
    `core.ignorecase=true` reads the tree clean: an upstream tracking `Handbrake/` and
    `HandBrake/`, which this volume holds as one folder, read as 2 uncommitted paths that
    `git status --short` did not show. A name counts only when `os.lstat` of it and of the
    tracked path it casefolds to is one file, so a hard link or a stale `core.ignorecase` on a
    case-sensitive volume still counts, and an edit to the file is the tracked path's own
    entry. An untracked folder counts only when every file in it does. One `ls-files -z`, an
    index read with no walk, and only when something is untracked on a case-insensitive volume.
    """
    if not untracked or not case_insensitive_volume(repo_path):
        return set()
    code, stdout, _ = git(repo_path, own_work_tree(repo_path) + ["ls-files", "-z"], git_path)
    if code != 0:
        return set()
    # A dict comprehension from each tracked path, casefolded, to the path as the index has it.
    tracked = {path.casefold(): path for path in stdout.split("\0") if path}
    twins: Set[str] = set()
    for entry in untracked:
        names = untracked_files(repo_path, entry) if entry.endswith("/") else [entry]
        # Every name is the file a tracked path names; `all` of none is no twin.
        if names and all(
            same_file(repo_path, name, tracked.get(name.casefold(), "")) for name in names
        ):
            twins.add(entry)
    return twins


def case_insensitive_volume(repo_path: str) -> bool:
    """Whether the checkout's `.git` and `.GIT` are one file, which only a volume that ignores
    case answers; False when either does not read."""
    try:
        exact = os.lstat(os.path.join(repo_path, ".git"))
        swapped = os.lstat(os.path.join(repo_path, ".GIT"))
    except OSError:
        return False
    return os.path.samestat(exact, swapped)


def untracked_files(repo_path: str, folder: str) -> List[str]:
    """Every file and link under an untracked folder `git status` named, relative to the
    checkout; a link to a folder is one name, as git lists it, and is not followed."""
    names: List[str] = []
    for parent, folders, files in os.walk(os.path.join(repo_path, folder)):
        # A list comprehension of the links among the folders, which `os.walk` does not enter.
        linked = [name for name in folders if os.path.islink(os.path.join(parent, name))]
        for name in files + linked:
            names.append(os.path.relpath(os.path.join(parent, name), repo_path))
    return names


def same_file(repo_path: str, untracked: str, tracked: str) -> bool:
    """Whether `os.lstat` reads the two relative paths as one file; False for no tracked path
    and for either one that does not read."""
    if not tracked or tracked == untracked:
        return False
    try:
        return os.path.samestat(
            os.lstat(os.path.join(repo_path, untracked)),
            os.lstat(os.path.join(repo_path, tracked)),
        )
    except OSError:
        return False


def current_branch(repo_path: str, git_path: str) -> Optional[str]:
    """None signals a detached HEAD, which git reports as the literal branch name 'HEAD'."""
    code, stdout, _ = git(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"], git_path)
    if code != 0:
        return None
    branch = stdout.strip()
    return None if branch in ("", "HEAD") else branch


def default_branch_name(repo_path: str, git_path: str) -> Optional[str]:
    """origin/HEAD when the clone recorded it, else whichever of main/master exists on origin."""
    code, stdout, _ = git(
        repo_path, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"], git_path
    )
    if code == 0 and stdout.strip():
        return stdout.strip().split("/", 1)[-1]
    for candidate in FALLBACK_DEFAULT_BRANCHES:
        probe_code, _, _ = git(
            repo_path,
            ["show-ref", "--verify", "--quiet", "refs/remotes/origin/" + candidate],
            git_path,
        )
        if probe_code == 0:
            return candidate
    return None


def without_userinfo(text: str) -> str:
    """git's stderr, stripped, with every URL in it passed through `redact_remote_url`: a failed
    fetch, ask or pull names its URL, and the note it becomes is written to an artifact."""
    return URL_IN_TEXT.sub(lambda found: redact_remote_url(found.group(0))[0], text.strip())


def remote_note(text: str, repo_path: str, git_path: str, remote: str) -> str:
    """git's stderr for a failed ask or fetch of `remote`, fit to be stored: the URL git used is
    replaced by the configured one, redacted, and every URL left goes through `without_userinfo`
    (`without_rewritten_url`).

    An `insteadOf` rewrite can put a token in the path, which no redaction finds, and git names
    the rewritten URL when it fails. Two reads that execute nothing, spent only on a failure.
    """
    code, stdout, _ = git(repo_path, ["remote", "get-url", "--", remote], git_path)
    effective = stdout.strip() if code == 0 else ""
    code, stdout, _ = git(
        repo_path, ["config", "--get-all", "remote.{}.url".format(remote)], git_path
    )
    return without_rewritten_url(text, first_line(stdout) if code == 0 else "", effective)


def first_line(text: str) -> str:
    """The first line of `text`, stripped; "" for none. `git config --get-all` lists a remote's
    URLs in order, and git fetches from the first, where `--get` answers the last."""
    lines = text.strip().splitlines()
    return lines[0].strip() if lines else ""


# Where `rewrite_is_local` expands a URL as a clone pasted anywhere else would: no repository's
# config, and no `includeIf "gitdir:..."` or `onbranch:` condition, applies there.
OUTSIDE_EVERY_REPOSITORY = os.sep


def without_rewritten_url(text: str, configured: str, effective: str) -> str:
    """`text` with every form of `effective`, the URL git used, replaced by `configured`
    redacted, then every URL passed through `without_userinfo`. A configured URL that did not
    read is named as the remote's URL rather than shown. Replaced when the two are the same
    too: `URL_IN_TEXT` stops at an apostrophe, so `?access_token=a'b` in a URL git quotes
    left `b` behind for the scrubber alone.

    The forms are the URL as git was given it and redacted, each also without a trailing `/`
    and without a trailing `.git` (`url_forms`): a fetch's `From <url>` line names the URL
    without its userinfo, its trailing slash or `.git`, so a token in a rewritten path would
    otherwise reach the stored note through that line. One pass over `text`, longest form
    first, so no shorter form is replaced inside a longer one or inside a replacement."""
    if effective:
        shown = redact_remote_url(configured)[0] if configured else "<the remote's URL>"
        forms = url_forms(effective) | url_forms(redact_remote_url(effective)[0])
        pattern = "|".join(re.escape(form) for form in sorted(forms, key=len, reverse=True))
        text = re.sub(pattern, lambda found: shown, text)
    return without_userinfo(text)


def url_forms(url: str) -> Set[str]:
    """`url`, without a trailing `/`, and without a trailing `.git` after that, each also
    without its user (`without_user`): the forms git prints the same remote in, since a fetch's
    `From` line names an ssh or scp-like URL without its user. Empty forms are left out."""
    bare = url.rstrip("/")
    forms = {url, bare}
    if bare.endswith(".git"):
        forms.add(bare[: -len(".git")])
    forms |= {without_user(form) for form in forms}
    return {form for form in forms if form}


# A URL's user, `ssh://git@host/...` or scp-like `git@host:path`: the scheme or nothing, then the
# user up to the `@` before the host.
URL_USER = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*://)?[^/@:]+(?::[^/@]*)?@(?=[^/@]+[:/])")


def without_user(url: str) -> str:
    """`url` with its user, and any password with it, removed: what git prints for it."""
    return URL_USER.sub(lambda found: found.group(1) or "", url, count=1)


def redact_remote_url(url: str) -> Tuple[str, bool]:
    """(the URL with any credential removed, whether anything was).

    Only a URL at the start of the string, `[<helper>::]<scheme>://`, is read as one, so a local
    path that merely contains `https://` is returned as it is. The authority runs to the first
    `/`, `?` or `#`, and its userinfo to the *last* `@` in it: a password may hold a raw `@`, and
    `https://user:A@user:B@host/` is sent by git as user `user:A@user`, password `B`. Over https
    and every other scheme the whole userinfo goes, because a token is as often the user part as
    the password. Over ssh only the user up to its first `:` or `@` stays: `ssh://git@host/...`
    names the account the key logs in to. Over http and https a query or fragment goes too, since
    `?access_token=...` is a token by another name. An scp-like `git@host:path` has no place for
    a password and is returned as it is.
    """
    found = URL_START.match(url)
    if not found:
        return url, False
    head, scheme, rest = found.group(1), found.group(2), url[found.end() :]
    authority_end = len(rest)
    for stop in "/?#":
        position = rest.find(stop)
        if position >= 0:
            authority_end = min(authority_end, position)
    authority, tail = rest[:authority_end], rest[authority_end:]
    removed = False
    userinfo, at, host = authority.rpartition("@")
    if at:
        removed = True
        user = re.split(r"[:@]", userinfo, maxsplit=1)[0]
        if scheme.lower() in SSH_SCHEMES and user:
            removed = user != userinfo
            authority = user + "@" + host
        else:
            authority = host
    # Only over http and https, where `?` and `#` cannot be part of the path git asks for: in a
    # `file://` or ssh URL they are literal, and `archive#mirror.git` is a repository's name.
    query = re.search(r"[?#]", tail) if scheme.lower() in ("http", "https") else None
    if query:
        removed = True
        tail = tail[: query.start()]
    return head + authority + tail, removed


# `branch.<name>.remote` for a branch tracking another local branch: this repository.
LOCAL_BRANCH_REMOTE = "."


def fetch_remote(repo_path: str, git_path: str) -> Tuple[str, str]:
    """(the remote `git fetch` with no argument fetches, why it is not fetched): the current
    branch's `branch.<name>.remote`, else `origin`, as git falls back; ("", "") when a read
    fails. A `branch.<name>.remote` that names no configured remote, a URL included, is
    ("", <why>): git would fetch the URL itself, and the note a failure leaves, which
    `remote_note` resolves only for a remote's name, would keep any token in it. Two launches,
    three with a branch remote, run only for `GitFetchFirst` when no upstream answer named one."""
    code, stdout, _ = git(repo_path, ["symbolic-ref", "--quiet", "--short", "HEAD"], git_path)
    if code == 1:
        return "origin", ""  # detached: git fetches origin
    if code != 0 or not stdout.strip():
        return "", ""
    branch = stdout.strip()
    code, stdout, _ = git(
        repo_path, ["config", "--get", "branch.{}.remote".format(branch)], git_path
    )
    if code == 1:
        return "origin", ""
    remote = stdout.strip() if code == 0 else ""
    # A name that reads as an option is not asked about; `remote_note` passes it after `--`.
    if not remote or remote.startswith("-"):
        return "", ""
    if remote == LOCAL_BRANCH_REMOTE:
        # A branch tracking another local branch: nothing to fetch, as `upstream_target` asks
        # nothing for it.
        return LOCAL_BRANCH_REMOTE, ""
    code, _, _ = git(repo_path, ["config", "--get-all", "remote.{}.url".format(remote)], git_path)
    if code == 1:
        return "", "branch.{}.remote is not a configured remote, so it is not fetched".format(
            branch
        )
    return (remote, "") if code == 0 else ("", "")


def tracked_remote_url(
    repo_path: str, git_path: str, branch: str, local_config: Dict[str, str]
) -> Tuple[str, str]:
    """(the URL as configured, the URL git uses) of the remote this branch pushes to, or
    origin's; "" for either that does not read.

    The branch's own remote rather than always `origin`, because a fork inverts the question
    this is asked for: `origin` on a fork *is* writable while the upstream project is not, and
    judging the project instead of the remote would call a repo you push to every day somebody
    else's.

    Two URLs because `url.<base>.insteadOf` rewrites one into the other, and the rewrite can put
    a token where no redaction can find it, in the path: `https://example.invalid/oauth2/<token>/`.
    The configured one is what is stored and handed over, since the clone it is pasted into
    applies the same rewrite; the one git uses is only read in memory, to name a GitHub repo.
    With no configured URL the first is "" rather than the one git uses, so a rewritten URL is
    never stored: the row then hands over no clone.
    """
    remote = (local_config.get("branch.{}.remote".format(branch), "") if branch else "").strip()
    remote = remote or "origin"
    code, stdout, _ = git(repo_path, ["remote", "get-url", "--", remote], git_path)
    effective = stdout.strip() if code == 0 else ""
    configured = local_config.get("remote.{}.url".format(remote), "").strip()
    return configured, effective


def rewrite_is_local(git_path: str, configured: str, effective: str) -> bool:
    """Whether the `url.<base>.insteadOf` rewrite that turned `configured` into `effective` in
    this checkout is one a clone pasted elsewhere would not apply, or could not be read.

    A clone pasted outside this checkout reads only the operator's config as it applies there,
    so a rule kept in the checkout, or a global one under `includeIf "gitdir:..."` that matches
    only here, leaves the configured URL unexpanded: `review:sample` clones nothing. Which scope
    a rule comes from cannot say that, since an included file reports the scope of the file that
    includes it, so the same URL is expanded again from `/`, outside every repository, by
    `git ls-remote --get-url`, which only applies the rules and contacts nothing. True when the
    two expansions differ or the read fails, since the command it decides is withheld either way.
    """
    code, stdout, _ = git(
        OUTSIDE_EVERY_REPOSITORY, ["ls-remote", "--get-url", "--", configured], git_path
    )
    return code != 0 or stdout.strip() != effective


def redacted_goes_elsewhere(git_path: str, redacted: str, effective: str) -> bool:
    """Whether a clone of `redacted`, pasted outside this checkout, would reach another
    repository than `effective`, the URL git expands the one with its credential to: the
    operator's own `insteadOf` rules can match the URL only once the credential is gone.

    Expanded from `/` as `rewrite_is_local` does. The same host and path is the same repository
    whatever the scheme, so a rule sending https to ssh on that host is not a difference
    (`url_destination`); anything that does not parse is compared as text. True when the read
    fails.
    """
    code, stdout, _ = git(
        OUTSIDE_EVERY_REPOSITORY, ["ls-remote", "--get-url", "--", redacted], git_path
    )
    if code != 0:
        return True
    expanded = stdout.strip()
    expected = redact_remote_url(effective)[0]
    there, here = url_destination(expanded), url_destination(expected)
    if there is not None and here is not None:
        return there != here
    return expanded != expected


# `scheme://...`, which `urllib.parse.urlsplit` reads, and scp-like `[user@]host:path`, whose
# host has no `[` (a bracketed IPv6 host is never scp-like here, so it is compared as text).
DESTINATION_SCHEME_URL = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
DESTINATION_SCP_URL = re.compile(r"^(?:[^@/:\[]*@)?([^/:\[\]]+):(?!//)(.*)$")
# The schemes `url_destination` reads by host and path; any other, `file://` included, is text.
DESTINATION_SCHEMES = ("http", "https", "git", "ssh", "git+ssh", "ssh+git")


# Schemes that carry a clone in the clear: a rule rewriting to one of these is another
# destination even on the same host and path, since anybody on the way can answer it.
PLAINTEXT_SCHEMES = ("http", "git")


def url_destination(url: str) -> Optional[Tuple[str, str, str, str]]:
    """(transport, host, port, path) of a remote URL: "plaintext" for `PLAINTEXT_SCHEMES`, else
    "" (https, ssh and scp-like alike); the host lowercased, an IPv6 host without its brackets;
    the port as written or "" when none is; and the path without its trailing `/`, and without
    a trailing `.git` only on `DOT_GIT_ALIASING_HOSTS`. The leading `/` stays: a scheme URL's
    path is absolute, and an scp-like `host:srv/repo` names `srv/repo` under the login's home
    folder, which an https URL for `/srv/repo` does not reach, so the two compare as different
    and the command waits. A forge such as GitHub answers both alike, which nothing here can
    tell from a login's home folder. None for a scheme other than `DESTINATION_SCHEMES`,
    `file://` included, a local path, a port that does not parse, a `#` or
    `?` in a URL that is not http or https, where git reads both as part of the path, or
    anything else, which `redacted_goes_elsewhere` then compares as text.

    Over ssh, a path in a home folder is named with whose (`home_folder_path`): git passes
    `~/repo.git` to the login, so `ssh://bob@host/~/repo.git` is under bob's home, which no
    https URL for `/~/repo.git` and no other login reaches."""
    transport = ""
    if DESTINATION_SCHEME_URL.match(url):
        scheme = url.split(":", 1)[0].lower()
        # Only the network transports git clones over compare by host and path: `file://`, or
        # any other scheme, reaches what its own rules say, so it is compared as text.
        if scheme not in DESTINATION_SCHEMES:
            return None
        if scheme not in ("http", "https") and ("#" in url or "?" in url):
            return None
        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port
        except ValueError:
            return None
        if not parts.hostname:
            return None
        host, path = parts.hostname, parts.path
        port_text = "" if port is None else str(port)
        transport = "plaintext" if scheme in PLAINTEXT_SCHEMES else ""
        if scheme in SSH_SCHEMES and path.startswith("/~"):
            path = home_folder_path(path[1:], parts.username or "")
    else:
        matched = DESTINATION_SCP_URL.match(url)
        if not matched or "#" in url or "?" in url:
            return None
        host, port_text, path = matched.group(1), "", matched.group(2)
        if not path.startswith("/"):
            login = url.partition("@")[0] if "@" in url.split(":", 1)[0] else ""
            path = home_folder_path(path if path.startswith("~") else "~/" + path, login)
    path = path.rstrip("/")
    # Only where the forge answers both alike: another server may serve `/team/demo` and
    # `/team/demo.git` as two repositories.
    if host.lower() in DOT_GIT_ALIASING_HOSTS and path.endswith(".git"):
        path = path[: -len(".git")]
    return transport, host.lower(), port_text, path


# Forges that serve `<path>.git` and `<path>` as the same repository, where `url_destination`
# drops a trailing `.git`; any other host's path is compared as written.
DOT_GIT_ALIASING_HOSTS = ("github.com", "gitlab.com", "bitbucket.org")


# The schemes git reaches over ssh, where a path starting `~` is in a home folder.
SSH_SCHEMES = ("ssh", "git+ssh", "ssh+git")


def home_folder_path(path: str, login: str) -> str:
    """An ssh path starting with `~`, named with whose home it is in: `~/x` is the login's own,
    written `~<login>/x`, and `~ann/x` is ann's whoever logs in."""
    named, _, rest = path[1:].partition("/")
    return "~{}/{}".format(named or login, rest)


def days_since_own_commit(
    repo_path: str, git_path: str, local_config: Dict[str, str]
) -> Optional[int]:
    """Days since the identity commits here would be made with last authored one. None = unknown.

    Not "have I ever committed here", which was the first version of this and cannot tell a
    working repository from a project somebody sent one patch to years ago. The measured
    counterexample is osquery: commit 29649fcf, `arubdesu@me.com`, a merged README typo fix
    from an upstream project nobody here has push access to. By existence it reads as *mine*;
    by recency it is what it is - a 10GB checkout of somebody else's code with one old
    contribution in it.

    None where there is no `user.email` to ask about, or where the log cannot be read. Unknown
    is not "never": a machine with no identity configured cannot be said to have never
    committed, and a missing answer must not be counted as evidence that a repo is foreign.
    """
    identity = local_config.get("user.email", "").strip()
    if not identity:
        return None
    found_code, found, _ = git(
        repo_path,
        ["log", "-1", "--author=" + identity, "--format=%ct", "--all"],
        git_path,
    )
    stamp = found.strip()
    if found_code != 0 or not stamp.isdigit():
        # No commit of yours at all. Distinguishable from unknown, and it is the strongest
        # version of the signal this function exists to give.
        return NEVER_COMMITTED if found_code == 0 else None
    return max(0, int((time.time() - float(stamp)) // SECONDS_PER_DAY))


def pack_bytes(repo_path: str) -> int:
    """Total size of every pack file under this repo, its own and its submodules'.

    Packs rather than a directory walk: they contain essentially all of the history, and walking
    `.git` of a 10GB clone stats hundreds of thousands of files to learn what a few dozen
    `stat` calls already say. Measured on this machine: 251 pack files for osquery, of which
    its own history is 27MB and its submodules' is 7808MB.
    """
    patterns = (
        os.path.join(repo_path, ".git", "objects", "pack", "*.pack"),
        os.path.join(repo_path, ".git", "modules", "**", "objects", "pack", "*.pack"),
    )
    total = 0
    for pattern in patterns:
        for found in glob.glob(pattern, recursive=True):
            try:
                total += os.path.getsize(found)
            except OSError:
                continue
    return total


def index_marks(repo_path: str, git_path: str) -> Optional[Tuple[bool, bool, str]]:
    """(whether `rm -rf` of this checkout would delete submodule history, whether its index
    marks any path skip-worktree or assume-unchanged, the listing itself, which the walk reads
    rather than listing the same index again); None when the index does not read.

    Submodule history is a `.git/modules` folder, which a retired submodule or a branch
    without `.gitmodules` leaves, or any gitlink in the index, an embedded repository with no
    `.gitmodules` included. Not `submodule_history_present`, which asks what migrating
    reclaims and so needs both `.gitmodules` and `.git/modules`.

    A marked path is one `git status` does not look at, so an edit to it is in no status, and
    `rm -rf` or `git worktree remove` deletes it unseen. A sparse checkout marks every path it
    leaves out, so it reads as marked too: unknown, which only withholds a command.

    One `ls-files --stage -v -z`, the only launch this adds to a checkout with no submodules.
    """
    code, stdout, _ = git(
        repo_path, own_work_tree(repo_path) + ["ls-files", "--stage", "-v", "-z"], git_path
    )
    if code != 0:
        return None
    gitlinks = os.path.isdir(os.path.join(repo_path, ".git", "modules"))
    marked = False
    # `<tag> <mode> <object> <stage>\t<path>`: `S` or a lowercase tag marks the path.
    for entry in stdout.split("\0"):
        tag, _, rest = entry.partition(" ")
        if not rest:
            continue
        gitlinks = gitlinks or rest.startswith(GITLINK_MODE + " ")
        marked = marked or tag == SKIP_WORKTREE_TAG or tag.islower()
    return gitlinks, marked, stdout


def submodule_history_present(repo_path: str) -> bool:
    """Declared submodules *and* history on disk for them, which is what migrating reclaims."""
    return os.path.isfile(os.path.join(repo_path, ".gitmodules")) and os.path.isdir(
        os.path.join(repo_path, ".git", "modules")
    )


def common_git_dir(repo_path: str) -> str:
    """The git dir a checkout shares with its linked worktrees, where `shallow` is written.

    `own_git_dir` for a clone, and for a submodule, whose `.git` file names a git dir of its
    own. A linked worktree's names one under the shared dir's `worktrees/`, which holds only
    per-worktree files and a `commondir` file pointing back at the shared dir, relative to it.
    """
    own = own_git_dir(repo_path)
    try:
        with open(os.path.join(own, "commondir")) as handle:
            common = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return own
    return os.path.normpath(os.path.join(own, common)) if common else own


def shallow_checkout(repo_path: str) -> bool:
    """Whether this checkout's history is cut short: git lists the boundary commits of a
    `--depth` clone in `shallow`, and removes the file when `fetch --unshallow` restores it.
    Absent or empty is a full clone; an unreadable one is treated as full, which leaves the
    checkout reported as it was rather than cleared on a read that did not happen."""
    try:
        return os.path.getsize(os.path.join(common_git_dir(repo_path), "shallow")) > 0
    except OSError:
        return False


def submodule_git_dirs(
    repo_path: str,
    budget: Optional["WalkBudget"] = None,
    unread: Optional[List[Tuple[str, str]]] = None,
) -> List[str]:
    """Every submodule's git dir under this checkout's `.git/modules`, nested ones included.

    A submodule's name may contain slashes, so its git dir can sit several directories down;
    each is recognized by its own `HEAD` and `objects`, and only its `modules` is walked on
    from there, so no object directory is ever listed. With a `budget`, the listing stops once
    its time is spent, and the budget says so.

    Appended to `unread`, as (folder, phrase): each folder that could not be listed, and each
    that has `HEAD` or `objects` without the other, or files with neither, which is a damaged
    git dir rather than a folder a slash in a name makes. `rm -rf` deletes both, so neither may
    be passed over.
    """

    def unlisted(error: OSError) -> None:
        # A folder gone since it was listed holds nothing to lose; any other failure may.
        if unread is not None and not isinstance(error, (FileNotFoundError, NotADirectoryError)):
            unread.append((str(error.filename), "its git dir could not be read"))

    found: List[str] = []
    walk = os.walk(os.path.join(repo_path, ".git", "modules"), onerror=unlisted)
    for directory, subdirectories, files in walk:
        if budget is not None and budget.expired():
            break
        head = os.path.isfile(os.path.join(directory, "HEAD"))
        objects = os.path.isdir(os.path.join(directory, "objects"))
        if head and objects:
            found.append(directory)
            subdirectories[:] = [name for name in subdirectories if name == "modules"]
        elif head or objects or files:
            if unread is not None:
                unread.append((directory, "its damaged git dir could not be read"))
            subdirectories[:] = []
    return sorted(found)


# A gitlink's mode in `git ls-files --stage`: the entry is a submodule.
GITLINK_MODE = "160000"
# How deep `submodule_local_work` follows submodules inside submodules.
SUBMODULE_DEPTH_LIMIT = 8
# What one walk may spend before it stops and withholds: git launches and seconds. A fixture of
# 49 submodules each with one nested takes 296 launches; osquery's 49 are under 160.
SUBMODULE_WALK_LAUNCHES = 600
SUBMODULE_WALK_SECONDS = 60.0
# What every walk one Git light run makes may spend together, its threads sharing it.
LIGHT_WALK_LAUNCHES = 1200
LIGHT_WALK_SECONDS = 90.0
# `git ls-files -v` tags: `S` is skip-worktree, a lowercase letter assume-unchanged. Either way
# `git status` does not look at the file, so an edit to it is invisible to every other read.
SKIP_WORKTREE_TAG = "S"
# Said after `worktree_phrase` for a checkout's own linked worktrees: where to look, and how a
# registration whose folder is gone goes away.
LINKED_WORKTREES_LOOK = (
    " (git worktree list names them; git worktree prune drops any whose folder is gone)"
)
# How many `ls-files` entries `submodule_findings` parses between two looks at the clock.
INDEX_ENTRIES_PER_CLOCK_LOOK = 1024


# What `WalkBudget.git` answers on stderr, with exit 1, once the budget is gone: no git ran, so
# no exit status means what git's would.
BUDGET_REFUSAL = "budget"


class WalkBudget:
    """The launches and seconds left to one `submodule_local_work`; `spent` once either ran out,
    after which every read answers as failed and the row says why."""

    def __init__(
        self, launches: int = SUBMODULE_WALK_LAUNCHES, seconds: float = SUBMODULE_WALK_SECONDS
    ) -> None:
        self.lock = threading.Lock()
        self.launches = launches
        self.given = launches
        self.seconds = seconds
        # Set at the first `expired` or launch, so time spent before any walk (the light's
        # fetches) is not the walks' (`remaining`).
        self.deadline: Optional[float] = None
        self.spent = False

    def remaining(self) -> float:
        """Seconds left, the clock started by the first call. Under `lock`."""
        now = time.monotonic()
        if self.deadline is None:
            self.deadline = now + self.seconds
        return self.deadline - now

    def spent_phrase(self) -> str:
        """What a row says once this budget ran out, naming what it was given."""
        return (
            "the walk stopped at its budget of {} git launches or {:.0f}s, before every "
            "submodule was read".format(self.given, self.seconds)
        )

    def expired(self) -> bool:
        """Whether the time is gone, which spends the budget."""
        with self.lock:
            if self.remaining() <= 0:
                self.spent = True
            return self.spent

    def git(self, repo_path: str, arguments: List[str], git_path: str) -> Tuple[int, str, str]:
        """`git`, counted, with no longer than the time left as its timeout; (1, "", "budget")
        without running anything once the budget is gone. A child the timeout stops fails, so
        its read is named as unread."""
        if self.expired():
            return 1, "", BUDGET_REFUSAL
        # Counted under the lock: the light's threads share one budget, and two taking the last
        # launch at once would run one more than it allows.
        with self.lock:
            if self.launches <= 0:
                self.spent = True
                return 1, "", BUDGET_REFUSAL
            self.launches -= 1
            remaining = self.remaining()
        return git(repo_path, arguments, git_path, timeout=max(1, min(GIT_TIMEOUT, int(remaining))))


def submodule_local_work(
    repo_path: str,
    git_path: str,
    budget: Optional[WalkBudget] = None,
    listing: Optional[str] = None,
) -> Optional[List[str]]:
    """What removing this checkout's submodule history would lose, one phrase per submodule
    naming it and what it holds: [] when nothing, None when the parent's own status failed.

    `submodule deinit --all --force` deletes every submodule's working tree, and `rm -rf
    .git/modules` every git dir under it, so each submodule the parent's index lists, initialized
    or not and recursively, is read on its own (`submodule_findings`). The parent's porcelain v2
    status adds what only the parent knows: a checked-out commit other than the recorded one
    (`C`), and a staged or unmerged pointer, which `deinit` forgets. `--ignore-submodules=dirty`
    there and in each submodule's status, because content is read by the submodule's own status
    and asking for it again from above makes git walk every submodule once per level. Then every
    git dir under `.git/modules` that no listed submodule uses is asked for commits no
    remote-tracking ref reaches, since removing it deletes them too. Every read that fails is
    named as unread, so it withholds the command like anything found, and a walk that spends
    `budget` names that too.

    Run by the Git light for an already-shallow reference checkout and stored on its record, and
    live only by the reference-clones Re-check (`resolvers_git.resolve_reference_clones`), never
    on every report build.

    That is deliberately wider than "unpushed": an upstream tag off every branch, or an ignored
    build folder, also counts, and a false *yes* only withholds a command.
    """
    budget = budget or WalkBudget()
    code, stdout, stderr = budget.git(
        repo_path,
        [
            *own_work_tree(repo_path),
            "status",
            "--porcelain=v2",
            "--ignore-submodules=dirty",
            "--untracked-files=normal",
            "-z",
        ],
        git_path,
    )
    if (code != 0 and not budget.spent) or (code == 0 and omitted_content(stderr)):
        return None
    held: Dict[str, List[str]] = {}
    for kind, changed, submodule, path in status_entries(stdout if code == 0 else ""):
        if not submodule.startswith(SUBMODULE_FIELD_PREFIX):
            continue
        phrases = held.setdefault(path, [])
        if submodule[1:2] == SUBMODULE_COMMIT_CHANGED:
            phrases.append("a checked-out commit other than the recorded one")
        if kind != "1" or changed[:1] != ".":
            phrases.append("a staged or unmerged change to its commit")
        elif changed[1:2] not in SUBMODULE_UNCHANGED_WORKTREE:
            phrases.append("its folder deleted or replaced")
    modules = os.path.join(repo_path, ".git", "modules")
    used: Set[str] = set()
    if listing is None:
        # Read here rather than in `submodule_findings`, which reads the same, so the retired
        # git dirs below can tell the parent's own files from a submodule's.
        listed, listing_out, _ = budget.git(
            repo_path, own_work_tree(repo_path) + ["ls-files", "--stage", "-v", "-z"], git_path
        )
        listing = listing_out if listed == 0 else None
    submodule_findings(repo_path, "", git_path, modules, held, used, 0, budget, listing)
    tracked = tracked_by_index(listing, budget)
    unread: List[Tuple[str, str]] = []
    for git_dir in submodule_git_dirs(repo_path, budget, unread):
        # Spent: every read below would answer as failed, and the row already says why.
        if budget.expired():
            break
        if os.path.realpath(git_dir) in used:
            continue
        name = os.path.relpath(git_dir, modules)
        # A deinitialized submodule's git dir keeps its index, and with it anything staged
        # there, which `rm -rf .git/modules` deletes with no work tree left to show it; and
        # the index of every linked worktree registered in it.
        for phrase in (
            worktree_phrase(git_dir),
            state_phrase(git_dir),
            retired_work_tree_phrase(git_dir, git_path, budget, repo_path, tracked),
            staged_phrase(git_dir, git_path, budget),
            unreached_phrase(git_dir, git_path, budget),
        ):
            if phrase:
                held.setdefault(name, []).append(phrase)
    for folder, phrase in unread:
        held.setdefault(os.path.relpath(folder, modules), []).append(phrase)
    if budget.spent or budget.expired():
        held.setdefault(".", []).append(budget.spent_phrase())
    # A list comprehension naming each submodule once, its phrases in the order found.
    return [
        "{} ({})".format(path, ", ".join(dict.fromkeys(phrases)))
        for path, phrases in held.items()
        if phrases
    ]


def submodule_findings(
    directory: str,
    prefix: str,
    git_path: str,
    modules: str,
    held: Dict[str, List[str]],
    used: Set[str],
    depth: int,
    budget: WalkBudget,
    listing: Optional[str] = None,
    git_dir: str = "",
) -> None:
    """Add to `held` what each submodule `directory`'s index lists holds, and recurse into it.

    `git_dir` is `directory`'s own, for a submodule: its `ls-files` names it and `directory` as
    `--git-dir` and `--work-tree`, since a `core.worktree` naming the parent checkout made the
    listing, run from the submodule's folder, the parent's index below that folder, nothing.

    One `ls-files --stage -v` per repository, the parent's included, lists its gitlinks, each
    once however many stages an unmerged one has, and, inside a submodule, its paths marked
    skip-worktree or assume-unchanged, whose edits no status shows and `deinit --force` deletes.
    Then per submodule at most one `status` and one `rev-list`:

    - not initialized (no `.git` in its folder): anything in the folder, which `deinit --force`
      empties though git reports nothing for it;
    - a `.git` directory in its folder, or a `.git` file naming a git dir outside `.git/modules`:
      `deinit` moves that git dir under `.git/modules`, and the command's `rm -rf` then deletes
      it, so it is named rather than counted on;
    - its own status, which outranks its own `.gitmodules` `ignore` settings as the parent's
      cannot, with `--ignored=matching`, since `deinit --force` deletes ignored files as well:
      modified content, untracked files, ignored files; its git dir and folder are named on the
      command line, since a `core.worktree` naming another folder would read that one;
    - its git dir's commits that no remote-tracking ref reaches (`unreached_phrase`).

    At `SUBMODULE_DEPTH_LIMIT` a repository that still lists gitlinks is named and not entered.
    """
    # `listing` is the parent's, already read by `index_marks`: the same command, not run twice.
    code, stdout, _ = (
        (0, listing, "")
        if listing is not None
        else budget.git(
            directory,
            (
                [*CASE_EXACT_READ, "--git-dir=" + git_dir, "--work-tree=" + directory]
                if git_dir
                else []
            )
            + ["ls-files", "--stage", "-v", "-z"],
            git_path,
        )
    )
    if code != 0:
        held.setdefault(prefix or ".", []).append("its index could not be read")
        return
    # A dict for its order and its constant-time lookup: an unmerged gitlink is listed once per
    # stage, and a listing can hold tens of thousands of entries.
    gitlinks: Dict[str, None] = {}
    # Gitlinks whose own entry is skip-worktree or assume-unchanged: the parent's status then
    # never compares the checked-out commit with the recorded one.
    flagged: Set[str] = set()
    hidden = False
    for position, entry in enumerate(stdout.split("\0")):
        # The clock, every `INDEX_ENTRIES_PER_CLOCK_LOOK` entries: the budget names the stop.
        if position % INDEX_ENTRIES_PER_CLOCK_LOOK == 0 and position and budget.expired():
            return
        fields, _, relative = entry.partition("\t")
        tag, _, rest = fields.partition(" ")
        if not relative:
            continue
        marked = tag == SKIP_WORKTREE_TAG or tag.islower()
        if rest.split(" ")[0] == GITLINK_MODE:
            gitlinks[relative] = None
            if marked:
                flagged.add(relative)
        elif marked:
            hidden = True
    if prefix and hidden:
        held.setdefault(prefix, []).append("paths marked skip-worktree or assume-unchanged")
    if gitlinks and depth >= SUBMODULE_DEPTH_LIMIT:
        held.setdefault(prefix or ".", []).append("submodules nested deeper than were read")
        return
    for relative in gitlinks:
        if budget.expired():
            return
        name = os.path.join(prefix, relative) if prefix else relative
        folder = os.path.join(directory, relative)
        phrases = held.setdefault(name, [])
        if relative in flagged:
            phrases.append("its own entry marked skip-worktree or assume-unchanged")
        dot_git = os.path.join(folder, ".git")
        if not os.path.lexists(dot_git):
            try:
                left = os.listdir(folder)
            except FileNotFoundError:
                continue
            except OSError:
                phrases.append("its folder could not be read")
                continue
            if left:
                phrases.append("files in its folder, which is not initialized")
            continue
        git_dir = submodule_git_dir(folder)
        if not git_dir:
            phrases.append("its .git file could not be read")
            continue
        if os.path.isdir(dot_git) and not os.path.islink(dot_git):
            phrases.append("its git dir inside its folder, not under .git/modules")
        elif not path_within(os.path.realpath(git_dir), os.path.realpath(modules)):
            phrases.append("its git dir outside .git/modules")
        used.add(os.path.realpath(git_dir))
        phrases.extend(
            phrase for phrase in (worktree_phrase(git_dir), state_phrase(git_dir)) if phrase
        )
        # The folder as the work tree, named on the command line: a `core.worktree` in the git
        # dir naming any other folder made the status read that one, and `deinit --force`
        # deletes this one. `core.fileMode=true` over the submodule's own `false`, which read
        # a 0644 to 0755 change as clean, and `core.ignorecase=false` (`CASE_EXACT_READ`).
        code, stdout, stderr = budget.git(
            folder,
            [
                "-c",
                "core.fileMode=true",
                *CASE_EXACT_READ,
                "--git-dir=" + git_dir,
                "--work-tree=" + folder,
                "status",
                "--porcelain=v2",
                "--ignore-submodules=dirty",
                "--untracked-files=normal",
                "--ignored=matching",
                "-z",
            ],
            git_path,
        )
        if code != 0 or omitted_content(stderr):
            phrases.append("its status could not be read")
        else:
            kinds = {kind for kind, _, _, _ in status_entries(stdout)}
            if kinds & set(STATUS_PATH_FIELD):
                phrases.append("modified content")
            if "?" in kinds:
                phrases.append("untracked files")
            if "!" in kinds:
                phrases.append("ignored files")
        unreached = unreached_phrase(git_dir, git_path, budget)
        if unreached:
            phrases.append(unreached)
        submodule_findings(
            folder, name, git_path, modules, held, used, depth + 1, budget, git_dir=git_dir
        )


# Every read of a work tree a removal depends on compares names exactly: a stale
# `core.ignorecase=true` on a case-sensitive volume, copied or restored there, hid an untracked
# `README` beside a tracked `Readme`, and the walk read clean. On a case-insensitive volume a
# name differing from the index only in case then reads as an untracked one, which withholds a
# removal, and which `case_twins` keeps out of the dirty count when it is the tracked file.
CASE_EXACT_READ = ["-c", "core.ignorecase=false"]
# What a row says of `case_twins`, which neither counts as uncommitted nor fails the light.
CASE_TWINS_NOTE = (
    "{} named only in case apart from tracked files, which this volume holds as one file"
)


def own_work_tree(repo_path: str) -> List[str]:
    """`-c core.ignorecase=false --work-tree=<repo_path>` for a read of a checkout's own work
    tree (`CASE_EXACT_READ`): git still finds the git dir from the folder, with its ownership
    check, but reads this folder rather than one a `core.worktree` in its config names, which
    `rm -rf` of this folder would not touch."""
    return [*CASE_EXACT_READ, "--work-tree=" + repo_path]


def submodule_git_dir(folder: str) -> str:
    """A submodule's git dir: its `.git` directory, or the one its `.git` file names, relative
    to the folder; "" when the file does not read or names none. Unlike `own_git_dir`, nothing
    unreadable falls back to a guess, because the answer decides whether history is deleted."""
    dot_git = os.path.join(folder, ".git")
    if os.path.isdir(dot_git):
        return dot_git
    try:
        with open(dot_git) as handle:
            first = handle.readline().strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if not first.startswith(GITDIR_PREFIX) or not first[len(GITDIR_PREFIX) :].strip():
        return ""
    return os.path.normpath(os.path.join(folder, first[len(GITDIR_PREFIX) :].strip()))


def path_within(path: str, directory: str) -> bool:
    """Whether `path` is `directory` or under it, compared as normalized text."""
    return path == directory or path.startswith(directory.rstrip(os.sep) + os.sep)


# What git leaves in a git dir while an operation is paused, and what each is called. A paused
# rebase's autostash is `rebase-merge/autostash` or `rebase-apply/autostash`, a merge's is
# `MERGE_AUTOSTASH`: the only copy of an edit, reached by no ref, reflog or status.
IN_PROGRESS_STATES = (
    ("MERGE_HEAD", "a merge in progress"),
    ("MERGE_AUTOSTASH", "an autostash a merge has not applied yet"),
    ("rebase-merge", "a rebase in progress"),
    ("rebase-apply", "a rebase or am in progress"),
    ("CHERRY_PICK_HEAD", "a cherry-pick in progress"),
    ("REVERT_HEAD", "a revert in progress"),
    ("sequencer", "a cherry-pick or revert sequence in progress"),
    ("BISECT_START", "a bisect in progress"),
)


def state_phrase(git_dir: str) -> str:
    """What a git dir has in progress, from the files git leaves there (`IN_PROGRESS_STATES`),
    joined; "" for nothing; "its in-progress state could not be read" when a lookup fails for any
    reason but the file being absent. No git launch: one `lstat` per state."""
    found: List[str] = []
    for name, phrase in IN_PROGRESS_STATES:
        try:
            os.lstat(os.path.join(git_dir, name))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return "its in-progress state could not be read"
        found.append(phrase)
    return ", ".join(found)


def worktree_phrase(git_dir: str) -> str:
    """ "linked worktrees registered in its git dir" when a submodule's git dir lists any under
    `worktrees/`; "" for none; "its linked worktrees could not be read" when the listing fails.

    A linked worktree keeps its index and HEAD in `<git dir>/worktrees/<name>`, so `rm -rf
    .git/modules` deletes what is staged there, and no status of the submodule's own work tree
    shows it. No git launch: the folder is read directly.
    """
    try:
        names = os.listdir(os.path.join(git_dir, "worktrees"))
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError:
        return "its linked worktrees could not be read"
    return "linked worktrees registered in its git dir" if names else ""


def retired_work_tree_phrase(
    git_dir: str,
    git_path: str,
    budget: WalkBudget,
    repo_path: str = "",
    tracked: Optional[Callable[[str], str]] = None,
) -> str:
    """ "files in its work tree, which no listed submodule reads" when a git dir no listed
    submodule uses names, in `core.worktree`, a folder that still holds anything; "" for an
    unset one, or a folder that is gone or empty, as `deinit` leaves it; "its work tree could not
    be read" when the setting or the folder does not read.

    With `tracked` (`tracked_by_index` on the parent's index) and the folder inside `repo_path`,
    a file the parent's index lists is the parent's own, which its status reads, and a folder of
    the parent's is walked for anything else (`untracked_left`): a submodule's path now holding
    the checkout's own files is not named, and an ignored file beside them is.

    A submodule retired with its folder kept, ignored by the parent, still has its edits there,
    which no status the walk runs reads and `rm -rf` deletes. Withheld rather than read: one
    `git config --file` launch, from `/`, which reads the file alone.
    """
    # From outside every repository: inside the git dir, git first sets up the work tree the
    # setting names, and fails where that folder is gone.
    code, stdout, _ = budget.git(
        OUTSIDE_EVERY_REPOSITORY,
        ["config", "--file", os.path.join(git_dir, "config"), "--get", "core.worktree"],
        git_path,
    )
    if code == 1 and not budget.spent:
        return ""
    if code != 0 or not stdout.strip():
        return "its work tree could not be read"
    folder = os.path.normpath(os.path.join(git_dir, stdout.strip()))
    try:
        left = os.listdir(folder)
    except (FileNotFoundError, NotADirectoryError):
        return ""
    except OSError:
        return "its work tree could not be read"
    # The submodule's own `.git` file alone is no work.
    entries = sorted(set(left) - {".git"})
    relative = os.path.relpath(folder, repo_path) if repo_path else os.pardir
    inside = relative != os.pardir and not relative.startswith(os.pardir + os.sep)
    if tracked is None or not inside:
        return LEFT_IN_RETIRED_WORK_TREE if entries else ""
    for entry in entries:
        found = untracked_left(folder, entry, relative, tracked, budget)
        if found:
            return found
    return ""


# Said of a retired git dir's work tree holding what no listed submodule and no parent's index
# entry accounts for; `UNREAD_WALK_PHRASE` reads it as unknown rather than work.
LEFT_IN_RETIRED_WORK_TREE = "files in its work tree, which no listed submodule reads"


def untracked_left(
    folder: str, entry: str, relative: str, tracked: Callable[[str], str], budget: WalkBudget
) -> str:
    """`LEFT_IN_RETIRED_WORK_TREE` when `entry` in a retired work tree at `folder` (`relative`
    to the checkout) is, or holds, anything the parent's index does not list as a file; "its work
    tree could not be read" when a folder under it does not list or the budget's time is gone;
    "" when every file in it is the parent's. A folder of the parent's is walked, because one
    tracked file in it says nothing of an ignored one beside it."""
    kind = tracked(os.path.join(relative, entry))
    path = os.path.join(folder, entry)
    if kind == INDEX_UNREAD:
        return "its work tree could not be read"
    if kind == INDEX_FILE:
        return ""
    if kind != INDEX_FOLDER or os.path.islink(path) or not os.path.isdir(path):
        return LEFT_IN_RETIRED_WORK_TREE
    unlisted: List[OSError] = []
    # The clock at each folder and every REFS_SCAN_CLOCK_FILES names: one folder can hold more
    # files than the whole budget has time to look up.
    looked = 0
    for directory, subdirectories, files in os.walk(path, onerror=unlisted.append):
        if budget.expired():
            return "its work tree could not be read"
        # Links to folders are listed with the folders and never followed: each is one entry.
        for name in files + [
            name for name in subdirectories if os.path.islink(os.path.join(directory, name))
        ]:
            looked += 1
            if looked % REFS_SCAN_CLOCK_FILES == 0 and budget.expired():
                return "its work tree could not be read"
            within = os.path.relpath(os.path.join(directory, name), folder)
            kind = tracked(os.path.join(relative, within))
            if kind == INDEX_UNREAD:
                return "its work tree could not be read"
            if kind != INDEX_FILE:
                return LEFT_IN_RETIRED_WORK_TREE
    return "its work tree could not be read" if unlisted else ""


# What `tracked_by_index` answers for a path: listed as a file (a gitlink included), a folder
# of listed files, neither (""), or not known because the budget's time ran out while the
# lookup was built.
INDEX_FILE = "file"
INDEX_FOLDER = "folder"
INDEX_UNREAD = "unread"


def tracked_by_index(
    listing: Optional[str], budget: Optional[WalkBudget] = None
) -> Optional[Callable[[str], str]]:
    """`INDEX_FILE`, `INDEX_FOLDER` or "" for a relative path, by an `ls-files --stage -v -z`
    listing; None without a listing. The sets are built at the first call, since most walks
    never ask, with `budget`'s clock read every REFS_SCAN_CLOCK_FILES entries: a parent index
    of 150,000 entries is a build longer than the budget. A build the clock stopped answers
    `INDEX_UNREAD` for every path, then and after."""
    if listing is None:
        return None
    files: Set[str] = set()
    folders: Set[str] = set()
    stopped: List[bool] = []

    def tracked(path: str) -> str:
        if stopped:
            return INDEX_UNREAD
        if not files:
            for number, entry in enumerate(listing.split("\0"), 1):
                if budget is not None and number % REFS_SCAN_CLOCK_FILES == 0 and budget.expired():
                    stopped.append(True)
                    files.clear()
                    folders.clear()
                    return INDEX_UNREAD
                relative = entry.partition("\t")[2]
                if not relative:
                    continue
                files.add(relative)
                folder = os.path.dirname(relative)
                while folder and folder not in folders:
                    folders.add(folder)
                    folder = os.path.dirname(folder)
        normal = os.path.normpath(path)
        return INDEX_FILE if normal in files else INDEX_FOLDER if normal in folders else ""

    return tracked


def staged_phrase(git_dir: str, git_path: str, budget: Optional[WalkBudget] = None) -> str:
    """ "changes staged in its saved index" when a git dir's index differs from its HEAD,
    unmerged entries included; "" when it matches or there is no index; "its saved index could
    not be read" when `diff-index` fails, an unborn HEAD included."""
    if not os.path.lexists(os.path.join(git_dir, "index")):
        return ""
    code, _, stderr = (budget.git if budget else git)(
        git_dir,
        # `--work-tree` for the reason `unreached_phrase` gives; `--cached` reads no work tree.
        [
            "--git-dir=" + git_dir,
            "--work-tree=" + git_dir,
            "diff-index",
            "--cached",
            "--quiet",
            "HEAD",
            "--",
        ],
        git_path,
    )
    if code == 0:
        return ""
    if code == 1 and stderr != BUDGET_REFUSAL:
        return "changes staged in its saved index"
    return "its saved index could not be read"


def unreached_phrase(git_dir: str, git_path: str, budget: Optional[WalkBudget] = None) -> str:
    """ "<n> commits no remote-tracking ref reaches" for a git dir, from every ref and reflog
    entry: a local branch, a tag, a stash, a detached commit or one reset away, and the commits
    `FETCH_HEAD` and `ORIG_HEAD` name, which `--all` leaves out and `rm -rf` deletes with the
    rest. "" for none, and "its commits could not be read" when `rev-list` fails.
    `--ignore-missing` passes over a name in those files whose object is already gone."""
    named = pseudo_ref_commits(git_dir)
    if named is None or refs_unreadable(git_dir, budget):
        return "its commits could not be read"
    code, stdout, _ = (budget.git if budget else git)(
        git_dir,
        # `--work-tree`, because the git dir of a deinitialized submodule still names a work
        # tree in `core.worktree` that is gone, and git refuses to run where it cannot chdir to
        # it ("cannot chdir to '../../vendor/deps'"); the command line outranks the config, and
        # `rev-list` reads no work tree.
        [
            "--git-dir=" + git_dir,
            "--work-tree=" + git_dir,
            "rev-list",
            "--count",
            "--ignore-missing",
            "--all",
            "--reflog",
            *named,
            "--not",
            "--remotes",
        ],
        git_path,
    )
    if code != 0 or not stdout.strip().isdigit():
        return "its commits could not be read"
    unreached = int(stdout.strip())
    if not unreached:
        return ""
    return "{} no remote-tracking ref reaches".format(dtcommon.counted(unreached, "commit"))


# The pseudo-refs whose commits `rev-list --all` does not include, one object name a line
# first: `FETCH_HEAD` lists every fetched head, `ORIG_HEAD` holds one.
PSEUDO_REFS = ("FETCH_HEAD", "ORIG_HEAD")
OBJECT_NAME = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


# How much of `FETCH_HEAD` or `ORIG_HEAD` `pseudo_ref_commits` reads; a longer one is unread.
PSEUDO_REF_READ_LIMIT = 1024 * 1024


def pseudo_ref_commits(git_dir: str) -> Optional[List[str]]:
    """Each object name `PSEUDO_REFS` in `git_dir` start a line with, read as text and never
    handed to git as a ref name; None when one is there and does not read, is not a regular
    file, or is longer than `PSEUDO_REF_READ_LIMIT` characters."""
    named: List[str] = []
    for name in PSEUDO_REFS:
        try:
            # Without blocking, and only a regular file (`open_regular_file`): a named pipe here
            # held the walk past its deadline, and is unread.
            descriptor = open_regular_file(os.path.join(git_dir, name))
            with os.fdopen(descriptor, errors="replace") as handle:
                text = handle.read(PSEUDO_REF_READ_LIMIT + 1)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return None
        if len(text) > PSEUDO_REF_READ_LIMIT:
            # Past the limit, names after it were never seen: unread, not the ones before it.
            return None
        lines = text.splitlines()
        named.extend(
            word
            for word in (line.split("\t")[0].strip() for line in lines)
            if OBJECT_NAME.match(word)
        )
    return list(dict.fromkeys(named))


def head_commit_age_days(repo_path: str, git_path: str) -> Optional[int]:
    """Days since HEAD was committed, or None when there is no commit to read.

    The other half of "is somebody working in here". `tree_status` answers it for edits
    that were never committed; this answers it for edits that were. A branch created this
    morning and committed to twice has a clean tree and no dirty mtime to find, so uncommitted
    reports it as untouched - which is how work in progress came to redden a light.

    Committer date, not author date: a rebased or cherry-picked commit keeps its original
    author date, and the question here is when this checkout last moved.
    """
    code, stdout, _ = git(repo_path, ["log", "-1", "--format=%ct", "HEAD"], git_path)
    if code != 0 or not stdout.strip().isdigit():
        return None
    age = (time.time() - float(stdout.strip())) / 86400.0
    return max(0, int(age))


def upstream_divergence(repo_path: str, git_path: str) -> Tuple[int, int, Optional[str]]:
    """(behind, ahead, note); note is set when there is no upstream to compare against.

    The zeros returned with a note are *not* a measurement, and no caller may read them as one.
    `commits_off_remote_default` is what answers the question in that case.
    """
    code, stdout, _ = git(
        repo_path, ["rev-list", "--left-right", "--count", "@{u}...HEAD"], git_path
    )
    if code != 0:
        return 0, 0, "no upstream"
    parts = stdout.split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return 0, 0, "unparsable rev-list output"
    return int(parts[0]), int(parts[1]), None


def commits_off_remote_default(
    repo_path: str, git_path: str, default_branch: str
) -> Tuple[int, bool]:
    """(commits on HEAD the remote's default does not have, whether that could be measured).

    Fills the hole `upstream_divergence` leaves. A branch created locally and never pushed has
    no upstream, so `rev-list @{u}...HEAD` fails and `ahead` comes back 0 - which classified a
    branch whose commits may exist on exactly one disk as the safest thing in the report. Asking
    `origin/<default>..HEAD` instead needs no upstream, and answers the question that actually
    matters: is there anything here the remote has never seen.

    Local refs only. No fetch, no network, no credentials - so the count is as old as the last
    fetch, which is the same caveat `behind` already has. False means there was nothing to
    compare against either (a clone with no remote, or one whose default ref is missing), and
    the caller must then say so rather than reporting zero: decision *A number nobody
    measured may not be reported as a measurement*.
    """
    if not default_branch:
        return 0, False
    ref = "refs/remotes/origin/" + default_branch
    verify_code, _, _ = git(repo_path, ["show-ref", "--verify", "--quiet", ref], git_path)
    if verify_code != 0:
        return 0, False
    code, stdout, _ = git(repo_path, ["rev-list", "--count", ref + "..HEAD"], git_path)
    if code != 0 or not stdout.strip().isdigit():
        return 0, False
    return int(stdout.strip()), True


def inspect_toolchain_pins(config: Dict[str, Any]) -> Tuple[bool, List[str], str]:
    """(read at all, detail lines, passing summary fragment). Never a failure reason.

    Read only with `git.pin_reports.enabled` on and a repo ticked in the *Tools* column, and only
    over the configs and locks in those repos. A stale pin, a report that is missing or old, and
    a pin no known command moves are all reported here and fail nothing: the two categories are
    quiet, and a pin the window does not show is said as a count, never as current.
    """
    if not dtconfig.setting(config, "git", "pin_reports", "enabled"):
        return False, ["toolchain pin reports: disabled (git.pin_reports.enabled)"], ""
    if not toolchain_scope.any_opted_in(config):
        return (
            False,
            [
                "toolchain pin reports: no repo is ticked in the Tools column ({})".format(
                    toolchain_scope.PREFERENCE_KEY
                )
            ],
            "",
        )
    scope = toolchain_scope.scope_of(config)
    details: List[str] = []
    fragments: List[str] = []
    for summary in pin_reports.summarize_configured(config, pin_audit_roots(config), scope):
        kind = str(summary["kind"])
        details.append("--- {} pins: {} ---".format(kind, summary["headline"]))
        details.append("  report: {}".format(summary["path"]))
        for line in summary["offenders"]:
            details.append("  " + line)
        if not pin_reports.measured(summary):
            details.append(
                "  not measured recently ({}); refresh with: {}".format(
                    unmeasured_state(summary), summary["refresh_command"]
                )
            )
            details.extend(refresh_follow_up(summary))
            # Whatever an old report says about the pins is not said as a finding about now.
            fragments.append("{} pins not measured recently".format(kind))
            continue
        hidden = summary["hidden_pins"]
        if summary["stale_pins"]:
            fragments.append(dtcommon.counted(summary["stale_pins"], kind + " pin") + " behind")
        elif hidden:
            # Unknown is not current: pins no known command moves are not "current".
            fragments.append(
                "no {} pin behind among those shown; {} not shown".format(kind, hidden)
            )
        else:
            fragments.append("{} pins current".format(kind))
    dtcommon.log("git: toolchain pins - {}".format("; ".join(fragments) or "no data"))
    return True, details, ", ".join(fragments)


def hook_tool_repos(config: Dict[str, Any]) -> List[str]:
    """The repos whose pre-commit hook tools are judged: every repo the light walks and the
    *Tools* column ticks, parked ones left out, and autopkg's recipe checkouts left out for the
    reason `pin_audit_roots` gives."""
    git_config = config.get("git", {})
    if not toolchain_scope.any_opted_in(config):
        return []
    in_scope = toolchain_scope.scope_of(config)
    plan = plan_repo_walk(list(git_config.get("roots", [])), git_config.get("ignore_repos", []))
    # A list comprehension over the walk: inspected, ticked repos only, none of autopkg's.
    return [
        str(entry["path"])
        for entry in plan
        if entry["kind"] == ENTRY_REPO
        and RECIPE_REPO_MARKER not in str(entry["path"])
        and in_scope(str(entry["path"]))
    ]


def inspect_hook_tools(config: Dict[str, Any], support_dir: str) -> Tuple[List[str], str]:
    """(detail lines, passing summary fragment) for pre-commit's hook tools. Never a reason.

    Read for the repos the *Tools* column ticks, and skipped with none ticked. A tool whose
    interpreter is gone is listed and fails nothing; its removal is a to-do of its own.
    """
    repos = hook_tool_repos(config)
    if not repos:
        return ["pre-commit hook tools: not checked, no repo is ticked in the Tools column"], ""
    found = hook_tools.survey(config, repos, support_dir)
    tally = hook_tools.counts(found)
    details = [
        "--- pre-commit hook tools: {} in {}, search path from {} ---".format(
            dtcommon.counted(len(found["tools"]), "hook"),
            dtcommon.counted(found["configs"], "config"),
            found["search_path_source"],
        )
    ]
    details.extend("  " + hook_tools.describe(tool) for tool in found["tools"])
    # Each state but the confirmed ones, said with its count when nonzero.
    noted = [
        "{} {}".format(tally[state], HOOK_STATE_WORDS[state])
        for state in hook_tools.STATES
        if state in HOOK_STATE_WORDS and tally[state]
    ]
    fragment = "hook tools: " + ", ".join(noted) if noted else ""
    dtcommon.log(
        "git: pre-commit hook tools - {}".format(
            ", ".join("{} {}".format(count, state) for state, count in tally.items() if count)
            or "none"
        )
    )
    return details, fragment


# The words each reported state takes in the light's passing summary.
HOOK_STATE_WORDS = {
    hook_tools.STATE_INTERPRETER_MISSING: "interpreter gone",
    hook_tools.STATE_MISSING: "missing",
    hook_tools.STATE_BEHIND: "behind",
    hook_tools.STATE_VERSION_UNKNOWN: "version unknown",
    hook_tools.STATE_UPSTREAM_UNKNOWN: "not compared",
    hook_tools.STATE_CONFIG_UNREAD: "config not read",
}


def pin_audit_roots(config: Dict[str, Any]) -> List[str]:
    """The roots the pin audits should walk: this light's own, as configured, that exist.

    Not autopkg's recipe checkouts. Their pins are their maintainers', `repo-update` overwrites
    any edit, and a finding nobody here can close is the one kind a light must not fail for - so
    the audit is not pointed at them even though this light walks them. A root containing a comma
    cannot be passed at all: the auditors split their input on commas.
    """
    roots: List[str] = []
    for root in config.get("git", {}).get("roots", []):
        expanded = os.path.expanduser(str(root))
        if "," in str(root) or RECIPE_REPO_MARKER in expanded or not os.path.isdir(expanded):
            continue
        roots.append(str(root))
    return roots


def refresh_follow_up(summary: pin_reports.PinSummary) -> List[str]:
    """Detail lines after the refresh command: the override's next step, then the one-off form."""
    kind = str(summary["kind"])
    roots_input = pin_reports.ROOTS_INPUTS.get(kind, "")
    lines: List[str] = []
    if not summary["override_path"]:
        lines.append(
            "  then set {} in the new override and run: autopkg run {}".format(
                roots_input, pin_reports.MADE_OVERRIDE_IDENTIFIERS.get(kind, "")
            )
        )
    elif summary["override_missing_roots"]:
        lines.append(
            "  override {} does not search {}; add to its {}".format(
                summary["override_path"], ", ".join(summary["override_missing_roots"]), roots_input
            )
        )
    lines.append("  or once, without an override: {}".format(summary["oneoff_command"]))
    return lines


def unmeasured_state(summary: pin_reports.PinSummary) -> str:
    """Which of the three ways a report fails to be evidence, in words for the details."""
    if not summary["present"]:
        return "no report ({})".format(summary["error"])
    if not summary["fresh"]:
        if summary["age_hours"] < 0:
            return "the report has no readable timestamp"
        return "report is {:.0f}h old".format(summary["age_hours"])
    return "report does not cover {}".format(", ".join(summary["uncovered_roots"]))


def reinspect(
    path: str, git_path: str, config: Dict[str, Any], upstream: Optional[UpstreamAnswer] = None
) -> Dict[str, Any]:
    """One repo inspected again for a re-check, under every knob the light reads for it.

    Shared by both re-checks that look at a repo again, so they cannot read a knob differently:
    `GitFetchFirst` and the `GitOverrideRepoHelpers` its fetch honors, `GitRecipeRepoMaxAgeDays`,
    `GitDirtyGraceDays`, whether the checkout is one something runs from, and the project
    remotes. `upstream` None records the question as not
    asked, which is right for a caller that reads only what is on disk.
    """
    git_config = config.get("git", {})
    executed = {str(name).lower() for name in git_config.get("executed_repos", [])}
    _, _, record = inspect_repo(
        path,
        bool(git_config.get("fetch_first", False)),
        git_path,
        recipe_repo_max_age_days(config),
        int(git_config.get("dirty_grace_days", DIRTY_GRACE_DAYS_DEFAULT)),
        # Both of these change the verdict and both were once left at their defaults, so the
        # light and the re-check could classify one repo two ways: `behind` is a problem only
        # for a checkout something is run from, and a recipe repo is judged against its tip.
        executed=os.path.basename(path.rstrip(os.sep)).lower() in executed,
        upstream=upstream,
        project_remote_names=project_remotes(config),
        # The same activity the light counts, or a re-check of a repo somebody is working in
        # through an agent would raise findings the light forgave.
        sessions=agent_sessions.launch_dirs(agent_sessions.CLAUDE_PROJECTS_DIR),
        override_helpers=normalized_repo_path(path) in override_helper_repos(config),
        # The walk's answer is kept only in the light's record, so a Re-check runs none.
        walk_submodules=False,
    )
    # The light's GitHub question too, so a re-check classifies a fork the way the light did; a
    # re-check that could not ask leaves the fork's lag unmeasured, which `repo_standing` keeps.
    annotate_forks([record], config, git_path)
    return record
