"""Which item commands the batch tool may run, and the one line the window hands over for them.

The daemon and the app run nothing that changes the disk. `sidecar/batch_pull.py` is the one
program that does, on request, and only for an item whose command is a fast-forward pull of
its own path (decision *The batch tool runs fast-forward pulls only, one per host at a time*).
Both halves need that test: the report, to put a batch command on a finding whose items have
such pulls, and the batch tool, to refuse anything else in a selection. So it is here, once,
in a leaf the tool imports from the daemon's directory.

The batch command is handed over like every other command, quoted per argument through
`shell_argument`, because the paths in it come off the disk.
"""

import os
import re
import shlex
from typing import Any, Dict, List, Mapping, Optional, Sequence

from resolution_model import shell_argument, shell_command

# The batch tool beside this directory: `Contents/Resources/sidecar` in the bundle, `sidecar/`
# in a checkout. Composed from this file's own location, as `resolutions.DAEMON_ENTRY_POINT`
# is, because the build installs into ~/Applications and the package into /Applications.
SIDECAR_ENTRY_POINT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sidecar", "batch_pull.py"
)
# The interpreter word the other self-invoking commands hand over (light 3's bootstrap row).
INTERPRETER = "managed_python3"
BATCH_COMMAND_KEY = "batch_command"
# A remote name as `git remote add` accepts it, and never an option: the fork rows name the
# project remote they compared with (`git -C <repo> pull --ff-only <project_remote> HEAD`).
REMOTE_NAME = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._/-]*$")
PULL_PREFIX = ("git", "-C")
PULL_WORDS = ("pull", "--ff-only")
# The ref the fork rows pull, `checks_git.PROJECT_REF`, restated so this leaf imports no checks.
PROJECT_REF = "HEAD"


def ff_only_pull(command: str, path: str) -> Optional[List[str]]:
    """The git arguments after `-C <path>` when `command` is a fast-forward pull of `path`.

    Exactly `git -C <path> pull --ff-only`, or with `<remote> HEAD` after it, parsed the way a
    shell would parse it. Anything else is None: a `gh repo sync … && git … pull`, which signs in
    to GitHub; a pull of another path than the item's; a remote that reads as an option; a line
    `shlex` cannot split. An item that is not exactly this is never run by the batch tool.
    """
    if not command or not path:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    head = list(PULL_PREFIX) + [path] + list(PULL_WORDS)
    if words[: len(head)] != head:
        return None
    rest = words[len(head) :]
    if not rest:
        return list(PULL_WORDS)
    if len(rest) == 2 and rest[1] == PROJECT_REF and REMOTE_NAME.match(rest[0]):
        return list(PULL_WORDS) + rest
    return None


def pull_paths(row: Mapping[str, Any]) -> List[str]:
    """The paths of a row's items whose command is a fast-forward pull of that path, in order."""
    found: List[str] = []
    for entry in row.get("items", []) or []:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path", ""))
        if path and path not in found and ff_only_pull(str(entry.get("command", "")), path):
            found.append(path)
    return found


def batch_command(paths: Sequence[str], entry_point: str = SIDECAR_ENTRY_POINT) -> str:
    """`managed_python3 <batch_pull.py> --path <p> …`, each value quoted, or "" for no paths."""
    if not paths:
        return ""
    parts = [INTERPRETER, shell_argument(entry_point)]
    for path in paths:
        parts += ["--path", shell_argument(path)]
    return shell_command(*parts)


def attach(rows: Sequence[Dict[str, Any]]) -> None:
    """Put a batch command on each row with at least one fast-forward pull item, and on no other.

    Removed from a row that has none, so a row a re-check emptied of its pulls does not keep a
    line naming paths it no longer lists.
    """
    for row in rows:
        command = batch_command(pull_paths(row))
        if command:
            row[BATCH_COMMAND_KEY] = command
        else:
            row.pop(BATCH_COMMAND_KEY, None)
