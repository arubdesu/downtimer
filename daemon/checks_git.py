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

import functools
import glob
import json
import os
import re
import time
from typing import (
    Any,
    Callable,
    Dict,
    List,
    Mapping,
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
# The shape of git-repos.json, checked by every reader rather than trusted.
GIT_RECORDS_SCHEMA = 1
# Remediation classes. The point of splitting them is that the fix differs wildly in risk:
# a pushed topic branch is safe to switch, unpushed commits must be pushed first or work is
# lost, and a dirty tree needs a human to look at what the changes actually are.
CLASS_CLEAN = "clean"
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
# git's stderr can contain a URL, and a URL can contain a token.
URL_USERINFO = re.compile(r"(://)[^/@\s]+@")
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
# `tree_status`'s answer: the branch, `upstream_divergence`'s (behind, ahead, note) or None for
# a `branch.ab` line it could not read, and (dirty paths, days since the newest, submodules).
TreeStatus = Tuple[Optional[str], Optional[Tuple[int, int, Optional[str]]], Tuple[int, int, int]]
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
# among the commits the rebase pulled, so it is recent; the patch text passes through this
# process: 4250 remote commits since a commit 2000 behind munki's master were 34 MB and 1.2s,
# the newest 1000 0.45s.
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
        first = URL_USERINFO.sub(r"\1", lines[0] if lines else "")[:160]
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
    # Apart from the repo offenders: no row is ever filed for a root, so counting one among them
    # failed the light for a category that could have no row for it.
    missing_roots: List[str] = []
    records: List[Dict[str, Any]] = []
    inspected = len(repo_entries)
    skipped_non_git = 0
    # Parked by `GitIgnoreRepos`: listed by name and path, never inspected and never counted.
    parked_records: List[Dict[str, Any]] = []
    for entry in plan:
        if entry["kind"] == ENTRY_MISSING_ROOT:
            details.append("{}: root missing".format(entry["name"]))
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
    if offenders or missing_roots:
        failures: List[dtcommon.LightFailure] = []
        if offenders:
            # Not "off default/HEAD" any more: since decision 11 that phrase describes a state
            # this count deliberately excludes, and naming the classes says what to go and do.
            failures.append(
                dtcommon.failure(
                    "repos_need_attention",
                    "{} of {} repos need attention".format(len(offenders), inspected),
                    category=REPO_CATEGORIES,
                    count=len(offenders),
                )
            )
        if missing_roots:
            # No category: GitRoots or a mkdir closes it, and no row does, which is exactly what
            # the menu says beside a reason that names none.
            failures.append(
                dtcommon.failure(
                    "git_root_missing",
                    "{} missing: {}".format(
                        dtcommon.counted(len(missing_roots), "configured root"),
                        ", ".join(missing_roots),
                    ),
                    count=len(missing_roots),
                )
            )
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
    return dtcommon.make_light(LIGHT_KEY, label, True, summary, details)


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
) -> Tuple[List[str], str, Dict[str, Any]]:
    """Returns (problems, human description, structured record).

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

        def fetch(command: str) -> Tuple[int, str, str]:
            return with_ssh_command(git, command)(
                repo_path,
                ["fetch", "--quiet", "--prune", "--upload-pack=git-upload-pack"],
                git_path,
                FETCH_TIMEOUT,
                overrides=overrides,
            )

        fetch_code, _, fetch_stderr = (
            ssh_session_call(
                ssh_session,
                repo_path,
                git_path,
                answer["remote"] or "origin",
                override_helpers,
                fetch,
            )
            if ssh_session is not None
            else fetch("")
        )
        if fetch_code != 0:
            failed_how = "fetch failed " + HELPERS_OVERRIDDEN_NOTE if overrides else "fetch failed"
            note = failed_how + ": " + fetch_stderr.strip()[:80]
            return stopped_record(
                repo_path,
                git_path,
                answer,
                project_remote_names,
                "fetch failed",
                note,
                (SKIP_ASK_FAILED, note),
                (SKIP_ASK_FAILED, note),
            )

    tree = tree_status(repo_path, git_path)
    divergence: Optional[Tuple[int, int, Optional[str]]] = None
    if tree is None:
        # A torn index fails `status` while HEAD and its upstream still read, so those are
        # asked on their own and only the tree is unknown.
        branch = current_branch(repo_path, git_path)
        dirty: Tuple[int, int, int] = (-1, -1, 0)
    else:
        branch, divergence, dirty = tree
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
        )

    default_branch = default_branch_name(repo_path, git_path)
    is_recipe_repo = RECIPE_REPO_MARKER in repo_path
    activity = work_activity(repo_path, git_path, sessions, dirty_grace_days, is_recipe_repo, dirty)
    work_is_recent = activity["work_is_recent"]
    local = tree_findings(branch, default_branch, activity)
    problems = local["problems"]
    descriptions = local["descriptions"]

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
    )
    descriptions.extend(ownership["descriptions"])
    dirty_count = activity["dirty_count"]
    dirty_age_days = activity["dirty_age_days"]
    record: Dict[str, Any] = {
        "fetch_age_days": age,
        "remote_url": ownership["remote_url"],
        # Days since your own last commit here; -1 for never, absent for unknown.
        "own_commit_age_days": ownership["own_commit_age_days"],
        "own_remote": ownership["own_remote"],
        # No commit of yours within `own_commit_stale_days`; None when unknown.
        "own_work_cold": ownership["own_work_cold"],
        "pack_bytes": ownership["pack_bytes"],
        "submodule_history": ownership["submodule_history"],
        "shallow": ownership["shallow"],
        "reference_clone": ownership["reference_clone"],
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
        # Submodules whose contents differ. Recorded rather than counted as dirty files: the
        # fix is a command run inside the submodule, which is a different repository.
        "submodule_dirty": activity["submodule_dirty"],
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
            activity["submodule_dirty"],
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
        **local_work_fields(repo_path, git_path, None, None, None),
    }
    return [problem], note, record


class WorkActivity(TypedDict):
    """The newest evidence that somebody works in a repo, and whether it makes findings advisory.

    `dirty_count` is -1 where the tree could not be read. `work_source` names which age
    `work_age_days` is: "dirty", "commit" or "agent-session", or "" when there is none.
    """

    dirty_count: int
    dirty_age_days: int
    submodule_dirty: int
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
    dirty: Tuple[int, int, int],
) -> WorkActivity:
    """Decision *Recent uncommitted work is not rot*, widened from uncommitted changes to the repo.

    Measured before anything decides whether a finding is a fault. A branch somebody is working
    in has its findings *reported* and none of them counted as faults: being on a topic branch,
    having no upstream yet and having commits nobody else has are all descriptions of work in
    progress, and a light that fails while somebody works is one they learn to ignore.

    `dirty` is `tree_status`'s (count, age in days, submodules) for the tree, -1s when unread.
    """
    dirty_count, dirty_age_days, submodule_dirty = dirty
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
        "submodule_dirty": submodule_dirty,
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
        problems.append("no default branch resolvable")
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
    if activity["submodule_dirty"] > 0:
        # Never a problem here: the remedy is inside the submodule, and this repository's own
        # tracked content is exactly as committed.
        descriptions.append(
            dtcommon.counted(activity["submodule_dirty"], "submodule") + " with modified content"
        )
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
    own_remote: bool
    own_commit_age_days: Optional[int]
    own_work_cold: Optional[bool]
    pack_bytes: int
    submodule_history: bool
    shallow: bool
    reference_clone: bool
    descriptions: List[str]


def checkout_ownership(
    repo_path: str,
    git_path: str,
    branch: str,
    local_config: Dict[str, str],
    own_remotes: List[str],
    own_commit_stale_days: int,
    reference_floor_bytes: int,
) -> CheckoutOwnership:
    """Two local questions, neither ever a problem: a full clone of somebody else's project is a
    suggestion about disk rather than drift, and nothing here can establish push access offline.
    """
    remote_url = tracked_remote_url(repo_path, git_path, branch, local_config)
    mine_by_remote = any(fragment and fragment in remote_url for fragment in own_remotes)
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
    return {
        "remote_url": remote_url,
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
            else github_forks.github_repo(str(record.get("remote_url", "")))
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
    # `key LF value NUL`, repeated; a later scope's value replaces an earlier one's.
    for token in stdout.split("\0") if code == 0 else []:
        key, _, value = token.partition("\n")
        if key:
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
    submodule_dirty: int = 0,
) -> Dict[str, Any]:
    """What a checkout has that exists nowhere else, and the commands the app hands over.

    For the Repositories table, where the question is whether deleting a checkout loses anything.
    The two reads are local refs only, so they are as old as the last fetch, like `ahead`. None
    is a read that failed or never ran, and decides `unknown` unless something was found anyway.

    A linked worktree shares its branches, stash and reflogs with the checkout it belongs to,
    and `git worktree remove` keeps all of them, so they are recorded but decide nothing here:
    counted, a clean worktree read as having the main checkout's stash. What removing it loses
    is its own uncommitted changes and the commits only its HEAD reaches.
    """
    worktree_of = linked_worktree_of(repo_path, git_path)
    branch_commits = local_branch_commits(repo_path, git_path)
    stash = stash_present(repo_path, git_path)
    reflog, reflog_tips = reflog_only_commits(repo_path, git_path, stash)
    head_commits: Optional[int] = 0
    if worktree_of:
        head_commits, reflog_tips = reflog_only_commits(repo_path, git_path, stash, "HEAD")
        local_work, detail = local_work_summary(
            0, 0, 0, False, dirty_count, submodule_dirty, 0, head_commits
        )
    else:
        local_work, detail = local_work_summary(
            ahead, unmerged, branch_commits, stash, dirty_count, submodule_dirty, reflog
        )
    if submodule_history_present(repo_path):
        # Their history lives under this repo's `.git/modules`, so removing it removes theirs,
        # and neither read above looks inside another repository.
        detail.insert(len(detail) - 1, "commits and stashes inside submodules are not checked")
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
        "local_work": local_work,
        "local_work_detail": detail,
        **local_work_commands(repo_path, local_work, worktree_of, reflog_tips),
    }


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


def local_branch_commits(repo_path: str, git_path: str) -> Optional[int]:
    """Commits on any local branch that no remote-tracking ref has, or None when unreadable.

    Wider than `ahead`, which compares one branch with one upstream: this sees every branch,
    including ones that never had an upstream, and a repo with no remote counts every commit.
    """
    code, stdout, _ = git(
        repo_path, ["rev-list", "--count", "--branches", "--not", "--remotes"], git_path
    )
    counted = stdout.strip()
    return int(counted) if code == 0 and counted.isdigit() else None


def reflog_only_commits(
    repo_path: str, git_path: str, stash: Optional[bool], reaching: str = "--reflog"
) -> Tuple[Optional[int], List[str]]:
    """Commits only a local reflog reaches and no remote has, and their tips; None if unread.

    What a `git reset` or a deleted branch leaves behind: on no branch, so `--branches` cannot
    see it, and lost with the checkout like any unpushed commit. `--reflog` also walks every
    remote-tracking ref's reflog, where a fetch of a force-pushed branch leaves the old tip, and
    `refs/stash`'s, which is reported as a stash. Every commit either reflog ever pointed at is
    excluded with its ancestry, and so is a commit whose patch a remote has, such as the original
    `pull --rebase` replaced. An unread stash leaves the two inseparable, so the count is unknown.
    `reaching` "HEAD" counts a linked worktree's own HEAD instead, which is what removing it
    loses: a detached commit, and with the same exclusions. Two git calls, six if any counts.
    """
    if stash is None:
        return None, []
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
    code, stdout, _ = git(
        repo_path,
        ["rev-list", "--parents", "--stdin", reaching, "--not", "--branches", "--remotes"],
        git_path,
        stdin_text="".join(entry + "\n" for entry in sorted(excluded)),
    )
    if code != 0:
        return None, []
    # A dict comprehension: each counted commit to its parents, from `--parents`' one line each.
    parents = {line.split()[0]: line.split()[1:] for line in stdout.splitlines() if line.strip()}
    for commit in patches_a_remote_has(repo_path, git_path, list(parents)):
        parents.pop(commit, None)
    # A set comprehension: every parent of a commit still counted, so the rest are the tips.
    inner = {parent for listed in parents.values() for parent in listed}
    return len(parents), sorted(commit for commit in parents if commit not in inner)


def patches_a_remote_has(repo_path: str, git_path: str, commits: List[str]) -> Set[str]:
    """Which of `commits` a remote has as another commit with the same patch.

    By `git patch-id --stable` over one `log -p` of the commits and every remote commit since
    the ancestor they all share; an older remote commit is in every one's history, so it is no
    copy of any. Not the commits' own parents: a rebased copy is often the parent of the next
    commit made. A merge or an empty commit has no patch, so it never matches; neither does a
    commit whose content changed, or whose copy is older than the newest PATCH_COMPARISON_LIMIT
    remote commits. With no shared ancestor or a failed read nothing matches and the commits stay
    counted: they are reachable only from a reflog, which is measured, and being elsewhere is
    not. Four git calls.
    """
    if not commits:
        return set()
    code, stdout, _ = git(repo_path, ["merge-base", "--octopus", "--all"] + commits, git_path)
    bases = stdout.split()
    if code != 0 or not bases:
        return set()
    # Formatting is fixed rather than configured: both sides come from one process, but a
    # colored or textconv'd diff is not a patch `patch-id` can read.
    shown = ["log", "-p", "--no-merges", "--no-color", "--no-ext-diff", "--no-textconv"]
    shown += ["--format=commit %H", "--stdin"]
    # Two reads, so every commit that is not one of `commits` is one a remote has: walked from
    # the commits, the log would also reach what only a remote's reflog records.
    code, remote_patches, _ = git(
        repo_path,
        shown + ["--remotes", "--max-count={}".format(PATCH_COMPARISON_LIMIT)],
        git_path,
        stdin_text="".join("^" + base + "\n" for base in bases),
    )
    if code != 0:
        return set()
    code, own_patches, _ = git(
        repo_path,
        shown + ["--no-walk"],
        git_path,
        stdin_text="".join(commit + "\n" for commit in commits),
    )
    if code != 0:
        return set()
    code, stdout, _ = git(
        repo_path, ["patch-id", "--stable"], git_path, stdin_text=remote_patches + own_patches
    )
    if code != 0:
        return set()
    by_patch: Dict[str, Set[str]] = {}
    for line in stdout.splitlines():
        patch, _, commit = line.partition(" ")
        by_patch.setdefault(patch, set()).add(commit.strip())
    counted = set(commits)
    # A set comprehension: a counted commit sharing its patch with a commit that is not counted.
    return {
        commit for sharing in by_patch.values() if sharing - counted for commit in sharing & counted
    }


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
    submodule_dirty: int = 0,
    reflog_commits: Optional[int] = 0,
    head_commits: Optional[int] = 0,
) -> Tuple[str, List[str]]:
    """(`local_work`, `local_work_detail`): the worst thing found, then everything found.

    Commits first, because a stash or a dirty tree is visible to anybody who opens the checkout
    and a commit on a branch nobody pushed is not. Unknown comes after every finding and before
    none: a read that failed is the one way to arrive at "none" without having looked.

    A submodule with modified content counts as uncommitted changes here, though `dirty_count`
    leaves it out: the light leaves it out because the remedy is inside the submodule, and this
    counts it because removing the checkout removes the submodule's working tree with it.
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
    if submodule_dirty:
        detail.append(dtcommon.counted(submodule_dirty, "submodule") + " with modified content")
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
    if (dirty_count or 0) > 0 or submodule_dirty > 0:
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
NON_INTERACTIVE_GIT = {"GIT_TERMINAL_PROMPT": "0"}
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


def hardened_command(
    arguments: List[str], git_path: str, overrides: Sequence[str] = (), ssh_command: str = ""
) -> Tuple[List[str], Dict[str, str]]:
    """(argv, environment) for `git`, hardened as `git` describes; run from the repo's directory.

    Apart from `git` for `sidecar/batch_pull.py`, whose pulls run through its own injectable
    runner with exactly this hardening: no prompt, ssh in batch mode, https and ssh only.
    """
    ssh_command = ssh_command or SSH_COMMAND
    hardening = ["-c", "core.sshCommand=" + ssh_command, "-c", "protocol.allow=never"]
    for protocol in ALLOWED_PROTOCOLS:
        hardening += ["-c", "protocol.{}.allow=always".format(protocol)]
    hardening += list(overrides)
    environment = dict(NON_INTERACTIVE_GIT)
    environment["GIT_SSH_COMMAND"] = ssh_command
    environment["GIT_ALLOW_PROTOCOL"] = ":".join(ALLOWED_PROTOCOLS)
    return [git_path] + hardening + arguments, environment


def tree_status(repo_path: str, git_path: str) -> Optional[TreeStatus]:
    """(branch, (behind, ahead, note), (dirty paths, days since the newest, submodules)) from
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
    updates nothing, so those entries are counted apart. `-z` so a path is never C-quoted.

    The age is the heuristic that keeps work in progress from reading as rot, measured from the
    dirty paths themselves rather than the repo directory, which build output and `.git` churn
    would keep fresh. Decision *Recent uncommitted work is not rot*.
    """
    code, stdout, _ = git(
        repo_path,
        [
            "status",
            "--porcelain=v2",
            "--branch",
            "--untracked-files=normal",
            "-z",
        ],
        git_path,
    )
    if code != 0:
        return None
    headers: Dict[str, str] = {}
    dirty: List[str] = []
    submodule_content = 0
    entries = iter(stdout.split("\0"))
    for entry in entries:
        kind = entry[:1]
        if entry.startswith("# "):
            name, _, value = entry[2:].partition(" ")
            headers[name] = value
        elif kind == "?":
            dirty.append(entry[2:])
        elif kind in STATUS_PATH_FIELD:
            fields = entry.split(" ", STATUS_PATH_FIELD[kind])
            if kind == "2":
                # `-z` gives a rename's original path a record of its own; the destination,
                # what exists on disk, is the one in this entry.
                next(entries, "")
            if len(fields) <= STATUS_PATH_FIELD[kind]:
                continue
            submodule = fields[2]
            if (
                kind != "u"
                and submodule.startswith(SUBMODULE_FIELD_PREFIX)
                and submodule[1:2] != SUBMODULE_COMMIT_CHANGED
            ):
                submodule_content += 1
                continue
            dirty.append(fields[STATUS_PATH_FIELD[kind]])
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
        return branch, divergence, (len(dirty), -1, submodule_content)
    age = max(0, int((time.time() - newest) // SECONDS_PER_DAY))
    return branch, divergence, (len(dirty), age, submodule_content)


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


def tracked_remote_url(
    repo_path: str, git_path: str, branch: str, local_config: Dict[str, str]
) -> str:
    """The URL of the remote this branch pushes to, or origin's, or "".

    The branch's own remote rather than always `origin`, because a fork inverts the question
    this is asked for: `origin` on a fork *is* writable while the upstream project is not, and
    judging the project instead of the remote would call a repo you push to every day somebody
    else's.
    """
    remote = (local_config.get("branch.{}.remote".format(branch), "") if branch else "").strip()
    code, stdout, _ = git(repo_path, ["remote", "get-url", remote or "origin"], git_path)
    return stdout.strip() if code == 0 else ""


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


def submodule_git_dirs(repo_path: str) -> List[str]:
    """Every submodule's git dir under this checkout's `.git/modules`, nested ones included.

    A submodule's name may contain slashes, so its git dir can sit several directories down;
    each is recognized by its own `HEAD` and `objects`, and only its `modules` is walked on
    from there, so no object directory is ever listed.
    """
    found: List[str] = []
    for directory, subdirectories, _ in os.walk(os.path.join(repo_path, ".git", "modules")):
        if os.path.isfile(os.path.join(directory, "HEAD")) and os.path.isdir(
            os.path.join(directory, "objects")
        ):
            found.append(directory)
            subdirectories[:] = [name for name in subdirectories if name == "modules"]
    return sorted(found)


def submodule_local_work(repo_path: str, git_path: str) -> Optional[bool]:
    """Whether removing this checkout's submodule history would lose anything only here.

    Two reads, both local. The parent's porcelain v2 status says whether any initialized
    submodule has modified or untracked content (`tree_status`), which `submodule deinit
    --force` deletes. Then each submodule git dir is asked for commits that no remote-tracking
    ref reaches, from every ref and every reflog entry: a local branch, a tag, a stash, a
    detached commit or one reset away, all of which removing `.git/modules` deletes. That is
    deliberately wider than "unpushed": an upstream tag off every branch, or an upstream tip
    since force-pushed, also counts, and a false *yes* only withholds a command. None when any
    read fails, which is not the same as nothing found.
    """
    status = tree_status(repo_path, git_path)
    if status is None:
        return None
    if status[2][2] > 0:
        return True
    for git_dir in submodule_git_dirs(repo_path):
        code, stdout, _ = git(
            git_dir,
            [
                "--git-dir=" + git_dir,
                "rev-list",
                "--count",
                "--all",
                "--reflog",
                "--not",
                "--remotes",
            ],
            git_path,
        )
        if code != 0 or not stdout.strip().isdigit():
            return None
        if int(stdout.strip()) > 0:
            return True
    return False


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
    )
    # The light's GitHub question too, so a re-check classifies a fork the way the light did; a
    # re-check that could not ask leaves the fork's lag unmeasured, which `repo_standing` keeps.
    annotate_forks([record], config, git_path)
    return record
