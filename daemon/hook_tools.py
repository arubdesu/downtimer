"""Pre-commit hook tools: the local programs a `language: system` hook runs, found and read offline.

The pin audit compares `rev:` pins with upstream and says nothing about a hook that runs a tool
already on the Mac: `entry: pylint` with `language: system` (`unsupported` since pre-commit 4.4,
which still accepts the old name). Those tools gate every commit at whatever version is
installed, and nothing else here reads them.

For each repo the git light walks and the *Tools* column ticks (`GitToolchainRepos`), outside
autopkg's recipe checkouts, this reads
`.pre-commit-config.yaml`, takes the first word of every such hook's `entry:`, and looks for it
where the operator decided (review 08): the repo's `.venv`, then each virtualenv
`GitHookToolVirtualenvs` lists, then the search path. The first executable file found is the one
pre-commit runs, and the item says which place answered. A name found nowhere, or only as a link
to nothing, is *missing*, never current.

**Nothing is executed.** The version comes from the hash-checked pip `RECORD` beside the file,
then from the readers `binary_version.read_version_without_executing` layers, with no receipt
lookup: a receipt is a `pkgutil` spawn, and a pip tool has none. The interpreter is read from the
file's first line, the way pre-commit reads it before running the hook: an interpreter that is
gone is its own state, listed with no version beside it, because a version printed beside it would
read as healthy (rule 2). It fails nothing: no hook-tool state does.

**What the window shows.** Only what downtimer knows a fix for (`shown`): a gone interpreter,
listed so the dead executable is not lost (its removal is a to-do of its own), and a tool behind
whose virtualenv
downtimer found and whose pip distribution it read, so `<venv>/bin/python -m pip install -U <dist>`
is the fix (`pip_command`). Every other state is hidden and counted.

**The upstream half asks nobody.** A figure comes only from light 3's `cli-upstream-versions.json`,
for a tool of the same name, with the date it was fetched. Most hook tools have no figure there,
so most read *not compared*: the processor T35 describes, which would report each hook tool's
upstream release, is not built.

**The YAML is read by lines, and refuses what it cannot read.** The daemon has no YAML parser, and
a config is a list of block mappings in practice. A hook written as a flow mapping
(`- {id: x, entry: y}`) or with a tab in its indentation makes the whole config *not read*, said
on the row, rather than read partly and counted as clean.
"""

import os
import re
import shlex
from typing import Any, Dict, List, Optional, Sequence, Tuple, TypedDict

import artifacts
import binary_version
import cli_tools
import dtconfig
from resolution_model import shell_argument, shell_command

CONFIG_NAME = ".pre-commit-config.yaml"
REPO_VENV = ".venv"
# pre-commit 4.4 renamed `system` to `unsupported` and maps the old name onto the new one.
SYSTEM_LANGUAGES = ("system", "unsupported")

STATE_INTERPRETER_MISSING = "interpreter_missing"
STATE_MISSING = "missing"
STATE_BEHIND = "behind"
STATE_CURRENT = "current"
STATE_OS_OWNED = "os_owned"
STATE_VERSION_UNKNOWN = "version_unknown"
STATE_UPSTREAM_UNKNOWN = "upstream_unknown"
# The entry names no tool: it runs a shell, an interpreter, or the repo's own script.
STATE_NOT_A_TOOL = "not_a_tool"
STATE_CONFIG_UNREAD = "config_unread"
# Every state, in the order the details list them. None fails a light.
STATES = (
    STATE_INTERPRETER_MISSING,
    STATE_MISSING,
    STATE_BEHIND,
    STATE_VERSION_UNKNOWN,
    STATE_UPSTREAM_UNKNOWN,
    STATE_NOT_A_TOOL,
    STATE_CONFIG_UNREAD,
    STATE_OS_OWNED,
    STATE_CURRENT,
)

FOUND_REPO_VENV = "the repo's .venv"
FOUND_LISTED = "listed virtualenv"
FOUND_SEARCH_PATH = "the search path"
FOUND_ENTRY_PATH = "the entry's own path"

# Where the search path came from, said beside every item it answered.
PATH_CONFIGURED = "AutopkgCliSearchPath"
PATH_LIGHT_3 = "light 3's last login-shell read"
PATH_GUESS = "the built-in order, since light 3 has not recorded one"

# First words that run something else rather than name a tool. The shell or interpreter itself is
# macOS's or a manager's, and the program it runs is in its arguments, which this does not parse.
RUNNERS = frozenset({"bash", "sh", "zsh", "dash", "ksh", "fish", "env", "perl", "ruby", "node"})
PYTHON_RUNNER = re.compile(r"python(\d+(\.\d+)?)?")

KEY_LINE = re.compile(
    r"^(?P<indent> *)(?P<dash>- +)?(?P<key>[A-Za-z_][\w-]*) *:(?: +(?P<value>.*))?$"
)
FLOW_ITEM = re.compile(r"^ *- *\{")
BLOCK_INDICATOR = re.compile(r"^[>|][+-]?\d*$")
SHEBANG_READ_BYTES = 1024
# pip's form for an interpreter path a kernel cannot take on a `#!` line (a space, or too long):
# `#!/bin/sh` and then `'''exec' "<python>" "$0" "$@"` on the second line.
PIP_SH_EXEC = re.compile(r"""^'''exec' "?([^"]+?)"? "\$0" "\$@"$""")


class HookTool(TypedDict):
    """One hook's tool in one repo, as found. `path` is empty when nothing was found."""

    repo: str
    config: str
    hook: str
    name: str
    state: str
    path: str
    found_in: str
    version: str
    version_source: str
    # The pip distribution whose hash-checked RECORD wrote the file, or "".
    distribution: str
    # The virtualenv that answered, the repo's `.venv` or a listed one, or "" for the search path.
    venv: str
    upstream: str
    upstream_fetched_epoch: int
    interpreter: str
    note: str


class Survey(TypedDict):
    """Every hook tool across the repos, and where the search path came from."""

    tools: List[HookTool]
    configs: int
    search_path_source: str


def listed_virtualenvs(config: Dict[str, Any]) -> List[str]:
    """`GitHookToolVirtualenvs`, tilde-expanded, blanks dropped."""
    listed = dtconfig.setting(config, "git", "hook_tool_virtualenvs") or []
    return [os.path.expanduser(str(entry).strip()) for entry in listed if str(entry).strip()]


def search_path(config: Dict[str, Any], support_dir: str) -> Tuple[List[str], str]:
    """(the search path a hook's tool is looked up on, where it came from).

    Never asks the shell: that runs the operator's profile, and light 3 already did, recording
    the order it resolved against in `cli-tools.json`. The configured list wins, as it does there.
    """
    configured = config.get("autopkg", {}).get("cli_search_path")
    if configured:
        return [os.path.expanduser(str(entry)) for entry in configured], PATH_CONFIGURED
    inventory, _ = cli_tools_inventory(support_dir)
    recorded = [str(entry) for entry in inventory.get("search_path") or [] if entry]
    if recorded:
        return recorded, PATH_LIGHT_3
    return [os.path.expanduser(entry) for entry in cli_tools.SEARCH_PATH_DEFAULT], PATH_GUESS


def cli_tools_inventory(support_dir: str) -> Tuple[Dict[str, Any], str]:
    """Light 3's published inventory, or ({}, why) when there is none to read."""
    if not support_dir:
        return {}, "no support directory"
    return artifacts.load(
        os.path.join(support_dir, cli_tools.INVENTORY_FILENAME), cli_tools.INVENTORY_SCHEMA
    )


def strip_comment(line: str) -> str:
    """`line` without a YAML comment: a `#` at the start or after whitespace, outside quotes."""
    quote = ""
    for index, character in enumerate(line):
        if quote:
            if character == quote:
                quote = ""
        elif character in "'\"":
            quote = character
        elif character == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index]
    return line


def unquote(value: str) -> str:
    """A YAML scalar's text without its quotes, the two escapes a hook line uses undone."""
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return value


def continues(value: str) -> bool:
    """Whether a scalar starting with `value` goes on over the lines indented under it."""
    if not value:
        return False  # a nested mapping or list follows, which is read as lines of its own
    if BLOCK_INDICATOR.match(value):
        return True
    if value[0] in "'\"":
        return len(value) < 2 or value[-1] != value[0]
    if value[0] in "[{":
        return value.count(value[0]) > value.count("]" if value[0] == "[" else "}")
    return True  # a plain scalar may fold onto the next, more indented line


def parse_hooks(text: str) -> Tuple[List[Dict[str, str]], str]:
    """(every block mapping with its scalar keys, why the config was not read or "").

    A mapping starts at a `- key:` line and owns the keys at that key's column below it, until a
    line at a shallower column. Scalars may continue over more indented lines, folded with a
    space, block scalars (`>-`, `|`) included; comments inside a block scalar are text.
    """
    mappings: List[Dict[str, str]] = []
    # Open mappings, outermost first, each with the column its keys start at.
    stack: List[Tuple[int, Dict[str, str]]] = []
    pending: Optional[Tuple[Dict[str, str], str, int, List[str]]] = None

    def close_pending() -> None:
        if pending is None:
            return
        owner, key, _, parts = pending
        joined = " ".join(part for part in parts if part)
        if key in owner and BLOCK_INDICATOR.match(owner[key]):
            owner[key] = joined
        else:
            owner[key] = unquote(" ".join(part for part in [owner[key], joined] if part))

    for number, raw in enumerate(text.splitlines(), start=1):
        indent = len(raw) - len(raw.lstrip(" "))
        if pending is not None and (not raw.strip() or indent > pending[2]):
            pending[3].append(raw.strip())
            continue
        close_pending()
        pending = None
        line = strip_comment(raw).rstrip()
        if not line.strip():
            continue
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            return [], "line {} is indented with a tab".format(number)
        if FLOW_ITEM.match(line):
            return [], "line {} writes a hook as a flow mapping".format(number)
        matched = KEY_LINE.match(line)
        if not matched:
            continue  # a list entry such as an argument, or a line of a flow list
        column = len(matched.group("indent")) + len(matched.group("dash") or "")
        if matched.group("dash"):
            while stack and stack[-1][0] >= column:
                stack.pop()
            current: Dict[str, str] = {}
            mappings.append(current)
            stack.append((column, current))
        else:
            while stack and stack[-1][0] > column:
                stack.pop()
            if not stack or stack[-1][0] != column:
                continue  # a top-level key such as `repos:` or `default_stages:`
            current = stack[-1][1]
        value = (matched.group("value") or "").strip()
        if value.startswith("[{") or value.startswith("{"):
            return [], "line {} writes a mapping in flow style".format(number)
        current[matched.group("key")] = unquote(value) if not continues(value) else value
        if continues(value):
            pending = (current, matched.group("key"), column, [])
    close_pending()
    return mappings, ""


def system_hooks(config_path: str) -> Tuple[List[Dict[str, str]], str]:
    """(each `language: system` hook with an entry, why the config was not read or "")."""
    try:
        with open(config_path, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as error:
        return [], "not readable: {}".format(error.strerror or error)
    mappings, why = parse_hooks(text)
    if why:
        return [], why
    hooks = [
        mapping
        for mapping in mappings
        if mapping.get("language") in SYSTEM_LANGUAGES and mapping.get("entry")
    ]
    return hooks, ""


def entry_command(entry: str, repo: str) -> Tuple[str, str]:
    """(what the hook runs, "") for a tool, or ("", why it names none)."""
    try:
        words = shlex.split(entry)
    except ValueError as error:
        return "", "its entry does not split into words ({})".format(error)
    if not words:
        return "", "its entry is empty"
    first = words[0]
    if first in RUNNERS or os.path.basename(first) in RUNNERS:
        return "", "its entry runs {}, so the program it runs is an argument".format(first)
    if PYTHON_RUNNER.fullmatch(os.path.basename(first)):
        return "", "its entry runs {}, so the program it runs is an argument".format(first)
    if "/" in first:
        resolved = os.path.normpath(os.path.join(repo, os.path.expanduser(first)))
        inside = os.path.commonpath([resolved, repo]) == repo
        venv = os.path.join(repo, REPO_VENV)
        if inside and os.path.commonpath([resolved, venv]) != venv:
            return "", "its entry is the repo's own script"
        return resolved, ""
    return first, ""


def runnable(path: str) -> bool:
    """An executable file, a link's target followed: what pre-commit accepts as found."""
    return os.path.isfile(path) and os.access(path, os.X_OK)


def locate(
    name: str, repo: str, venvs: Sequence[str], path_entries: Sequence[str]
) -> Tuple[str, str, str, List[str]]:
    """(path, which place answered, its virtualenv or "", every link to nothing passed)."""
    dangling: List[str] = []
    repo_venv = os.path.join(repo, REPO_VENV)
    places: List[Tuple[str, str, str]] = [
        (os.path.join(repo_venv, "bin"), FOUND_REPO_VENV, repo_venv)
    ]
    # Two list comprehensions: each listed virtualenv's bin, then each search path directory.
    places += [(os.path.join(venv, "bin"), FOUND_LISTED + " " + venv, venv) for venv in venvs]
    places += [(directory, FOUND_SEARCH_PATH, "") for directory in path_entries]
    for directory, label, venv in places:
        candidate = os.path.join(directory, name)
        if runnable(candidate):
            return candidate, label, venv, dangling
        if os.path.islink(candidate) and not os.path.exists(candidate):
            dangling.append(candidate)
    return "", "", "", dangling


def interpreter_of(path: str, path_entries: Sequence[str]) -> Tuple[str, bool]:
    """(the interpreter the file's first line names, whether it is there) or ("", True).

    Read as pre-commit reads it before running a hook: `#!/usr/bin/env <name>` looks `<name>`
    up on the search path, and an absolute interpreter must be an executable file. A binary, or a
    script with no `#!`, has no interpreter to lose.
    """
    try:
        with open(path, "rb") as handle:
            head = handle.read(SHEBANG_READ_BYTES)
    except OSError:
        return "", True
    if not head.startswith(b"#!"):
        return "", True
    lines = head.decode("utf-8", "replace").splitlines()
    try:
        words = shlex.split(lines[0][2:].strip())
    except ValueError:
        words = lines[0][2:].split()
    if not words:
        return "", True
    if words[0] in ("/bin/sh", "/bin/bash") and len(lines) > 1:
        wrapped = PIP_SH_EXEC.match(lines[1].strip())
        if wrapped:
            return wrapped.group(1), runnable(wrapped.group(1))
    if os.path.basename(words[0]) == "env":
        names = [word for word in words[1:] if not word.startswith("-")]
        if not names:
            return words[0], runnable(words[0])
        found = [os.path.join(entry, names[0]) for entry in path_entries]
        return names[0], any(runnable(candidate) for candidate in found)
    return words[0], runnable(words[0])


def read_version(path: str, index: binary_version.DistInfoIndex) -> Tuple[str, str, str]:
    """(version, how it was read, pip distribution or ""), running nothing and asking no receipt."""
    version, distribution = binary_version.version_from_dist_info(path, index)
    if version:
        return version, binary_version.SOURCE_DIST_INFO, distribution
    version, source, _ = binary_version.read_version_without_executing(
        path, receipt_reader=cli_tools.no_receipt
    )
    return version, source, ""


def os_owned(path: str) -> bool:
    """Whether the file is macOS's own, which a macOS update moves and nothing else does."""
    return os.path.dirname(os.path.realpath(path)) in cli_tools.SYSTEM_BINARY_DIRS


def blank(repo: str, config: str, hook: str, name: str, state: str, note: str) -> HookTool:
    """A hook tool with nothing found or read yet."""
    return {
        "repo": repo,
        "config": config,
        "hook": hook,
        "name": name,
        "state": state,
        "path": "",
        "found_in": "",
        "version": "",
        "version_source": "",
        "distribution": "",
        "venv": "",
        "upstream": "",
        "upstream_fetched_epoch": 0,
        "interpreter": "",
        "note": note,
    }


def judge(
    tool: HookTool,
    command: str,
    venvs: Sequence[str],
    path_entries: Sequence[str],
    upstream: Dict[str, Dict[str, Any]],
    index: binary_version.DistInfoIndex,
) -> None:
    """Find `command` for `tool` and settle its state, in place."""
    venv = ""
    if os.path.isabs(command):
        path = command if runnable(command) else ""
        found_in = FOUND_ENTRY_PATH if path else ""
        dangling = [command] if os.path.islink(command) and not path else []
    else:
        path, found_in, venv, dangling = locate(command, tool["repo"], venvs, path_entries)
    if not path:
        tool["state"] = STATE_MISSING
        if dangling:
            tool["note"] = "only a link to nothing: " + ", ".join(dangling)
        return
    tool["path"], tool["found_in"], tool["venv"] = path, found_in, venv
    interpreter, present = interpreter_of(path, path_entries)
    tool["interpreter"] = interpreter
    if not present:
        tool["state"] = STATE_INTERPRETER_MISSING
        return
    if os_owned(path):
        tool["state"] = STATE_OS_OWNED
        return
    tool["version"], tool["version_source"], tool["distribution"] = read_version(path, index)
    if not tool["version"]:
        tool["state"] = STATE_VERSION_UNKNOWN
        return
    figure = upstream.get(tool["name"]) or {}
    tool["upstream"] = str(figure.get("upstream_version") or "")
    fetched = figure.get("fetched_epoch")
    tool["upstream_fetched_epoch"] = fetched if isinstance(fetched, int) else 0
    currency = cli_tools.compare_currency(tool["version"], tool["upstream"])
    tool["state"] = {
        cli_tools.CURRENCY_BEHIND: STATE_BEHIND,
        cli_tools.CURRENCY_CURRENT: STATE_CURRENT,
    }.get(currency, STATE_UPSTREAM_UNKNOWN)


def survey(config: Dict[str, Any], repos: Sequence[str], support_dir: str) -> Survey:
    """Every `language: system` hook's tool in `repos`, found and judged.

    One per repo and tool name, the first hook naming it standing for the rest: two hooks
    running `pylint` run the same file. A repo with no config contributes nothing.
    """
    venvs = listed_virtualenvs(config)
    path_entries, path_source = search_path(config, support_dir)
    upstream = cli_tools.load_upstream_cache(support_dir, include_stale=True) if support_dir else {}
    index: binary_version.DistInfoIndex = {}
    tools: List[HookTool] = []
    configs = 0
    for repo in repos:
        config_path = os.path.join(repo, CONFIG_NAME)
        if not os.path.isfile(config_path):
            continue
        configs += 1
        hooks, why = system_hooks(config_path)
        if why:
            tools.append(blank(repo, config_path, "", "", STATE_CONFIG_UNREAD, why))
            continue
        seen: set[str] = set()
        for hook in hooks:
            hook_id = hook.get("id", "")
            command, why_not = entry_command(hook["entry"], repo)
            if not command:
                tools.append(blank(repo, config_path, hook_id, "", STATE_NOT_A_TOOL, why_not))
                continue
            name = os.path.basename(command)
            if command in seen:
                continue
            seen.add(command)
            tool = blank(repo, config_path, hook_id, name, STATE_MISSING, "")
            judge(tool, command, venvs, path_entries, upstream, index)
            tools.append(tool)
    return {"tools": tools, "configs": configs, "search_path_source": path_source}


def pip_command(tool: HookTool) -> str:
    """The line that upgrades a tool behind, or "" when downtimer does not know one that works.

    Only for a tool a virtualenv downtimer found answered, whose distribution a hash-checked
    RECORD named: that venv's own interpreter runs pip, so the upgrade lands where the commit
    finds the tool. A tool from the search path has no installer downtimer can name.
    """
    if tool["state"] != STATE_BEHIND or not tool["venv"] or not tool["distribution"]:
        return ""
    return shell_command(
        shell_argument(os.path.join(tool["venv"], "bin", "python")),
        "-m pip install -U",
        shell_argument(tool["distribution"]),
    )


def shown(tool: HookTool) -> bool:
    """Whether the window lists this tool: a gone interpreter, or a tool behind with a known fix.

    Current and macOS's own are confirmations, never counted. Everything else is hidden and
    counted by `hidden`: an entry naming no tool, a tool missing, a version or an upstream
    figure not read, a config not read, and a tool behind that no known installer owns.
    """
    return tool["state"] == STATE_INTERPRETER_MISSING or bool(pip_command(tool))


def hidden(tools: Sequence[HookTool]) -> int:
    """How many tools are neither shown nor confirmed: the count the rows' note says."""
    return sum(
        not shown(tool) and tool["state"] not in (STATE_CURRENT, STATE_OS_OWNED) for tool in tools
    )


def counts(found: Survey) -> Dict[str, int]:
    """How many hook tools are in each state, every state present."""
    tally = dict.fromkeys(STATES, 0)
    for tool in found["tools"]:
        tally[tool["state"]] = tally.get(tool["state"], 0) + 1
    return tally


def describe(tool: HookTool) -> str:
    """One line for the light's details and a row's item: the tool, its state, who answered."""
    repo = os.path.basename(tool["repo"].rstrip(os.sep))
    subject = "{} in {}".format(tool["name"] or tool["hook"] or CONFIG_NAME, repo)
    if tool["state"] == STATE_CONFIG_UNREAD:
        return "{}: {} not read: {}".format(repo, CONFIG_NAME, tool["note"])
    if tool["state"] == STATE_NOT_A_TOOL:
        return "{} (hook {}): {}".format(repo, tool["hook"], tool["note"])
    if tool["state"] == STATE_MISSING:
        looked = "looked in the repo's .venv, the listed virtualenvs and the search path"
        return "{}: missing; {}{}".format(
            subject, looked, "; " + tool["note"] if tool["note"] else ""
        )
    where = "{}, from {}".format(tool["path"], tool["found_in"])
    if tool["state"] == STATE_INTERPRETER_MISSING:
        return "{}: its interpreter {} is gone ({})".format(subject, tool["interpreter"], where)
    if tool["state"] == STATE_OS_OWNED:
        return "{}: macOS's own ({})".format(subject, where)
    if tool["state"] == STATE_VERSION_UNKNOWN:
        return "{}: version not readable without running it ({})".format(subject, where)
    version = "{} ({})".format(tool["version"], tool["version_source"])
    if tool["state"] == STATE_UPSTREAM_UNKNOWN:
        return "{}: {}, upstream unknown ({})".format(subject, version, where)
    return "{}: {}, {} upstream {} ({})".format(
        subject,
        version,
        "behind" if tool["state"] == STATE_BEHIND else "current against",
        tool["upstream"],
        where,
    )
