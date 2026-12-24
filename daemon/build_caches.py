"""Build and tool caches: Bazel, Go, pip, npm and pre-commit, each measured against its own
threshold, with that tool's own cleanup command (decision *Each build and tool cache is its own
optional category, with its own threshold, and orphans at any size*).

Light 3 surveys them and publishes `build-caches.json`; the report reads that, so a report
build walks nothing and runs nothing. Re-check This walks one cache again live, with the location
last asked (`cache_locations.locations(ask=False)`), and writes its survey back.

Each cache is a category of its own, drawn only while it has rows: *Bazel cache*, *Go cache*,
*pip cache*, *npm cache*. pre-commit's row stays in *Pre-commit*. None blocks a light (rule 1):
nothing about a cache is out of date.

What a line is, per tool:

  Bazel       one output base per workspace path. A base whose workspace still exists gets
              `cd <workspace> && bazel clean --expunge_async` while the root is over its
              threshold. A base whose workspace is gone (its `README`'s `WORKSPACE:` line, or
              `DO_NOT_BUILD_HERE`, names a path that does not exist on a mounted volume) and
              whose server pid is not alive is an orphan, listed at any size with
              `chmod -R u+w <dir> && rm -rf <dir>`: Bazel can clean only from inside the
              workspace, and it writes read-only files. A `<md5>_tmp_*` sibling is an async
              clean still deleting, listed nowhere. `cache/` and `install/` count toward the
              total and get no line, since Bazel has no command for them.
  Go, pip,    the whole cache, one line, with `go clean -cache`, `pip cache purge` or
  npm         `npm cache clean --force`, while it is over its threshold.
  pre-commit  `pre-commit gc` while the store is over its threshold or `db.db` lists a config
              whose file is gone, at any size.

A line that frees less than `operator_cache.LISTED_FLOOR_BYTES` (100 MB) is not listed, except an
orphan, which frees what nothing can read again whatever its size.

Unknown is not zero (rule 2): a location an ask could not establish is a row saying so; an
entry that does not read makes a total a floor, and a floor under the threshold is not measured.
"""

import os
import re
import sqlite3
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple, TypedDict, cast

import artifacts
import cache_locations
import cache_prune
import clones
import dtcommon
import dtconfig
import operator_cache
from resolution_model import (
    TIER_PER_ITEM,
    Resolution,
    ResolutionItem,
    item,
    make_resolution,
    shell_argument,
    shell_command,
)

SURVEY_NAME = "build-caches.json"
SURVEY_SCHEMA = 1
# The caches with a category of their own, in sidebar order; pre-commit's row is in its own.
CATEGORY_BY_TOOL = {
    "bazel": "bazel-cache",
    "go": "go-cache",
    "pip": "pip-cache",
    "npm": "npm-cache",
}
TOOL_BY_CATEGORY = {category: tool for tool, category in CATEGORY_BY_TOOL.items()}
PRECOMMIT = "precommit"
PRECOMMIT_CATEGORY = "pre-commit"
TOOLS = tuple(CATEGORY_BY_TOOL) + (PRECOMMIT,)
TOOL_NAMES = {"bazel": "Bazel", "go": "Go", "pip": "pip", "npm": "npm", PRECOMMIT: "pre-commit"}
# Each cache's threshold key, under `caches`; 0 turns its size lines off.
THRESHOLD_KEYS = {
    "bazel": ("BazelCacheThresholdGB", "bazel_threshold_gb"),
    "go": ("GoCacheThresholdGB", "go_threshold_gb"),
    "pip": ("PipCacheThresholdGB", "pip_threshold_gb"),
    "npm": ("NpmCacheThresholdGB", "npm_threshold_gb"),
    PRECOMMIT: ("PreCommitCacheThresholdGB", "precommit_threshold_gb"),
}
BAZEL_BASE = re.compile(r"^[0-9a-f]{32}$")
BAZEL_DELETING = re.compile(r"^[0-9a-f]{32}_tmp_")
# What an entry of a Bazel root is.
LIVE, ORPHAN, IN_USE, DELETING, SHARED, UNKNOWN, WHOLE = (
    "live",
    "orphan",
    "in-use",
    "deleting",
    "shared",
    "unknown",
    "whole",
)
PRECOMMIT_DATABASE = "db.db"
# The pre-commit gc row's key, by which a pre-commit re-check swaps in a fresh one.
GC_KEY = "pre-commit.gc"


class Entry(TypedDict):
    path: str
    bytes: int
    # Why `bytes` is not a measurement, else "".
    size_error: str
    state: str
    # The workspace a Bazel output base names, else "".
    workspace: str
    # Why `state` is unknown, else "".
    note: str


class CacheSurvey(TypedDict):
    tool: str
    root: str
    # The binary asked for the location, "" for Bazel and pre-commit or when none was found.
    binary: str
    # Why the location is unknown, else "".
    location_error: str
    # Why the root was not read at all, else "".
    not_looked: str
    total_bytes: int
    # "<name> (<error>)" per entry that did not read; the total is then a floor.
    unread: List[str]
    size_unread: int
    entries: List[Entry]
    # pre-commit only: configs `db.db` lists whose file is gone, and why it did not read.
    gone_configs: List[str]
    configs_error: str
    # Whether the size was walked: False while the threshold is 0 and nothing else needs it.
    walked: bool


def threshold_bytes(config: Mapping[str, Any], tool: str) -> int:
    """The tool's threshold in decimal bytes; 0 when off. A value that is not a number is the
    default, logged."""
    key, setting = THRESHOLD_KEYS[tool]
    resolved = dict(config)
    # Each read spelled out, so the accessor test can hold every path to FALLBACK_DEFAULTS.
    configured = {
        "bazel": lambda: dtconfig.setting(resolved, "caches", "bazel_threshold_gb"),
        "go": lambda: dtconfig.setting(resolved, "caches", "go_threshold_gb"),
        "pip": lambda: dtconfig.setting(resolved, "caches", "pip_threshold_gb"),
        "npm": lambda: dtconfig.setting(resolved, "caches", "npm_threshold_gb"),
        PRECOMMIT: lambda: dtconfig.setting(resolved, "caches", "precommit_threshold_gb"),
    }[tool]()
    try:
        gigabytes = float(configured)
    except (TypeError, ValueError):
        dtcommon.log("{} {!r} is not a number; using the default".format(key, configured))
        gigabytes = float(dtconfig.FALLBACK_DEFAULTS["caches"][setting])
    return int(gigabytes * operator_cache.BYTES_PER_GB) if gigabytes > 0 else 0


def survey_all(
    config: Mapping[str, Any],
    support_dir: str,
    search_path: Sequence[str],
    runner: cache_locations.Runner = dtcommon.run,
) -> List[CacheSurvey]:
    """Every cache, for light 3: the locations (asked when due), then each walked as needed. A
    tool whose threshold is 0 and that has no orphans to find is neither asked nor walked."""
    thresholds = {tool: threshold_bytes(config, tool) for tool in TOOLS}
    # A set comprehension of the asked tools whose size lines are on: the others are not asked.
    wanted = {tool for tool in cache_locations.ASKED_TOOLS if thresholds[tool]}
    found = cache_locations.locations(support_dir, search_path, runner, ask_tools=wanted)
    return [survey_one(tool, found[tool], thresholds[tool]) for tool in TOOLS]


def survey_one(tool: str, location: cache_locations.Location, threshold: int) -> CacheSurvey:
    """One cache measured. Bazel and pre-commit look for orphans even with the threshold off."""
    surveyed: CacheSurvey = {
        "tool": tool,
        "root": location["location"],
        "binary": location["binary"],
        "location_error": location["error"],
        "not_looked": "",
        "total_bytes": 0,
        "unread": [],
        "size_unread": 0,
        "entries": [],
        "gone_configs": [],
        "configs_error": "",
        "walked": False,
    }
    root = location["location"]
    if location["error"] or not root:
        return surveyed
    if tool == PRECOMMIT:
        surveyed["gone_configs"], surveyed["configs_error"] = gone_precommit_configs(root)
    if not threshold and tool != "bazel":
        return surveyed
    if not os.path.lexists(root):
        surveyed["walked"] = True
        return surveyed
    if tool == "bazel":
        walk_bazel_root(surveyed)
    else:
        measure_entry(surveyed, root, WHOLE, "")
    surveyed["walked"] = True
    return surveyed


def measure_entry(
    surveyed: CacheSurvey, path: str, state: str, workspace: str, note: str = ""
) -> None:
    """Adds `path` as an entry with what deleting it frees; an unread one is a floor's reason."""
    entry: Entry = {
        "path": path,
        "bytes": 0,
        "size_error": "",
        "state": state,
        "workspace": workspace,
        "note": note,
    }
    try:
        entry["bytes"], unread = operator_cache.entry_bytes(path)
    except OSError as read_error:
        entry["size_error"] = type(read_error).__name__
        surveyed["unread"].append("{} ({})".format(os.path.basename(path), entry["size_error"]))
    else:
        surveyed["total_bytes"] += entry["bytes"]
        surveyed["size_unread"] += unread
    surveyed["entries"].append(entry)


def walk_bazel_root(surveyed: CacheSurvey) -> None:
    """Each entry of Bazel's output user root, classified and measured."""
    root = surveyed["root"]
    try:
        names = sorted(os.listdir(root))
    except OSError as list_error:
        surveyed["not_looked"] = "{} did not list ({})".format(root, type(list_error).__name__)
        return
    for name in names:
        path = os.path.join(root, name)
        if not os.path.isdir(path) or os.path.islink(path):
            measure_entry(surveyed, path, SHARED, "")
        elif BAZEL_DELETING.match(name):
            measure_entry(surveyed, path, DELETING, "")
        elif BAZEL_BASE.match(name):
            workspace, note = bazel_workspace(path)
            measure_entry(surveyed, path, bazel_state(path, workspace, note), workspace, note)
        else:
            measure_entry(surveyed, path, SHARED, "")


def bazel_workspace(base: str) -> Tuple[str, str]:
    """(the workspace an output base names, "") or ("", why it does not read).

    `README`'s first line is `WORKSPACE: <path>`; `DO_NOT_BUILD_HERE` holds the bare path, whole,
    so where both read and differ it is the one taken: a path with a newline in it breaks the
    README's line, and the broken half would name a checkout that does not exist."""
    from_readme = bare = ""
    try:
        with open(os.path.join(base, "README"), encoding="utf-8", errors="replace") as handle:
            first = handle.readline().rstrip("\n")
        if first.startswith("WORKSPACE: "):
            from_readme = first[len("WORKSPACE: ") :]
    except OSError:
        pass
    try:
        with open(os.path.join(base, "DO_NOT_BUILD_HERE"), encoding="utf-8") as handle:
            bare = handle.read()
    except (OSError, UnicodeDecodeError):
        pass
    if bare.startswith("/"):
        return bare, ""
    if from_readme.startswith("/"):
        return from_readme, ""
    return "", "neither README nor DO_NOT_BUILD_HERE names its workspace"


def bazel_state(base: str, workspace: str, note: str) -> str:
    """live, orphan, in-use (its server is alive), or unknown (no key, or an unmounted volume)."""
    if note or not workspace:
        return UNKNOWN
    if os.path.exists(workspace):
        return LIVE
    if not volume_mounted(workspace):
        return UNKNOWN
    if server_alive(base):
        return IN_USE
    return ORPHAN


def volume_mounted(path: str) -> bool:
    """False only for a path under `/Volumes/<name>` whose volume is not there."""
    parts = path.split(os.sep)
    if len(parts) > 2 and parts[1] == "Volumes":
        return os.path.isdir(os.sep.join(parts[:3]))
    return True


def server_alive(base: str) -> bool:
    """Whether the pid in `server/server.pid.txt` is a live process. That it is Bazel's server
    for this base is inferred, not checked."""
    try:
        with open(os.path.join(base, "server", "server.pid.txt")) as handle:
            pid = int(handle.read().strip())
    except (OSError, ValueError):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return pid > 0


def gone_precommit_configs(root: str) -> Tuple[List[str], str]:
    """(configs `db.db` lists whose file is gone on a mounted volume, why it did not read)."""
    database = os.path.join(root, PRECOMMIT_DATABASE)
    if not os.path.exists(database):
        return [], ""
    try:
        connection = sqlite3.connect("file:{}?mode=ro".format(database), uri=True)
        try:
            rows = connection.execute("select path from configs").fetchall()
        finally:
            connection.close()
    except sqlite3.Error as database_error:
        return [], "{} did not read ({})".format(database, database_error)
    # A sorted list comprehension of the listed configs whose file is gone.
    gone = sorted(
        str(path)
        for (path,) in rows
        if str(path) and not os.path.exists(str(path)) and volume_mounted(str(path))
    )
    return gone, ""


def publish(support_dir: str, surveys: List[CacheSurvey]) -> None:
    if not support_dir:
        return
    artifacts.publish_or_log(
        os.path.join(support_dir, SURVEY_NAME),
        SURVEY_SCHEMA,
        {"caches": surveys},
        "build caches not published",
    )


def read_surveys(status_path: str) -> Tuple[Dict[str, CacheSurvey], bool]:
    """Each tool's last survey, and whether the artifact read."""
    path = os.path.join(os.path.dirname(os.path.expanduser(status_path)), SURVEY_NAME)
    rows, written = artifacts.rows_if_written(path, SURVEY_SCHEMA, "caches")
    surveys: Dict[str, CacheSurvey] = {}
    for row in rows:
        tool = str(row.get("tool", ""))
        if tool in TOOLS:
            surveys[tool] = cast(CacheSurvey, row)
    return surveys, written


def examined(status_path: str) -> List[str]:
    """The cache categories whose last survey walked their cache: a location known and its root
    read. An unread entry under the threshold is the resolver's to report as not measured."""
    surveys, written = read_surveys(status_path)
    if not written:
        return []
    # A list comprehension of each category whose survey looked.
    return [
        CATEGORY_BY_TOOL[tool]
        for tool, surveyed in surveys.items()
        if tool in CATEGORY_BY_TOOL
        and not surveyed["location_error"]
        and not surveyed["not_looked"]
        and surveyed["walked"]
    ]


def describe(surveys: List[CacheSurvey]) -> List[str]:
    """One detail line per cache for light 3's details."""
    lines = []
    for surveyed in surveys:
        name = TOOL_NAMES[surveyed["tool"]]
        if surveyed["location_error"]:
            lines.append(
                "  {} cache: location unknown: {}".format(name, surveyed["location_error"])
            )
        elif surveyed["not_looked"]:
            lines.append("  {} cache: {}".format(name, surveyed["not_looked"]))
        elif surveyed["walked"]:
            lines.append(
                "  {} cache: {} at {}{}".format(
                    name,
                    cache_prune.size_text(surveyed["total_bytes"]),
                    surveyed["root"],
                    " (at least; {} unread)".format(len(surveyed["unread"]))
                    if surveyed["unread"]
                    else "",
                )
            )
    return lines


def resolve(status_path: str, config: Mapping[str, Any]) -> List[Resolution]:
    """Every cache's rows from `build-caches.json`, thresholds read now from `config`."""
    surveys, written = read_surveys(status_path)
    if not written:
        return []
    rows: List[Resolution] = []
    for tool in TOOLS:
        if tool in surveys:
            rows.extend(resolve_tool(surveys[tool], threshold_bytes(config, tool)))
    return rows


def resolve_tool(surveyed: CacheSurvey, threshold: int) -> List[Resolution]:
    """One cache's rows: its location unknown, its size not measured, or its lines."""
    tool = surveyed["tool"]
    if surveyed["location_error"]:
        if not surveyed["binary"]:
            # Not on the search path: nothing was asked, and there is no tool to clean with.
            return []
        return [
            unknown_row(
                tool,
                "where its cache is was not established: {}".format(surveyed["location_error"]),
            )
        ]
    if surveyed["not_looked"]:
        return [unknown_row(tool, surveyed["not_looked"])]
    if tool == PRECOMMIT:
        return precommit_rows(surveyed, threshold)
    if tool == "bazel":
        return bazel_rows(surveyed, threshold)
    return whole_cache_rows(surveyed, threshold)


def unknown_row(tool: str, why: str) -> Resolution:
    return make_resolution(
        category=CATEGORY_BY_TOOL.get(tool, PRECOMMIT_CATEGORY),
        tier=TIER_PER_ITEM,
        blocks_light=False,
        walkthrough="clear-build-cache",
        actionable=False,
        key="build-caches.not-measured",
        title_args={"tool": TOOL_NAMES[tool]},
        detail="{}. Unknown is not small, so whether it is over its threshold is not reported "
        "either way.".format(why[:1].upper() + why[1:]),
        count=0,
        command="",
        command_note="Nothing to run. The next third-party run looks again.",
    )


def over_threshold(surveyed: CacheSurvey, threshold: int) -> Tuple[bool, str]:
    """(whether the total is at or over `threshold`, why that is not known, else "")."""
    if not threshold or not surveyed["walked"]:
        return False, ""
    total = surveyed["total_bytes"]
    if surveyed["unread"] and total < threshold:
        return False, "{} did not read, and the {} that did is under the {} threshold: {}".format(
            dtcommon.counted(len(surveyed["unread"]), "entry", "entries"),
            cache_prune.size_text(total),
            cache_prune.size_text(threshold),
            "; ".join(surveyed["unread"]),
        )
    return total >= threshold, ""


def worth_listing(entry: Entry) -> bool:
    """A line that frees at least the floor; one whose size did not read is not listed by size."""
    return not entry["size_error"] and entry["bytes"] >= operator_cache.LISTED_FLOOR_BYTES


def entry_size(entry: Entry) -> str:
    if entry["size_error"]:
        return "size not measured ({})".format(entry["size_error"])
    return cache_prune.size_text(entry["bytes"])


def standing(surveyed: CacheSurvey, threshold: int, key: str) -> str:
    """The sentence naming the total against the threshold and the key that sets it."""
    floor = "at least " if surveyed["unread"] else ""
    if not threshold:
        return "{} contains {}{}; {} is 0, so its size lists nothing.".format(
            surveyed["root"], floor, cache_prune.size_text(surveyed["total_bytes"]), key
        )
    return "{} contains {}{} against its {} threshold ({}).{}".format(
        surveyed["root"],
        floor,
        cache_prune.size_text(surveyed["total_bytes"]),
        cache_prune.size_text(threshold),
        key,
        " The total {}: {} whose private size did not read.".format(
            clones.SHARED_CAVEAT, dtcommon.counted(surveyed["size_unread"], "file")
        )
        if surveyed["size_unread"]
        else "",
    )


def threshold_note(key: str) -> str:
    return (
        "To change when the size lines appear: `defaults write com.github.arubdesu.downtimer "
        "{} -float <gigabytes>`, or 0 to turn them off.".format(key)
    )


def bazel_rows(surveyed: CacheSurvey, threshold: int) -> List[Resolution]:
    """Orphans at any size; live output bases over the floor while the root is over threshold."""
    over, why = over_threshold(surveyed, threshold)
    entries = sorted(surveyed["entries"], key=lambda entry: (-entry["bytes"], entry["path"]))
    items: List[ResolutionItem] = []
    for entry in entries:
        if entry["state"] == ORPHAN:
            items.append(
                item(
                    "Bazel cache, checkout gone: {} ({})".format(
                        entry_size(entry), entry["workspace"]
                    ),
                    entry["path"],
                    shell_command(
                        "chmod -R u+w",
                        shell_argument(entry["path"]),
                        "&& rm -rf",
                        shell_argument(entry["path"]),
                    ),
                )
            )
    for entry in entries:
        if over and entry["state"] == LIVE and worth_listing(entry):
            items.append(
                item(
                    "Bazel cache: {} ({})".format(entry_size(entry), entry["workspace"]),
                    entry["path"],
                    shell_command(
                        "cd", shell_argument(entry["workspace"]), "&& bazel clean --expunge_async"
                    ),
                )
            )
    if not items:
        return [unknown_row("bazel", why)] if why else []
    # Sentences for the entries that get no line, by state.
    unlisted = []
    for state, words in (
        (IN_USE, "workspace gone and a server still running, so not offered yet"),
        (DELETING, "an async clean still deleting"),
        (UNKNOWN, "workspace not known or on a volume that is not mounted"),
        (SHARED, "Bazel's shared repository cache and install base, with no Bazel command"),
    ):
        # A list comprehension of the entries in this state.
        members = [entry for entry in entries if entry["state"] == state]
        if members:
            unlisted.append(
                "{}: {}".format(
                    words,
                    ", ".join(
                        "{} ({})".format(os.path.basename(entry["path"]), entry_size(entry))
                        for entry in members
                    ),
                )
            )
    key = THRESHOLD_KEYS["bazel"][0]
    detail = (
        "{} Bazel keeps one output base per workspace path, and nothing in Bazel notices when "
        "the checkout goes. A base whose checkout is gone is listed at any size, removed directly "
        "since Bazel can clean only from inside the workspace; `chmod -R u+w` first, because "
        "Bazel writes read-only files. A base whose checkout is still here is listed while the "
        "total is over the threshold, with `bazel clean --expunge_async`, which moves the base "
        "aside and deletes it in the background, so the workspace is usable at once; its next "
        "build starts from nothing. A large cache is not a fault, so nothing fails for it.{}"
    ).format(
        standing(surveyed, threshold, key),
        (" Not listed: " + "; ".join(unlisted) + ".") if unlisted else "",
    )
    return [
        make_resolution(
            category=CATEGORY_BY_TOOL["bazel"],
            tier=TIER_PER_ITEM,
            blocks_light=False,
            walkthrough="clear-build-cache",
            key="bazel-cache.output-bases",
            detail=detail,
            count=len(items),
            command="",
            command_note="Re-check This walks Bazel's output root again. " + threshold_note(key),
            items=items,
        )
    ]


def whole_cache_rows(surveyed: CacheSurvey, threshold: int) -> List[Resolution]:
    """Go, pip or npm: one line with the tool's own command while the cache is over threshold."""
    tool = surveyed["tool"]
    over, why = over_threshold(surveyed, threshold)
    if why:
        return [unknown_row(tool, why)]
    whole = surveyed["entries"][0] if surveyed["entries"] else None
    if not over or whole is None or not worth_listing(whole):
        return []
    name = TOOL_NAMES[tool]
    binary = os.path.basename(surveyed["binary"]) or tool
    key = THRESHOLD_KEYS[tool][0]
    return [
        make_resolution(
            category=CATEGORY_BY_TOOL[tool],
            tier=TIER_PER_ITEM,
            blocks_light=False,
            walkthrough="clear-build-cache",
            key="build-caches.over-threshold",
            title_args={
                "tool": name,
                "over": operator_cache.over_text(surveyed["total_bytes"], threshold),
                "threshold": cache_prune.size_text(threshold),
            },
            detail=(
                "{} {} asked for its cache's location, `{}`. Clearing it costs a rebuild or a "
                "download the next time something needs what it held. A large cache is not a "
                "fault, so nothing fails for it."
            ).format(standing(surveyed, threshold, key), name, surveyed["binary"]),
            count=1,
            command="",
            command_note="Re-check This walks the cache again. " + threshold_note(key),
            items=[
                item(
                    "{} cache: {}".format(name, entry_size(whole)),
                    surveyed["root"],
                    # Each tool's own words, literal per branch so nothing unquoted is built.
                    shell_command(
                        shell_argument(binary),
                        "clean -cache"
                        if tool == "go"
                        else "cache purge"
                        if tool == "pip"
                        else "cache clean --force",
                    ),
                )
            ],
        )
    ]


def precommit_rows(surveyed: CacheSurvey, threshold: int) -> List[Resolution]:
    """`pre-commit gc` for configs that are gone, at any size, or a store over its threshold."""
    over, why = over_threshold(surveyed, threshold)
    whole = surveyed["entries"][0] if surveyed["entries"] else None
    big = over and whole is not None and worth_listing(whole)
    gone = surveyed["gone_configs"]
    if not gone and not big:
        return [unknown_row(PRECOMMIT, why)] if why else []
    reasons = []
    if gone:
        reasons.append(
            "{} pre-commit still lists {} gone: {}".format(
                dtcommon.counted(len(gone), "config"),
                "is" if len(gone) == 1 else "are",
                ", ".join(gone),
            )
        )
    if big:
        reasons.append("the store is over its threshold")
    key = THRESHOLD_KEYS[PRECOMMIT][0]
    return [
        make_resolution(
            category=PRECOMMIT_CATEGORY,
            tier=TIER_PER_ITEM,
            blocks_light=False,
            walkthrough="clear-build-cache",
            key=GC_KEY,
            detail=(
                "{} {}. `pre-commit gc` drops configs whose file is gone and the hook repos only "
                "they used, and keeps whatever a live config still uses; how much that frees is "
                "not known until it runs.{} A large cache is not a fault, so nothing fails for it."
            ).format(
                standing(surveyed, threshold, key) if surveyed["walked"] else surveyed["root"],
                "; ".join(reasons)[:1].upper() + "; ".join(reasons)[1:],
                " " + surveyed["configs_error"] + "." if surveyed["configs_error"] else "",
            ),
            count=1,
            command="",
            command_note="Re-check This reads the store again. " + threshold_note(key),
            items=[
                item(
                    "pre-commit cache: {}".format(
                        entry_size(whole) if whole else "size not walked"
                    ),
                    surveyed["root"],
                    "pre-commit gc",
                )
            ],
        )
    ]


def precommit_size_sentence(status_path: str) -> str:
    """The pre-commit store's size from the last survey, for the sprawl row, or "" if unknown."""
    surveys, _ = read_surveys(status_path)
    surveyed: Optional[CacheSurvey] = surveys.get(PRECOMMIT)
    if surveyed is None or not surveyed["walked"] or surveyed["location_error"]:
        return ""
    return " The store at {} is {}{} as of the last third-party run.".format(
        surveyed["root"],
        "at least " if surveyed["unread"] else "",
        cache_prune.size_text(surveyed["total_bytes"]),
    )


def recheck_sentence(category: str, status_path: str) -> str:
    """Where a re-checked cache now stands, for the outcome line's summary."""
    tool = TOOL_BY_CATEGORY[category]
    surveyed = read_surveys(status_path)[0].get(tool)
    if surveyed is None or not surveyed["walked"]:
        return "{}'s cache was not walked.".format(TOOL_NAMES[tool])
    return "{}'s cache is now {}{}.".format(
        TOOL_NAMES[tool],
        "at least " if surveyed["unread"] else "",
        cache_prune.size_text(surveyed["total_bytes"]),
    )


def recheck(
    category: str, config: Mapping[str, Any], status_path: str
) -> Tuple[List[Resolution], str]:
    """(the category's rows from a fresh walk, why nothing was verified, else ""). Asks no tool:
    the location is the one last asked. The survey is written back, so the next report build
    does not restore what this cleared."""
    tool = TOOL_BY_CATEGORY.get(category, PRECOMMIT)
    support_dir = os.path.dirname(os.path.expanduser(status_path))
    location = cache_locations.locations(support_dir, (), ask=False)[tool]
    if location["error"]:
        return [], "{}'s cache location is unknown: {}".format(TOOL_NAMES[tool], location["error"])
    threshold = threshold_bytes(config, tool)
    fresh = survey_one(tool, location, threshold)
    surveys, _ = read_surveys(status_path)
    if surveys.get(tool) != fresh:
        # Written only when it changed, so a second re-check rewrites nothing.
        surveys[tool] = fresh
        publish(support_dir, [surveys[name] for name in TOOLS if name in surveys])
    if fresh["not_looked"]:
        return [], fresh["not_looked"]
    return resolve_tool(fresh, threshold), ""
