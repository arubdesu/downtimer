"""The `pre-commit` category's hook-tool rows, built from a fresh `hook_tools.survey`.

Live, like the light's own read: the same repos (`checks_git.hook_tool_repos`, the ones the *Tools*
column ticks), the same search path and the same states, so Re-check This, which rebuilds the
`pre-commit` rows, sees a reinstalled tool at once. Two rows at most, neither blocking: a tool
whose interpreter is gone, listed so the dead executable is not lost, and a tool behind with the
pip line that upgrades it in the virtualenv that answered. Every other state is hidden and only
counted (`hook_tools.hidden`), which the caller says beside the rows: decision *A pre-commit or
Terraform item is shown only when downtimer knows its fix*.
"""

import os
from typing import Any, Dict, List, Tuple

import checks_git
import hook_tools
from resolution_model import TIER_PER_ITEM, Resolution, item, make_resolution

CATEGORY = "pre-commit"


def resolve(config: Dict[str, Any]) -> Tuple[List[Resolution], int]:
    """(the hook-tool rows for this Mac now, how many tools were found and not shown)."""
    repos = checks_git.hook_tool_repos(config)
    if not repos:
        return [], 0
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path") or "")))
    found = hook_tools.survey(config, repos, support_dir)
    # Two list comprehensions over the shown tools, split by the row they belong on.
    broken = [
        tool for tool in found["tools"] if tool["state"] == hook_tools.STATE_INTERPRETER_MISSING
    ]
    upgradable = [tool for tool in found["tools"] if hook_tools.pip_command(tool)]
    rows: List[Resolution] = []
    if broken:
        rows.append(
            make_resolution(
                category=CATEGORY,
                walkthrough="precommit-hook-tools",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pre-commit.hook-tool-interpreter-missing",
                detail=(
                    "Each tool below is the file pre-commit finds for its hook's entry, and the "
                    "interpreter its first line names is not there, so the hook fails on the next "
                    "commit. Usually a Python upgrade removed the version the tool was installed "
                    "under. Reinstall the tool with the pip of a Python that exists, into the "
                    "repo's .venv or a virtualenv listed in GitHookToolVirtualenvs, or delete the "
                    "stale copy so the next place answers. Nothing fails over this."
                ),
                count=len(broken),
                command_note=(
                    "No command is offered: which Python and which virtualenv the tool belongs "
                    "in is your choice, and a reinstall runs that package's install code."
                ),
                items=[item(hook_tools.describe(tool), tool["path"]) for tool in broken],
            )
        )
    if upgradable:
        rows.append(
            make_resolution(
                category=CATEGORY,
                walkthrough="precommit-hook-tools",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                key="pre-commit.hook-tool-behind",
                detail=(
                    "The installed version, read without running the tool, is below the upstream "
                    "figure light 3 last read for a command-line tool of the same name. Each item "
                    "upgrades it with the pip of the virtualenv the hook finds it in, so the "
                    "commit runs the new one. Nothing fails over this."
                ),
                count=len(upgradable),
                command_note=(
                    "Runs that package's install code from PyPI. Commit afterwards to see the hook "
                    "run with the new version."
                ),
                items=[
                    item(hook_tools.describe(tool), tool["path"], hook_tools.pip_command(tool))
                    for tool in upgradable
                ],
            )
        )
    return rows, hook_tools.hidden(found["tools"])
