"""Every finding category, and the four facts each surface needs about it.

A category was six edits in four files: the light that owns it, whether its rows block that
light, how it re-checks, the Swift enum, that enum's light and label switches, and the README.
Nothing compared the two sides, so a category could exist in the daemon with no row in the
sidebar and every test would pass - `reference-clones` nearly shipped that way.

The facts live here as data rather than as three dicts keyed by the same strings in three
places. `resolutions` derives its lookups from this, and `test_classification` compares the
keys against the Swift enum, so a category added on one side and forgotten on the other fails
the suite rather than going quiet in a window.

**What is deliberately not here.** The explanation each sidebar row shows when a category is
empty stays in Swift. It has to exist when there is no finding to include it, and putting prose
in an artifact the app must read to render a static label buys coupling and no correctness. So
the daemon owns the shape of the set and the app owns what the rows say about themselves.

**Shaped for a store it does not yet have.** If the accounting of findings ever moves into
SQLite, this is the categories table: flat rows, a stable key, no behavior. Nothing here
imports anything, which is what keeps that move a copy rather than an unpicking.
"""

from typing import Dict, List, Sequence, Set, Tuple, TypedDict

# Which lights exist, in the order every surface shows them. `prerequisite` is not a light: it
# is where a category sits that no single light owns, which the sidebar draws above the three.
LIGHT_APPLE = "apple"
LIGHT_GIT = "git"
LIGHT_THIRDPARTY = "thirdparty"
LIGHT_PREREQUISITE = "prerequisite"
# The three squares, as a set to test membership against. `prerequisite` is deliberately not in
# it: it is where a category sits that no single light owns, and a dependency declaring it - or
# declaring the daemon itself, which is not a light at all - is declaring that nothing fails for it.
LIGHT_KEYS = (LIGHT_APPLE, LIGHT_GIT, LIGHT_THIRDPARTY)

# How a category answers "is this cleared?" without re-running the light that found it. The
# distinction exists because light 3 spends minutes on `autopkg run --check` to answer what the
# filesystem often already knows.
RECHECK_LIVE = "live"  # re-derived from disk or preferences, cheap, authoritative
RECHECK_NARROWED = "narrowed"  # live, but only for the items this finding names
RECHECK_ARTIFACT = "artifact"  # the audit report *is* the source; re-read it and report its age
RECHECK_ARTIFACT_AND_DISK = "artifact+disk"  # the report for versions, disk for what is there
RECHECK_NEEDS_LIGHT = "needs-light"  # cannot be answered offline at all


class Category(TypedDict):
    """One category, as every surface needs to know it.

    `blocks` is the default answer to "does its light fail over this", not a tier: tier is how
    much work a row is, and plenty of one-command work is optional. A resolver in a category
    with rows on both sides passes `blocks_light` per row and overrides this.
    """

    key: str
    light: str
    blocks: bool
    recheck: str
    note: str


CATEGORIES: Tuple[Category, ...] = (
    {
        "key": "dependencies",
        # Not a light's. The tools here are required by different lights - osqueryi by
        # apple, git by git, autopkg by third-party, the interpreter by all of them - so filing
        # the row under any one of them picks a winner arbitrarily. The outline has no fourth
        # group, so it files them under apple and the sidebar sits them above the lights, which
        # is the honest placement. A failing dependency also reaches the details of whichever
        # light needed it, so the tree's choice loses nothing but precision about ownership.
        "light": LIGHT_APPLE,
        "blocks": True,
        "recheck": RECHECK_LIVE,
        "note": "a check that cannot run is fail-closed",
    },
    {
        "key": "apple-updates",
        "light": LIGHT_APPLE,
        "blocks": True,
        # Needs its light. Only `softwareupdate --list` can say an update is no longer offered,
        # and that is a scan of Apple's catalog over the network (4.2s to 4.9s in the measured
        # stage timings, bounded at 300s), which no resolver may make. What closes the row is an
        # install, and a macOS update restarts the Mac; the apple agent is RunAtLoad, so light 1
        # runs again at the next login.
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "Software Update installs them; asking again is a network scan, so light 1 does",
    },
    {
        "key": "mac-app-store",
        "light": LIGHT_APPLE,
        "blocks": True,
        # What changes when somebody presses Update is the bundle on disk, and reading that
        # needs nothing. The store figure beside it is the light's last measurement and asking
        # Apple again does need the network - so the row closes on fresh local evidence against
        # a remembered upstream one, exactly as a CLI tool's does.
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "one click in the App Store; the installed version is re-read from the bundle",
    },
    {
        "key": "apple-bundled",
        # Verified-only. It owns no findings, but the window groups by light and would default
        # this to thirdparty, putting Apple's own apps under the wrong heading.
        "light": LIGHT_APPLE,
        "blocks": False,
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "confirmed-fine rows only",
    },
    {
        "key": "git-repos",
        "light": LIGHT_GIT,
        "blocks": True,
        "recheck": RECHECK_NARROWED,
        "note": "every offender has a git command; a finding names the repos to re-inspect",
    },
    {
        "key": "duplicate-recipe-repos",
        "light": LIGHT_GIT,
        # Has rows on both sides. The reproducible duplicates are disk, not drift, and fail
        # nothing - light 2 does not count their problems either; the ones with work were
        # taken from `git-repos` ahead of it, so that row blocks exactly when one of its repos
        # has a problem. `checks_git.counts_toward_light` answers per repo for both.
        "blocks": False,
        # Narrowed: what closes an unpushed-work row is a commit, a push or a discard, which only
        # inspecting those repos again can see. The reproducible row's claim is that the
        # checkout exists, which is re-read from the disk without asking git anything.
        "recheck": RECHECK_NARROWED,
        "note": "a duplicate checkout is disk; the work one has is re-inspected per repo",
    },
    {
        "key": "reference-clones",
        "light": LIGHT_GIT,
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "somebody else's project, cloned with more history than anything here reads",
    },
    {
        "key": "terraform",
        "light": LIGHT_GIT,
        # Never: decision *Pre-commit and Terraform findings never fail a light, and a repo is
        # checked only when ticked*.
        "blocks": False,
        "recheck": RECHECK_ARTIFACT,
        "note": "the pin is edited to the newer rev; re-auditing needs no credential",
    },
    {
        "key": "pre-commit",
        "light": LIGHT_GIT,
        # Never: decision *Pre-commit and Terraform findings never fail a light, and a repo is
        # checked only when ticked*.
        "blocks": False,
        "recheck": RECHECK_ARTIFACT,
        "note": "the pin is edited to the newer rev; re-auditing needs a token",
    },
    {
        "key": "autopkg-repos",
        "light": LIGHT_THIRDPARTY,
        "blocks": True,
        "recheck": RECHECK_LIVE,
        "note": "repo-add, then the recipe becomes reachable",
    },
    {
        "key": "autopkg-overrides",
        "light": LIGHT_THIRDPARTY,
        "blocks": True,
        "recheck": RECHECK_LIVE,
        "note": "make-override",
    },
    {
        "key": "autopkg-recipes",
        "light": LIGHT_THIRDPARTY,
        # Not blocking, and the distinction is decision 11's: an app with no `.install` recipe
        # needs authoring or an upstream conversation, which no command here closes. A light
        # may only fail for something a command fixes.
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "authoring or asking; the row names the owner",
    },
    {
        "key": "autopkg-updates",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: an app behind what its recipe offers, or a new download whose
        # version was not read, blocks; one unchanged upstream and not compared is optional work.
        "blocks": True,
        # The install rewrites the bundle, so it is re-read against the offered version the
        # light's check recorded. A download with no readable version stays until the light.
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "the recipe offers a newer version than installed; the run installs the checked "
        "download while it is unchanged",
    },
    {
        "key": "recipe-feeds",
        "light": LIGHT_THIRDPARTY,
        # Blocks: the app is behind the feed its own bundle declares while its recipe check said
        # current, and pointing the override at that feed, or the app's own updater, closes it.
        "blocks": True,
        # The install rewrites the bundle, so it is re-read against the feed figure the light
        # measured, as self-updating's is; asking the feed again needs the light.
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "the override is pointed at the app's own feed and run; re-read from the bundle",
    },
    {
        "key": "autopkg-checks",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides, answered per row by `resolve_recipe_checks`. A check that
        # failed blocks: the recipe, its override or its repo is somebody's to fix, and the row
        # hands over the run that reproduces it. A check GitHub's rate limit refused blocks
        # nothing, because only waiting or a token lifts the limit (decision: a rate limit is
        # not a failure).
        "blocks": True,
        # Only running the check again says a recipe works now, and that is the network.
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "checks that reached no verdict: a failure to fix, or a refusal that waits",
    },
    {
        "key": "jetbrains-toolbox",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: a tool behind its channel is one Toolbox update away, one
        # that could not be compared is a report. `jetbrains_toolbox.resolve` answers per row.
        "blocks": True,
        # Toolbox changes the bundle and nothing else, so the installed side is re-read from
        # disk and set against the release figure the light last measured, as the store's is.
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "update in Toolbox; the installed version is re-read from the bundle",
    },
    {
        "key": "pkg-receipts",
        "light": LIGHT_THIRDPARTY,
        "blocks": True,
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "one autopkg run per package; the installed version is re-read from the receipt",
    },
    {
        "key": "self-updating",
        "light": LIGHT_THIRDPARTY,
        # An app behind its own updater's feed is one launch away from current, so it blocks;
        # one whose feed could not settle it is a report. `self_updaters.resolve` answers per row.
        "blocks": True,
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "open the app and its own updater installs it; re-read from the bundle",
    },
    {
        "key": "staged-updates",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: a Squirrel update staged older than the installed copy is a
        # downgrade on the app's next quit, and removing it closes that, so it blocks; one newer
        # or the same applies on quit, and one whose version did not read is a report.
        # `staged_updates.resolve` answers per row.
        "blocks": True,
        # Both halves are on this disk - the staged bundle and the installed one - so a re-check
        # reads them again and is authoritative.
        "recheck": RECHECK_LIVE,
        "note": "remove the staged update; both bundles are re-read from disk",
    },
    {
        "key": "rosetta",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: an executable with no arm64 slice and a known arm64 build, or
        # a universal app set to Open using Rosetta, blocks; one with no arm64 build known, and a
        # universal one whose recipe offers an arm64-only build, are reported.
        # `rosetta.resolve` answers per row.
        "blocks": True,
        # The executable's header and Launch Services' preference are both on this disk.
        "recheck": RECHECK_LIVE,
        "note": "switch to the arm64 build; the executable's header is re-read from disk",
    },
    {
        "key": "autopkg-cache",
        "light": LIGHT_THIRDPARTY,
        # Optional, decided 2026-12-08: a large cache is not a fault, so under rule 1 it fails
        # nothing; the row is offered, never demanded.
        "blocks": False,
        # The cache is on this disk, walked again in under a second.
        "recheck": RECHECK_LIVE,
        "note": "autopkg's own cache over its threshold; autopkg's clear-cache, a recipe at a time",
    },
    {
        "key": "bazel-cache",
        "light": LIGHT_THIRDPARTY,
        # Optional, like autopkg-cache: nothing about a cache is out of date (rule 1). Drawn only
        # while it has rows, and re-checked by walking the cache again from the location last
        # asked, with no tool run.
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "Bazel output bases: orphans at any size, live ones over the threshold",
    },
    {
        "key": "go-cache",
        "light": LIGHT_THIRDPARTY,
        # Optional, like autopkg-cache: nothing about a cache is out of date (rule 1). Drawn only
        # while it has rows, and re-checked by walking the cache again from the location last
        # asked, with no tool run.
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "Go's build cache over its threshold; `go clean -cache`",
    },
    {
        "key": "pip-cache",
        "light": LIGHT_THIRDPARTY,
        # Optional, like autopkg-cache: nothing about a cache is out of date (rule 1). Drawn only
        # while it has rows, and re-checked by walking the cache again from the location last
        # asked, with no tool run.
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "pip's cache over its threshold; `pip cache purge`",
    },
    {
        "key": "npm-cache",
        "light": LIGHT_THIRDPARTY,
        # Optional, like autopkg-cache: nothing about a cache is out of date (rule 1). Drawn only
        # while it has rows, and re-checked by walking the cache again from the location last
        # asked, with no tool run.
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "npm's cache over its threshold; `npm cache clean --force`",
    },
    {
        "key": "unused-apps",
        "light": LIGHT_THIRDPARTY,
        "blocks": True,
        "recheck": RECHECK_LIVE,
        "note": "unpatched code to remove",
    },
    {
        "key": "app-leftovers",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides, optional by default: a removed app's data costs disk and is not
        # out of date (rule 1), so it fails nothing; a launchd job whose program is gone, or a
        # privileged helper whose app is gone, has a known removal and blocks.
        # `app_leftovers.resolve` answers per row.
        "blocks": False,
        # Every leftover is on this disk, so a re-check looks at each path light 3 recorded.
        "recheck": RECHECK_LIVE,
        "note": "what a removed app left behind; a job or helper still registered blocks",
    },
    {
        "key": "cli-tools",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: a stale tool with a recipe that installs is closable work,
        # one without is a report. `resolve_cli_tools` answers per row.
        "blocks": True,
        "recheck": RECHECK_ARTIFACT_AND_DISK,
        "note": "only when the tool has a recipe that installs; versions from the report",
    },
    {
        "key": "cli-tool-repos",
        "light": LIGHT_THIRDPARTY,
        "blocks": False,
        "recheck": RECHECK_LIVE,
        "note": "a repo nobody added, so a version cannot be checked",
    },
    {
        "key": "munki-managed",
        "light": LIGHT_THIRDPARTY,
        # Never blocks: a newer version munki's report says is waiting is reported, and running
        # Managed Software Center installs it, with no command of downtimer's (rule 1). An item
        # marked Mine leaves munki's exemption and blocks, if at all, in the category that
        # checks it as the user's own.
        "blocks": False,
        # The newer versions are munki's report, read by light 3; a Managed Packages choice is
        # read when the report is next built.
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "apps munki enforces, and its items with a newer version waiting in its report",
    },
    {
        "key": "carafe",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: a formula carafe installs through munki is reported, and one
        # the operator marked Mine blocks while behind, with `brew upgrade` to close it.
        "blocks": False,
        # The newer version is Homebrew's API cache, read by light 3's survey.
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "formulae munki installs with carafe; Mine hands one to the user",
    },
    {
        "key": "workbrew",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides, as carafe's.
        "blocks": False,
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "formulae and casks in a Homebrew prefix Workbrew owns; Mine hands one over",
    },
    {
        "key": "brewfile",
        "light": LIGHT_THIRDPARTY,
        # Has rows on both sides: the user's own formulae, behind with `brew upgrade`, block; one
        # whose newer version could not be read is reported.
        "blocks": False,
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "formulae and casks the user's Brewfile declares; `brew bundle` puts them back",
    },
    {
        "key": "in-house",
        "light": LIGHT_THIRDPARTY,
        "blocks": False,
        "recheck": RECHECK_NEEDS_LIGHT,
        "note": "confirmed-fine rows only; built here, no upstream to compare",
    },
)


# The walkthrough a category's rows open by default: a `**Walkthrough key:**` in
# docs/common-downtime-tasks.md, which the app bundles and renders behind the window's (i) button.
# A key rather than a task number, because the tasks are renumbered and the keys are not. A row
# in a category that has several kinds of work names its own with `make_resolution`'s
# `walkthrough`; the categories absent here have confirmed-fine rows only, which ask for nothing.
CATEGORY_WALKTHROUGHS: Dict[str, str] = {
    "dependencies": "fix-dependency",
    "apple-updates": "install-apple-updates",
    "mac-app-store": "install-app-store-updates",
    "git-repos": "git-default-branch",
    "duplicate-recipe-repos": "duplicate-recipe-repo",
    "reference-clones": "shallow-clone-swap",
    "terraform": "terraform-pins",
    "pre-commit": "precommit-pins",
    "autopkg-repos": "create-install-overrides",
    "autopkg-overrides": "create-install-overrides",
    "autopkg-recipes": "author-install-recipe",
    "autopkg-updates": "install-downloaded-update",
    "recipe-feeds": "stale-recipe-feed",
    "autopkg-checks": "fix-failed-recipe-check",
    "jetbrains-toolbox": "toolbox-update",
    "pkg-receipts": "update-package",
    "self-updating": "self-updater",
    "staged-updates": "remove-staged-update",
    "rosetta": "switch-to-arm64-build",
    "autopkg-cache": "clear-autopkg-cache",
    "bazel-cache": "clear-build-cache",
    "go-cache": "clear-build-cache",
    "pip-cache": "clear-build-cache",
    "npm-cache": "clear-build-cache",
    "unused-apps": "remove-unused-apps",
    "app-leftovers": "remove-app-leftovers",
    "cli-tools": "stale-cli-on-path",
    "cli-tool-repos": "stale-cli-on-path",
    "munki-managed": "managed-package",
    "carafe": "managed-package",
    "workbrew": "managed-package",
    "brewfile": "managed-package",
}
# The categories that have confirmed-fine rows only, so no row of theirs asks for work.
CONFIRMATION_ONLY_CATEGORIES = ("apple-bundled", "in-house")
# Categories whose `blocks` is False and whose resolver still passes `blocks_light` per row or per
# setting, so a row of theirs can block in some configuration: a duplicate that has unpushed work,
# an app with no `.install` while `AutopkgUnrecipeableAppsFail` is set, a removed app's launchd
# job whose program is gone or privileged helper whose app is gone, and a formula behind that
# the user manages, by Mine in Settings → Managed Packages or by declaring it in a Brewfile.
# `blocks` alone cannot say this, because it is only the default a resolver overrides.
# `test_classification` walks every resolver and fails if a category outside this list and outside
# `blocks` can block.
SOMETIMES_BLOCKING_CATEGORIES = (
    "duplicate-recipe-repos",
    "autopkg-recipes",
    "app-leftovers",
    "carafe",
    "workbrew",
    "brewfile",
)
# The categories no row can ever block, derived rather than listed: the Resolutions sidebar folds
# exactly these behind a line at the bottom of each one's own light's section, and
# `test_classification` compares them with the Swift `SidebarCategory.canBlockALight` in both
# directions.
QUIET_CATEGORIES = tuple(
    entry["key"]
    for entry in CATEGORIES
    if not entry["blocks"] and entry["key"] not in SOMETIMES_BLOCKING_CATEGORIES
)


def by_key() -> Dict[str, Category]:
    """The registry keyed for lookup, built once per caller rather than kept as a second copy."""
    return {entry["key"]: entry for entry in CATEGORIES}


def keys() -> List[str]:
    """Every category key, in registry order."""
    return [entry["key"] for entry in CATEGORIES]


def keys_of_lights(lights: Sequence[str]) -> Set[str]:
    """The category keys the named lights own: what a light switched off takes out of a report."""
    return {entry["key"] for entry in CATEGORIES if entry["light"] in lights}
