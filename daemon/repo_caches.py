"""What a checkout leaves behind when it goes, chained into its *Remove from disk* command
(decision *Removing a checkout cleans its Bazel output base and its pre-commit config in the same
command*).

The git light composes `removal_command` per repository (`checks_git.local_work_commands`); this
wraps it, as the records are published, in up to three parts, each run only if the one before
succeeded:

  1. `(cd <repo> && bazel clean --expunge_async)`, only when Bazel's output root has a base whose
     `README` names this checkout on its `WORKSPACE:` line. It must run while the checkout still
     exists, because Bazel cleans only from inside its workspace, and the async form moves the
     base aside and returns. A subshell, so the person's shell is not left inside a directory the
     next part deletes.
  2. the checkout's own removal, unchanged: `git worktree remove` or `rm -rf`.
  3. `pre-commit gc`, only when the checkout has a `.pre-commit-config.yaml`: once the file is gone,
     gc drops the config from pre-commit's store and the hook repos only it used.

`removal_note` names each part and its size: the output base's from the last third-party survey
(`build-caches.json`), or that it was not measured; the checkout's and gc's are not measured.
Every value is quoted per argument.
"""

import os
from typing import Any, Dict, List, Tuple

import build_caches
import cache_locations
import cache_prune
from resolution_model import shell_argument, shell_command

PRECOMMIT_CONFIG = ".pre-commit-config.yaml"
BAZEL_CLEAN = "bazel clean --expunge_async"


def bazel_bases(root: str) -> Dict[str, str]:
    """Each workspace's real path to its output base under `root`, by the base's own `README`."""
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return {}
    bases: Dict[str, str] = {}
    for name in names:
        if not build_caches.BAZEL_BASE.match(name):
            continue
        base = os.path.join(root, name)
        workspace, _ = build_caches.bazel_workspace(base)
        if workspace:
            bases[os.path.realpath(workspace)] = base
    return bases


def surveyed_sizes(status_path: str) -> Dict[str, int]:
    """Each Bazel entry's measured size from the last survey, by path."""
    surveys, _ = build_caches.read_surveys(status_path)
    bazel = surveys.get("bazel")
    if bazel is None:
        return {}
    # A dict comprehension of the entries whose size read.
    return {entry["path"]: entry["bytes"] for entry in bazel["entries"] if not entry["size_error"]}


def chain_removals(records: List[Dict[str, Any]], status_path: str) -> None:
    """Rewrites each record's `removal_command` into the chain, and sets `removal_note`."""
    bases = bazel_bases(cache_locations.bazel_location()["location"])
    sizes = surveyed_sizes(status_path) if bases else {}
    for record in records:
        removal = str(record.get("removal_command") or "")
        path = str(record.get("path") or "")
        if not removal or not path:
            continue
        record["removal_command"], record["removal_note"] = chained(
            path, removal, bases.get(os.path.realpath(path), ""), sizes
        )


def chained(repo_path: str, removal: str, base: str, sizes: Dict[str, int]) -> Tuple[str, str]:
    """(the chained command, the note naming its parts) for one checkout."""
    parts: List[str] = []
    notes: List[str] = []
    if base:
        parts.append(shell_command("(cd", shell_argument(repo_path), "&&", BAZEL_CLEAN + ")"))
        size = (
            "{} as of the last third-party run".format(cache_prune.size_text(sizes[base]))
            if base in sizes
            else "size not measured"
        )
        notes.append(
            "`{}` in the checkout, freeing its Bazel output base {} ({})".format(
                BAZEL_CLEAN, base, size
            )
        )
    parts.append(removal)
    notes.append("removing the checkout (size not measured)")
    if os.path.isfile(os.path.join(repo_path, PRECOMMIT_CONFIG)):
        parts.append("pre-commit gc")
        notes.append(
            "`pre-commit gc`, dropping this checkout's config and the hook repos only it used "
            "from pre-commit's store (how much that frees is not known until it runs)"
        )
    if len(parts) == 1:
        return removal, ""
    note = "Runs {} parts in order, each only if the one before succeeded: {}.".format(
        len(parts), "; ".join(notes)
    )
    # Each part is already quoted per argument, so joining them adds only the operators.
    return " && ".join(parts), note
