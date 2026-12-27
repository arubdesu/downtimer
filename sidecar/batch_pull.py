#!/usr/bin/env managed_python3
"""Run the fast-forward pulls of the findings a person selected, one supervised batch.

The one program in Downtimer that changes the disk, and only when a person runs it. The daemon
and the app hand over commands and run none (decision *The batch tool runs fast-forward pulls
only, one per host at a time*). Started from Terminal with the line the Resolutions window's
*Copy Batch Command* copies, or typed: `--path` once per selected item.

Per item, in order: find it in resolutions.json, re-check it with the window's own re-check
(`resolutions.recheck_category`, measured and not published), and plan it. Only an item whose
fresh command is exactly `git -C <path> pull --ff-only [<remote> HEAD]` is pulled; a cleared
item is skipped and said so, and anything else is listed with its command, for pasting.
`--dry-run` stops after the plan. Pulls run one at a time, hosts interleaved, with `--pause`
seconds between two pulls to one host, and the run stops at the first rate-limit answer.
Every result is logged and recorded in `batch-pull.json` under the support directory; the rows
clear on the window's next re-check. docs/exit-codes.md's *Error handling and exit code map* lists
the exit codes.
"""

import argparse
import contextlib
import os
import re
import sys
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypedDict

# The daemon's modules, beside this directory in a checkout and in the bundle alike
# (`Contents/Resources/daemon` and `Contents/Resources/sidecar`).
DAEMON_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "daemon")
if DAEMON_DIR not in sys.path:
    sys.path.insert(0, DAEMON_DIR)

import artifacts  # noqa: E402
import batch_handover  # noqa: E402
import checks_git  # noqa: E402
import child_usage  # noqa: E402
import cli_tools  # noqa: E402
import dependencies  # noqa: E402
import dtcommon  # noqa: E402
import dtconfig  # noqa: E402
import resolutions  # noqa: E402
import ssh_multiplex  # noqa: E402

# Fatal exits, ascending in the order `main` can first reach them. 1 is also Python's own exit
# for an uncaught exception, which includes the daemon's modules failing to import.
EXIT_UNEXPECTED = 1
EXIT_USAGE = 2  # argparse's own
EXIT_BAD_CONFIG = 3
EXIT_REPORT_UNREADABLE = 4
EXIT_NO_GIT = 5
EXIT_GIT_LIGHT_RUNNING = 6
EXIT_RATE_LIMITED = 7
EXIT_PULL_FAILED = 8

LOG_LABEL = "batch"
# Two seconds between pulls to one host, one pull at a time. Nobody has measured what GitHub or
# a self-hosted GitLab tolerates for pulls (T20 asks for that before numbers are chosen), so the
# default is set against what these hosts already take from this Mac without a recorded refusal:
# the Git light asks them with up to six `ls-remote`s at once (PARALLEL_WORKER_CEILING), so one
# at a time with a pause is well under that, and 31 pulls to one host add a minute of pauses.
DEFAULT_PAUSE_SECONDS = 2.0
# The Git light's run lock: while it is held a light is reading the repos these pulls move, and
# while this run holds it the light's scheduled run does nothing and runs at its next interval.
LOCK_LIGHT = "git"
# A pull of a large repo is minutes, not the 30s an inspection gets.
PULL_TIMEOUT_SECONDS = 600
REMOTE_URL_TIMEOUT_SECONDS = 30
UNREAD_HOST = "(host not read)"
# git's own wording for an HTTP 429 over https, beside the daemon's refusal pattern
# (`cli_tools.GITHUB_REFUSAL`: `status code 403|429`, or a body saying `rate limit`).
GIT_HTTP_REFUSAL = re.compile(r"returned error: 429\b")
RECORD_FILENAME = "batch-pull.json"
RECORD_SCHEMA = 1
RECORD_RUNS_KEPT = 20
OUTPUT_KEPT_CHARACTERS = 2000

# What happened to each selected item.
NOT_IN_REPORT = "not in the report"
NOT_RECHECKED = "not re-checked"
REFILED = "filed elsewhere"
CLEARED = "already cleared"
NOT_RUN = "not run by the batch tool"
PLANNED = "planned"
PULLED = "pulled"
FAILED = "failed"
REFUSED = "refused"
LEFT = "left"

Recheck = Callable[..., Tuple[List[Any], str, bool]]
Runner = Callable[..., Tuple[int, str, str]]


class Item(TypedDict):
    """One selected path and what the batch did with it."""

    path: str
    category: str
    command: str
    verdict: str
    note: str
    host: str
    pull: List[str]
    exit_code: int
    output: str


def main(
    argv: List[str],
    recheck: Recheck = resolutions.recheck_category,
    runner: Runner = dtcommon.run,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    verify: Callable[[str, Dict[str, Any]], Tuple[bool, str]] = dependencies.verify_dependency,
) -> int:
    """Parse, read, re-check, plan, then pull. The keywords are for tests' fakes."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--path", action="append", required=True, help="a selected item's path")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and run nothing")
    parser.add_argument(
        "--pause",
        type=float,
        default=DEFAULT_PAUSE_SECONDS,
        help="seconds between two pulls to one host (default %(default)s)",
    )
    parser.add_argument("--config", default=dtconfig.DEFAULT_CONFIG_PATH, help="config JSON path")
    parser.add_argument("--status", default=None, help="the status.json whose directory to use")
    arguments = parser.parse_args(argv)
    if arguments.pause < 0:
        parser.error("--pause cannot be negative")
    started_utc = dtcommon.utc_stamp()
    started = clock()
    log_error = dtcommon.open_log_file(LOG_LABEL)
    if log_error:
        dtcommon.log("batch: log file unavailable, logging to stdout only: " + log_error)
    config, config_error = dtconfig.load_config(arguments.config)
    if config_error:
        dtcommon.log("batch: FATAL config: " + config_error)
        return EXIT_BAD_CONFIG
    status_path = os.path.expanduser(arguments.status or str(config["status_path"]))
    dtconfig.relocate_status(config, status_path)
    support_dir = os.path.dirname(status_path)
    report_path = os.path.join(support_dir, resolutions.RESOLUTIONS_FILENAME)
    report, report_error = artifacts.load(report_path, resolutions.RESOLUTIONS_SCHEMA)
    if report_error:
        dtcommon.log("batch: FATAL {}".format(report_error))
        return EXIT_REPORT_UNREADABLE
    git_path = dependencies.resolve_path("git", config)
    if not os.access(git_path, os.X_OK):
        dtcommon.log("batch: FATAL git is not executable at {}".format(git_path))
        return EXIT_NO_GIT
    # The Git light's own check: the signature pin is evaluated before git is ever run, so a
    # replaced binary refuses the batch the way it refuses the light.
    git_ok, git_detail = verify("git", config)
    if not git_ok:
        dtcommon.log("batch: FATAL git refused: {}".format(git_detail))
        return EXIT_NO_GIT
    # Order-preserving dedup of the selection.
    selection = list(dict.fromkeys(arguments.path))
    with contextlib.ExitStack() as stack:
        if not arguments.dry_run:
            holder = stack.enter_context(artifacts.run_lock(support_dir, LOCK_LIGHT))
            if holder:
                dtcommon.log("batch: FATAL the Git light is running ({})".format(holder))
                return EXIT_GIT_LIGHT_RUNNING
        rows = [row for row in report.get("resolutions", []) if isinstance(row, dict)]
        dtcommon.log("batch: re-checking {}".format(dtcommon.counted(len(selection), "item")))
        items = [plan_item(path, rows, config, status_path, recheck) for path in selection]
        planned = order_by_host(
            [item for item in items if item["verdict"] == PLANNED], git_path, runner
        )
        print_plan(items, planned, arguments.pause, arguments.dry_run)
        stopped_by = ""
        if not arguments.dry_run and planned:
            stopped_by = run_pulls(planned, git_path, arguments.pause, runner, sleep, clock)
        record_run(support_dir, started_utc, arguments.dry_run, arguments.pause, stopped_by, items)
    print_summary(items, stopped_by, arguments.dry_run, clock() - started)
    if stopped_by:
        return EXIT_RATE_LIMITED
    if any(item["verdict"] == FAILED for item in items):
        return EXIT_PULL_FAILED
    return 0


def plan_item(
    path: str,
    rows: List[Dict[str, Any]],
    config: Dict[str, Any],
    status_path: str,
    recheck: Recheck,
) -> Item:
    """Find `path` in the report, re-check it, and decide whether its fresh command is a pull."""
    item: Item = {
        "path": path,
        "category": "",
        "command": "",
        "verdict": NOT_IN_REPORT,
        "note": "",
        "host": "",
        "pull": [],
        "exit_code": -1,
        "output": "",
    }
    located = locate(path, rows)
    if located is None:
        return item
    item["category"], item["command"] = located
    refiled: Dict[str, Dict[str, Any]] = {}
    fresh, note, verified = recheck(item["category"], config, status_path, path, refiled, None)
    if not verified:
        # A re-check that could not look acts on nothing: rule 2's corollary.
        item["verdict"], item["note"] = NOT_RECHECKED, note
        return item
    if path in refiled:
        item["verdict"] = REFILED
        return item
    entry = fresh_entry(path, item["category"], fresh)
    if entry is None:
        item["verdict"] = CLEARED
        return item
    item["command"] = str(entry.get("command", ""))
    pull = batch_handover.ff_only_pull(item["command"], path)
    if pull is None:
        item["verdict"] = NOT_RUN
        return item
    item["verdict"], item["pull"] = PLANNED, pull
    return item


def locate(path: str, rows: List[Dict[str, Any]]) -> Optional[Tuple[str, str]]:
    """(category, command) of the report's item at `path`, a pull item's first, or None."""
    found: List[Tuple[str, str]] = []
    for row in rows:
        for entry in row.get("items", []) or []:
            if isinstance(entry, dict) and str(entry.get("path", "")) == path:
                found.append((str(row.get("category", "")), str(entry.get("command", ""))))
    # A pull item before any other row that names the same path, else the first.
    pulls = [pair for pair in found if batch_handover.ff_only_pull(pair[1], path)]
    ranked = pulls + found
    return ranked[0] if ranked else None


def fresh_entry(path: str, category: str, rows: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """The re-checked item at `path` in `category`, or None when the re-check left none."""
    for row in rows:
        if not isinstance(row, dict) or row.get("category") != category:
            continue
        for entry in row.get("items", []) or []:
            if isinstance(entry, dict) and str(entry.get("path", "")) == path:
                return entry
    return None


def order_by_host(planned: List[Item], git_path: str, runner: Runner) -> List[Item]:
    """Each item's host read, then the items interleaved across hosts, selection order kept."""
    by_host: Dict[str, List[Item]] = {}
    for item in planned:
        item["host"] = remote_host(item, git_path, runner)
        by_host.setdefault(item["host"], []).append(item)
    ordered: List[Item] = []
    queues = list(by_host.values())
    while any(queues):
        for queue in queues:
            if queue:
                ordered.append(queue.pop(0))
    return ordered


def remote_host(item: Item, git_path: str, runner: Runner) -> str:
    """The host the pull would ask: the URL git expands for its remote, read without asking it.

    `ls-remote --get-url` applies `insteadOf` and talks to nobody; with no remote named it takes
    the current branch's, or origin, which is the remote a bare `git pull` asks.
    """
    remote = item["pull"][2:3]
    argv, environment = checks_git.hardened_command(["ls-remote", "--get-url"] + remote, git_path)
    code, stdout, _ = runner(
        argv, timeout=REMOTE_URL_TIMEOUT_SECONDS, cwd=item["path"], extra_env=environment
    )
    url = stdout.strip() if code == 0 else ""
    if "://" in url:
        host = urllib.parse.urlsplit(url).hostname or ""
    else:
        destination = ssh_multiplex.ssh_destination(url) if url else None
        host = destination[1].rsplit("@", 1)[-1] if destination else ""
    return host.lower() or UNREAD_HOST


def print_plan(items: List[Item], planned: List[Item], pause: float, dry_run: bool) -> None:
    """What will run, in order, and what will not, each with its reason."""
    dtcommon.log(
        "batch: plan: {} to pull, one at a time, {:.1f}s between pulls to one host{}".format(
            len(planned), pause, " (dry run: nothing runs)" if dry_run else ""
        )
    )
    if planned and not dry_run:
        dtcommon.log(
            "batch: each pull signs in with your own git credentials (a credential helper or "
            "an ssh key) and is never answered a prompt: one that needs one fails"
        )
    for index, item in enumerate(planned, start=1):
        line = "{}. {} [{}]: {}".format(index, item["path"], item["host"], item["command"])
        dtcommon.log("batch:   " + line)
    for item in items:
        if item["verdict"] == PLANNED:
            continue
        detail = item["command"] if item["verdict"] == NOT_RUN else item["note"]
        suffix = ": " + detail if detail else ""
        dtcommon.log("batch:   {}: {}{}".format(item["verdict"], item["path"], suffix))


def run_pulls(
    planned: List[Item],
    git_path: str,
    pause: float,
    runner: Runner,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> str:
    """Pull each planned item, pausing per host; the refusal line that stopped it, or ""."""
    finished_at: Dict[str, float] = {}
    for index, item in enumerate(planned):
        since = finished_at.get(item["host"])
        if since is not None and clock() - since < pause:
            sleep(pause - (clock() - since))
        # `fetch.all` off and no submodule fetched: the output is cleaned against the one remote
        # the pull asks, and another remote's or a submodule's URL may hold a token. The flag
        # outranks `submodule.recurse=true` in the operator's config too, so a checkout set to
        # update its submodules on every pull has them left at their old commits: run
        # `git submodule update` there after the batch.
        pull = item["pull"]
        argv, environment = checks_git.hardened_command(
            ["-c", "fetch.all=false", *pull[:1], "--no-recurse-submodules", *pull[1:]], git_path
        )
        code, stdout, stderr = runner(
            argv, timeout=PULL_TIMEOUT_SECONDS, cwd=item["path"], extra_env=environment
        )
        finished_at[item["host"]] = clock()
        item["exit_code"] = code
        # A pull names its URL, failed or not ("From <url>"), and the URL can contain a token:
        # neither the stored output nor the logged refusal may. The URL git used is the one an
        # `insteadOf` rule rewrote, which can hold a token in its path, so it is replaced by the
        # configured one first.
        configured, effective = pull_urls(item, git_path, runner)
        item["output"] = checks_git.without_rewritten_url(stdout + stderr, configured, effective)[
            -OUTPUT_KEPT_CHARACTERS:
        ]
        refusal = (
            checks_git.without_rewritten_url(
                refusal_line(stdout + "\n" + stderr), configured, effective
            )
            if code != 0
            else ""
        )
        item["verdict"] = PULLED if code == 0 else REFUSED if refusal else FAILED
        dtcommon.log("batch: {}: {} (exit {})".format(item["verdict"], item["path"], code))
        if refusal:
            dtcommon.log("batch: stopping: {} refused: {}".format(item["host"], refusal))
            for left in planned[index + 1 :]:
                left["verdict"] = LEFT
            return refusal
    return ""


def pull_urls(item: Item, git_path: str, runner: Runner) -> Tuple[str, str]:
    """(the configured URL, the URL git used) of the remote `item`'s pull asked, read without
    asking it; "" for either that does not read.

    The pull's own remote when it names one, else the current branch's `branch.<name>.remote`,
    else origin, which is the remote a bare `git pull` asks.
    """

    def read(arguments: List[str]) -> str:
        argv, environment = checks_git.hardened_command(arguments, git_path)
        code, stdout, _ = runner(
            argv, timeout=REMOTE_URL_TIMEOUT_SECONDS, cwd=item["path"], extra_env=environment
        )
        return stdout if code == 0 else ""

    remote = item["pull"][2] if len(item["pull"]) > 2 else ""
    if not remote:
        branch = read(["symbolic-ref", "--quiet", "--short", "HEAD"]).strip()
        if branch:
            remote = read(["config", "--get", "branch.{}.remote".format(branch)]).strip()
        remote = remote or "origin"
    if remote.startswith("-"):
        # A name from the checkout's config that reads as an option is asked nothing.
        return "", ""
    effective = read(["ls-remote", "--get-url", remote]).strip()
    configured = checks_git.first_line(
        read(["config", "--get-all", "remote.{}.url".format(remote)])
    )
    return configured, effective


def refusal_line(output: str) -> str:
    """The first line of a failed pull's output that is a rate-limit answer, or ""."""
    for line in output.splitlines():
        if cli_tools.GITHUB_REFUSAL.search(line) or GIT_HTTP_REFUSAL.search(line):
            return line.strip()
    return ""


def record_run(
    support_dir: str,
    started_utc: str,
    dry_run: bool,
    pause: float,
    stopped_by: str,
    items: List[Item],
) -> None:
    """Append this run to `batch-pull.json`, keeping the last RECORD_RUNS_KEPT runs."""
    path = os.path.join(support_dir, RECORD_FILENAME)
    runs = artifacts.previous(path, RECORD_SCHEMA, "runs")[-(RECORD_RUNS_KEPT - 1) :]
    runs.append(
        {
            "started_utc": started_utc,
            "finished_utc": dtcommon.utc_stamp(),
            "dry_run": dry_run,
            "pause_seconds": pause,
            "stopped_by": stopped_by,
            "items": items,
        }
    )
    artifacts.publish_or_log(path, RECORD_SCHEMA, {"runs": runs}, "batch: record")


def print_summary(items: List[Item], stopped_by: str, dry_run: bool, seconds: float) -> None:
    """Counts per verdict, then the commands left for pasting."""
    counts: Dict[str, int] = {}
    for item in items:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    # "3 pulled, 1 already cleared", in the order verdicts were first met.
    tally = ", ".join("{} {}".format(count, verdict) for verdict, count in counts.items())
    dtcommon.log(
        "batch: {}{}{} ({:.1f}s)".format(
            "dry run: " if dry_run else "",
            tally or "nothing selected",
            "; stopped on a rate-limit answer" if stopped_by else "",
            seconds,
        )
    )
    for item in items:
        if item["verdict"] in (NOT_RUN, LEFT, FAILED, REFUSED) and item["command"]:
            dtcommon.log("batch: to paste ({}): {}".format(item["verdict"], item["command"]))


if __name__ == "__main__":
    # Its children run in sessions of their own, so a stop meant for this process stops them too.
    child_usage.stop_children_on_signals()
    sys.exit(main(sys.argv[1:]))
