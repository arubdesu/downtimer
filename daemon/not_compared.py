"""What light 3 could not compare, rolled up by reason, for the Resolutions window's dimmed heading.

A CLI tool is compared when both halves are known: the installed version and the newest one a
`.download` recipe offers. Most tools on a search path have only one half or neither, and before
this the whole of that lived in one details line ("41 version unknown"). This module sorts every
tool the inventory lists into exactly one place, so the window can state the count and the reason:

- compared: its currency is `current`, `behind` or `other-line`, or the package that installed it
  was compared (`THROUGH_PACKAGE`, `pkg_receipts.tools_compared_through_packages`);
- a reason group, counted as not compared (`REASONS`, in the order they are tried);
- Apple's own copies, one group marked excluded, which is not a gap;
- out of scope: a script outside any git checkout or app bundle, counted in one sentence and not
  listed (`is_untracked_script`).

The rule it holds, recorded in docs/design-blockage-and-todos.md as *A roll-up states its count
and where the rest are, and never drops a member*: those four always add up to the inventory.

Reads the inventory dicts it is handed and the first bytes of each script candidate. Runs
nothing, so the roll-up costs one 4-byte read per unattributed tool on a report build.
"""

import os
from typing import Any, Collection, Dict, List, Mapping, Optional, Sequence, TypedDict

import cli_tools
import download_gate
import dtcommon
from resolution_model import ResolutionItem

CATEGORY = "cli-tools"
# The report's key, matched by the app (`ResolutionReport.notCompared`).
REPORT_KEY = "not_compared"
COMPARED = (cli_tools.CURRENCY_CURRENT, cli_tools.CURRENCY_BEHIND, cli_tools.CURRENCY_OTHER_LINE)
REASON_APPLE = "apple"
REASON_KEPT_ELSEWHERE = "kept_elsewhere"
REASON_UPSTREAM_REFUSED = "upstream_refused"
REASON_LOW_DATA = "low_data"
REASON_VERSION_UNREADABLE = "version_unreadable"
REASON_RECIPE_NO_VERSION = "recipe_no_version"
REASON_REPO_NOT_ADDED = "repo_not_added"
REASON_VERSIONS_UNMATCHED = "versions_unmatched"
REASON_NO_RECIPE = "no_recipe"
# Not a reason: a tool with no comparison of its own whose package the receipt check compared.
# Counted as compared, and named on the confirmation row while its package is current.
THROUGH_PACKAGE = "through_package"
# Where the follow-up list lives and the command that regenerates it. Named in the heading's
# detail as a pointer: the window copies nothing from a roll-up.
FOLLOW_UP_DOCUMENT = "docs/coverage-gaps.md"
FOLLOW_UP_COMMAND = "managed_python3 daemon/coverage_report.py --generate-coverage"
# Mach-O thin (both byte orders, 32 and 64 bit) and fat (32 and 64 bit) magic numbers. A file that
# starts with none of them is not a compiled binary, which is the first half of being a script.
# A set comprehension of the magic numbers as the bytes a file starts with.
MACHO_MAGICS = frozenset(
    bytes.fromhex(magic)
    for magic in (
        "feedface",
        "feedfacf",
        "cefaedfe",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
    )
)
# What `owner` says keeps a tool current, in the words its item row uses.
OWNER_WORDS = {
    cli_tools.OWNER_MUNKI: "munki keeps it",
    "mac_app_store": "the App Store keeps it",
    "toolbox_managed": "JetBrains Toolbox keeps it",
    "in_house": "built in-house, no upstream",
    "updates_itself": "Downtimer's own updater keeps it",
    "updates_off": "Downtimer's own updater is turned off for it",
}


class Reason(TypedDict):
    """One group's fixed wording: what it is called, what it means, and its one remedy."""

    reason: str
    label: str
    meaning: str
    # The one thing a person can do about every tool in the group, "" when there is nothing.
    remedy: str
    excluded: bool


class Group(TypedDict):
    """One reason with its count and the tools in it, as the report publishes it."""

    reason: str
    label: str
    meaning: str
    remedy: str
    excluded: bool
    count: int
    items: List[ResolutionItem]


class Rollup(TypedDict):
    """The dimmed heading for one category: `REPORT_KEY` holds a list of these."""

    category: str
    light: str
    title: str
    count: int
    detail: str
    compared: int
    out_of_scope: int
    groups: List[Group]


def reason(key: str, label: str, meaning: str, remedy: str = "", excluded: bool = False) -> Reason:
    return {
        "reason": key,
        "label": label,
        "meaning": meaning,
        "remedy": remedy,
        "excluded": excluded,
    }


def reasons(execute_flag_on: bool) -> List[Reason]:
    """Every group in the order the pane lists them, the excluded one last."""
    unreadable_remedy = (
        "AutopkgCliExecuteVersionFlag is on and running these printed no version, so the "
        "remaining step is the vendor's: a version the file or its receipt states."
        if execute_flag_on
        else "Turn on the AutopkgCliExecuteVersionFlag setting. It runs `--version` only on a "
        "binary signed with a Developer ID Team ID, so an ad hoc or unsigned copy stays unread."
    )
    return [
        reason(
            REASON_NO_RECIPE,
            "No recipe this Mac can run",
            "No `.download` recipe in a repo this Mac has matches the tool, so there is no newest "
            "version to compare with.",
            "Write or request a `.download` recipe for it in the AutoPkg org.",
        ),
        reason(
            REASON_REPO_NOT_ADDED,
            "Recipe in a repo not added",
            "A `.download` recipe exists in a recipe repo this Mac has not added.",
            "Add the repo: the CLI tool repos finding has the `autopkg repo-add` command.",
        ),
        reason(
            REASON_VERSION_UNREADABLE,
            "Version unreadable without running it",
            "The newest version is known, and the installed one could not be read from the file, "
            "its receipt or its bundle without running the binary.",
            unreadable_remedy,
        ),
        reason(
            REASON_RECIPE_NO_VERSION,
            "Recipe gives no version",
            "The tool's `.download` recipe ran and printed no version, and the download it left "
            "states none either.",
            "Fix the recipe: downtime task 20, *Fix a recipe that resolves no upstream version*.",
        ),
        reason(
            REASON_LOW_DATA,
            "Not asked on a low data connection",
            "The connection was expensive or in Low Data Mode, and the tool's `.download` last "
            "downloaded more than LowDataSkipThresholdMB, or has no recorded download, so it was "
            "not asked, and no earlier figure was kept.",
            "Nothing to fix: the next third-party run on another connection asks again, and Check "
            "anyway in the status menu asks once now, downloads included.",
        ),
        reason(
            REASON_UPSTREAM_REFUSED,
            "Upstream ask refused",
            "GitHub refused this run's ask for the newest version, and no earlier figure was kept.",
        ),
        reason(
            REASON_VERSIONS_UNMATCHED,
            "Versions that do not compare",
            "Both versions were read, and they are not in a form that orders one against the "
            "other.",
        ),
        reason(
            REASON_KEPT_ELSEWHERE,
            "Kept current by something else",
            "munki, a version manager or the app the tool ships in keeps it current, or it is "
            "built in-house with no upstream, so the keeper is what is compared, not the tool.",
        ),
        reason(
            REASON_APPLE,
            "Apple's own copies",
            "macOS ships and updates these. Left out on purpose, so they are not a gap.",
            excluded=True,
        ),
    ]


def is_macho(path: str) -> Optional[bool]:
    """Whether the file starts with a Mach-O magic number; None when it cannot be read."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return None
    return head in MACHO_MAGICS


def inside_git_work_tree(path: str) -> bool:
    """Whether a directory above `path` contains `.git`, a directory or a worktree's file."""
    directory = os.path.dirname(path)
    while True:
        if os.path.lexists(os.path.join(directory, ".git")):
            return True
        parent = os.path.dirname(directory)
        if parent == directory:
            return False
        directory = parent


def is_untracked_script(tool: Mapping[str, Any]) -> bool:
    """Out of scope: a script no recipe matched, outside any app bundle and any git work tree.

    The operator's rule: a script with no git tracking is dark matter, outside the threat model
    and the feature set. Defined so that nothing compiled is ever caught by it: the file a name
    resolves to must be readable and start with no Mach-O magic number, so an unsigned or ad hoc
    binary in `~` (ruff, terraform) stays counted. Inside an `.app` it ships with an app; inside
    a git work tree its history is somebody's; matched to a recipe it is distributed. A file
    that cannot be read is kept counted, because unknown is not out of scope.
    """
    if tool.get("recipe"):
        return False
    resolved = os.path.realpath(str(tool.get("path", "")))
    if ".app/" in resolved:
        return False
    if is_macho(resolved) is not False:
        return False
    return not inside_git_work_tree(resolved)


def classify(tool: Mapping[str, Any], through_packages: Collection[str] = ()) -> str:
    """The one place a tool goes: "" for compared, `THROUGH_PACKAGE`, "out_of_scope", or a
    reason key. `through_packages` holds the paths of tools a compared package installed."""
    currency = str(tool.get("currency", ""))
    if currency in COMPARED:
        return ""
    path = str(tool.get("path", ""))
    if (
        tool.get("signing") == cli_tools.SIGNING_APPLE_OS
        or currency == cli_tools.CURRENCY_OS_OWNED
        or tool.get("owner") == "apple_bundled"
        or os.path.dirname(path) in cli_tools.SYSTEM_BINARY_DIRS
    ):
        return REASON_APPLE
    if tool.get("owner"):
        return REASON_KEPT_ELSEWHERE
    # After Apple and the owners, which say who keeps the file current: a compared package is
    # this tool's comparison only when nothing else is.
    if str(tool.get("path", "")) in through_packages:
        return THROUGH_PACKAGE
    if is_untracked_script(tool):
        return "out_of_scope"
    upstream = str(tool.get("upstream_version", ""))
    version = str(tool.get("version", ""))
    if upstream and not version:
        return REASON_VERSION_UNREADABLE
    if upstream:
        return REASON_VERSIONS_UNMATCHED
    if download_gate.is_skip_note(str(tool.get("upstream_refused") or "")):
        return REASON_LOW_DATA
    if tool.get("upstream_refused"):
        return REASON_UPSTREAM_REFUSED
    if tool.get("recipe_available"):
        return REASON_RECIPE_NO_VERSION
    if tool.get("recipe") and str(tool.get("recipe_note", "")).startswith("repo not added"):
        return REASON_REPO_NOT_ADDED
    return REASON_NO_RECIPE


def item_name(tool: Mapping[str, Any], key: str) -> str:
    """The tool's name, with the one fact that says why it is in its group."""
    name = str(tool.get("name", ""))
    owner = str(tool.get("owner", ""))
    if key == REASON_KEPT_ELSEWHERE:
        return "{} — {}".format(name, OWNER_WORDS.get(owner, owner + " keeps it"))
    if key == REASON_VERSION_UNREADABLE:
        return "{} — newest {}".format(name, tool.get("upstream_version"))
    if key == REASON_RECIPE_NO_VERSION and tool.get("upstream_unread"):
        return "{} — {}".format(name, tool.get("upstream_unread"))
    if key == REASON_VERSIONS_UNMATCHED:
        return "{} — {} against {}".format(name, tool.get("version"), tool.get("upstream_version"))
    return name


def rollup(
    tools: Sequence[Mapping[str, Any]],
    config: Mapping[str, Any],
    through_packages: Collection[str] = (),
) -> Optional[Rollup]:
    """The CLI tools heading, or None when every tool in scope was compared.

    `through_packages` holds the paths of tools whose package the receipt check compared; they
    count as compared.
    """
    flag_on = bool(config.get("autopkg", {}).get("cli_execute_version_flag", False))
    placed: Dict[str, List[Mapping[str, Any]]] = {}
    for tool in sorted(tools, key=lambda entry: str(entry.get("name", "")).lower()):
        placed.setdefault(classify(tool, through_packages), []).append(tool)
    groups: List[Group] = []
    for fixed in reasons(flag_on):
        members = placed.get(fixed["reason"], [])
        if members:
            # A list comprehension: one item row per tool in the group, with nothing to copy.
            items = [
                ResolutionItem(
                    name=item_name(tool, fixed["reason"]),
                    path=str(tool.get("path", "")),
                    command="",
                )
                for tool in members
            ]
            groups.append(
                Group(
                    reason=fixed["reason"],
                    label=fixed["label"],
                    meaning=fixed["meaning"],
                    remedy=fixed["remedy"],
                    excluded=fixed["excluded"],
                    count=len(members),
                    items=items,
                )
            )
    # A generator over the groups that count: Apple's excluded group is listed, never counted.
    count = sum(group["count"] for group in groups if not group["excluded"])
    if not count:
        return None
    packaged = len(placed.get(THROUGH_PACKAGE, []))
    compared = len(placed.get("", [])) + packaged
    out_of_scope = len(placed.get("out_of_scope", []))
    return {
        "category": CATEGORY,
        "light": cli_tools.LIGHT_KEY,
        "title": "{} not compared".format(dtcommon.counted(count, "CLI tool")),
        "count": count,
        "detail": detail(count, compared, out_of_scope, groups, packaged),
        "compared": compared,
        "out_of_scope": out_of_scope,
        "groups": groups,
    }


def detail(
    count: int, compared: int, out_of_scope: int, groups: List[Group], packaged: int = 0
) -> str:
    """The pane's account: the first sentence states the funnel, the rest where everything is."""
    # A generator over the excluded groups, which is Apple's alone today.
    excluded = sum(group["count"] for group in groups if group["excluded"])
    total = compared + count + excluded + out_of_scope
    sentences = [
        "{} of {} on the search path were compared with their newest release, and these {} "
        "were not, grouped by why.".format(compared, dtcommon.counted(total, "CLI tool"), count)
    ]
    if packaged:
        sentences.append(
            "{} of those compared {} compared through the package that installed {}, under "
            "Packages.".format(
                packaged,
                "was" if packaged == 1 else "were",
                "it" if packaged == 1 else "them",
            )
        )
    if excluded:
        sentences.append("{} of Apple's own are excluded, not a gap.".format(excluded))
    if out_of_scope:
        sentences.append(
            "{} outside any git checkout or app bundle {} left out as out of scope, and not "
            "listed.".format(
                dtcommon.counted(out_of_scope, "script"), "is" if out_of_scope == 1 else "are"
            )
        )
    sentences.append(
        "Select a reason for what it means and the one thing to do, if any. The follow-up list "
        "for recipe gaps is {}, regenerated by `{}`.".format(FOLLOW_UP_DOCUMENT, FOLLOW_UP_COMMAND)
    )
    return " ".join(sentences)
