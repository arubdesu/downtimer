"""Which repos have their pre-commit hooks and Terraform providers checked, and which have either.

Two questions the Settings → Repositories tab asks, answered in one place for the daemon.

**Which repos are checked.** `GitToolchainRepos` lists repo paths, written by the tab's *Tools*
column, and is empty by default: no repo produces a `terraform` or `pre-commit` row until the
operator ticks it (decision *Pre-commit and Terraform findings never fail a light, and a repo is
checked only when ticked*). A path in a pin report, a hook config or a lock file is in scope when
it is an opted-in repo or under one, compared after `realpath`, as `checks_git.normalized_repo_path`
compares the other repo lists. Nothing here makes a row block: the two categories are quiet in
`categories.py`, whatever this list says.

**Which repos have each topic.** Each record in `git-repos.json` names the topics it has, so the
tab's *Pre-commit* and *Terraform* switches can narrow the table without reading the disk:
`pre-commit` for a `.pre-commit-config.yaml` at the repo's top, the file pre-commit reads with no
`-c`, and `terraform` for a `.terraform.lock.hcl` anywhere under it. The lock files come from the
Terraform audit's report when it covers every root, because that report already walked them;
otherwise from `terraform_lock_files`, the bounded walk the spread fallback used to make, measured
on 2026-12-21 at 0.83s cold and 0.28s warm over `~/Documents/GitHub` (5 locks in 1 repo).
"""

import os
from typing import Any, Callable, Dict, List, Sequence, Tuple

import dtcommon
import pin_reports

PREFERENCE_KEY = "GitToolchainRepos"
CONFIG_KEY = "toolchain_repos"
TOPIC_PRECOMMIT = "pre-commit"
TOPIC_TERRAFORM = "terraform"
TOPICS = (TOPIC_PRECOMMIT, TOPIC_TERRAFORM)
LOCK_FILENAME = ".terraform.lock.hcl"
# Where the lock list came from, for the light's log line.
LOCKS_FROM_REPORT = "the Terraform audit's report"
LOCKS_FROM_WALK = "a walk of the roots"
# The lock-file walk's bounds, matching osquery-extensions/terraform_providers.py: depth below
# each root, and directories that contain dependencies or caches rather than anybody's own modules.
LOCK_WALK_MAX_DEPTH = 8
LOCK_WALK_SKIP = frozenset(
    {".git", "node_modules", ".terraform", "vendor", ".venv", "venv", "Cache", "Caches", ".cache"}
)

Scope = Callable[[str], bool]


def normalized(path: str) -> str:
    """One spelling of a path: tilde expanded, links resolved, no trailing separator."""
    return os.path.realpath(os.path.expanduser(path)).rstrip(os.sep) or os.sep


def opted_in_repos(config: Dict[str, Any]) -> List[str]:
    """`GitToolchainRepos`, normalized, in order. A bare string is one path; blanks are dropped."""
    configured = config.get("git", {}).get(CONFIG_KEY, [])
    entries = [configured] if isinstance(configured, str) else configured
    if not isinstance(entries, (list, tuple)):
        return []
    found: List[str] = []
    for entry in entries:
        if isinstance(entry, str) and entry.strip():
            path = normalized(entry.strip())
            if path not in found:
                found.append(path)
    return found


def any_opted_in(config: Dict[str, Any]) -> bool:
    """Whether any repo is ticked in the *Tools* column, which is whether the two categories are
    examined at all."""
    return bool(opted_in_repos(config))


def scope_of(config: Dict[str, Any]) -> Scope:
    """Whether a path is an opted-in repo or inside one. Matches nothing with no repo ticked."""
    repos = opted_in_repos(config)

    def in_scope(path: str) -> bool:
        if not path or not repos:
            return False
        wanted = normalized(path)
        # A generator over the ticked repos: the path is one of them, or under one.
        return any(
            wanted == repo or wanted.startswith(repo.rstrip(os.sep) + os.sep) for repo in repos
        )

    return in_scope


def terraform_lock_files(roots: Sequence[str]) -> List[str]:
    """Every `.terraform.lock.hcl` under each root, depth-bounded and skipping `LOCK_WALK_SKIP`.

    The roots themselves rather than their parents: a git root's parent is `~/Documents` or
    `~/Library/AutoPkg`, whose caches and dependency trees contain no lock file anybody maintains.
    """
    found: List[str] = []
    for root in roots:
        expanded = os.path.expanduser(root)
        base_depth = expanded.rstrip(os.sep).count(os.sep)
        for directory, subdirectories, files in os.walk(expanded):
            # Pruned in place, which is how os.walk is told not to descend.
            subdirectories[:] = (
                []
                if directory.count(os.sep) - base_depth >= LOCK_WALK_MAX_DEPTH
                else [name for name in subdirectories if name not in LOCK_WALK_SKIP]
            )
            if LOCK_FILENAME in files:
                found.append(os.path.join(directory, LOCK_FILENAME))
    # Roots can nest; a lock file under two of them is one lock file.
    return sorted(set(found))


def terraform_locks(config: Dict[str, Any], roots: Sequence[str]) -> Tuple[List[str], str]:
    """(every lock file under `roots`, where the list came from).

    The audit's report when one is on disk and walked every root, whatever its age: a lock is a
    tracked file that moves rarely, and an old list misses a new lock until the next run, which
    the walk would cost on every run to avoid. Otherwise the walk.
    """
    summary = pin_reports.summarize_for(pin_reports.KIND_TERRAFORM, config, roots)
    if summary["present"] and not summary["uncovered_roots"]:
        return pin_reports.lock_paths(summary["path"]), LOCKS_FROM_REPORT
    return terraform_lock_files(roots), LOCKS_FROM_WALK


def topics_of(repo_path: str, locks: Sequence[str]) -> List[str]:
    """The topics a repo has: its own pre-commit config, and any lock file under it."""
    topics: List[str] = []
    if os.path.isfile(os.path.join(repo_path, pin_reports.PRECOMMIT_DEFAULT_CONFIG)):
        topics.append(TOPIC_PRECOMMIT)
    repo = normalized(repo_path).rstrip(os.sep) + os.sep
    if any(normalized(lock).startswith(repo) for lock in locks):
        topics.append(TOPIC_TERRAFORM)
    return topics


def annotate_topics(config: Dict[str, Any], records: Sequence[Dict[str, Any]]) -> None:
    """Add `topics` to each record with a path, in place: the tab's switches read nothing else."""
    if not records:
        return
    roots = [str(root) for root in config.get("git", {}).get("roots", [])]
    existing = [root for root in roots if os.path.isdir(os.path.expanduser(root))]
    locks, source = terraform_locks(config, existing)
    for record in records:
        path = str(record.get("path") or "")
        if path:
            record["topics"] = topics_of(path, locks)
    dtcommon.log(
        "git: repo topics from {}: {}, {}".format(
            source,
            dtcommon.counted(
                sum(TOPIC_PRECOMMIT in record.get("topics", []) for record in records),
                "repo with a pre-commit config",
                "repos with a pre-commit config",
            ),
            dtcommon.counted(
                sum(TOPIC_TERRAFORM in record.get("topics", []) for record in records),
                "repo with a Terraform lock",
                "repos with a Terraform lock",
            ),
        )
    )


def not_shown_sentence(hidden: int) -> str:
    """The one line a row's explanation says about the items left out of it, or "" for none.

    Never zero and never current: the items exist, were found in an opted-in repo, and are left
    out only because downtimer does not yet know a fix it can stand behind for them.
    """
    if not hidden:
        return ""
    return " {} not shown here because their fix is not known yet.".format(
        dtcommon.counted(hidden, "item was", "items were")
    )
