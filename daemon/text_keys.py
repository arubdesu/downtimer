"""Every finding title and every light failure reason, by a fixed key, with its English.

A key names a message, never its wording: rewording the English here changes no key, so a
finding is recognized across runs by `title_key` rather than by its title. The window's
struck-through history, the menu's *new* marks, snoozes and `churn.jsonl` all match on it, and a
build that rewords a title no longer reads as a finding closing and another opening.

The English stays here, in the daemon, as the fallback: `status.json` and `resolutions.json`
carry the full sentence beside the key, so a log line and the window always agree, and an app
older than the daemon still shows correct English. `tools/text_catalog.py --write` copies the keys
and their English into the app's String Catalog (`Localizable.xcstrings`), and the docs audit
fails when the two disagree.

Key format: `<category>.<slug>` for a title, where `<category>` is the row's category key, or
one of `AREAS` when one call site writes rows into several categories. A failure reason's key is
its `reason`, already matched by machines; its catalog entry is `reason.<reason>`.

A title's English is a `Title`: its `one` and `other` forms, `{count}` where the count goes and
`{name}` for any other value the call site passes in `title_args`. Plural rules for any other
language live in the app's catalog; this module keeps English's two forms only.

Only a message whose one value is the count has a catalog entry. A title naming a tool, a
version or a size takes those values from `title_args`, and the app shows the daemon's English
for it until the catalog can take arguments: that is the larger, later part of T18, with the
descriptions.
"""

import string
from typing import Dict, List, Mapping, NamedTuple, Optional, Set, Tuple

import dtcommon

# Prefixes for keys whose call site writes rows into several categories (a cache per tool, a pin
# audit per kind, a package manager per category). Every other key starts with its category.
AREAS = frozenset({"build-caches", "pins", "report", "team-managed"})
# The catalog key of a failure reason: `reason.` and the reason, so it can never equal a title's
# key or the English an app literal is keyed by.
REASON_PREFIX = "reason."


class Title(NamedTuple):
    """A message's English in each CLDR plural category English has."""

    one: str
    other: str


def fixed(text: str) -> Title:
    """A message that reads the same at every count."""
    return Title(text, text)


def counted(template: str, noun: str, plural: str = "") -> Title:
    """`template`'s first `{}` is the count and its noun: `noun` for one, `plural` (default
    `noun` plus "s") for any other count. The call sites' own convention before keys existed."""
    return Title(
        template.replace("{}", "{count} " + noun, 1),
        template.replace("{}", "{count} " + (plural or noun + "s"), 1),
    )


GC_TITLE = "Clean pre-commit's hook cache with pre-commit gc"
HELD_TITLE = "{} with a newer release still cooling"

TITLES: Dict[str, Title] = {
    # build_caches
    "build-caches.not-measured": fixed("{tool}'s cache was not measured"),
    "bazel-cache.output-bases": counted("{} clear Bazel's output bases", "line"),
    "build-caches.over-threshold": counted(
        "{} clear {tool}'s cache, {over} over its {threshold} threshold", "line"
    ),
    "pre-commit.gc": fixed(GC_TITLE),
    # hold_rows
    "cli-tools.held-cooling": counted(HELD_TITLE, "command-line tool"),
    "autopkg-updates.held-cooling": counted(HELD_TITLE, "app"),
    # jetbrains_toolbox
    "jetbrains-toolbox.behind": counted("{} behind their Toolbox channel", "JetBrains tool"),
    "jetbrains-toolbox.not-compared": counted("{} could not be compared", "Toolbox tool"),
    # operator_cache
    "autopkg-cache.duplicate-product": fixed(
        "A product is cached more than once in AutoPkg's cache"
    ),
    "autopkg-cache.clear-duplicates": counted(
        "{} clear a second copy of a product from AutoPkg's cache", "line"
    ),
    "autopkg-cache.not-measured": fixed("AutoPkg's cache size was not measured"),
    # resolutions: a category whose artifact is there and did not read, in any category
    "report.backing-unreadable": fixed("{name} did not read, so these findings are not shown"),
    "autopkg-cache.over-threshold": counted(
        "{} clear AutoPkg's cache, {over} over its {threshold} threshold, by recipe", "line"
    ),
    # pkg_receipts
    "pkg-receipts.behind-installable": counted(
        "{} behind upstream, with a recipe that installs", "package"
    ),
    "pkg-receipts.behind-no-command": counted(
        "{} behind upstream that no single command closes", "package"
    ),
    "pkg-receipts.currency-unknown": counted(
        "{} whose currency could not be established", "package"
    ),
    "pkg-receipts.name-match-only": counted(
        "{} a recipe may patch, matched by name only", "package"
    ),
    "pkg-receipts.software-gone": counted("{} for software no longer on disk", "receipt"),
    # recipe_feeds
    "recipe-feeds.behind-feed": counted(
        "{} behind their own update feed while their recipe check says current", "app"
    ),
    "recipe-feeds.held-cooling": counted(
        "{} whose update service names a newer release still cooling", "app"
    ),
    # resolutions: dependencies, unused apps
    "dependencies.not-usable": fixed("{name} is not usable"),
    "unused-apps.unused": counted("{} unused long enough to be worth removing", "app"),
    # resolutions: command-line tools
    "cli-tools.behind-within-line": counted(
        "{} behind within the line their version manager keeps", "command-line tool"
    ),
    "cli-tools.version-manager-differs": counted(
        "{} from upstream",
        "command-line tool a version manager keeps differs",
        "command-line tools a version manager keeps differ",
    ),
    "cli-tools.mirror-not-compared": counted(
        "{} whose mirror could not be compared", "version manager tool"
    ),
    "cli-tools.newer-line-on-mirror": counted(
        "{} with a newer release line on your mirror", "version manager tool"
    ),
    "cli-tools.behind-install-changes-nothing": counted(
        "{} behind upstream, but an install would not change what runs", "command-line tool"
    ),
    "cli-tools.behind-installable": counted(
        "{} behind upstream, with a recipe that installs", "command-line tool"
    ),
    "cli-tools.superseded-copies": counted(
        "{} of updated tools still on disk", "superseded copy", "superseded copies"
    ),
    "cli-tools.duplicates-os-copy": counted(
        "{} of a tool macOS already provides, no newer than Apple's", "copy", "copies"
    ),
    "cli-tools.newer-copy-not-run": counted(
        "{} a newer copy installed that your shell does not run", "tool has", "tools have"
    ),
    "cli-tools.duplicates-os-binary": counted(
        "{} a binary the OS provides",
        "command-line tool duplicates",
        "command-line tools duplicate",
    ),
    "cli-tools.behind-no-recipe": counted(
        "{} behind upstream, no recipe that installs", "command-line tool"
    ),
    "cli-tool-repos.not-added": fixed("{names} cannot be version-checked: {repos} not added"),
    "cli-tools.launcher-dangling": counted(
        "{} at nothing",
        "launcher on your search path points",
        "launchers on your search path point",
    ),
    "cli-tools.search-path-repeated": counted(
        "{} listed more than once", "search-path entry", "search-path entries"
    ),
    "cli-tools.recipes-without-override": fixed(
        "{tools} AutoPkg could keep current: {recipes} with no override"
    ),
    # resolutions: AutoPkg readiness
    "autopkg-repos.search-path-gone": counted(
        "{} in the search path, no longer on disk", "recipe repo"
    ),
    "autopkg-repos.needs-repo": counted("{} a recipe repo added first", "app needs", "apps need"),
    "autopkg-overrides.no-override": counted(
        "{} an .install recipe but no override", "app has", "apps have"
    ),
    # override_trust
    "autopkg-overrides.trust-differs": Title(
        "{count} override autopkg refuses to run until it is trusted again",
        "{count} overrides autopkg refuses to run until they are trusted again",
    ),
    "autopkg-overrides.trust-unknown": counted("{} whose trust was not compared", "override"),
    "autopkg-recipes.no-usable-install": counted(
        "{} recipes but no usable .install", "app has", "apps have"
    ),
    "autopkg-recipes.no-recipe-in-org": counted("{} matched no recipe in the org", "app"),
    # resolutions: Apple
    "apple-updates.offered-unlisted": counted("{} offered by Software Update", "Apple update"),
    "apple-updates.offered": Title(
        "{name} is offered by Software Update",
        "{count} Apple updates are offered by Software Update",
    ),
    "mac-app-store.replaced-by-editions": counted(
        "{} no longer on the App Store, replaced by editions you have installed", "Apple app"
    ),
    "mac-app-store.inside-grace": counted(
        "{} released in the last {days}, which the App Store may not offer yet",
        "App Store update",
    ),
    "mac-app-store.needs-newer-macos": counted(
        "{} a newer macOS than this Mac runs",
        "App Store update needs",
        "App Store updates need",
    ),
    "mac-app-store.not-offered": counted(
        "{} the store lists newer than the App Store offers", "Creator Studio app"
    ),
    "mac-app-store.offer-unconfirmed": counted(
        "{} whose App Store offer could not be confirmed", "Creator Studio app"
    ),
    "mac-app-store.behind": counted("{} behind the store", "App Store app"),
    # resolutions: AutoPkg updates and checks
    "autopkg-updates.behind-own-build": counted(
        "{} behind a package your own autopkg run already built", "app"
    ),
    "autopkg-updates.behind-recipe": counted("{} behind the version their recipe offers", "app"),
    "autopkg-updates.download-version-unread": counted(
        "{} a new download whose version was not read", "app has", "apps have"
    ),
    "autopkg-updates.recipe-download-version-unread": counted(
        "{} whose recipe download's version was not read", "app"
    ),
    "autopkg-checks.rate-limited": counted(
        "{} refused by GitHub's rate limit, keeping the last answer", "recipe check"
    ),
    "autopkg-checks.not-asked": counted(
        "{} not asked this run, keeping the last answer", "GitHub-backed recipe check"
    ),
    "autopkg-checks.low-data": counted(
        "{} not checked on a low data connection, keeping the last result", "recipe check"
    ),
    "autopkg-checks.low-power": counted(
        "{} not checked in Low Power Mode, keeping the last result", "recipe check"
    ),
    "autopkg-checks.failed": counted("{} failed", "recipe check"),
    # resolvers_git: checkouts
    "reference-clones.larger-than-needed": counted(
        "{} to be: a shallow clone would do",
        "checkout larger than it needs",
        "checkouts larger than they need",
    ),
    "duplicate-recipe-repos.reproducible": counted(
        "{} checked out twice, safely reproducible", "recipe repo"
    ),
    "duplicate-recipe-repos.unpushed-work": counted(
        "{} work not on any remote", "duplicate recipe repo has", "duplicate recipe repos have"
    ),
    "duplicate-recipe-repos.unpushed-work-or-unchecked": counted(
        "{} work not on any remote, or could not be checked",
        "duplicate recipe repo has",
        "duplicate recipe repos have",
    ),
    "git-repos.unpushed-commits": counted(
        "{} commits that exist nowhere else", "repo has", "repos have"
    ),
    "git-repos.unmeasured-topic-branch": counted(
        "{} off default, and whether the work exists elsewhere is unknown", "repo"
    ),
    "git-repos.pushed-topic-branch": counted(
        "{} checked out somewhere other than the remote's default", "repo"
    ),
    "git-repos.behind-upstream": counted("{} on the default branch but behind", "repo"),
    "git-repos.behind-purpose-unknown": counted(
        "{} on the default branch but behind, and why it is checked out is unknown", "repo"
    ),
    "git-repos.fork-behind-project": counted(
        "{} upstream project", "fork behind its", "forks behind their"
    ),
    "git-repos.upstream-unknown": counted("{} whose upstream was not asked", "repo"),
    "git-repos.autopkg-recipe-repo": counted(
        "{} drifted", "AutoPkg recipe repo has", "AutoPkg recipe repos have"
    ),
    "git-repos.recipe-repos-unfetched": fixed(
        "AutoPkg recipe repos last fetched {days}d ago ({count} of them)"
    ),
    "git-repos.recipe-repos-behind": counted("{} behind their remote", "AutoPkg recipe repo"),
    "git-repos.dirty-tree": counted("{} uncommitted changes", "repo has", "repos have"),
    "git-repos.other": counted("{} in another state", "repo"),
    # resolvers_git: pins
    "terraform.behind": counted("{} behind the registry", "provider pin"),
    "pre-commit.behind": counted("{} behind upstream", "hook pin"),
    "pins.not-measured-cannot-run": fixed(
        "{kind} pin currency has not been measured recently, and the audit cannot run here"
    ),
    "pins.not-measured": fixed("{kind} pin currency has not been measured recently"),
    "pre-commit.hook-tool-interpreter-missing": counted(
        "{} whose interpreter is gone", "pre-commit hook tool"
    ),
    "pre-commit.hook-tool-behind": counted("{} behind upstream", "pre-commit hook tool"),
    "pre-commit.hook-cache-sprawl": fixed(
        "Hook cache sprawl, and local CLI tools the pin audit does not see"
    ),
    # rosetta
    "rosetta.arm64-available": counted(
        "{} running under Rosetta with an arm64 build to switch to", "install"
    ),
    "rosetta.forced": counted("{} set to Open using Rosetta", "app"),
    "rosetta.no-arm64-known": counted(
        "{} running under Rosetta with no arm64 build known", "install"
    ),
    "rosetta.arm64-only-offered": counted(
        "{} whose recipe offers an arm64-only build", "universal install"
    ),
    # self_updaters
    "self-updating.behind": counted("{} behind their own updater", "app"),
    "self-updating.held-cooling": counted(HELD_TITLE, "self-updating app"),
    "self-updating.feed-unsettled": counted(
        "{} whose feed does not settle it", "self-updating app"
    ),
    # staged_updates
    "staged-updates.older-than-installed": counted(
        "{} with a staged update older than the installed copy", "app"
    ),
    "staged-updates.applies-on-quit": counted(
        "{} with a staged update that applies when they quit", "app"
    ),
    "staged-updates.not-compared": counted("{} whose version was not compared", "staged update"),
    # app_leftovers
    "app-leftovers.running": counted(
        "{} left by a removed app", "background job or helper", "background jobs or helpers"
    ),
    "app-leftovers.data": counted(
        "{} left by a removed app", "folder or preference file", "folders and preference files"
    ),
    "app-leftovers.not-read": counted("{} not read", "Library folder"),
    # team_managed
    "team-managed.newer-version": counted("{} with a newer version {updater} installs", "package"),
    "team-managed.yours-newer": counted("{} of yours with a newer version", "package"),
    "team-managed.snoozed": counted("{} snoozed until the version after", "package"),
    "team-managed.not-checked": counted("{} not checked, by your choice", "package"),
    "team-managed.newer-unreadable": counted("{} whose newer version could not be read", "package"),
    "team-managed.mine-elsewhere": counted("{} you manage yourself", "package"),
}

# Every light failure reason. A reason whose text names values (versions, names, durations)
# maps to None: its call site writes the English through `dtcommon.failure`, and it has no
# catalog entry yet. A reason whose only value is the count has its English here, and its call
# site writes it through `failure` below, so the sentence exists once.
REASONS: Dict[str, Optional[Title]] = {
    # checks_apple
    "sofa_unreachable": None,
    "macos_behind": None,
    "unpatched_cves": Title("{count} unpatched CVE", "{count} unpatched CVEs"),
    "beta_feed_disabled": fixed("no release data and beta feed disabled"),
    "beta_feed_unavailable": fixed("beta feed unavailable"),
    "no_feed_knows_this_build": None,
    "beta_build_uncomparable": None,
    "beta_build_behind": None,
    "xprotect_unavailable": fixed("XProtect comparison unavailable"),
    "signal_unreadable": None,
    "signal_delivery_stalled": None,
    "softwareupdate_unavailable": fixed("softwareupdate scan unavailable"),
    "apple_updates_offered": None,
    "store_lookup_unavailable": fixed("Mac App Store lookup unavailable"),
    "store_apps_outdated": counted("{} outdated", "App Store app"),
    "store_apps_unresolved": counted("{} unresolved", "App Store app"),
    # checks_autopkg
    "packages_behind": None,
    "managed_packages_behind": None,
    "apps_behind_own_updater": None,
    "staged_update_older": None,
    "app_leftover_running": None,
    "nothing_verified": fixed("nothing verified: no `.install` override on a still-used app"),
    "cli_tools_behind": None,
    "apps_unused": None,
    "apps_not_ready": None,
    "override_trust_differs": None,
    "apps_unrecipeable": counted("{} no usable recipe", "app has", "apps have"),
    "rosetta_fixable": None,
    "rosetta_forced": None,
    "updates_available": None,
    "recipe_feed_stale": None,
    "awaiting_baseline": fixed("{count} awaiting baseline"),
    "check_errors": counted("{}", "check error"),
    "provenance_unavailable": fixed("provenance unavailable, so counts below are overstated"),
    # checks_git
    "repos_need_attention": None,
    "git_root_missing": None,
    # dependencies
    "dependency_missing": None,
    "dependency_unusable": None,
    # jetbrains_toolbox
    "toolbox_tools_behind": None,
}


def fields(text: str) -> Set[str]:
    """The named placeholders in `text`: `count` and any `title_args` it needs."""
    # A set comprehension over the format string's parsed fields, literal text skipped.
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def form(title: Title, count: int) -> str:
    """The form of `title` English uses for `count`."""
    return title.one if dtcommon.plural_category(count) == "one" else title.other


def render(title: Title, count: int, args: Optional[Mapping[str, str]] = None) -> str:
    """`title` in English for `count`, with `args` in its named placeholders."""
    return form(title, count).format(count=count, **dict(args or {}))


def title_text(key: str, count: int, args: Optional[Mapping[str, str]] = None) -> str:
    """The English title `key` names, for `count`. A key not in `TITLES` raises `KeyError`:
    a finding with no registered title is a programming error the suite catches."""
    return render(TITLES[key], count, args)


def recount(title: str, key: str, args: Mapping[str, str], count: int) -> str:
    """A row's title after a re-check moved its count to `count`.

    A row this build knows by its key is said again from `TITLES`, its noun agreeing. A row with
    no key, or a key this build does not have, was written by another build: its leading number
    moves and its words stay as they were until the next light run writes it again.
    """
    known = TITLES.get(key) if key else None
    if known is not None:
        try:
            return render(known, count, args)
        except (KeyError, IndexError, ValueError):
            pass
    head = title.split(" ", 1)
    if head[0].isdigit():
        return " ".join([str(count)] + head[1:])
    return title


def failure(reason: str, category: str = "", count: int = 0) -> dtcommon.LightFailure:
    """`dtcommon.failure` for a reason whose English is in `REASONS`, said for `count`."""
    english = REASONS[reason]
    if english is None:
        raise KeyError("{} names values; pass its text to dtcommon.failure".format(reason))
    return dtcommon.failure(reason, render(english, count), category=category, count=count)


def catalog_value(text: str) -> str:
    """`text` as a format string: `%` escaped, `{count}` as the `%lld` the app passes."""
    return text.replace("%", "%%").replace("{count}", "%lld")


def catalog_entries() -> List[Tuple[str, Title]]:
    """(catalog key, English) for every message the app can render from its catalog: every
    title and reason whose only value is the count. Sorted by key."""
    entries: List[Tuple[str, Title]] = []
    for key, title in TITLES.items():
        if fields(title.one) | fields(title.other) <= {"count"}:
            entries.append((key, title))
    for reason, english in REASONS.items():
        if english is not None and fields(english.one) | fields(english.other) <= {"count"}:
            entries.append((REASON_PREFIX + reason, english))
    return sorted(entries)
