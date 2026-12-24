"""What every resolver builds, and the two facts every resolver asks about a path.

Split out of `resolutions.py` because it was underneath all seventeen resolvers and the report
assembly both: a row's shape, how a row is sorted, and whether the thing a row names is still
there. Keeping it here is what lets a resolver live in its own module without importing the
orchestrator that calls it.

Nothing here reads a light's artifacts or decides what is wrong. It is the vocabulary the
resolvers speak, and the layer below both them and the report they end up in.
"""

import os
import plistlib
import re
import shlex
from typing import Any, Dict, List, Mapping, NotRequired, Optional, Sequence, Set, Tuple, TypedDict

import categories
import dtcommon
import text_keys

# autopkg's own preference domain, read for the paths and repos it was configured with, a key at
# a time: it can contain a GitHub token in plain text, and nothing here has a use for one.
AUTOPKG_PREFERENCES_DOMAIN = "com.github.autopkg"
# The two lists a recipe repo can be named in: `repo-update` walks the first, lookup the second.
AUTOPKG_REPO_KEYS = ("RECIPE_REPOS", "RECIPE_SEARCH_DIRS")
# How autopkg names a cloned recipe repo on disk. Read by the git resolvers to tell a
# recipe checkout from somebody's own repo, and by the autopkg ones to name it back.
RECIPE_REPO_PREFIX = "com.github.autopkg."
# autopkg's documented cache when its CACHE_DIR preference is unset: where `autopkg run` with no
# `-k CACHE_DIR=` builds, and so where the operator's own runs leave their receipts and packages.
AUTOPKG_CACHE_DIR_DEFAULT = "~/Library/AutoPkg/Cache"

# How much work a row is, which is the order somebody wants to be handed them in. Effort, not
# severity: plenty of one-command work is optional, and a judgment call can be urgent.
TIER_ONE_COMMAND = 1  # one command, no judgment needed
TIER_READ_OUTPUT = 2  # one command, but read what it says afterwards
TIER_PER_ITEM = 3  # a decision or a diff per item
TIER_NEEDS_WORK = 4  # needs a decision nobody has made yet, or new code

# Derived, never hand-kept: `categories.py` is the one place a category is declared.
LIGHT_BY_CATEGORY = {entry["key"]: entry["light"] for entry in categories.CATEGORIES}
# Whether a light fails over a category's rows by default. Several categories have rows on both
# sides and answer per row instead: `mac-app-store` emits "outdated" (one click from current)
# beside "superseded ... still installed" (cleanup nothing fails over) and the updates the App
# Store may not offer yet (a release inside its window, or one needing a newer macOS), `cli-tools`
# splits on whether a stale tool has a recipe that installs, `jetbrains-toolbox` on whether a
# tool was compared at all, and `autopkg-checks` on whether a check failed or GitHub refused it.
# Decision 11 is why the default exists at all - a light may only fail for something wrong, so
# everything outside this set is hygiene the window offers and no light fails for.
BLOCKING_CATEGORIES = frozenset(entry["key"] for entry in categories.CATEGORIES if entry["blocks"])


class RemoveCheck(TypedDict):
    """The folder check on a collapsed removal: `state` is `unverified`, `verified` or `failed`;
    `symbol` the mark beside it, `text` what it says, `accessible` the same without the mark."""

    state: str
    symbol: str
    text: str
    accessible: str
    checked_utc: str
    # The receipt's folder the short form deletes whole, and for a failure the files on disk in
    # it the receipt does not list.
    folders: List[str]
    unlisted: List[str]


class ResolutionItem(TypedDict):
    """One thing to fix, as a row rather than as prose inside a sentence.

    The window renders findings as light -> finding type -> items, and the third level needs
    structure the `detail` string never had: a name, where it is, and the single command that
    closes *this* one. Prose is still written for the report and for anyone reading the JSON;
    these are the same facts in a form a table can lay out.
    """

    name: str
    path: str
    command: str
    # Only on a command-line tool's item (`cli_removal.attach_removals`): the command that
    # removes the tool the way it was installed, "" when there is none, and what it does or why
    # there is none. Absent everywhere else, so no other row's JSON changes.
    remove_command: NotRequired[str]
    remove_note: NotRequired[str]
    # Only on an override autopkg refuses on trust (`override_trust.refused_item`): the
    # `autopkg update-trust-info` that trusts it again, the step after reading the diff its
    # `command` prints. The window shows it under the command with *Copy Trust Command*.
    retrust_command: NotRequired[str]
    # A package collapsed to its own folders (`cli_removal`): whether the folder check ran and
    # passed, for the window's mark and its accessible label. Absent where nothing collapsed.
    remove_check: NotRequired["RemoveCheck"]
    # Only on an app's item (`app_removal.attach`): the removal that also takes its caches,
    # preferences and data folders. The default `remove_command` keeps those.
    remove_full_command: NotRequired[str]
    remove_full_note: NotRequired[str]
    # The retry label of the source this item's verdict rests on (`autopkg-<target>`,
    # `self-updater-<app>`), so a flaky notice for it lands on this row
    # (`footprint_store.attach_row_notices`). Absent on items that rest on no one source.
    source: NotRequired[str]
    # What the command is, when its row says more than *the command that closes this*: only
    # `install early`, on a cooling update's item (`hold_rows`), whose command installs a release
    # before its cooldown ends. Absent everywhere else.
    command_label: NotRequired[str]
    # What the name leaves out, when it counts things rather than naming each: only on a
    # command-line item one install recipe closes for several tools (`grouped_cli_item`), every
    # tool with its own figures. Absent everywhere else.
    detail: NotRequired[str]


class Resolution(TypedDict):
    """One closable gap. `command` empty means there is no single command that fixes it."""

    category: str
    # The English sentence, the fallback any reader of the JSON can show.
    title: str
    # What names the finding across runs and builds, whatever its wording or count: a key of
    # `text_keys.TITLES`, and the app's catalog key for it. Empty only on a row built outside
    # the daemon's resolvers (a test's fixture).
    title_key: str
    # The values the title names besides the count (a tool, a size), by placeholder, so a
    # re-check can say the title again for a new count. Empty for most titles.
    title_args: Dict[str, str]
    detail: str
    count: int
    command: str
    command_note: str
    spends_credentials: bool
    privileged: bool
    tier: int
    light: str
    blocks_light: bool
    items: List[ResolutionItem]
    # The `**Walkthrough key:**` of the task in docs/common-downtime-tasks.md that walks this
    # row's work step by step; the window's (i) button opens it. Empty for none.
    walkthrough: str
    # False for a finding reported so it is known, with nothing anybody can do about it now:
    # an update the App Store does not offer yet, a GitHub limit that resets on its own. Such a
    # finding is shown and never counted as work, in the light's heading or the sidebar.
    actionable: bool
    # The light's flaky notices for a source this row's verdict rests on, added at publish
    # (`footprint_store.attach_row_notices`). Advice: it never makes a row block. Absent for none.
    notices: NotRequired[List[dtcommon.LightNotice]]
    # The line that hands this finding's fast-forward pulls to the batch tool, added at publish
    # (`batch_handover.attach`). Absent on a row with none.
    batch_command: NotRequired[str]


class Verification(TypedDict):
    """One thing that was checked and found fine, for the window's collapsed reassurance rows."""

    category: str
    title: str
    count: int
    detail: str
    items: List[ResolutionItem]


def cheapest_first(resolution: Mapping[str, Any]) -> Tuple[int, int, str]:
    """Sort key: tier, then the bigger count, then category so runs stay comparable.

    Reads defensively rather than by key, because the re-check path merges rows that *this* code
    did not write - a resolutions.json from before `tier` existed sorts rather than raising. A
    missing tier defaults to per-item, so an older row is never mistaken for free work.

    `Mapping`, because it sorts both the report's `Resolution` rows and the re-check's plain
    dicts, and a TypedDict is assignable to no mutable dict type. Narrowing it back would still
    pass mypy: the report's `sorted` call sits in a `Dict[str, Any]` value, which solves the
    element type to Any. ty is what catches it.
    """
    tier = resolution.get("tier", TIER_PER_ITEM)
    return (
        int(tier) if isinstance(tier, int) else TIER_PER_ITEM,
        -int(resolution.get("count", 0) or 0),
        str(resolution.get("category", "")),
    )


def make_resolution(
    category: str,
    title: str = "",
    detail: str = "",
    count: int = 0,
    command: str = "",
    command_note: str = "",
    spends_credentials: bool = False,
    privileged: bool = False,
    tier: int = TIER_PER_ITEM,
    items: Optional[List[ResolutionItem]] = None,
    blocks_light: Optional[bool] = None,
    walkthrough: str = "",
    actionable: bool = True,
    key: str = "",
    title_args: Optional[Dict[str, str]] = None,
) -> Resolution:
    """With `key`, the title is `text_keys.TITLES[key]` said for `count` with `title_args`, and
    `title` is ignored. Every resolver passes a key (`test_text_keys` holds them to it); `title`
    alone is for a fixture that stands in for a row another build wrote."""
    args = dict(title_args or {})
    return {
        "category": category,
        "title": text_keys.title_text(key, count, args) if key else title,
        "title_key": key,
        "title_args": args,
        "detail": detail,
        "count": count,
        "command": command,
        "command_note": command_note,
        "spends_credentials": spends_credentials,
        "privileged": privileged,
        "tier": tier,
        # Which light owns this, so the window can group without knowing the categories.
        "light": LIGHT_BY_CATEGORY.get(category, "thirdparty"),
        # Whether ignoring this row leaves a light failing. All else is offered, not demanded.
        # None defers to the category; a resolver in a mixed category answers for its own row.
        "blocks_light": (category in BLOCKING_CATEGORIES if blocks_light is None else blocks_light),
        "items": items or [],
        # The row's own walkthrough when its category has several kinds of work, else the
        # category's; see categories.CATEGORY_WALKTHROUGHS.
        "walkthrough": walkthrough or categories.CATEGORY_WALKTHROUGHS.get(category, ""),
        # A finding that fails a light is always work: rule 1 lets one fail only with a remedy.
        "actionable": actionable
        or (category in BLOCKING_CATEGORIES if blocks_light is None else blocks_light),
    }


def recount_title(row: Mapping[str, Any], count: int) -> str:
    """`row`'s title for `count`, said again from its key; see `text_keys.recount`."""
    args = row.get("title_args")
    # A dict comprehension: the stored values as strings, whatever a reader of the file made them.
    return text_keys.recount(
        str(row.get("title", "")),
        str(row.get("title_key") or ""),
        {str(name): str(value) for name, value in args.items()} if isinstance(args, dict) else {},
        count,
    )


def item(name: str, path: str = "", command: str = "", source: str = "") -> ResolutionItem:
    """One row under a finding. `path` is where it is; empty when the thing has no location.
    `source` is the retry label its verdict rests on, kept only when given."""
    made: ResolutionItem = {"name": name, "path": path, "command": command}
    if source:
        made["source"] = source
    return made


def check_source(check: Mapping[str, Any]) -> str:
    """The retry label a recipe check ran under, `autopkg-<target>` as `checks_autopkg` names it,
    or "" for a record with no target."""
    target = str(check.get("target") or "")
    return "autopkg-" + target if target else ""


def read_autopkg_preferences(keys: Sequence[str]) -> Dict[str, Any]:
    return dtcommon.read_user_domain(AUTOPKG_PREFERENCES_DOMAIN, keys)


def autopkg_repo_names(preferences: Optional[Dict[str, Any]] = None) -> Set[str]:
    """Every repo name autopkg knows, from both preference lists, prefix stripped.

    Here rather than in the git resolvers because light 2 reads it too, to count by the split
    the duplicate rows file by, and the resolvers import the light rather than the reverse.
    """
    if preferences is None:
        preferences = read_autopkg_preferences(AUTOPKG_REPO_KEYS)
    names: Set[str] = set()
    for key in preferences.get("RECIPE_REPOS") or {}:
        names.add(os.path.basename(str(key)).replace(RECIPE_REPO_PREFIX, ""))
    for search_dir in preferences.get("RECIPE_SEARCH_DIRS") or []:
        names.add(os.path.basename(str(search_dir)).replace(RECIPE_REPO_PREFIX, ""))
    return {name for name in names if name}


AUTOPKG_DEFAULT_OVERRIDE_DIR = "~/Library/AutoPkg/RecipeOverrides"


def reachable_override_dirs(config: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """(dirs autopkg will search, configured dirs it will not). Both expanded.

    An override autopkg cannot find is not an override. `RECIPE_OVERRIDE_DIRS` is what autopkg
    searches, and a directory we are configured to read that is absent from it contains files
    autopkg will never resolve - so counting one as `ready` promises a `make-override` and a run
    against a recipe autopkg reports as missing. Same reasoning as `configured_repos`, which
    refuses to trust `RECIPE_REPOS` without the directory existing.

    Measured on one machine: 32 override files sat in a second configured directory while the
    preference was unset, so autopkg searched only its own default and resolved none of them.
    """
    preferences = read_autopkg_preferences(("RECIPE_OVERRIDE_DIRS",))
    autopkg_dirs = preferences.get("RECIPE_OVERRIDE_DIRS") or [AUTOPKG_DEFAULT_OVERRIDE_DIR]
    if isinstance(autopkg_dirs, str):
        autopkg_dirs = [autopkg_dirs]
    searched = {os.path.realpath(os.path.expanduser(str(item))) for item in autopkg_dirs}
    reachable: List[str] = []
    unreachable: List[str] = []
    for item in config.get("autopkg", {}).get("override_dirs", []):
        expanded = os.path.expanduser(str(item))
        target = reachable if os.path.realpath(expanded) in searched else unreachable
        target.append(expanded)
    return reachable, unreachable


# The recipe file names autopkg reads. Matched as suffixes rather than by containing `.recipe`,
# which also counts `Foo.install.recipe.bak` as an override autopkg will never load.
OVERRIDE_SUFFIXES = (".recipe", ".recipe.plist", ".recipe.yaml")
YAML_SUFFIX = ".yaml"
YAML_IDENTIFIER = re.compile(r"""^Identifier:\s*(?P<value>"[^"]*"|'[^']*'|[^#\s]+)""")


def override_stem(entry_name: str) -> str:
    """`<Base>.<type>` for a file autopkg reads as a recipe, "" for anything else."""
    for suffix in OVERRIDE_SUFFIXES:
        if entry_name.endswith(suffix):
            return entry_name[: -len(suffix)]
    return ""


def index_override_stems(override_dirs: List[str]) -> Dict[str, Tuple[str, str]]:
    """normalized "<Base>.<type>" -> (path, identifier) for every override on disk."""
    stems: Dict[str, Tuple[str, str]] = {}
    for override_dir in override_dirs:
        if not os.path.isdir(override_dir):
            continue
        for entry_name in sorted(os.listdir(override_dir)):
            stem = override_stem(entry_name)
            if not stem:
                continue
            path = os.path.join(override_dir, entry_name)
            stems.setdefault(normalize_shortname(stem), (path, read_override_identifier(path)))
    return stems


def read_override_identifier(override_path: str) -> str:
    """Identifiers are unambiguous where shortnames collide with the parent recipe."""
    if override_path.endswith(YAML_SUFFIX):
        return read_yaml_identifier(override_path)
    try:
        with open(override_path, "rb") as override_handle:
            contents = plistlib.load(override_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    return str(contents.get("Identifier", "")) if isinstance(contents, dict) else ""


def read_yaml_identifier(override_path: str) -> str:
    """The top-level `Identifier:` of a YAML override, "" when there is none to read.

    Deliberately not a YAML parser, so the daemon takes no dependency for one key: an override
    autopkg writes puts `Identifier` at column 0 as a plain or quoted scalar, and that is all this
    reads. An indented `Identifier` belongs to a nested mapping and is not the recipe's. Anything
    stranger - a block scalar, an anchor - reads as "", which callers treat as no identifier.
    """
    try:
        with open(override_path, encoding="utf-8") as override_handle:
            lines = override_handle.readlines()
    except (OSError, UnicodeDecodeError):
        return ""
    for line in lines:
        found = YAML_IDENTIFIER.match(line)
        if found:
            return found.group("value").strip("\"'")
    return ""


def normalize_shortname(name: str) -> str:
    """The collapsing rule both halves use, so an override file and a recipe name meet.

    Lives here rather than in either caller because the two would otherwise each have their
    own, and the day they disagree is the day an override on disk stops matching the recipe it
    overrides.
    """
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def override_made_for(recipe: str, config: Dict[str, Any]) -> str:
    """The override file for `recipe` if autopkg can find one now, else "".

    Read from disk on purpose. `autopkg-recipe-map.json` records what light 3 last saw, and the
    one thing somebody does between light runs is exactly `autopkg make-override` - so a window
    re-checking this category against the map reports the work it was just asked about as still
    outstanding. The map is the light's memory; this is the question.
    """
    if not recipe:
        return ""
    reachable, _ = reachable_override_dirs(config)
    found = index_override_stems(reachable).get(normalize_shortname(recipe))
    return found[0] if found else ""


def shell_argument(value: str) -> str:
    """One dynamic value, quoted so a person can paste the line it appears in.

    Nothing here ever runs these commands - decision 6 - which is exactly why the quoting
    matters: the command is *handed over*, and the shell that receives it is the operator's.
    An app called `Some App.app`, a configured map path with a space, a recipe identifier with
    a quote in it all break the line silently; `"/tmp/$(touch x)"` does something worse,
    because command substitution is live inside double quotes and a rendered path is not
    always one somebody chose - an app name comes off the disk.

    `shlex.quote` leaves an ordinary path alone and wraps anything else in single quotes, so
    the common line stays readable and the unusual one stays inert. Template placeholders -
    `<repo>`, `<app name>` - are not values and must not come through here: quoting them would
    turn an instruction into a literal argument.
    """
    return shlex.quote(value)


def shell_command(*parts: str) -> str:
    """A command line from a program name and its already-safe or literal parts.

    A thin join, so the call sites read as argv and the quoting decision stays visible at each
    argument rather than being buried in a format string.
    """
    return " ".join(part for part in parts if part)


def still_on_disk(repo: Dict[str, Any]) -> bool:
    """Whether the checkout this record describes is still there.

    One `isdir` per repo, and worth every one of them. git-repos.json describes the git light's
    last run, and the useful half of what it says - which repos exist, and where - stops being
    true the moment somebody acts on the report. Six duplicate checkouts were removed twenty
    minutes after a run here and kept being recommended for removal, because an age threshold
    cannot catch a record that is only minutes old and already wrong.

    Age still gets reported, for the attributes this cannot cheaply confirm: a branch name or a
    dirty count needs git, not a stat. Existence is the one fact worth re-checking on every read,
    because it is the one that makes a whole row meaningless rather than slightly off.
    """
    path = str(repo.get("path", ""))
    return bool(path) and os.path.isdir(path)
