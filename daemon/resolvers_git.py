"""Every resolver the git light feeds, and the helpers only they use.

The seam this sits on: `resolutions.py` had grown to contain seventeen resolvers, the report they
are assembled into, the re-check machinery and the publishing, and the four had nothing to say
to each other. This is the largest coherent group - repos, duplicate checkouts, reference
clones, and the two pin audits that ride on the same light - with the constants and helpers
that exist solely to serve them.

Imports run one way: this module knows the model it builds and the artifacts it reads, and
knows nothing about the report it ends up in or the window that renders it.
"""

import json
import os
import re
import shlex
import sqlite3
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple, cast

import artifacts
import build_caches
import checks_git
import dependencies
import dtcommon
import dtconfig
import github_forks
import hook_tool_rows
import pin_reports
import toolchain_scope
from resolution_model import (
    AUTOPKG_REPO_KEYS,
    TIER_NEEDS_WORK,
    TIER_PER_ITEM,
    Resolution,
    ResolutionItem,
    autopkg_repo_names,
    item,
    make_resolution,
    read_autopkg_preferences,
    recount_title,
    shell_argument,
    shell_command,
    still_on_disk,
)

PRECOMMIT_CACHE_DB = "~/.cache/pre-commit/db.db"


GIT_RECORDS_FILENAME = "git-repos.json"


# The git light runs on a 180-minute agent, so a record older than that has almost certainly been
# overtaken by something. Anything derived from it says so rather than presenting it as current.
GIT_RECORDS_FRESH_HOURS = 3.0


# Ordered by how safely a human can act, easiest first. Only `unpushed_commits` risks losing
# work if ignored, so it leads despite being the smallest group.
GIT_CLASS_ORDER: Tuple[Tuple[str, Dict[str, str]], ...] = (
    (
        "unpushed_commits",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.unpushed-commits",
            "detail": "On a topic branch with local commits ahead of upstream. The only class "
            "here where doing nothing can lose work, so it leads:",
            "command": "git -C <repo> push -u origin HEAD",
            "note": "Push first. Only then is switching branches safe.",
        },
    ),
    (
        "unmeasured_topic_branch",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.unmeasured-topic-branch",
            "detail": "Off the remote's default branch with no upstream, and no "
            "`origin/<default>` ref to compare against either — so whether this branch has "
            "commits nobody else has could not be established. Unknown, not zero: the row below "
            "deliberately does not offer to switch away, because nothing here measured that it "
            "would be safe. `git -C <repo> remote -v` says whether there is a remote at all, "
            "and the command below both answers the question and puts the work somewhere other "
            "than this disk:",
            "command": "git -C <repo> push -u origin HEAD",
            "note": "Reaches the network and uses whatever credentials git is configured with. "
            "Once the branch has an upstream, later runs measure it rather than guessing, and "
            "the repo moves to a class that can promise something. A repo with no remote at "
            "all is a decision nobody has made yet, not a thing to push.",
        },
    ),
    (
        "pushed_topic_branch",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.pushed-topic-branch",
            "detail": "Nothing unpushed — measured, either against an upstream or against "
            "`origin/<default>` — so the checkout is a bookmark rather than a risk. Two "
            "different situations land here and only one is a topic branch. A "
            "branch with its own commits on the remote is work you may want to merge before "
            "leaving. A local branch sitting at the same commit as the default has nothing at "
            "all: often a `main` created against a repo whose default is still `master`, with no "
            "upstream and no counterpart on the remote, in which case switching loses precisely "
            "nothing. The per-repo command names the branch the remote actually points at:",
            # `switch -` goes to whatever branch was checked out *before*, which is arbitrary
            # and often another topic branch. <default> is substituted per repo from the branch
            # the remote actually points at.
            "command": "git -C <repo> switch <default>",
            "note": "No commits are lost either way, and a row marked uncommitted has changes "
            "that `switch` brings along — look at those before switching, since `switch` refuses "
            "outright if they would conflict. The command used to be `git switch -`, which "
            "goes to whichever branch happened to be checked out before — arbitrary, and in a "
            "repo with several topic branches frequently still off default. Park one left on its "
            "branch on purpose by unticking Check in Settings → Repositories rather than "
            "switching.",
        },
    ),
    (
        "behind_upstream",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.behind-upstream",
            "detail": "Clean tree, right branch, just stale — the cheapest class to close. Each "
            "item says why the checkout exists, which chose its command:",
            # Per repo, `checkout_purpose` decides: a fork GitHub measured behind its parent gets
            # `gh repo sync` before the pull; a repo with no known purpose is filed in
            # BEHIND_PURPOSE_UNKNOWN's row instead, which has no command.
            "command": "git -C <repo> pull --ff-only",
            "note": "--ff-only refuses to create a merge commit, so it fails loudly rather "
            "than inventing history. A repo you only read or commit to is pulled. A fork that "
            "GitHub measured behind its parent, and would sync, is synced on GitHub first with "
            "`gh repo sync`, which signs in as you, and then pulled.",
        },
    ),
    (
        "fork_behind_project",
        {
            "walkthrough": "fork-sync",
            "key": "git-repos.fork-behind-project",
            "detail": "Level with the remote each branch tracks, and behind the project that "
            "remote was forked from - measured either by the remote named in GitProjectRemotes, "
            "asked for its default branch and compared with the local default branch, or by "
            "GitHub, which compared the fork with its parent while the local default branch "
            "sits at the fork's tip (GitAskForkParent). The fork has not taken the project's "
            "newer commits, which its own remote cannot say. Advisory unless the checkout is one "
            "something runs from (GitExecutedRepos):",
            # Per row, `<project_remote>` is the remote that was asked. The pull names its
            # HEAD, `checks_git.PROJECT_REF`, because that is the tip it was compared with: the
            # local default branch's name is the fork's, and a project whose default is named
            # otherwise (munki: `master` here, `main` there) has no such ref to pull. A row
            # GitHub can sync has `gh repo sync` instead; see `fork_syncable`.
            "command": "git -C <repo> pull --ff-only <project_remote> HEAD",
            "note": "--ff-only refuses rather than inventing a merge: a fork with commits of "
            "its own stops here, and folding those in is a rebase or a merge somebody chooses. "
            "Where GitHub measured the fork, the row's command is `gh repo sync <fork>` and then "
            "a fast-forward pull: GitHub brings the fork level with its parent, the pull brings "
            "this checkout level with the fork, and no project remote is needed. `gh repo sync` "
            "signs in as you, so it spends your GitHub credentials; it is offered only when the "
            "fork has no commits of its own on its default branch and the two default branches "
            "share a name, because otherwise GitHub refuses it. Pulling from the project remote "
            "instead leaves the fork behind until you push. Pushing to origin afterwards brings "
            "the fork itself level, so the next run finds both remotes agreeing.",
        },
    ),
    (
        "upstream_unknown",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.upstream-unknown",
            "detail": "Nothing measured here is wrong, and nothing measured says these are "
            "current either: the remote was not asked - or, for a fork level with its own "
            "remote, the project it was forked from - so whether upstream has moved is "
            "unknown, which is not the same as level. None of them fails the light or passes "
            "it. Each row says why it was not asked:",
            # Per row, `<remote>` and `<ref>` are the exact question the light would have
            # asked. A row the pre-flight refused gets the config that caused it instead.
            "command": "git -C <repo> ls-remote -- <remote> <ref>",
            "note": "Running ls-remote yourself shows the answer or the failure the light got. "
            "A repo refused for its config is shown with `git config` rather than ls-remote, "
            "because asking from a shell would run, without this tool's protocol allowlist, "
            "exactly the helper or transport that was refused. GitAskUpstream turns asking "
            "back on for scheduled runs; re-checking one repo from this window asks it even "
            "with the preference off, unless GitUpstreamSkipRepos names it. Adding a repo to "
            "that list, from the command line, stops asking it and keeps it out of this row.",
        },
    ),
    (
        "autopkg_recipe_repo",
        {
            "walkthrough": "refresh-recipe-repos",
            "key": "git-repos.autopkg-recipe-repo",
            "detail": "These are managed by `autopkg repo-update`, not by hand, so drift means "
            "either the tool has not run or something edited a checkout in place:",
            # Rewritten per run by autopkg_repo_argument: `all` walks every installed
            # repo, which on a machine with dozens is a long wait to fix the one that
            # drifted.
            "command": "autopkg repo-update <repo>",
            "note": "If drift survives repo-update, a local edit is the cause — check `git "
            "-C <repo> status` before discarding anything.",
        },
    ),
    (
        "dirty_tree",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.dirty-tree",
            "detail": "The one class no command can judge: the changes might be a day's work "
            "or a stray formatter run. Nothing here is offered as an action:",
            "command": "git -C <repo> status --short",
            "note": "Read each one. A repo left dormant on purpose is parked by unticking Check "
            "in Settings → Repositories; there is deliberately no bulk fix.",
        },
    ),
    (
        "other",
        {
            "walkthrough": "git-default-branch",
            "key": "git-repos.other",
            # Each repo is followed by its own cause (`other_cause`), since the four do not share
            # a remedy and the record says which one it was.
            "detail": "Detached HEAD, no upstream, a failed fetch, or a git status that failed. "
            "Each repo, with its cause:",
            "command": "git -C <repo> status",
            "note": "Per-repo judgment; these do not share a remedy.",
        },
    ),
)


# Classes that are known and deliberately draw no row. `clean` is the verified row's, and
# `upstream_declined` is a repo `GitUpstreamSkipRepos` names with nothing local to
# report: an "upstream unknown" row for it would alert the operator about their own choice.
GIT_CLASSES_QUIET: Tuple[str, ...] = (checks_git.CLASS_CLEAN, checks_git.CLASS_UPSTREAM_DECLINED)


# Why a checkout exists, as far as its record measured it. It decides the one command a repo
# behind upstream is handed: a pull for one you read or commit to, `gh repo sync` and a pull for a
# fork GitHub would sync. A reproducible duplicate of a recipe repo never gets here, because its
# own row takes precedence and hands over the removal. Unknown is its own answer, never a pull.
PURPOSE_FORK = "fork"
PURPOSE_YOURS = "yours"
PURPOSE_READ = "read"
PURPOSE_UNKNOWN = ""

# The row for repos behind upstream whose purpose is unknown: the behind_upstream class split by
# what its records measured, with no command, so no item inherits the row's pull.
BEHIND_PURPOSE_UNKNOWN: Dict[str, str] = {
    "walkthrough": "git-default-branch",
    "key": "git-repos.behind-purpose-unknown",
    "detail": "Clean tree, right branch, behind the remote it tracks. Nothing measured says "
    "whether you read it, commit to it or contribute through it as a fork, and each of those "
    "takes a different command, so none is chosen. Each item says what is missing:",
    "command": "",
    "note": "Set user.email in git so your commits here can be found, or name the remote in "
    "GitOwnRemotes, and the next Git run chooses the command. The walkthrough lists the "
    "command for each kind of checkout.",
}


def checkout_purpose(repo: Dict[str, Any]) -> str:
    """Why `repo` is checked out: a fork, yours, one you only read, or unknown.

    A fork first, because a fork you never committed to is still the copy you contribute
    through: GitHub answered that it is one, or a project remote (`GitProjectRemotes`) is set.
    Then yours, by a remote in `GitOwnRemotes` or a commit of yours within
    `GitOwnCommitStaleDays`; then read, with no such commit. `own_work_cold` is None without an
    identity to find commits by, and absent from a record written before it existed: both are
    unknown, because no identity is not evidence the repo is somebody else's.
    """
    if repo.get("fork_state") == github_forks.STATE_ASKED or repo.get("project_remote"):
        return PURPOSE_FORK
    if repo.get("own_remote"):
        return PURPOSE_YOURS
    cold = repo.get("own_work_cold")
    if cold is True:
        return PURPOSE_READ
    if cold is False:
        return PURPOSE_YOURS
    return PURPOSE_UNKNOWN


def purpose_phrase(repo: Dict[str, Any]) -> str:
    """The item text that says why the checkout exists, or why that is unknown."""
    purpose = checkout_purpose(repo)
    age = repo.get("own_commit_age_days")
    if purpose == PURPOSE_FORK:
        if repo.get("fork_parent"):
            return "a fork of {}".format(repo.get("fork_parent"))
        return "a fork, with project remote {}".format(repo.get("project_remote", ""))
    if purpose == PURPOSE_YOURS:
        if repo.get("own_remote"):
            return "yours: its remote is in GitOwnRemotes"
        return "yours: you committed here {}".format("today" if age == 0 else "{}d ago".format(age))
    if purpose == PURPOSE_READ:
        if age == checks_git.NEVER_COMMITTED:
            return "you only read it: no commit of yours"
        return "you only read it: no commit of yours in {}d".format(age)
    if "own_work_cold" not in repo:
        return "why it is checked out is unknown: recorded before the Git light asked"
    return (
        "why it is checked out is unknown: your commits here could not be looked up, and its "
        "remote is not in GitOwnRemotes"
    )


def sync_then_pull(repo: Dict[str, Any]) -> bool:
    """Whether a fork behind its own remote is handed `gh repo sync` before the pull: GitHub
    measured the fork behind its parent, and nothing it measured says GitHub would refuse."""
    return (
        checkout_purpose(repo) == PURPOSE_FORK
        and repo.get("fork_state") == github_forks.STATE_ASKED
        and int(repo.get("fork_behind") or 0) > 0
        and bool(repo.get("fork_repo"))
        and not fork_sync_blocker(repo)
    )


def by_purpose(
    state: str, spec: Dict[str, str], repos: List[Dict[str, Any]]
) -> List[Tuple[str, Dict[str, str], List[Dict[str, Any]]]]:
    """`repos` of one class as rows: behind_upstream split into a known purpose and an unknown
    one, so an unknown repo is never handed the row's pull; every other class unchanged."""
    if state != checks_git.CLASS_BEHIND:
        return [(state, spec, repos)]
    known = [repo for repo in repos if checkout_purpose(repo) != PURPOSE_UNKNOWN]
    unknown = [repo for repo in repos if checkout_purpose(repo) == PURPOSE_UNKNOWN]
    return [
        (state, part_spec, part)
        for part_spec, part in ((spec, known), (BEHIND_PURPOSE_UNKNOWN, unknown))
        if part
    ]


def git_records_age_note(payload: Dict[str, Any]) -> str:
    """A suffix naming how old the evidence is, or "" while it is still fresh.

    Everything derived from git-repos.json describes the light's *last run*, not the disk, and the
    gap between those matters as soon as anybody acts on it: six duplicate checkouts were removed
    and kept being reported for the rest of the session, because nothing here knew the record had
    been overtaken. `pin_reports` already treats report age as a first-class field for exactly
    this reason - "a missing report means nobody ran the audit, which is a different statement
    from your pins are stale" - and this is the same failure one artifact over.
    """
    age_hours = pin_reports.report_age_hours(str(payload.get("generated_utc", "")))
    if age_hours < 0:
        return " Evidence has no timestamp, so its age is unknown."
    if age_hours <= GIT_RECORDS_FRESH_HOURS:
        return ""
    return (
        " Evidence is {:.1f}h old and describes the git light's last run, not the disk; "
        "re-run it before acting.".format(age_hours)
    )


# A Re-check's own submodule walks, by checkout path, beside git-repos.json rather than in it:
# rewriting git-repos.json would move the fingerprint every git-repos clearance is held against.
SUBMODULE_WALKS_FILENAME = "submodule-walks.json"
SUBMODULE_WALKS_SCHEMA = 1
# How long before a Git light's `checked_utc`, plus its duration, a walk may have started and
# still be that run's: the light stamps its verdict after every repo is inspected.
LIGHT_RUN_SLACK_SECONDS = 600.0
# What a shallow item says when it hands over no command because no recent walk stands behind it.
UNWALKED_REASON = "submodules not read since the Git light ran"
# The seconds one Re-check spends walking, every checkout it walks together: the app stops a
# Re-check at 60 (`RecheckOutcome.ceiling`), and the report still has to be built and printed
# after the walks. A walk the budget stops names that and withholds its command.
RECHECK_WALK_SECONDS = 40.0
# How far ahead of this computer's clock a stored stamp may be and still be read: a stamp
# further ahead was not written by a walk that has happened, so no age can be told from it.
STAMP_SKEW_SECONDS = 60.0


def resolve_reference_clones(
    status_path: str,
    config: Optional[Dict[str, Any]] = None,
    live: bool = False,
    live_path: str = "",
    walk_budget: Optional[checks_git.WalkBudget] = None,
) -> List[Resolution]:
    """Full clones of somebody else's project, where the use for them is reading.

    `live` is the reference-clones Re-check's: it walks an already-shallow checkout's
    submodules again (`checks_git.submodule_local_work`) instead of reading a stored walk, only
    the checkout at `live_path` when one was asked about, and records each walk in
    `SUBMODULE_WALKS_FILENAME` under the state lock (`record_live_walks`), so the next report
    build, from any light, reads it instead of the light's older one. Otherwise the newest stored
    walk, the light's or a Re-check's, is read, and `stored_walk_withheld` decides whether it
    is still recent enough to hand a command over.

    Never blocking and never automated. Nothing here is drift: the checkout is doing its job,
    it simply contains history and vendored submodules that the job does not need. What
    makes it worth saying is the ratio - on the machine this was written against, osquery has
    7836MB of packs of which 27MB is its own history, to support about 13MB of source somebody
    reads.

    Two conditions decided this repo is reference material and both are local: no commit of
    yours for `own_commit_stale_days`, and a remote that is not in `own_remotes`. Neither
    establishes push access, which is not knowable offline - so the row says what it measured
    and offers a suggestion rather than asserting a permission.

    Pack sizes and submodule history are re-measured here rather than read from the record, by
    the same either-arm rule the light classifies with, so a re-check after a migration answers
    from disk instead of repeating what the light last saw. A repo parked since the light ran
    is dropped here: this category re-checks live, so no narrowing step would drop it later.
    """
    if "git" in dtconfig.lights_off(config or {}):
        # No rows are published for a light that is off, so nothing here is worth a git launch.
        return []
    candidates, _ = reference_clone_candidates(status_path, config or {})
    if not candidates:
        return []
    git_path = dependencies.resolve_path("git", config or {})
    rechecked = read_live_walks(status_path)
    git_light = git_light_run(status_path)
    walked: Dict[str, Dict[str, Any]] = {}
    # One budget for every walk this Re-check makes, so the walks together end before the app's
    # ceiling, rather than each spending its own `SUBMODULE_WALK_SECONDS`. A Re-check that
    # measures again after a collision passes `walk_budget` in, so its retry spends what its
    # first attempt left rather than a second `RECHECK_WALK_SECONDS`.
    budget = (walk_budget or checks_git.WalkBudget(seconds=RECHECK_WALK_SECONDS)) if live else None
    for repo in candidates:
        # Already shallow, so listed only for its submodule history. Whether removing that
        # history would lose anything is a walk: the Git light's, from the record, or a
        # Re-check's, from SUBMODULE_WALKS_FILENAME, whichever is newer. Only this category's
        # Re-check walks again, since a walk is hundreds of git launches and a report is built
        # on every light run and re-check.
        if not repo.get("shallow"):
            continue
        path = str(repo.get("path", ""))
        if live and (not live_path or path == live_path):
            stamp = dtcommon.utc_stamp()
            repo["submodule_local_work"] = checks_git.submodule_local_work(path, git_path, budget)
            repo["submodule_walked_utc"] = stamp
            # A walk the budget cut short withholds this report's command, and is recorded only
            # when it found work: recorded, a walk that found nothing but its stop would outrank
            # the light's complete walk at every later report build, and not recorded, one that
            # found work would leave the light's older clean walk handing the command over.
            found = repo["submodule_local_work"]
            if budget is None or not budget.spent or (found and checks_git.holds_known_work(found)):
                walked[path] = {
                    "walked_utc": stamp,
                    "submodule_local_work": repo["submodule_local_work"],
                }
            continue
        reason = newest_stored_walk(repo, rechecked.get(path), git_light)
        if reason:
            repo["submodule_local_work_withheld"] = reason
    if walked:
        record_live_walks(status_path, walked)
    any_shallow = any(repo.get("shallow") for repo in candidates)
    biggest = max(int(repo.get("pack_bytes", 0)) for repo in candidates)
    with_submodules = any(repo.get("submodule_history") for repo in candidates)
    return [
        make_resolution(
            category="reference-clones",
            tier=TIER_NEEDS_WORK,
            blocks_light=False,
            key="reference-clones.larger-than-needed",
            detail=(
                "A clone of a project you read rather than commit to{}. Nothing is wrong "
                "with it and no light fails over it - the "
                "question is only whether the disk is worth it. Largest here is {}MB of pack "
                "files. A shallow clone without submodules keeps every line somebody reads and "
                "drops the rest; what it gives up is history depth and the ability to build, "
                "so it is the wrong move for a repo you compile.".format(
                    ", with its submodule history on disk" if with_submodules else "",
                    biggest // (1024 * 1024),
                )
            ),
            count=len(candidates),
            command="",
            command_note=(
                "Each row clones a shallow copy *beside* the original rather than touching it, "
                "so nothing is lost if the answer turns out to be no: compare the two, then "
                "swap and delete at your leisure. The in-place alternative is `git -C <repo> "
                "submodule deinit --all -f` followed by removing `.git/modules`, in that order "
                "and with one caveat - deinit discards whatever is inside those submodules, "
                "including modified content you did not put there deliberately. Do not do "
                "either to a repo you build: the submodules are its dependencies. "
                "`--filter=blob:none` is the option people reach for here and it is the wrong "
                "one for reading, because it fetches file contents lazily and turns every read "
                "into a network call.{}".format(SHALLOW_SUBMODULE_NOTE if any_shallow else "")
            ),
            items=[
                item(
                    "{} — {}MB of packs, {}{}{}".format(
                        repo.get("name"),
                        int(repo.get("pack_bytes", 0)) // (1024 * 1024),
                        shallow_item_note(repo),
                        "no commit of yours"
                        if int(repo.get("own_commit_age_days", -1) or -1) < 0
                        else "your last commit {}d ago".format(repo.get("own_commit_age_days")),
                        credential_item_note(repo),
                    ),
                    str(repo.get("path", "")),
                    reference_clone_command(repo),
                )
                for repo in sorted(candidates, key=lambda entry: -int(entry.get("pack_bytes", 0)))
            ],
        )
    ]


def newest_stored_walk(
    repo: Dict[str, Any], rechecked: Optional[Dict[str, Any]], git_light: Tuple[float, float]
) -> str:
    """Put the newest stored walk on `repo` and return why it hands over no command, or "".

    A Re-check's walk replaces the record's when it started no earlier. Then the walk withholds
    when there is none, when it started more than `GIT_RECORDS_FRESH_HOURS` ago, or, for the
    light's own walk, when the Git light ran again since without walking: a run that failed, or
    one whose verdict was carried, leaves the record of an earlier run, and git-repos.json says
    nothing about that.
    """
    record_stamp = str(repo.get("submodule_walked_utc", ""))
    record_at = dtcommon.parse_utc_stamp(record_stamp)
    record_age = dtcommon.age_seconds(record_stamp)
    from_record = "submodule_local_work" in repo and record_at is not None
    if isinstance(rechecked, dict) and "submodule_local_work" in rechecked:
        recheck_stamp = str(rechecked.get("walked_utc", ""))
        recheck_at = dtcommon.parse_utc_stamp(recheck_stamp)
        recheck_age = dtcommon.age_seconds(recheck_stamp)
        # At or after the light's: stamps have second precision, and a Re-check in the same
        # second as the light's walk read the disk later. A stamp in the future is not a walk
        # that happened, so it never outranks the record.
        newer = recheck_at is not None and (
            not from_record or record_at is None or recheck_at >= record_at
        )
        if newer and recheck_age is not None and recheck_age >= -STAMP_SKEW_SECONDS:
            repo["submodule_local_work"] = rechecked["submodule_local_work"]
            repo["submodule_walked_utc"] = recheck_stamp
            return walk_age_reason(recheck_age)
    if not from_record or record_age is None or record_age < -STAMP_SKEW_SECONDS:
        return UNWALKED_REASON
    light_age, light_duration = git_light
    if light_age >= 0 and record_age > light_age + light_duration + LIGHT_RUN_SLACK_SECONDS:
        return "the Git light ran since without reading its submodules"
    return walk_age_reason(record_age)


def walk_age_reason(age_seconds: float) -> str:
    """Why a walk `age_seconds` old hands over no command, "" while it is recent enough."""
    if age_seconds <= GIT_RECORDS_FRESH_HOURS * 3600:
        return ""
    return "submodules last read {:.1f}h ago, so press Re-check This before acting".format(
        age_seconds / 3600
    )


def git_light_run(status_path: str) -> Tuple[float, float]:
    """(seconds since the Git light's verdict in status.json was stamped, its duration), or
    (-1.0, 0.0) when status.json or the light does not read."""
    try:
        with open(status_path) as handle:
            status = json.load(handle)
    except (OSError, ValueError):
        return -1.0, 0.0
    lights = status.get("lights") if isinstance(status, dict) else None
    for light in lights if isinstance(lights, list) else []:
        if isinstance(light, dict) and light.get("key") == "git":
            age = dtcommon.age_seconds(str(light.get("checked_utc", "")))
            duration = light.get("duration_seconds")
            return (
                -1.0 if age is None else age,
                float(duration) if isinstance(duration, (int, float)) else 0.0,
            )
    return -1.0, 0.0


def read_live_walks(status_path: str) -> Dict[str, Dict[str, Any]]:
    """SUBMODULE_WALKS_FILENAME's walks by path; {} when it does not read."""
    payload, _ = artifacts.load(
        os.path.join(os.path.dirname(status_path), SUBMODULE_WALKS_FILENAME),
        SUBMODULE_WALKS_SCHEMA,
    )
    walks = payload.get("walks")
    return walks if isinstance(walks, dict) else {}


def record_live_walks(status_path: str, walked: Dict[str, Dict[str, Any]]) -> None:
    """Add a Re-check's walks to SUBMODULE_WALKS_FILENAME, read-modify-write under the state
    lock, dropping any clean walk too old to hand a command over and any walk of a checkout
    deleted from a folder still there (`checkout_deleted`) that git-repos.json no longer
    lists, and keeping every other veto.
    Best effort: a walk not recorded
    only means the next report build reads an older one, which its age then withholds.

    Two Re-checks can finish out of order, so a walk replaces the stored one only when it
    started later (`newer_walk`), and the older, clean one finishing last never erases a veto."""
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            dtcommon.log("reference clones: walk not recorded: " + lock_error)
            return
        # A dict comprehension: every walk still worth keeping. A clean one goes with age, since
        # it could hand a command over only while recent; a veto stays until a later walk of
        # its own checkout replaces it, since the Repositories tab and the duplicate row read
        # it against git-repos.json's walk, which may be older still.
        # The light's records: a checkout git-repos.json still lists keeps its veto, since the
        # tab reads that record's command until the next light run drops it.
        recorded = {
            str(repo.get("path", ""))
            for repo in read_git_records(
                os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME)
            ).get("repos", [])
            if isinstance(repo, dict)
        }
        walks = {
            path: walk
            for path, walk in read_live_walks(status_path).items()
            if isinstance(walk, dict)
            and (walk_still_readable(walk) or walk.get("submodule_local_work") != [])
            and (path in recorded or not checkout_deleted(path))
        }
        for path, walk in walked.items():
            if newer_walk(walk, walks.get(path)):
                walks[path] = walk
        error = artifacts.publish(
            os.path.join(os.path.dirname(status_path), SUBMODULE_WALKS_FILENAME),
            SUBMODULE_WALKS_SCHEMA,
            {"walks": walks},
        )
        if error:
            dtcommon.log("reference clones: walk not recorded: " + error)


def checkout_deleted(path: str) -> bool:
    """Whether a walked checkout is gone from a folder that is still there: its veto then
    guards nothing and no later walk of it will ever replace it. Gone only when `os.lstat`
    says it is not there (`FileNotFoundError`, `NotADirectoryError`): any other error, such as
    EACCES or a privacy permission taken away, says nothing about whether it will be back. A
    checkout whose parent is gone too may be on a volume not mounted now, and its veto stays
    for when it is back."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return os.path.isdir(os.path.dirname(path))
    except OSError:
        return False
    return False


def read_git_records(path: str) -> Dict[str, Any]:
    """git-repos.json at `path`, {} when it does not read or is of another schema than
    `checks_git.GIT_RECORDS_SCHEMA`: a schema 1 record's `local_work` and `removal_command` were
    measured before every submodule, retired git dir and worktree was read, so nothing composes
    a command from one."""
    payload, _ = artifacts.load(path, checks_git.GIT_RECORDS_SCHEMA)
    return payload


def newer_walk(walk: Dict[str, Any], stored: Optional[Dict[str, Any]]) -> bool:
    """Whether `walk` replaces `stored`: it started later, or at the same second and is anything
    but clean (`[]`): found work, or read nothing (None), since a stamp has one-second
    resolution and the walk that withholds is the safe one to keep."""
    if stored is None:
        return True
    started = dtcommon.parse_utc_stamp(str(walk.get("walked_utc", "")))
    before = dtcommon.parse_utc_stamp(str(stored.get("walked_utc", "")))
    if started is None or before is None:
        return before is None
    if started != before:
        return started > before
    return walk.get("submodule_local_work") != []


def vetoed_by_recheck(
    repo: Mapping[str, Any], walk: Optional[Mapping[str, Any]], generated_utc: str
) -> bool:
    """Whether a stored Re-check walk of `repo` found work or read nothing, and started no
    earlier than the record's own walk (`submodule_walked_utc`, else git-repos.json's
    `generated_utc`): `rm -rf` or a move to the Trash would take what it found. A stamp that
    does not parse on either side vetoes. The Repositories tab reads the same rule
    (`SubmoduleWalkVeto`)."""
    if not isinstance(walk, Mapping) or walk.get("submodule_local_work") == []:
        return False
    started = dtcommon.parse_utc_stamp(str(walk.get("walked_utc", "")))
    light = dtcommon.parse_utc_stamp(str(repo.get("submodule_walked_utc") or generated_utc))
    return started is None or light is None or started >= light


def walk_still_readable(walk: Dict[str, Any]) -> bool:
    """Whether a stored Re-check walk is worth keeping: its stamp parses, is not ahead of this
    computer's clock by more than `STAMP_SKEW_SECONDS`, and is no older than
    `GIT_RECORDS_FRESH_HOURS`. Any other walk could never hand a command over."""
    age = dtcommon.age_seconds(str(walk.get("walked_utc", "")))
    return age is not None and -STAMP_SKEW_SECONDS <= age <= GIT_RECORDS_FRESH_HOURS * 3600


def reference_clone_candidates(
    status_path: str, config: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """(records still reference clones on disk now, paths of those parked by GitIgnoreRepos)."""
    # Through `artifacts.load`, so a record of another schema, whose walks and URLs an older
    # build wrote, lists nothing rather than composing a command from them.
    payload = read_git_records(os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME))
    if not payload:
        return [], []
    is_parked = checks_git.parked_matcher(config.get("git", {}).get("ignore_repos", []))
    floor_bytes = int(dtconfig.setting(config, "git", "reference_clone_floor_mb")) * 1024 * 1024
    candidates: List[Dict[str, Any]] = []
    parked: List[str] = []
    for repo in payload.get("repos", []):
        if not isinstance(repo, dict) or not repo.get("reference_clone"):
            continue
        if not still_on_disk(repo):
            continue
        path = str(repo.get("path", ""))
        if is_parked(path):
            parked.append(path)
            continue
        # Live measurement: the row is about size, so it has to be the size now.
        measured = checks_git.pack_bytes(path)
        submodule_history = checks_git.submodule_history_present(path)
        shallow = checks_git.shallow_checkout(path)
        # `inspect_repo`'s rule exactly, through the one predicate both call: submodule history
        # at any size, 0 included, since its objects can be loose; or packs over the floor; and
        # never a shallow checkout with no submodule history, which has nothing left to drop.
        # `pack_bytes` has no unreadable answer apart from 0, and a checkout gone from disk was
        # dropped above.
        if not checks_git.larger_than_needed(measured, floor_bytes, submodule_history, shallow):
            continue
        candidates.append(
            dict(repo, pack_bytes=measured, submodule_history=submodule_history, shallow=shallow)
        )
    return candidates, parked


# Said once in the row's note when any listed checkout is already shallow.
SHALLOW_SUBMODULE_NOTE = (
    " A checkout that is already shallow is listed only for its submodule history, so its "
    "command works in place instead of cloning again: `submodule deinit --all --force`, then "
    "removing `.git/modules`. Both delete more than history, so every submodule, initialized "
    "or not and nested ones included, is read on its own first. The command is handed over "
    "only when none has modified content, untracked or ignored files, a checked-out commit "
    "other than the recorded one, a staged or unmerged pointer, or a commit out of every "
    "remote-tracking ref's reach, counting branches, tags, stashes and reflogs; when no "
    "folder of one that is not initialized has files in it; when every git dir is under "
    "`.git/modules`; and when every read succeeded. Otherwise the row names each submodule "
    "and what it holds, and has no command, since removing that history is the only thing "
    "that would clear it."
)


def shallow_item_note(repo: Dict[str, Any]) -> str:
    """What an already-shallow checkout's item adds after its size, ending in ", "."""
    if not repo.get("shallow"):
        return ""
    local_work = repo.get("submodule_local_work")
    withheld = repo.get("submodule_local_work_withheld")
    if withheld:
        return "already shallow, {}, no command, ".format(withheld)
    if local_work == []:
        return "already shallow, submodule history only, "
    if local_work:
        return "already shallow, submodules have local work: {}, no command, ".format(
            "; ".join(str(each) for each in local_work)
        )
    return "already shallow, submodule local work could not be read, no command, "


# Said on a full clone's item when its remote's URL had a user name or token in it.
REMOTE_CREDENTIAL_NOTE = (
    ", its remote's URL has a user name, token or query in it, which the command leaves out: "
    "supply it yourself when git asks"
)


# Said on a full clone's item when a clone made elsewhere would not reach its remote's address:
# a rule kept in the checkout, or one of the operator's own matching only the redacted URL.
REMOTE_REWRITE_LOCAL_NOTE = (
    ", its remote's URL is expanded by a url.<base>.insteadOf rule that a clone made elsewhere "
    "would not apply the same way, one kept in this checkout or one of yours that matches the "
    "URL only without its credential, so no command: make your own git config expand both "
    "alike, and the next Git light run hands one over"
)


# Said on a full clone's item whose record does not say whether a rule rewrites its remote,
# which only a record an older build wrote leaves out: no command until the light runs again.
OLDER_RECORD_NOTE = (
    ", its record was written by an older build that did not check its remote's insteadOf "
    "rules, so no command: the next Git light run hands one over"
)


def credential_item_note(repo: Dict[str, Any]) -> str:
    """`REMOTE_CREDENTIAL_NOTE` for a full clone whose remote's URL had a credential in it, by
    the light's record or by the URL itself in a record written before the light redacted it;
    `REMOTE_REWRITE_LOCAL_NOTE` or, for a record with no `remote_rewrite_local` at all,
    `OLDER_RECORD_NOTE` where `reference_clone_command` withholds the clone; "" otherwise. A
    shallow checkout's command clones nothing, so it says nothing."""
    if repo.get("shallow"):
        return ""
    if repo.get("remote_rewrite_local", True):
        return REMOTE_REWRITE_LOCAL_NOTE if "remote_rewrite_local" in repo else OLDER_RECORD_NOTE
    _, in_url = checks_git.redact_remote_url(str(repo.get("remote_url", "")))
    return REMOTE_CREDENTIAL_NOTE if repo.get("remote_credential") or in_url else ""


def reference_clone_command(repo: Dict[str, Any]) -> str:
    """The command for one listed checkout, never run here.

    A full clone gets a shallow clone beside the original, which is the reversible half of the
    suggestion. An already-shallow one has nothing a clone would drop - it is listed only for
    its submodule history - so it gets the in-place removal of that history, and only when
    `checks_git.submodule_local_work` established that nothing there is only on this disk.
    """
    path = str(repo.get("path", ""))
    if repo.get("shallow"):
        # Only on a read that found nothing: None is unread and a list names what is there.
        if (
            not path
            or repo.get("submodule_local_work") != []
            or repo.get("submodule_local_work_withheld")
        ):
            return ""
        return "{} && {}".format(
            # `--work-tree`, as the walk read it: a `core.worktree` naming an enclosing folder
            # made the deinit clear that folder's submodule copy instead.
            shell_command(
                "git -C",
                shell_argument(path),
                "--work-tree=" + shell_argument(path),
                "submodule deinit --all --force",
            ),
            shell_command("rm -rf", shell_argument(os.path.join(path, ".git", "modules"))),
        )
    # A record without `remote_rewrite_local` was written by an older build, which stored the
    # URL an `insteadOf` rule rewrote, with any token the rule put in its path: none is handed
    # over until the next Git light run rewrites the record.
    if repo.get("remote_rewrite_local", True):
        # The URL means something only inside this checkout, and the expanded one may hold a
        # token: neither is handed over.
        return ""
    # Redacted again here, as every reader of a stored URL does.
    url, _ = checks_git.redact_remote_url(str(repo.get("remote_url", "")))
    destination = shallow_destination(path)
    if not url or not destination:
        return ""
    # `--` so a URL starting with `-` is never read as an option.
    return "git clone --depth 1 --single-branch --no-recurse-submodules -- {} {}".format(
        shlex.quote(url), shlex.quote(destination)
    )


# What `shallow_destination` names a shallow clone after; a path ending in it is its stem.
SHALLOW_SUFFIX = ".shallow"
# How many `-<n>` suffixes `shallow_destination` tries before it hands over nothing.
SHALLOW_DESTINATION_TRIES = 100


def shallow_destination(path: str) -> str:
    """A path beside `path` for its shallow clone that nothing occupies: `<stem>.shallow`, then
    `<stem>.shallow-2` and on. The stem drops a `.shallow` the path already ends in, so a
    full clone that was named by an earlier suggestion never gets `.shallow.shallow`; and a
    destination already on disk would make `git clone` refuse, or a later swap overwrite it.
    Empty for an empty path, or when every try is taken.
    """
    if not path:
        return ""
    stem = path.rstrip(os.sep)
    if stem.endswith(SHALLOW_SUFFIX):
        stem = stem[: -len(SHALLOW_SUFFIX)]
    for attempt in range(1, SHALLOW_DESTINATION_TRIES + 1):
        candidate = stem + SHALLOW_SUFFIX + ("" if attempt == 1 else "-{}".format(attempt))
        if not os.path.lexists(candidate):
            return candidate
    return ""


def resolve_duplicate_recipe_repos(
    status_path: str, settled: Optional[Set[str]] = None
) -> List[Resolution]:
    """Recipe repos checked out in a git root that autopkg already has its own copy of.

    Two copies of the same repo is not a disk problem - the seven found here total 25 MB. It is a
    *state* problem twice over. The copy in a git root drifts, gets reported by light 2 forever,
    and is not the copy autopkg actually reads; and every one of the seven turned out to be an
    offender, which is 7 of light 2's 44. Six sit on a pushed topic branch named after the fix
    that was sent upstream - `re-fix_ripgrep`, `cursor_arch_specific` - which is exactly what a
    finished contribution leaves behind.

    A repo living in both places is also a signal rather than only a cost: somebody cared enough
    to fork it, so its recipes are almost certainly in use.

    The split matters more than the count. A clean, fully pushed checkout is reproducible from the
    remote and safe to remove; one with uncommitted changes, a stash or commits on any local
    branch no remote has is not - the record's `local_work`, which the Repositories tab shows
    too - and no amount of "it is a duplicate" changes that. They are reported separately and only
    the first group is ever described as removable.

    This resolver takes precedence over `resolve_git_repos` for the repos it names, so a
    duplicate whose dirty tree fails light 2 is filed here and nowhere else. Which repos count
    is `checks_git.counts_toward_light`, the answer light 2 counts by: a reproducible duplicate's
    problems count nowhere and its row never blocks, and the unpushed-work row blocks exactly when
    one of its repos counts. `repos_need_attention` names this category beside `git-repos`.
    Without that, the light failed for repos the window filed as optional.

    `settled` is what a re-check of this category re-inspected and found no longer having
    work. Those repos are left out of every row, as a recorded clearance leaves them out when
    any light republishes - so the two agree until light 2 runs again and files them afresh.
    """
    payload = read_git_records(os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME))
    if not payload:
        return []
    known = autopkg_repo_names()
    if not known:
        return []
    age_note = git_records_age_note(payload)
    walks = read_live_walks(status_path)

    reproducible: List[Dict[str, Any]] = []
    holds_work: List[Dict[str, Any]] = []
    # Settled by a re-check, and still counted toward whether the row blocks: a republish rebuilt
    # from the light's records raises the flag from every repo the light filed, and a re-check
    # lowering it would leave the two documents disagreeing about the same row.
    settled_work: List[Dict[str, Any]] = []
    for repo in payload.get("repos", []):
        if not isinstance(repo, dict) or str(repo.get("name", "")) not in known:
            continue
        # autopkg's own checkout lives under a com.github.autopkg.* path; that copy is the point.
        if repo.get("is_recipe_repo") or not still_on_disk(repo):
            continue
        # The Repositories tab's verdict, so the two cannot disagree about one checkout: a stash
        # or a commit on another local branch is lost with the copy as surely as a dirty tree,
        # and a record that could not say - or predates the field - is not shown reproducible.
        # The same split light 2 counts by, so a reproducible duplicate's problem fails nothing.
        walk = walks.get(str(repo.get("path", "")))
        vetoed = vetoed_by_recheck(repo, walk, str(payload.get("generated_utc", "")))
        if vetoed and isinstance(walk, Mapping):
            # The record says none; only the walk knows why it is not reproducible, so the row
            # names that rather than "unknown state" (`describe_uncommitted`).
            repo = dict(repo, recheck_found=walk.get("submodule_local_work"))
        if checks_git.reproducible_duplicate(repo, known) and not vetoed:
            reproducible.append(repo)
        elif str(repo.get("path", "")) in (settled or set()):
            settled_work.append(repo)
        else:
            holds_work.append(repo)

    resolutions: List[Resolution] = []
    if reproducible:
        names = sorted(str(repo.get("name", "")) for repo in reproducible)
        resolutions.append(
            make_resolution(
                category="duplicate-recipe-repos",
                tier=TIER_PER_ITEM,
                key="duplicate-recipe-repos.reproducible",
                detail=(
                    "autopkg already has its own copy of each, and these are clean and fully "
                    "pushed, so the remote is the only thing needed to get them back: "
                    + ", ".join(names)
                    + ". Light 2 names each in its details every run and fails for none of "
                    "them while it stays reproducible." + age_note
                ),
                count=len(names),
                # The removal, because the copy exists only as a duplicate and its remote gives it
                # back: pulling or switching it is busywork. To the Trash, so it can be restored,
                # and not renamed beside itself, which light 2 would walk as a new repo.
                items=[
                    item(
                        duplicate_item_name(repo),
                        str(repo.get("path", "")),
                        # The Trash left bare for zsh to expand: a quoted `~` is a literal name.
                        shell_command("mv", shell_argument(str(repo.get("path", ""))), "~/.Trash/"),
                    )
                    for repo in sorted(reproducible, key=lambda r: str(r.get("name", "")))
                ],
                command="mv <repo> ~/.Trash/",
                command_note=(
                    "Moves the copy to the Trash, from where it can be dragged back until the "
                    "Trash is emptied. For a fix later, clone to /tmp for the length of the fix "
                    "rather than keeping a second copy: git -C /tmp clone "
                    "git@github.com:autopkg/<repo>.git."
                ),
            )
        )
    if holds_work:
        described = ", ".join(
            "{} ({})".format(repo.get("name"), describe_uncommitted(repo)) for repo in holds_work
        )
        # Which of them fail the light, since the others are listed beside them.
        failing = ", ".join(
            "{} ({})".format(repo.get("name"), "; ".join(str(p) for p in repo["problems"]))
            for repo in holds_work
            if checks_git.counts_toward_light(repo, known)
        )
        resolutions.append(
            make_resolution(
                category="duplicate-recipe-repos",
                tier=TIER_NEEDS_WORK,
                key=(
                    "duplicate-recipe-repos.unpushed-work"
                    if all(local_work_known(repo) for repo in holds_work)
                    else "duplicate-recipe-repos.unpushed-work-or-unchecked"
                ),
                detail=(
                    "autopkg has its own copy of each of these too, but yours have work that is "
                    "on no remote, so deleting them would lose it: "
                    + described
                    + (". Failing the light: " + failing if failing else "")
                    + age_note
                ),
                count=len(holds_work),
                # The rule `resolve_git_repos` applies, for the repos this resolver took from it:
                # a dirty tree untouched past the grace window is a problem whichever row files
                # it, and a row listing one that did not block was a failing light with nothing
                # in the window to act on. The per-repo answer is the one light 2 counts by.
                blocks_light=any(
                    checks_git.counts_toward_light(repo, known)
                    for repo in holds_work + settled_work
                ),
                items=[work_item(repo) for repo in holds_work],
                command="",
                command_note=(
                    "Each copy's command shows the work that is only there, and changes nothing. "
                    "Then commit and push what you want to keep, and delete what you do not. A "
                    "copy with nothing of its own left is listed with a command that moves it to "
                    "the Trash."
                ),
            )
        )
    return resolutions


def work_item(repo: Dict[str, Any]) -> ResolutionItem:
    """One copy with work of its own: what the work is, and the command that shows it, which is
    the record's own look at its `local_work`, quoted where `checks_git.local_work_commands` built
    it, or its worktrees when nothing else is known of it, which `git status` would not explain."""
    path = str(repo.get("path", ""))
    command = str(repo.get("status_command", ""))
    if repo.get("local_work") == checks_git.LOCAL_WORK_UNKNOWN and repo.get("nested_worktrees"):
        command = shell_command("git -C", shell_argument(path), "worktree list")
    elif not command:
        command = shell_command("git -C", shell_argument(path), "status --short --branch")
    return item(
        "{} — {}".format(duplicate_item_name(repo), describe_uncommitted(repo)), path, command
    )


def duplicate_item_name(repo: Dict[str, Any]) -> str:
    """The repo's name, and how far its project or its fork on GitHub is ahead of it."""
    name = str(repo.get("name", ""))
    extras = lag_extras(repo)
    return "{} — {}".format(name, ", ".join(extras)) if extras else name


def blocks_after_narrowing(row: Resolution, recorded: Dict[str, Dict[str, Any]]) -> bool:
    """Whether a git finding still blocks once a re-check has removed some of its repos.

    A finding built by the git resolvers blocks when any of its repos recorded a problem. After
    parked or settled repos leave it, that answer belongs to the repos that remain: parking the
    one repo that blocked must stop the finding blocking, or the light keeps failing for a repo
    it no longer looks at. A remaining repo with no record cannot be judged, so it keeps the
    finding's answer rather than clearing it.
    """
    if not row.get("blocks_light"):
        return False
    for entry in row["items"]:
        record = recorded.get(str(entry.get("path", "")))
        if record is None or record.get("problems"):
            return True
    return False


def narrow_duplicate_rows(
    rows: List[Resolution], config: Dict[str, Any], status_path: str
) -> Tuple[List[Resolution], Dict[str, str]]:
    """This category's rows after re-inspecting the checkouts they name. (rows, unmeasured).

    The remedy the unpushed-work row hands over is commit and push, or discard: a change to the
    working tree that the light's records cannot see until light 2 runs again. So the repos in
    that row are inspected again, under the knobs the light uses, and one now with nothing
    is settled - it leaves the row. The safely-reproducible row's claim is that the checkout
    exists, which `still_on_disk` already re-reads; those repos are not inspected.

    `unmeasured` is each repo kept only because nothing could be read from it: no `.git` left,
    or a read that failed. It stays in its row, because unmeasured is not fixed, and the caller
    answers *unknown* when that is all that is left. Rows come back with only the items
    `rows` had, so a re-check of one item answers for that item.
    """
    # Unreadable, or of another schema, is caught before this by the category's backing check.
    payload: Any = read_git_records(
        os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME)
    )
    recorded_repos = payload.get("repos", []) if isinstance(payload, dict) else []
    # Keyed by path, the key every item has.
    recorded = {
        str(repo.get("path", "")): repo for repo in recorded_repos if isinstance(repo, dict)
    }
    git_path = dependencies.resolve_path("git", config)
    named = {str(entry.get("path", "")) for row in rows for entry in row["items"]}
    settled: Set[str] = set()
    unmeasured: Dict[str, str] = {}
    # What blocking is decided from: the light's records, with each repo this re-check read
    # replaced by what it read. A repo left with work for a reason that is not a problem - a
    # stash where a dirty tree was - stays in the row and must stop it blocking.
    standing = dict(recorded)
    for path in sorted(named):
        repo = recorded.get(path)
        if repo is None or not checks_git.holds_local_work(repo):
            continue
        if not checks_git.is_checkout(path):
            unmeasured[path] = "no git repository left to read"
            continue
        fresh = checks_git.reinspect(path, git_path, config)
        if fresh.get("local_work") == checks_git.LOCAL_WORK_NONE:
            settled.add(path)
        elif fresh.get("local_work") == checks_git.LOCAL_WORK_UNKNOWN:
            # Not looked at, so not cleared: the recorded standing is all there is to go on.
            unmeasured[path] = "what it contains could not be read"
        else:
            standing[path] = fresh
    narrowed: List[Resolution] = []
    for row in resolve_duplicate_recipe_repos(status_path, settled):
        # Only the items this re-check was asked about, so one item's answer stays one item's.
        kept = [entry for entry in row["items"] if str(entry.get("path", "")) in named]
        if not kept:
            continue
        if len(kept) != len(row["items"]):
            row["items"] = kept
            row["count"] = len(kept)
            row["title"] = recount_title(row, len(kept))
        # Rebuilt from every recorded duplicate, parked ones included, so the answer is re-taken
        # from the repos the finding still lists.
        row["blocks_light"] = blocks_after_narrowing(row, standing)
        narrowed.append(row)
    return narrowed, unmeasured


def describe_uncommitted(repo: Dict[str, Any]) -> str:
    """`14 dirty, 1 unpushed, a stash` - every irreproducible state that applies.

    A linked worktree's branches and stash are its main checkout's and survive its removal, so
    only its own changes and the commits only its HEAD reaches are named, as `local_work` does.
    """
    parts = []
    if repo.get("dirty_count"):
        parts.append("{} dirty".format(repo["dirty_count"]))
    # A Re-check walk newer than the record found work, or could not read (`vetoed_by_recheck`).
    if "recheck_found" in repo:
        found = repo["recheck_found"]
        parts.append(
            "a Re-check found " + "; ".join(str(phrase) for phrase in found)
            if isinstance(found, list) and found
            else "a Re-check could not read its submodules"
        )
    if repo.get("worktree_of"):
        if repo.get("head_only_commits"):
            parts.append("{} only its HEAD reaches".format(repo["head_only_commits"]))
        return ", ".join(parts) or "unknown state"
    if repo.get("ahead"):
        parts.append("{} unpushed".format(repo["ahead"]))
    if repo.get("local_branch_commits"):
        parts.append("{} on local branches no remote has".format(repo["local_branch_commits"]))
    if repo.get("stash_present"):
        parts.append("a stash")
    nested = repo.get("nested_worktrees")
    if isinstance(nested, list) and nested:
        parts.append(
            "{} inside it: {}".format(
                dtcommon.counted(len(nested), "worktree"), ", ".join(str(path) for path in nested)
            )
        )
    # Found by the Git light's submodule walk, which no count above covers.
    if repo.get("local_work") == checks_git.LOCAL_WORK_SUBMODULES:
        parts.append(checks_git.LOCAL_WORK_SUBMODULES)
    return ", ".join(parts) or "unknown state"


def local_work_known(repo: Dict[str, Any]) -> bool:
    """Whether the record measured what removing the checkout would lose."""
    measured = str(repo.get("local_work", checks_git.LOCAL_WORK_UNKNOWN))
    return measured != checks_git.LOCAL_WORK_UNKNOWN


def claimed_paths(resolutions: List[Resolution]) -> Set[str]:
    """Every path already reported by a more specific finding.

    Precedence between resolvers, which decision 24 only ever established *within* the git
    classes. Two resolvers can see the same repo, and when they do the one that knows more about
    it should be the one that reports it.
    """
    return {
        str(entry.get("path", ""))
        for resolution in resolutions
        for entry in resolution.get("items", [])
        if entry.get("path")
    }


# A fetch older than this makes "level" worth qualifying. Not a threshold for action - an
# untouched project is not a fault - just the point past which the word overstates the evidence.
STALE_FETCH_DAYS = 30


def level_is_as_old_as_the_fetch(repos: List[Dict[str, Any]]) -> str:
    """Says how far "level" can be trusted, which depends on whether the remote was asked.

    A repo whose upstream was asked was compared against the remote's live tip. One that was
    not - a recipe repo with the comparison off, or a record from before the field existed -
    compares against the remote-tracking ref, which nothing moves without a fetch, so a repo
    nobody has fetched in two years reports zero commits behind and lands here, in the section
    that tells somebody their work is done. The count is stated rather than the claim being
    softened for everyone: most of these really were fetched recently.
    """
    unasked = [repo for repo in repos if repo.get("upstream_state") != checks_git.UPSTREAM_ASKED]
    if not unasked:
        return "Each was compared against its remote's live tip, not against its last fetch."
    ages = [
        int(repo["fetch_age_days"])
        for repo in unasked
        if isinstance(repo.get("fetch_age_days"), int)
    ]
    stale = [age for age in ages if age >= STALE_FETCH_DAYS]
    if not stale:
        return (
            "{} of these were not asked upstream, so for them this compares against the last "
            "fetch.".format(len(unasked))
        )
    return (
        "Read \u201clevel\u201d as of each repo's last fetch for the {} not asked upstream. "
        "{} of them were last fetched over {} days ago, the oldest {} days, so for those the "
        "comparison is that old too.".format(len(unasked), len(stale), STALE_FETCH_DAYS, max(stale))
    )


def resolve_git_repos(status_path: str, claimed: Optional[Set[str]] = None) -> List[Resolution]:
    """One row per remediation class, because the risk differs enormously between them.

    Reads git-repos.json rather than re-parsing the light's prose, which is what an earlier
    version did and what broke whenever the wording changed. A single "44 repos off default"
    row was also actively unhelpful: it buried the one repo with unpushed commits — the only
    case where doing nothing risks losing work — among seventeen that are merely on a branch.
    """
    payload = read_git_records(os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME))
    if not payload:
        return []
    already_reported = claimed or set()
    # Skipped rather than downgraded: a repo a more specific resolver already named is fully
    # described there, and a second row for it makes one job look like two.
    repos = [
        repo
        for repo in payload.get("repos", [])
        if isinstance(repo, dict)
        and still_on_disk(repo)
        and str(repo.get("path", "")) not in already_reported
    ]
    return git_rows_from_records(repos, git_records_age_note(payload))


def other_cause(record: Dict[str, Any]) -> str:
    """Why a repo filed `other` is there, from its record: its problems when it has any, else
    the facts recency made advisory (`checks_git.advisory_findings`), saying so."""
    problems = [str(problem) for problem in record.get("problems") or []]
    if problems:
        return ", ".join(problems)
    # A branch with no commit yet has no default to compare with, so only its tree is named.
    unborn = bool(record.get("unborn"))
    facts = [] if record.get("default_branch") or unborn else ["default branch unknown"]
    if record.get("tracking_note"):
        facts.append(str(record["tracking_note"]))
    return ", ".join(facts or ["no problem recorded"]) + (
        " (advisory while worked on)" if record.get("work_is_recent") else ""
    )


def git_rows_from_records(records: List[Dict[str, Any]], age_note: str) -> List[Resolution]:
    """The git-repos rows for `records`, one per remediation class and blocking part.

    Shared by the report and by a re-check that measured some of these repos again, so a repo
    whose class moved is filed in the row that now describes it, built by the same rules.
    """
    grouped: Dict[str, List[Dict[str, Any]]] = {}
    for repo in records:
        state = str(repo.get("remediation_class", ""))
        if state and state != "clean":
            grouped.setdefault(state, []).append(repo)
    artifacts.unhandled(
        "git remediation classes",
        sorted(grouped),
        tuple(state for state, _ in GIT_CLASS_ORDER) + GIT_CLASSES_QUIET,
    )

    resolutions: List[Resolution] = []
    # A comprehension over each class's repos split into those that block and those that do not,
    # so a blocking row lists only repos the light is failing for: a class can contain a repo whose
    # findings are faults beside one whose findings are live work, and one row for both counted
    # the live one as work to fix. Empty parts are dropped.
    parts = [
        filed
        for state, spec in GIT_CLASS_ORDER
        for part in blocking_apart(grouped.get(state, []))
        for filed in by_purpose(state, spec, part)
    ]
    for state, spec, repos in parts:
        names = sorted(str(r.get("name", "")) for r in repos)
        detail = spec["detail"] + " " + ", ".join(names)
        if state == "other":
            # Comprehension: "<name>: <cause>" per repo, in name order.
            detail = (
                spec["detail"]
                + " "
                + "; ".join(
                    "{}: {}".format(repo.get("name", ""), other_cause(repo))
                    for repo in sorted(repos, key=lambda r: str(r.get("name", "")))
                )
            )
        command = spec["command"]
        # The class's title, by its key in `text_keys.TITLES`.
        key = spec["key"]
        title_args: Dict[str, str] = {}
        if state == "autopkg_recipe_repo":
            detail += recipe_repo_split(repos)
            modified = [repo for repo in repos if not repo_update_fixable(repo)]
            if not modified and all(merely_unfetched(repo) for repo in repos):
                # Every recipe repo shares one fetch cadence, because `repo-update` moves them
                # together. So the whole set going stale on the same day is one fact about the
                # machine, not N findings about N repos, and "drifted" is the wrong word for it:
                # nothing edited these, the tool simply has not run.
                oldest = max(
                    (
                        int(repo["fetch_age_days"])
                        for repo in repos
                        if isinstance(repo.get("fetch_age_days"), int)
                    ),
                    default=0,
                )
                key, title_args = "git-repos.recipe-repos-unfetched", {"days": str(oldest)}
                # `all` rather than 33 names: naming them is shorter only while a few are behind.
                command = "autopkg repo-update all"
            elif not modified:
                # The remote was asked and answered: these specific repos are behind, which is
                # a statement about them rather than about when anybody last looked.
                key = "git-repos.recipe-repos-behind"
                command = shell_command(
                    "autopkg repo-update",
                    *[
                        shell_argument(
                            autopkg_repo_argument(
                                str(repo.get("name", "")), str(repo.get("path", ""))
                            )
                        )
                        for repo in sorted(repos, key=lambda r: str(r.get("name", "")))
                    ],
                )
            else:
                # Some checkouts have a problem repo-update does not clear, such as a branch other
                # than the default; a dirty one is filed under `dirty_tree` before it gets here.
                # The finding's one command updates every repo it does clear, all on one line;
                # each other checkout's own item hands over `git status` instead. Building this
                # line from those repos made it name them alone and drop the ones it would fix.
                fixable = [repo for repo in repos if repo_update_fixable(repo)]
                command = (
                    shell_command(
                        "autopkg repo-update",
                        *[
                            shell_argument(
                                autopkg_repo_argument(
                                    str(repo.get("name", "")), str(repo.get("path", ""))
                                )
                            )
                            for repo in sorted(fixable, key=lambda r: str(r.get("name", "")))
                        ],
                    )
                    if fixable
                    else ""
                )
        if state == checks_git.CLASS_UPSTREAM_UNKNOWN:
            # A setting is one reason for many rows, so it is said once here rather than on
            # each of them.
            by_policy = [
                repo
                for repo in repos
                if repo.get("upstream_skip_reason") in checks_git.POLICY_SKIPS
            ]
            if by_policy:
                detail += ". {} were not asked because {}.".format(
                    len(by_policy), by_policy[0].get("upstream_skip_detail", "a setting says so")
                )
        detail += age_note
        resolutions.append(
            make_resolution(
                items=[
                    git_repo_item(state, spec, repo)
                    for repo in sorted(repos, key=lambda r: str(r.get("name", "")))
                ],
                category="git-repos",
                tier=TIER_PER_ITEM,
                # Per row rather than per category: a class can contain both a repo whose findings
                # are faults and one whose findings are live work, and the light is red only for
                # the first. A row marked blocking beside a passing light breaks the invariant
                # `test_light_promise.py` pins, so the question asked here is exactly the one the
                # light asks - did any repo in this row contribute a problem.
                blocks_light=any(repo.get("problems") for repo in repos),
                key=key,
                title_args=title_args,
                detail=detail,
                count=len(repos),
                command=command,
                command_note=spec["note"],
                walkthrough=spec["walkthrough"],
                # `gh repo sync` signs in as the operator; said on the row that hands it over.
                spends_credentials=any(
                    fork_syncable(repo)
                    if state == checks_git.CLASS_PROJECT_BEHIND
                    else state == checks_git.CLASS_BEHIND and sync_then_pull(repo)
                    for repo in repos
                ),
            )
        )
    return resolutions


def blocking_apart(repos: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """`repos` as [those with a problem, those without], leaving out an empty part."""
    blocking = [repo for repo in repos if repo.get("problems")]
    optional = [repo for repo in repos if not repo.get("problems")]
    return [part for part in (blocking, optional) if part]


def separate_optional(
    rows: List[Dict[str, Any]], standing: Dict[str, Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """`rows` with each blocking git-repos row's non-blocking repos moved to a row of their own.

    `resolve_git_repos` builds the rows apart; a re-check, or a republish honoring one, can find
    a repo in a blocking row no longer blocking while the row still blocks for another. Left in
    place it is counted as work to fix, so it moves to a copy of the row that blocks nothing.
    Judged from `standing`, the records with what the re-check measured over them; a repo with
    no record keeps its row's answer, as `blocks_after_narrowing` does.
    """
    separated: List[Dict[str, Any]] = []
    for row in rows:
        if row.get("category") != "git-repos" or not row.get("blocks_light"):
            separated.append(row)
            continue
        items = [entry for entry in row.get("items", []) or [] if isinstance(entry, dict)]
        # A list comprehension of the items whose repo was read and has no problem.
        lowered = [
            entry
            for entry in items
            if str(entry.get("path", "")) in standing
            and not standing[str(entry.get("path", ""))].get("problems")
        ]
        if not lowered or len(lowered) == len(items):
            separated.append(row)
            continue
        kept = [entry for entry in items if entry not in lowered]
        separated.append(restated_row(row, kept))
        separated.append(dict(restated_row(row, lowered), blocks_light=False))
    return separated


def restated_row(row: Dict[str, Any], kept: List[Any]) -> Dict[str, Any]:
    """`row` with only `kept`, its count, title and list of names said again to match.

    The detail lists repo names, which are the checkouts' directory names rather than the items'
    names: an item's name includes what else is true of the repo after a dash.
    """
    before = ", ".join(
        os.path.basename(str(entry.get("path", "")).rstrip(os.sep)) for entry in row["items"]
    )
    after = ", ".join(os.path.basename(str(entry.get("path", "")).rstrip(os.sep)) for entry in kept)
    updated = dict(row)
    updated["items"] = kept
    updated["count"] = len(kept)
    updated["title"] = recount_title(row, len(kept))
    updated["detail"] = str(row.get("detail", "")).replace(before, after, 1)
    return updated


def refiled_rows(
    rows: List[Dict[str, Any]],
    recorded: Dict[str, Dict[str, Any]],
    remeasured: Dict[str, Dict[str, Any]],
    age_note: str,
    lowered: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """`rows` with the git-repos rows built again when a re-check measured a repo into another
    class than the one the light recorded for it.

    A row's title is a claim about every repo in it: a repo pushed since the light ran is no
    longer one whose "commits exist nowhere else", and narrowing alone kept it there. So the
    repos the git-repos rows list are filed again by `git_rows_from_records`, each from its
    `remeasured` record where there is one and the light's otherwise, with the repos in
    `lowered` - found no longer blocking by an earlier re-check - carrying no problems. Rows of
    other categories pass through. Nothing changes when no listed repo moved class, or when a
    listed repo has no record at all: it cannot be filed, and dropping it would clear it.
    """
    git_rows = [row for row in rows if row.get("category") == "git-repos"]
    # Every item path the git-repos rows list, once each, in the order they list them.
    paths = list(
        dict.fromkeys(
            str(entry.get("path", ""))
            for row in git_rows
            for entry in row.get("items", []) or []
            if isinstance(entry, dict) and entry.get("path")
        )
    )
    moved = [
        path
        for path in paths
        if path in remeasured
        and remeasured[path].get("remediation_class")
        != recorded.get(path, {}).get("remediation_class")
    ]
    if not moved or any(path not in recorded and path not in remeasured for path in paths):
        return rows
    records: List[Dict[str, Any]] = []
    for path in paths:
        if path in remeasured:
            records.append(remeasured[path])
        elif path in (lowered or set()):
            records.append(dict(recorded[path], problems=[]))
        else:
            records.append(recorded[path])
    others = [row for row in rows if row.get("category") != "git-repos"]
    return others + cast(List[Dict[str, Any]], git_rows_from_records(records, age_note))


def git_repo_item(state: str, spec: Dict[str, str], repo: Dict[str, Any]) -> ResolutionItem:
    """One repo's row, with the command that closes it - or, upstream unknown, explains it.

    `<repo>`, `<default>`, `<remote>`, `<ref>` and `<project_remote>` are placeholders in a
    template; what replaces them is a path, a branch, a remote name and a ref off the disk, so
    each substituted value is quoted while the template around it is not.

    An unknown repo whose own upstream answered is unknown for its project, so its command is
    about the project question: the same `ls-remote`, or the config the pre-flight refused.
    """
    path = str(repo.get("path", ""))
    if state == checks_git.CLASS_UPSTREAM_UNKNOWN:
        if repo.get("upstream_state") == checks_git.UPSTREAM_ASKED and repo.get("project_remote"):
            if repo.get("project_skip_reason") in checks_git.PREFLIGHT_SKIPS:
                return item(
                    repo_row_name(repo),
                    path,
                    shell_command(
                        "git -C",
                        shell_argument(path),
                        "config --show-origin --get-regexp",
                        shell_argument(checks_git.PREFLIGHT_CONFIG_PATTERN),
                    ),
                )
            return item(
                repo_row_name(repo),
                path,
                spec["command"]
                .replace("<repo>", shell_argument(path))
                .replace("<remote>", shell_argument(str(repo.get("project_remote", ""))))
                .replace("<ref>", shell_argument(checks_git.PROJECT_REF)),
            )
        if repo.get("upstream_skip_reason") in checks_git.PREFLIGHT_SKIPS:
            # Never `ls-remote` for these: pasted into a shell, it runs without this tool's
            # allowlist, which is exactly the helper or transport the pre-flight refused.
            return item(
                repo_row_name(repo),
                path,
                shell_command(
                    "git -C",
                    shell_argument(path),
                    "config --show-origin --get-regexp",
                    shell_argument(checks_git.PREFLIGHT_CONFIG_PATTERN),
                ),
            )
        if not repo.get("upstream_remote") or not repo.get("upstream_ref"):
            # Not asked because a setting said not to, before the question was worked out;
            # the row's detail names the setting, and there is no honest command to offer.
            return item(repo_row_name(repo), path)
        return item(
            repo_row_name(repo),
            path,
            spec["command"]
            .replace("<repo>", shell_argument(path))
            .replace("<remote>", shell_argument(str(repo.get("upstream_remote", ""))))
            .replace("<ref>", shell_argument(str(repo.get("upstream_ref", "")))),
        )
    if state == checks_git.CLASS_PROJECT_BEHIND and checks_git.fork_local_behind(repo):
        if fork_syncable(repo):
            # GitHub brings the fork level with its parent, then the pull brings this checkout
            # level with the fork. The pull names nothing: the class is only filed for a
            # checkout on its default branch, level with the remote it tracks, which is the fork.
            return item(
                repo_row_name(repo),
                path,
                shell_command(
                    "gh repo sync",
                    shell_argument(str(repo.get("fork_repo", ""))),
                    "&& git -C",
                    shell_argument(path),
                    "pull --ff-only",
                ),
            )
        if not repo.get("project_remote"):
            # Nothing else to pull from, and a fork GitHub would refuse to sync gets no command
            # rather than one that fails; the row's text says why.
            return item(repo_row_name(repo), path)
    if state == checks_git.CLASS_BEHIND:
        named = "{} — {}".format(repo_row_name(repo), purpose_phrase(repo))
        if checkout_purpose(repo) == PURPOSE_UNKNOWN:
            # Rule 2: nothing measured why the checkout exists, so no command is guessed.
            return item(named, path)
        if sync_then_pull(repo):
            return item(
                named,
                path,
                shell_command(
                    "gh repo sync",
                    shell_argument(str(repo.get("fork_repo", ""))),
                    "&& git -C",
                    shell_argument(path),
                    "pull --ff-only",
                ),
            )
        return item(named, path, spec["command"].replace("<repo>", shell_argument(path)))
    if state == "autopkg_recipe_repo" and not repo_update_fixable(repo):
        # A checkout repo-update would not clear, such as one on another branch: what to run first
        # is the look at it. The finding's own command updates the others.
        return item(
            repo_row_name(repo),
            path,
            shell_command("git -C", shell_argument(path), "status --short"),
        )
    return item(
        repo_row_name(repo),
        path,
        spec["command"]
        .replace(
            "<default>",
            shell_argument(str(repo.get("default_branch", "")) or "-"),
        )
        .replace("<project_remote>", shell_argument(str(repo.get("project_remote", ""))))
        .replace(
            "<repo>",
            shell_argument(
                autopkg_repo_argument(str(repo.get("name", "")), path)
                if state == "autopkg_recipe_repo"
                else path
            ),
        ),
    )


def repo_row_name(repo: Dict[str, Any]) -> str:
    """The repo's name, plus whatever else is true of it that its class does not say.

    `classify_repo` names only the most irreversible problem, which is right for grouping and
    wrong for a row somebody is about to copy a command from: a repo filed under "off the
    default branch" was handing over `git switch` with no mention of the twelve modified files
    that switch would drag along. `also_dirty` and `also_unpushed` were recorded for exactly
    this and read by nobody.
    """
    name = str(repo.get("name", ""))
    extras: List[str] = []
    # First, because it is why the row is optional and somebody will otherwise ask.
    if repo.get("work_is_recent"):
        age = repo.get("work_age_days")
        worked = "worked on today" if age == 0 else "worked on {}d ago".format(age)
        source = checks_git.WORK_SOURCE_PHRASES.get(str(repo.get("work_source", "")), "")
        extras.append("{} ({})".format(worked, source) if source else worked)
    if repo.get("also_dirty"):
        extras.append("{} uncommitted".format(repo.get("dirty_count", 0)))
    unmerged = int(repo.get("unmerged_commits", 0) or 0)
    ahead = int(repo.get("ahead", 0) or 0)
    if ahead > 0:
        extras.append("{} unpushed".format(ahead))
    elif unmerged > 0:
        extras.append(dtcommon.counted(unmerged, "commit") + " the remote lacks")
    if repo.get("behind_is_floor"):
        extras.append(
            "behind by at least {}, count unknown until fetched".format(repo.get("behind", 1))
        )
    extras.extend(lag_extras(repo))
    # Unknown on the repo's own row, with the reason. A setting is the same reason for every
    # repo, so the row's detail says that once instead.
    unasked = repo.get("upstream_state") in (
        checks_git.UPSTREAM_STALE,
        checks_git.UPSTREAM_NOT_ASKED,
    )
    skip_reason = repo.get("upstream_skip_reason")
    if unasked and skip_reason not in checks_git.POLICY_SKIPS + (checks_git.SKIP_NO_UPSTREAM,):
        extras.append("upstream unknown: {}".format(repo.get("upstream_skip_detail", "")))
    if repo.get("project_remote") and repo.get("project_state") == checks_git.UPSTREAM_NOT_ASKED:
        extras.append(
            "project {} unknown: {}".format(
                repo.get("project_remote", ""), repo.get("project_skip_detail", "")
            )
        )
    for warning in repo.get("upstream_warnings") or []:
        extras.append("warning: {}".format(warning))
    return "{} — {}".format(name, ", ".join(extras)) if extras else name


def lag_extras(repo: Dict[str, Any]) -> List[str]:
    """What the repo's project and its fork on GitHub are ahead of it by, as row text.

    Said on whichever row the repo is in, since behind the project is the one finding a closer
    class can outrank and so hide - the duplicate recipe rows included, which named three forks
    25, 8 and 4 commits behind by name alone. GitHub's count is said once: where it replaced the
    project's floor it is the project's number, and otherwise it is the fork's own line.
    """
    extras: List[str] = []
    project_behind = int(repo.get("project_behind") or 0)
    if repo.get("project_state") == checks_git.UPSTREAM_ASKED and project_behind > 0:
        extras.append(
            "{}{} behind project {}{}".format(
                "at least " if repo.get("project_behind_is_floor") else "",
                project_behind,
                repo.get("project_remote", ""),
                ", count unknown until fetched"
                if repo.get("project_behind_is_floor")
                else " (counted by GitHub)"
                if repo.get("project_counted_by_github")
                else "",
            )
        )
    fork_behind = int(repo.get("fork_behind") or 0)
    if repo.get("fork_state") == github_forks.STATE_ASKED and fork_behind > 0:
        if not repo.get("project_counted_by_github"):
            extras.append(
                "{} {} behind {}".format(
                    "local {} at the fork's tip, so".format(repo.get("fork_default", ""))
                    if repo.get("fork_local_level")
                    else "fork {} on GitHub".format(repo.get("fork_repo", "")),
                    fork_behind,
                    repo.get("fork_parent", ""),
                )
            )
        if repo.get("fork_carried_from_utc"):
            extras.append(
                "GitHub's count as of {}, not renewed: {}".format(
                    repo.get("fork_carried_from_utc"), repo.get("fork_skip_detail", "")
                )
            )
        sync_blocker = fork_sync_blocker(repo)
        if sync_blocker:
            extras.append(sync_blocker)
    elif repo.get("fork_state") == github_forks.STATE_NOT_ASKED:
        extras.append("GitHub fork check unknown: {}".format(repo.get("fork_skip_detail", "")))
    return extras


def fork_sync_blocker(repo: Dict[str, Any]) -> str:
    """Why `gh repo sync` would fail for this fork, or "" when nothing measured says it would."""
    fork_default = str(repo.get("fork_default", ""))
    parent_default = str(repo.get("fork_parent_default", ""))
    if fork_default and parent_default and fork_default != parent_default:
        return (
            "the fork's default branch is {} and {}'s is {}, so gh repo sync cannot bring "
            "it level".format(fork_default, repo.get("fork_parent", ""), parent_default)
        )
    fork_ahead = int(repo.get("fork_ahead") or 0)
    if fork_ahead > 0:
        return "the fork's {} has {} {} lacks, so gh repo sync refuses it".format(
            fork_default, dtcommon.counted(fork_ahead, "commit"), repo.get("fork_parent", "")
        )
    return ""


def fork_syncable(repo: Dict[str, Any]) -> bool:
    """Whether `gh repo sync` is the honest command: GitHub measured the fork behind, and nothing
    it measured says GitHub would refuse the sync."""
    return checks_git.fork_local_behind(repo) and not fork_sync_blocker(repo)


def autopkg_repo_argument(name: str, path: str) -> str:
    """What to hand `autopkg repo-update` for one checkout.

    `org/name` derived from the directory, because autopkg names a checkout
    `com.github.<org>.<name>` and `expand_repo_url` turns `org/name` back into the URL it
    recorded. A bare `name` also works, but only for the autopkg org - expansion defaults there,
    so anyone else's repo would silently fail to resolve. Anything not matching that shape falls
    back to the path, which is a RECIPE_REPOS key by construction.
    """
    match = re.match(r"^com\.github\.([^.]+)\.(.+)$", name)
    return "{}/{}".format(match.group(1), match.group(2)) if match else path


# What `autopkg repo-update` actually fixes: it pulls, so it closes both "upstream moved" and
# "nobody looked lately", and leaves a local edit exactly where it was.
REPO_UPDATE_FIXES = ("not fetched", "behind remote")


def repo_update_fixable(repo: Dict[str, Any]) -> bool:
    """Whether `repo-update` closes every complaint this recipe repo has.

    A modified checkout needs somebody to look at it, so mixing the two into one row and one
    command is how you run `repo-update` twice and conclude it does not work.
    """
    problems = [str(problem) for problem in repo.get("problems") or []]
    return bool(problems) and all(
        any(fix in problem for fix in REPO_UPDATE_FIXES) for problem in problems
    )


def merely_unfetched(repo: Dict[str, Any]) -> bool:
    """Whether the only thing known is that nobody has fetched lately.

    That is the degraded answer, reached when the remote could not be asked. It flags every
    recipe repo at once because `repo-update` moves them together, so it names the set rather
    than pretending to have singled anybody out.
    """
    problems = [str(problem) for problem in repo.get("problems") or []]
    return bool(problems) and all("not fetched" in problem for problem in problems)


def recipe_repo_split(repos: List[Dict[str, Any]]) -> str:
    """Distinguish "nobody fetched" from "somebody edited a checkout".

    Same command either way, but only one of them is actually fixed by it: `repo-update` clears
    staleness and leaves a local edit exactly where it was. Saying which is which up front
    avoids running it twice and concluding it does not work.
    """
    stale: List[str] = []
    drifted: List[str] = []
    for repo in repos:
        problems = " ".join(str(p) for p in repo.get("problems", []))
        if "not fetched" in problems:
            stale.append("{} ({}d)".format(repo.get("name"), repo.get("fetch_age_days")))
        else:
            drifted.append(str(repo.get("name")))
    parts: List[str] = []
    if stale:
        parts.append("{} stale, cleared by repo-update: {}".format(len(stale), ", ".join(stale)))
    if drifted:
        parts.append(
            "{} locally modified, NOT cleared by repo-update: {}".format(
                len(drifted), ", ".join(drifted)
            )
        )
    return ". " + "; ".join(parts) if parts else ""


def upgrades_sentence(kind: str, report_path: str, scope: pin_reports.Scope) -> str:
    """The sentence `Upgrades: aws -> 6.75.0 in 4 locks, ...` for a stale-pin row's detail.

    The detail is the finding heading's description in the pane, so the heading names each
    upgrade once while its items stay one per file to open.
    """
    upgrades = pin_reports.shared_upgrades(kind, report_path, scope)
    return " Upgrades: {}.".format(upgrades) if upgrades else ""


def note_hidden(rows: List[Resolution], hidden: int) -> List[Resolution]:
    """Every row with the count of items left out of its category said at the end of its detail.

    Said on each row rather than one, because any of them can be the one left: a category whose
    only row is the audit's or a tool's still says what it did not show.
    """
    sentence = toolchain_scope.not_shown_sentence(hidden)
    for row in rows:
        row["detail"] = row["detail"] + sentence
    return rows


def resolve_terraform(config: Dict[str, Any]) -> Tuple[List[Resolution], int]:
    """(rows, provider pins found in opted-in repos and not shown), from the audit's report.

    Only a stale pin in the public registry is shown: `init -upgrade` moves it inside the
    constraint the module already has. A pin a major line behind, ahead, with no stable release,
    unparsable or on a private registry has no command downtimer can stand behind, so it is only
    counted (decision *A pre-commit or Terraform item is shown only when downtimer knows its
    fix*). With no report nothing is said about the pins, only that they were not measured.
    """
    scope = toolchain_scope.scope_of(config)
    summary = pin_reports.summarize_for(
        pin_reports.KIND_TERRAFORM, config, checks_git.pin_audit_roots(config), scope=scope
    )
    resolutions: List[Resolution] = []
    if summary["present"] and summary["stale_pins"]:
        bumps = pin_reports.terraform_work(summary["path"], scope)
        resolutions.append(
            make_resolution(
                category="terraform",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="terraform.behind",
                detail="{}.{} Each lock below names its stale providers and the line that "
                "moves them inside the version its constraint already permits.".format(
                    summary["headline"],
                    upgrades_sentence(pin_reports.KIND_TERRAFORM, summary["path"], scope),
                ),
                count=summary["stale_pins"],
                # Per lock, on its item: one command for the whole fleet does not exist.
                command="",
                command_note=(
                    "One line per lock. `init -upgrade` is what moves a pin: it re-selects "
                    "the newest version every constraint in the module allows - modules "
                    "included - while `providers lock` alone keeps each existing selection "
                    "and only adds checksums. `-backend=false` keeps init away from state "
                    "and the backend's credentials. The `providers lock` after it adds the "
                    "other platform's checksums, which init does not record, so a lock "
                    "bumped on Apple Silicon still works for a linux_amd64 teammate or CI "
                    "runner. init fills `.terraform/`, which is ignored by convention. Read "
                    "the lock diff before committing; Re-check This re-reads the report, so "
                    "rerun the audit after the bumps land."
                ),
                items=[
                    item(work["name"], work["directory"], work["pin_command"]) for work in bumps
                ],
            )
        )
    resolutions.extend(stale_report_resolution(summary, config))
    hidden = summary["hidden_pins"] if summary["present"] else 0
    return note_hidden(resolutions, hidden), hidden


def strip_dependency_suffix(repo: str) -> str:
    """`https://github.com/x/y:some-dep` -> `https://github.com/x/y`, keeping the scheme.

    pre-commit appends `:additional_dependencies` to the repo key, so the same hook at one
    revision appears several times. A naive split on ":" also severs "https://", which collapses
    every entry into a single bogus "https" group.
    """
    scheme, separator, remainder = repo.partition("://")
    if separator:
        return scheme + separator + remainder.partition(":")[0]
    return repo.partition(":")[0]


def resolve_precommit(config: Dict[str, Any]) -> Tuple[List[Resolution], int]:
    """(rows, pins and hook tools found in opted-in repos and not shown).

    Only a stale pin, which `autoupdate --repo` moves, and the hook tools `hook_tool_rows` shows
    are listed. A pin ahead, frozen to a SHA, on another host, or whose upstream the audit could
    not read is counted, not shown, and so is a hook tool with no known fix.
    """
    scope = toolchain_scope.scope_of(config)
    summary = pin_reports.summarize_for(
        pin_reports.KIND_PRECOMMIT, config, checks_git.pin_audit_roots(config), scope=scope
    )
    resolutions: List[Resolution] = []
    if summary["present"] and summary["stale_pins"]:
        resolutions.append(
            make_resolution(
                category="pre-commit",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pre-commit.behind",
                detail="{}.{} Each config below names its stale hooks and the line that bumps "
                "exactly those.".format(
                    summary["headline"],
                    upgrades_sentence(pin_reports.KIND_PRECOMMIT, summary["path"], scope),
                ),
                count=summary["stale_pins"],
                # Per config, on its item: the hooks behind differ from one config to the next.
                command="",
                command_note=(
                    "Each line names its stale hook repos, never a bare `autoupdate`: the "
                    "unqualified form rewrites every rev: in the config at once, and the report "
                    "already knows which pins are behind. Scoped, the diff is the lines the "
                    "report found. `install-hooks` afterwards is the gate - it proves the new "
                    "hook environment builds before anybody commits the bump, and hook code "
                    "executes on the next commit either way. Re-check This re-reads the report, "
                    "so rerun the audit after the bumps land."
                ),
                items=[
                    item(work["name"], work["directory"], work["pin_command"])
                    for work in pin_reports.precommit_work(summary["path"], scope)
                ],
            )
        )
    resolutions.extend(resolve_precommit_cache(config))
    # The tools `language: system` hooks run, found and read from the disk as it is now.
    tool_rows, tools_hidden = hook_tool_rows.resolve(config)
    resolutions.extend(tool_rows)
    resolutions.extend(stale_report_resolution(summary, config))
    hidden = (summary["hidden_pins"] if summary["present"] else 0) + tools_hidden
    return note_hidden(resolutions, hidden), hidden


def override_guidance(summary: pin_reports.PinSummary, config: Dict[str, Any]) -> str:
    """What to do with the audit recipe's override, in the row's words: make it, fix it, or nothing.

    The override comes first because it is where the roots belong: set once, run on any
    schedule, and the same for every operator. Roots typed after `-k` are the alternative.
    """
    kind = str(summary["kind"])
    roots_input = pin_reports.ROOTS_INPUTS.get(kind, "")
    roots = ", ".join(checks_git.pin_audit_roots(config)) or "the folders containing your repos"
    if not summary["override_path"]:
        return (
            " No override of {recipe} exists yet. Make one with the command below, set "
            "{roots_input} in it to the folders containing your repos ({roots}), then run "
            "`autopkg run {made}`.".format(
                recipe=pin_reports.AUDIT_RECIPES.get(kind, kind),
                roots_input=roots_input,
                roots=roots,
                made=pin_reports.MADE_OVERRIDE_IDENTIFIERS.get(kind, ""),
            )
        )
    if summary["override_missing_roots"]:
        return (
            " The override at {path} does not search {missing}: add {plural} to its "
            "{roots_input} input before running it, or the report will not cover what this "
            "light walks.".format(
                path=summary["override_path"],
                missing=", ".join(summary["override_missing_roots"]),
                plural="it" if len(summary["override_missing_roots"]) == 1 else "them",
                roots_input=roots_input,
            )
        )
    return ""


def stale_report_resolution(
    summary: pin_reports.PinSummary, config: Dict[str, Any]
) -> List[Resolution]:
    """Evidence that is missing, old or partial is its own closable gap, distinct from a stale pin.

    Never blocking: the category is quiet. Its command is the one that works as copied: the
    recipe with the light's own roots, because the recipe defaults to ~/Documents/GitHub alone
    and a fresh report of that root is not evidence about the rest. With the recipe not
    resolvable there is no such command, so the row says why and hands over the repo command
    that would make it resolvable.
    """
    if pin_reports.measured(summary):
        return []
    kind = str(summary["kind"])
    if not summary["present"]:
        state = "No report at {} ({}).".format(summary["path"], summary["error"])
    elif summary["age_hours"] < 0:
        state = "The report at {} has no readable timestamp.".format(summary["path"])
    elif not summary["fresh"]:
        state = "Last written {}, {:.0f}h ago.".format(
            summary["generated_utc"], summary["age_hours"]
        )
    else:
        state = "Written {}, but it does not cover {}.".format(
            summary["generated_utc"], ", ".join(summary["uncovered_roots"])
        )
    # Both readers' keys: the recipe map's, and the repo lists `autopkg_repo_names` reads below.
    preferences = read_autopkg_preferences(pin_reports.RECIPE_MAP_KEYS + AUTOPKG_REPO_KEYS)
    resolvable, why_not = pin_reports.recipe_resolves(pin_reports.AUDIT_RECIPES[kind], preferences)
    unjudged = (
        " Until it is rerun, nothing here can tell a current pin from an unmeasured one."
        " Nothing fails over this."
    )
    if not resolvable:
        configured = pin_reports.AUDIT_RECIPE_REPO in autopkg_repo_names(preferences)
        return [
            make_resolution(
                walkthrough="run-pin-audits",
                category=kind,
                key="pins.not-measured-cannot-run",
                title_args={"kind": kind},
                detail=(state + unjudged + " It cannot be refreshed either: {}.".format(why_not)),
                count=1,
                blocks_light=False,
                # Placeholder-free and quoted per argument: the one value is a repo name.
                command=shell_command(
                    "autopkg",
                    "repo-update" if configured else "repo-add",
                    shell_argument(pin_reports.AUDIT_RECIPE_REPO),
                ),
                command_note=(
                    "Reaches the network. Once the recipe resolves, the next run of any light "
                    "rebuilds this row with the audit's own command."
                ),
            )
        ]
    return [
        make_resolution(
            walkthrough="run-pin-audits",
            category=kind,
            key="pins.not-measured",
            title_args={"kind": kind},
            detail=state + unjudged + override_guidance(summary, config),
            count=1,
            blocks_light=False,
            command=summary["refresh_command"],
            command_note=(
                "Reaches the network. The pre-commit audit reads AutoPkg's GITHUB_TOKEN "
                "preference or ~/.autopkg_gh_token if present; the Terraform audit needs no "
                "credential at all. Re-check This re-reads the report once it is written. "
                "One-off, without an override: {}".format(summary["oneoff_command"])
            ),
            spends_credentials=kind == pin_reports.KIND_PRECOMMIT,
        )
    ]


def resolve_precommit_cache(config: Dict[str, Any]) -> List[Resolution]:
    """Cache sprawl, and the operator's own tool checker when one is configured.

    The audit compares `rev:` pins to upstream and says nothing about the disk the cache is
    using. The tools a `language: system` hook runs are `hook_tool_rows`'s, read offline. An
    external checker named by `GitPreCommitCheckerPath` may cover more, and is surfaced as a
    command rather than invoked: it is the operator's script, may read credentials, and works on
    one repo's cwd at a time.
    """
    database = os.path.expanduser(PRECOMMIT_CACHE_DB)
    if not os.path.exists(database):
        return []
    try:
        connection = sqlite3.connect("file:{}?mode=ro".format(database), uri=True)
        rows = connection.execute("select repo, ref from repos").fetchall()
        connection.close()
    except sqlite3.Error:
        return []
    by_repo: Dict[str, Set[str]] = {}
    for repo, ref in rows:
        by_repo.setdefault(strip_dependency_suffix(str(repo)), set()).add(str(ref))
    sprawl = {repo: refs for repo, refs in by_repo.items() if len(refs) > 1}
    configured_checker = str(config.get("git", {}).get("precommit_checker_path") or "")
    checker = os.path.expanduser(configured_checker) if configured_checker else ""
    detail = "{} across {}".format(
        dtcommon.counted(len(by_repo), "hook repo"),
        dtcommon.counted(len(rows), "cached checkout"),
    )
    if sprawl:
        worst = max(sprawl.items(), key=lambda item: len(item[1]))
        detail += "; {} pinned at more than one revision, widest {} at {}".format(
            dtcommon.counted(len(sprawl), "repo"), worst[0].rsplit("/", 1)[-1], len(worst[1])
        )
    detail += (
        ". Each cached checkout is third-party code that runs on commit. The pin audit judges "
        "rev: pins only; the tools language: system hooks run are the hook tool rows'."
    )
    # The store's size from light 3's survey; `pre-commit gc` is its own row (build_caches).
    detail += build_caches.precommit_size_sentence(str(config.get("status_path") or ""))
    if not checker or not os.path.isfile(checker):
        # Said rather than dropped: a configured checker that is gone is a setting to fix.
        missing = (
            " The configured checker {} does not exist.".format(checker)
            if checker
            else " No pre-commit tool checker of your own is configured."
        )
        return [
            make_resolution(
                category="pre-commit",
                tier=TIER_PER_ITEM,
                # Nothing fails over disk sprawl or over a tool the audit never measured.
                blocks_light=False,
                key="pre-commit.hook-cache-sprawl",
                detail=detail + missing,
                count=len(by_repo),
                command_note=(
                    "Set GitPreCommitCheckerPath to a script of your own that checks what a "
                    "config invokes, and this row offers it as a command."
                ),
            )
        ]
    return [
        make_resolution(
            category="pre-commit",
            tier=TIER_PER_ITEM,
            # Nothing fails over disk sprawl or over a tool the audit never measured.
            blocks_light=False,
            key="pre-commit.hook-cache-sprawl",
            detail=detail,
            count=len(by_repo),
            # `<repo>` is an instruction to the reader and stays literal; the path is a value
            # and is quoted. Mixing the two in one line is why the quoting is per argument
            # rather than applied to the whole string.
            command="cd <repo> && {}".format(shell_argument(checker)),
            command_note=(
                "The operator's own script, which may read credentials, so downtimer never runs "
                "it for you. Operates on one repo's cwd at a time; activate any environment it "
                "needs first."
            ),
            spends_credentials=True,
        )
    ]
