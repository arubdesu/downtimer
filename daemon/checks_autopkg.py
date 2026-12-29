"""Light 3: are the apps on disk ready to go with `.install` overrides, and are they current?

The goal, in order:
  a. the repos that contain the recipes are added
  b. every installed app that *has* a recipe upstream is matched to it
  c. each of those has an `.install` override, so it can actually be checked

An earlier version answered the wrong question. It matched apps against `autopkg list-recipes`,
which only sees repos already added, so "no recipe" really meant "no recipe in the 40 repos I
happen to have" - conflating a repo you have not added with a recipe that does not exist. The
autopkg search index (see recipe_index.py) covers all 149 repos, so the two are now distinct.

Every app lands in exactly one state:

  ready              an `.install` override exists; this is the set that gets checked
  needs_override     `.install` recipe sits in a repo you already have -> make-override
  needs_repo         `.install` recipe exists elsewhere -> repo-add, then make-override
  no_install_recipe  recipes exist but no usable `.install`: none, a deprecated one, or one whose
                     install step copies a different bundle or to a different place -> author one
  no_recipe          nothing in the org -> Apple, Mac App Store, or in-house

The first three are actionable today and fail the light. The last two need authoring or upstream
work that no command here can do, so they are reported but do not fail unless you ask them to.

An app nothing matched may still be one part of a suite the org has recipes for: GPG Keychain is
one of the twelve packages GPG Suite installs. suite_components.py walks its receipt to the suite's
recipe, and it lands in `suite_component` instead of `no_recipe`, confirmed and pointing at the
suite and what the suite's `.install` needs. Its version is never compared with the suite's
release, which is a different number.

A bundle with no executable of its own never reaches those five, or the question of who patches
it: it lands in `no_executable` first. A URL-scheme stub or a Safari web app has nothing to be
behind a version, so a recipe for it is one that should never be written. Nor is it ever code to
remove, however long it sits unopened, because it contains no code.

A Chromium browser's web-app shim lands in `browser_web_app` the same way, by its own Info.plist
fields: the web app behind it updates with the browser or from the web, so it is counted on the
details line and reported nowhere else.

Cutting across all five is whether anybody still uses the app. app_usage.py reads munki's usage
database through osquery, and an app with a dated last-launch older than the threshold supersedes
whatever state it landed in: it becomes code to remove rather than code to manage. That still
fails the light - unpatched executable code on disk is the gap, and nothing about disuse closes
it - but under its own reason, because the remedy is an uninstall rather than a repo and an
override. Authoring a recipe for something last opened half a year ago manages a liability
instead of deleting it. Reclassification needs a dated record: an app the usage monitor never saw
is `unknown` and stays in the ordinary pipeline, because background agents never reach the window
server and telling somebody to delete their EDR agent is the one mistake worth designing out.
A dated record gets the same skepticism: a menubar app or a login item can run for months without
ever generating one, so app_usage checks it against the live process list before believing it.
Apps munki enforces are exempted before any of this: munki keeps them patched, and deleting one
locally just gets it reinstalled, so naming it as code to remove would be advice that cannot work.

Every autopkg invocation hard-codes --check. An `.install` recipe installs software; --check
stops after the download phase, and nothing here should ever install anything.
"""

import concurrent.futures
import difflib
import json
import os
import platform
import plistlib
import re
import tempfile
import threading
import time
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    NotRequired,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
    cast,
)

import app_leftovers
import app_provenance
import app_usage
import artifacts
import build_caches
import cache_prune
import cask_hints
import check_costs
import child_usage
import cli_tools
import dependencies
import download_gate
import download_versions
import dtcommon
import dtconfig
import footprint
import github_budget
import github_forks
import jetbrains_toolbox
import mounted_dmg
import munki_managed
import nvm_mirror
import osquery_client
import override_download
import override_munki
import override_trust
import pin_audits
import pkg_receipts
import progress
import recipe_approvals
import recipe_feeds
import recipe_index
import release_holds
import resolution_model
import resolutions
import rosetta
import self_updaters
import staged_updates
import suite_components
import team_managed
import text_keys
import transfer_bytes
import version_memo

LIGHT_KEY = "thirdparty"
# What the progress rows call this stage. `cli_tools` names the other one; both are this
# light's, and they run in sequence, so the newest write is always the stage in flight.
RECIPE_STAGE = "recipe checks"
LIGHT_LABEL = "Third-party apps"
LIST_RECIPES_TIMEOUT = 300
CHECK_TIMEOUT = 300
# How much of autopkg's failure a check keeps for the log and its row.
FAILURE_CLIP = 160
# hdiutil on macOS 27 prints this on every call, exit 0 or not, and AutoPkg's DmgMounter embeds
# hdiutil's whole stderr in its error, so the warning sits between the dmg path and the reason.
HDIUTIL_DEPRECATION = re.compile(
    r"hdiutil: WARNING: '[^'\n]*' is deprecated\. Please use '[^'\n]*' instead\.\n?"
)
# What is left once the warning is gone, joined to `failed: ` with no line break before it:
# `hdiutil: attach failed - image not recognized`.
HDIUTIL_FAILURE = re.compile(r"hdiutil: [^\n]*\bfailed\b[^\n]*")
MAKE_OVERRIDE_TIMEOUT = 300
# autopkg 2.9.0's `list-recipes --plist` raises on non-serializable recipe values, so the
# column-aligned text form is the only reliable index; fields are separated by 2+ spaces.
COLUMN_SPLIT = re.compile(r"\s{2,}")
NON_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")
FUZZY_CUTOFF = 0.85
RECIPE_MAP_SCHEMA = 2
# The shape of recipe-checks.json, which resolutions reads for both of its verdicts. 2 since a
# record has the offered version its verdict was decided against, and `current` means the
# installed copy is at least that version rather than that nothing downloaded.
RECIPE_CHECKS_SCHEMA = 2
# Per-recipe `--check` verdicts, so "confirmed current" can be sourced from the check
# rather than inferred from an override existing.
RECIPE_CHECKS_FILENAME = "recipe-checks.json"
# Every verdict recipe-checks.json can contain; `resolutions` restates the set and a test keeps the
# two together. `check_one_recipe` also returns `rate-limited`, and `plan_github_checks`
# `not-asked`, and `plan_download_checks` `skipped`, which never reach the file:
# `settle_recipe_checks` turns each into the verdict it records, a refusal into `unknown`, and a
# skip with no verdict to keep into `not-checked`.
PUBLISHED_VERDICTS = (
    "current",
    "update-available",
    "update-unconfirmed",
    "unchanged",
    "seeded",
    "error",
    "unknown",
    "not-checked",
)
# The verdicts a refused check may keep. `seeded` and `error` reached no verdict to keep.
CARRIED_VERDICTS = ("current", "update-available")
# What `plan_github_checks` settles a GitHub-backed check with when it is kept inside its re-ask
# interval; like `rate-limited`, it never reaches the file.
VERDICT_NOT_ASKED = "not-asked"
# What `plan_download_checks` settles a check the download gate skipped with, and what one with
# no verdict to keep is recorded as: not checked, which fails nothing, its last result in the note.
VERDICT_SKIPPED = "skipped"
VERDICT_NOT_CHECKED = "not-checked"
# The stage names the download gate counts its skips under, for the light's details.
RECIPE_CHECKS_STAGE = "app recipe checks"
UPDATER_OFFERS_STAGE = "self-updater download recipes"
# The measured verdicts the interval keeps: a failure was measured too, and stays one. `seeded`
# and `unknown` measured nothing, so the check runs.
INTERVAL_CARRIED_VERDICTS = (
    "current",
    "update-available",
    "update-unconfirmed",
    "unchanged",
    "error",
)
STATE_READY = "ready"
STATE_NEEDS_OVERRIDE = "needs_override"
STATE_NEEDS_REPO = "needs_repo"
STATE_NO_INSTALL_RECIPE = "no_install_recipe"
# Where autopkg keeps its checkouts; the deprecation walk resolves parents relative to this.
RECIPE_REPOS_ROOT = os.path.expanduser("~/Library/AutoPkg/RecipeRepos")
STATE_NO_RECIPE = "no_recipe"
STATE_MAC_APP_STORE = "mac_app_store"
STATE_APPLE_BUNDLED = "apple_bundled"
STATE_MUNKI_MANAGED = "munki_managed"
STATE_IN_HOUSE = "in_house"
# At a path JetBrains Toolbox records installing to. Toolbox updates it, and whether it has is
# jetbrains_toolbox's comparison rather than a recipe's.
STATE_TOOLBOX_MANAGED = "toolbox_managed"
# Downtimer's own bundle, wherever it is installed: its own updater keeps it current, so no
# recipe is owed for it.
STATE_UPDATES_ITSELF = "updates_itself"
# The same bundle with `UpdatesDisabled` true, from any layer: the person or the administrator
# turned its updater off, so its updates are muted rather than owed to a recipe.
STATE_UPDATES_OFF = "updates_off"
DOWNTIMER_BUNDLE_ID = dtcommon.PREFERENCES_DOMAIN
UPDATES_DISABLED_KEY = "UpdatesDisabled"
# Somebody patches each of these, and it is never autopkg, so none of them fail the light.
COVERED_ELSEWHERE_STATES = (
    STATE_MAC_APP_STORE,
    STATE_APPLE_BUNDLED,
    STATE_TOOLBOX_MANAGED,
    STATE_MUNKI_MANAGED,
    STATE_IN_HOUSE,
    STATE_UPDATES_ITSELF,
    STATE_UPDATES_OFF,
)
# Nobody patches these, because there is nothing in the bundle to patch: see
# `executable_absence`. Out of scope for the reason an Apple platform binary is, and like those
# never a failure - and a state rather than a filter, so the bundle stays accounted for.
STATE_NO_EXECUTABLE = "no_executable"
# A Chromium browser's web-app shim (app_provenance.web_app_browser). The web app updates with the
# browser or from the web, so nothing here can hand over a resolution: no row, no confirmed-fine
# row, not even a removal when unused, and only a count on the details line. A state rather than
# a filter, so the bundle stays accounted for in the map.
STATE_BROWSER_WEB_APP = "browser_web_app"
# One part of a suite whose recipe the org has: suite_components.py. Confirmed rather than a
# finding, because no recipe should be written for it, and never compared, because the suite's
# recipe offers the suite's version, which is not this app's.
STATE_SUITE_COMPONENT = "suite_component"
# The bundles never offered for removal as unused code: one has no code of its own, and the
# other's code is the browser's loader, which the browser replaces.
NEVER_REMOVED_STATES = (STATE_NO_EXECUTABLE, STATE_BROWSER_WEB_APP)
DOWNLOAD_RECIPE_TYPE = "download"
# The one recipe type an app is matched to, because it is the one that puts the app on this
# Mac: a `.pkg` builds a package and a `.munki` imports one into a fleet repo. Every reason,
# label and command downstream is written for `.install`, so this is not a setting.
INSTALL_RECIPE_TYPE = "install"
# Deep enough for /Applications/Utilities and ~/Applications/Chrome Apps.localized, shallow
# enough that a root pointed at a home directory does not become a full-disk walk.
APP_SCAN_MAX_DEPTH = 3
OSQUERY_APPS_TIMEOUT = 60
UNSCANNED_REPORT_LIMIT = 6
# The currencies check_upstream assigns only after a figure was asked for or remembered. `""`
# and `os-owned` mean no question was put, so neither counts toward either half of the split.
UPSTREAM_COMPARED = (
    cli_tools.CURRENCY_CURRENT,
    cli_tools.CURRENCY_BEHIND,
    cli_tools.CURRENCY_UNKNOWN,
    cli_tools.CURRENCY_OTHER_LINE,
)
# Closable with a command today, so they block the light until closed - unless app_usage found
# the app unused, which routes it to the removal set instead of this one.
ACTIONABLE_STATES = (STATE_NEEDS_OVERRIDE, STATE_NEEDS_REPO)
UNRECIPEABLE_STATES = (STATE_NO_INSTALL_RECIPE, STATE_NO_RECIPE)
AUTOPKG_RECIPE_REPO_PREFIX = "com.github.autopkg."
# The passing summary of a Mac where no still-used app is this light's to verify by a recipe
# check, so none ran: every app is kept current by somebody else, or there are none.
NOTHING_TO_VERIFY = "No third-party app for a recipe check to verify"
DOWNLOAD_SUMMARY_KEYS = check_costs.DOWNLOAD_SUMMARY_KEYS
AUTOPKG_PREFERENCES_DOMAIN = "com.github.autopkg"
AUTOPKG_CACHE_DIR_DEFAULT = resolution_model.AUTOPKG_CACHE_DIR_DEFAULT
# The operator's AutoPkg home: its recipe repos, overrides and default cache. Never pruned into.
AUTOPKG_HOME = "~/Library/AutoPkg"


class MapEntry(TypedDict):
    """One app-to-recipe-to-override mapping.

    `approved` is the verdict this run acted on: the operator's answer from the approvals file
    (`recipe_approvals`), else the exact-match default. It is never written to the map.
    """

    app: str
    # Where the bundle is on disk, so a consumer can reveal it in Finder.
    path: str
    bundle_id: str
    installed_version: str
    state: str
    recipe: str
    recipe_identifier: str
    # Why a state is what it is, when the state alone would mislead. Set when an `.install`
    # exists but is deprecated: "no install recipe" is then true of what is *usable* and false
    # of what exists, and the difference decides the remedy. Set for `no_executable` too, where
    # it names which of the three shapes the bundle has - and, for a symlink, where its code is.
    recipe_note: str
    # What the `.install` chosen for the app was found to install: `recipe_index.INSTALL_TARGETS`,
    # or "" where no `.install` was chosen and so nothing was looked at. Only `verified` says the
    # recipe replaces this bundle. The note names what it copies and where, or why it was not read.
    install_target: str
    install_target_note: str
    repo: str
    repo_configured: bool
    available_types: List[str]
    confidence: str
    approved: Optional[bool]
    override_path: str
    override_identifier: str
    trusted: bool
    download_repo: str
    # The `.download` recipe `download_repo` was named for, by identifier; "" when there is none.
    # An app with no `.install` is asked its version through it (`download_recipe_offer`).
    download_recipe: str
    usage: str
    days_idle: Optional[int]
    days_until_unused: Optional[int]
    # The main executable's architectures as the provenance helper read its header; [] when it
    # read none. rosetta.json records the verdict, with Spotlight's answer ahead of this one.
    architectures: List[str]
    # Why an app every usage source called unused reads `unknown`: munki's catalog or report did
    # not read (`munki_managed.unread_note`), so it may be one munki enforces. Counted by
    # `munki_usage_gap`; absent on every other entry.
    usage_withheld: NotRequired[str]


class InstalledApp(TypedDict):
    """One bundle on disk: its version, and the two keys a usage record can be matched on."""

    version: str
    bundle_id: str
    path: str


class RecipeCheck(TypedDict):
    """One ready recipe's `--check`, as recipe-checks.json records it."""

    app: str
    recipe: str
    # What the check ran, so the window's command runs the same thing. The shortname is not
    # that: autopkg matches names case-sensitively, and an override filed as
    # `JetbrainsToolbox.install` is missed by `JetBrainsToolbox.install`, which then runs the
    # public recipe with its own inputs - Intel, on this machine.
    target: str
    installed_version: str
    verdict: str
    note: str
    # When `verdict` was measured: this run, the run a kept verdict came from, or "" for an
    # `unknown` nothing measured.
    measured_utc: str
    # Set when GitHub refused this run's check: `refusal` is the line autopkg printed, and
    # `carried_from_utc` is `measured_utc` when the verdict was kept from an earlier check.
    rate_limited: bool
    carried_from_utc: str
    refusal: str
    # Set when this run did not ask because the check is GitHub-backed and its last measurement
    # is inside `github_budget.MIN_GITHUB_REASK_SECONDS`: why, and when it is next asked. The
    # verdict is that measurement's, and `carried_from_utc` its date.
    not_asked: str
    # Set when the download gate skipped this run's check (`download_gate.skip_note`): why. The
    # verdict is the last measured `current` or `update-available` against the version installed
    # now, dated by `carried_from_utc`, or `not-checked` with the last result in `note`.
    skipped: str
    # The bundle the verdict is about, and its CFBundleVersion as the check read it, so the
    # re-check can read the same bundle again and compare it the same way.
    path: str
    installed_build: str
    # What the recipe offered: `CheckFigures`, as the check that decided `verdict` read them.
    offered_version: str
    offered_build: str
    offered_source: str
    offered_path: str
    # The ETag and length the server named for that download, so the window can tell whether
    # the operator's own last run of the override fetched the same file and would skip installing.
    offered_etag: str
    offered_size: str
    # When the offer was read from the file, for one answered by `version_memo` without opening
    # it; "" when this run read it.
    offered_memo_utc: str
    # Light 3's cooldown decision for an `update-available` verdict (`release_holds`); absent
    # when neither the cooldown nor a scanner report applies.
    release_hold: NotRequired[Dict[str, Any]]


class CheckFigures(TypedDict):
    """What one check compared: the offered version, where it was read, and the installed build.

    `offered_source` is one of `recipe_feeds.OFFER_SOURCES`. `offered_path` is the download this
    run resolved, from the receipt, whether or not it downloaded anything; `offered_etag` and
    `offered_size` the identity the server gave it there. `offered_memo_utc` is when the file was
    read, for an offer `version_memo` answered without opening it, else "".
    """

    offered_version: str
    offered_build: str
    offered_source: str
    offered_path: str
    offered_etag: str
    offered_size: str
    offered_memo_utc: str
    installed_build: str


def check_autopkg(config: Dict[str, Any], bootstrap: bool) -> dtcommon.Light:
    """Entry point called from main(): classify every app, then check what is actually ready.

    Sequences the stages: dependencies and the recipe index, `session_evidence` for every
    osquery-backed read, classification (with the override bootstrap), `classification_failures`,
    the surveys that each publish their own artifact, `rosetta_failures`, then either
    `coverage_without_autopkg` or the recipe checks and `recipe_check_findings`.
    """
    autopkg_config = config.get("autopkg", {})
    retry_policy = config.get("retry", {})
    mark = dtcommon.stage_mark()
    details, dependency_failures = dependencies.verify_for_light(LIGHT_KEY, config)
    dependency_failures, coverage, mode_line = dependencies.degrade_for_light(
        LIGHT_KEY, config, dependency_failures
    )
    details.append(mode_line)
    mark = dtcommon.log_stage("autopkg: dependencies", mark)
    if dependency_failures:
        stopped = dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            False,
            dtcommon.failure_summary(dependency_failures),
            details,
            dependency_failures,
        )
        stopped["coverage"] = coverage
        return stopped
    # Only degraded mode reaches here with autopkg missing. Everything that runs autopkg, or whose
    # remedy is an autopkg command, is skipped below and counted for the gap; everything else -
    # usage, provenance, the App Store and munki exemptions, self-updaters' own feeds, staged
    # updates, Toolbox and the Open using Rosetta setting - runs as it always does.
    autopkg_usable = not any(gap["tool"] == "autopkg" and not gap["blocks"] for gap in coverage)

    # Only the directories autopkg will actually search. An override in a directory absent
    # from RECIPE_OVERRIDE_DIRS cannot be resolved by autopkg, so reading it would classify an
    # app `ready` and hand over a command that fails.
    override_dirs, unreachable_override_dirs = resolution_model.reachable_override_dirs(config)
    map_path = os.path.expanduser(str(autopkg_config.get("recipe_map_path", "")))
    index_cache = os.path.join(os.path.dirname(map_path) or ".", "autopkg-search-index.json")

    # Read once per run, before the index: the index's refresh interval and every `--check`
    # below read the same answer. `check_anyway` is `--check-anyway`, never a stored setting.
    helper = munki_managed.resolve_inventory_helper(config)
    check_anyway = bool(config.get("check_anyway"))
    downloads = download_gate.open_gate(config, helper, check_anyway=check_anyway)
    index_age = index_max_age(downloads)
    index, index_source, index_error = recipe_index.load_index(index_cache, retry_policy, index_age)
    if index_error or index is None:
        return dtcommon.failed_light(
            LIGHT_KEY, LIGHT_LABEL, "recipe index unavailable: {}".format(index_error)
        )
    repos = configured_repos(config)
    lookup = recipe_index.build_lookup(index, repos)
    dtcommon.log(
        "autopkg: index from {}; {}, {}".format(
            index_source,
            dtcommon.counted(len(lookup), "shortname base"),
            dtcommon.counted(len(repos), "configured repo"),
        )
    )
    mark = dtcommon.log_stage("autopkg: recipe index", mark, index_source)

    installed = scan_installed_apps(
        list(autopkg_config.get("app_dirs", [])),
        int(autopkg_config.get("app_scan_max_depth", APP_SCAN_MAX_DEPTH)),
    )
    app_paths = [bundle["path"] for bundle in installed.values()]
    scanned = dtcommon.counted(len(installed), "bundle")
    mark = dtcommon.log_stage("autopkg: app scan", mark, scanned)
    scope_check, scope_waiting = scope_check_decision(config)
    evidence = session_evidence(config, app_paths, scope_check)
    usage = evidence["usage"]
    managed = evidence["managed"]
    receipts = evidence["receipts"]
    receipt_source = evidence["receipt_source"]
    receipt_error = evidence["receipt_error"]
    osqueryi_ok = evidence["osqueryi_ok"]
    # One line for the whole session: usage, munki manifest and the unscanned-location sweep
    # share an osqueryi, so their costs are not separable and pretending otherwise would invent
    # precision the measurement does not have.
    mark = dtcommon.log_stage("autopkg: osquery session", mark)
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    by_package = map_enforced_package_apps(managed, installed, support_dir)
    if by_package:
        dtcommon.log("munki: apps a package it enforces installed: " + ", ".join(by_package))
    # Outside the session block on purpose: provenance reads the Security framework through its
    # own helper now, so it neither needs the session nor should hold it open while it runs.
    provenance = app_provenance.load_provenance(config, app_paths)
    read = dtcommon.counted(len(app_paths), "bundle")
    mark = dtcommon.log_stage("autopkg: provenance", mark, read)
    details.extend(app_usage.describe(usage))
    details.append(munki_managed.describe(managed))
    details.append(app_provenance.describe(provenance))
    details.append("  " + evidence["session_note"])
    details.extend(evidence["unscanned"] or scope_waiting)
    details.extend(unreachable_override_notes(unreachable_override_dirs))
    override_stems = resolution_model.index_override_stems(override_dirs)
    # Each override's own `.download`, which the checks that ask by `.download` run instead of
    # the index's first option: decision *A product is cached once*.
    download_pins = override_download.pins(override_dirs, index, RECIPE_REPOS_ROOT)
    details.append(override_download.describe(download_pins))
    existing = load_recipe_map(map_path)
    # Before anything classifies: the map's own `approved` answers move out once, here, and from
    # then on the approvals file is read and never written. See recipe_approvals.
    approvals = recipe_approvals.read(map_path, existing.values(), move=True)
    approvals_unreadable = approvals["state"] == recipe_approvals.STATE_UNREADABLE
    details.extend(recipe_approvals.describe(approvals))
    if approvals["state"] != recipe_approvals.STATE_FILE:
        dtcommon.log("autopkg:" + "".join(recipe_approvals.describe(approvals)))
    extra_store_ids = set(autopkg_config.get("store_managed_bundle_ids", []))
    # From the receipts and the index already read, so finding a suite spawns nothing.
    suites = suite_components.suites_by_bundle(
        [bundle["bundle_id"] for bundle in installed.values()],
        [] if receipt_error else receipts,
        index,
        lookup,
    )
    # Local and cheap: what Toolbox installed is out of the recipe pipeline whatever its feed says.
    toolbox = jetbrains_toolbox.load_state()
    toolbox_paths = toolbox_owned_paths(toolbox, existing)
    entries = refresh_map_entries(
        installed,
        lookup,
        approvals["answers"],
        override_stems,
        usage,
        managed,
        provenance,
        extra_store_ids,
        index,
        RECIPE_REPOS_ROOT,
        toolbox_paths=toolbox_paths,
        suites=suites,
        download_pins=download_pins,
        answers_unreadable=approvals_unreadable,
    )

    if bootstrap and not autopkg_usable:
        details.append("  bootstrap: not run, autopkg is missing")
    if bootstrap and autopkg_usable:
        created, bootstrap_notes = bootstrap_overrides(entries, override_dirs, config)
        details.extend(bootstrap_notes)
        dtcommon.log("autopkg: bootstrap created {}".format(dtcommon.counted(created, "override")))
        # Re-classify: anything bootstrapped is now ready and should be checked this run.
        override_stems = resolution_model.index_override_stems(override_dirs)
        download_pins = override_download.pins(override_dirs, index, RECIPE_REPOS_ROOT)
        entries = refresh_map_entries(
            installed,
            lookup,
            approvals["answers"],
            override_stems,
            usage,
            managed,
            provenance,
            extra_store_ids,
            index,
            RECIPE_REPOS_ROOT,
            toolbox_paths=toolbox_paths,
            suites=suites,
            download_pins=download_pins,
            answers_unreadable=approvals_unreadable,
        )

    if approvals["state"] == recipe_approvals.STATE_MOVE_FAILED:
        # The answers are only in the map until the approvals file exists, so the map that
        # holds them is not replaced by one without them.
        details.append("  recipe map not rewritten: its approvals are not moved yet")
    else:
        write_recipe_map(
            map_path,
            entries,
            installed,
            signing_teams(installed, provenance),
            munki_managed.ownership_note(managed),
        )
    classified = dtcommon.counted(len(entries), "entry", "entries")
    mark = dtcommon.log_stage("autopkg: classify", mark, classified)
    # Bare binaries, which the bundle scan above cannot see at all. After the classification,
    # because a tool inside an app somebody else keeps current takes that app's owner, and
    # before `failures`, which is why the closable stale ones are kept in a local.
    # A dict comprehension: each such app's real bundle path to the state that names its owner.
    app_owners = {
        os.path.realpath(entry["path"]): entry["state"]
        for entry in entries
        if entry["state"] in COVERED_ELSEWHERE_STATES and entry["path"]
    }
    # The same scan the receipt survey reads below, cached, so asking it here costs a stat walk.
    named_by = (
        pkg_receipts.recipes_naming(
            [receipt["package_id"] for receipt in receipts],
            config,
            os.path.dirname(os.path.expanduser(str(config.get("status_path", "")))),
        )
        if receipts and not receipt_error
        else {}
    )
    # One gate for every GitHub-backed ask this run makes, from the CLI asks to the recipe checks:
    # closed until a reset the fork check recorded for a refusal, and by the first refusal seen.
    gate = github_budget.open_gate(github_forks.load_cache(support_dir).get("limit"))
    if github_budget.closed_note(gate):
        dtcommon.log("github: " + github_budget.closed_note(gate) + ", as the fork check recorded")
    # Homebrew's cask paths for app removals: one compare call through the same GitHub gate,
    # skipped by the download gate as every optional download is. Read at report time only.
    details.append(
        cask_hints.refresh(
            support_dir,
            # A list comprehension: each scanned bundle's path and id.
            [(bundle["path"], str(bundle.get("bundle_id") or "")) for bundle in installed.values()],
            # `is True`: a config that never passed through load_config (a fixture) has no key,
            # and reads as off rather than fetching.
            autopkg_config.get("homebrew_cask_hints") is True,
            gate,
            downloads,
        )
    )
    mark = dtcommon.log_stage("autopkg: cask hints", mark)
    # The cooldown pass (decision *A release's cooldown counts from when downtimer first saw
    # it*): opened once the override pins are final, finished before the private cache prune.
    holds = release_holds.open_pass(
        config,
        support_dir,
        index,
        RECIPE_REPOS_ROOT,
        download_pins,
        recipe_index.core_processors(dependencies.resolve_path("autopkg", config))
        if autopkg_usable
        else set(),
    )
    tools, stale_closable, mark = survey_cli_tools(
        config,
        lookup,
        managed,
        mark,
        app_owners=app_owners,
        receipt_families=pkg_receipts.receipt_families(named_by, lookup, index),
        autopkg_usable=autopkg_usable,
        gate=gate,
        downloads=downloads,
        download_pins=download_pins,
        index=index,
        repo_root=RECIPE_REPOS_ROOT,
    )
    details.extend(cli_tools.describe(tools))
    # Only where an ask resolved a figure: the cache directory may come from autopkg's preferences.
    if autopkg_usable and any(tool.get("upstream_version") for tool in tools):
        release_holds.apply_to_tools(holds, tools, resolve_cache_dir(config))
        # A list comprehension: what still blocks once cooling tools are reported instead.
        stale_closable = [tool for tool in stale_closable if not release_holds.is_cooling(tool)]
        details.extend(release_holds.countdown_lines(tools, holds["now"], "name"))
    # Before the inventory is published, so each tool's record has its architectures.
    tool_slices = rosetta.read_tools(tools)
    cli_tools.publish(
        os.path.dirname(os.path.expanduser(str(config.get("status_path", "")))) or ".",
        tools,
        cli_tools.resolved_search_path(),
        cli_tools.found_orphans(),
        cli_tools.search_path_duplicates(),
    )
    by_state = group_by_state(entries)

    # Disuse supersedes whatever state an app landed in, so the removal set is carved out first
    # and every downstream count is taken from what is left. It leads the details as well as the
    # summary: an uninstall closes the gap outright where a recipe only keeps it current.
    removal = [entry for entry in entries if not still_used(entry) and holds_own_code(entry)]
    ready = [entry for entry in by_state.get(STATE_READY, []) if still_used(entry)]
    actionable = [
        entry
        for state in ACTIONABLE_STATES
        for entry in by_state.get(state, [])
        if still_used(entry)
    ]
    running = [entry for entry in entries if entry["usage"] == app_usage.VERDICT_RUNNING]
    if running:
        details.extend(describe_running(running))
    depended = [entry for entry in entries if entry["usage"] == app_usage.VERDICT_DEPENDED_ON]
    if depended:
        details.extend(describe_depended_on(depended))
    # A forecast of the removal list, so it exempts what that list exempts: "fails in 9d" is
    # false of a bundle the removal reason can never name.
    approaching = [
        entry
        for entry in entries
        if entry["days_until_unused"] is not None and holds_own_code(entry)
    ]
    if approaching:
        details.extend(describe_approaching(approaching, usage["threshold_days"]))
    if removal:
        details.extend(describe_removal(removal, usage["threshold_days"]))
    details.extend(describe_map(installed, by_state, map_path, index_source))
    failures = classification_failures(
        stale_closable,
        removal,
        actionable,
        by_state,
        bool(autopkg_config.get("unrecipeable_apps_fail", False)) and autopkg_usable,
        autopkg_usable,
        usage["threshold_days"],
    )
    # Ahead of the early return below, which would otherwise skip it on a machine with nothing
    # ready. Unused tools are passed so the removal list supersedes an update, as it does above.
    toolbox_details, toolbox_failures, toolbox_note = jetbrains_toolbox.check(
        config, toolbox, {entry["path"] for entry in removal}
    )
    details.extend(toolbox_details)
    failures.extend(toolbox_failures)
    mark = dtcommon.log_stage("autopkg: toolbox", mark, toolbox_note)
    suite_receipts = suite_receipt_owners(entries, suites)
    # Ahead of the early return too: a package is behind or not whether or not any app is ready.
    # Last among the classifiers because it needs all of them - an app or a tool that already
    # answers for a product is the row for it, so the package is not reported a second time.
    # Resolved only when there is a package to ask about: the cache directory can come from
    # autopkg's preferences, and a run with no receipts has no reason to read them.
    receipt_records = (
        pkg_receipts.survey(
            config,
            receipts,
            lookup,
            index,
            managed,
            pkg_receipts.covered_products(installed, entries, tools, suite_receipts),
            override_stems,
            dependencies.resolve_path("autopkg", config),
            resolve_cache_dir(config),
            ask_upstream=autopkg_usable,
            repo_root=RECIPE_REPOS_ROOT,
            gate=gate,
            downloads=downloads,
            # Each package records which of these it installed, so a tool no recipe compares
            # is compared through its package's row.
            tool_paths=[tool["path"] for tool in tools if tool["path"]],
        )
        if receipts and not receipt_error
        else []
    )
    # No "." fallback: a config with no status path has nowhere this belongs, and the working
    # directory is somebody's checkout.
    pkg_receipts.publish(
        os.path.dirname(os.path.expanduser(str(config.get("status_path", "")))),
        receipt_records,
        receipt_source,
        receipt_error,
    )
    details.extend(pkg_receipts.describe(receipt_records, receipt_source, receipt_error))
    receipts_closable = [record for record in receipt_records if record["blocks"]]
    if receipts_closable:
        failures.append(
            dtcommon.failure(
                "packages_behind",
                "{} behind upstream with a recipe that installs: {}".format(
                    dtcommon.counted(len(receipts_closable), "package"),
                    ", ".join(record["package_id"] for record in receipts_closable),
                ),
                category=pkg_receipts.CATEGORY,
                count=len(receipts_closable),
            )
        )
    mark = dtcommon.log_stage(
        "autopkg: package receipts",
        mark,
        "{} read from {}, {} blocking".format(
            len(receipt_records), receipt_source, len(receipts_closable)
        ),
    )
    # Ahead of the early return as well: what a team manages, and what a Brewfile declares, is
    # read whether or not any app is ready. Only the user's own packages, behind and not
    # snoozed, fail the light; a team's newer version has no command here (rule 1).
    team_packages, team_readings = team_managed.survey(config, managed)
    team_managed.publish(
        os.path.dirname(os.path.expanduser(str(config.get("status_path", "")))),
        team_packages,
        team_readings,
    )
    details.extend(team_managed.describe(team_readings))
    for category, names in sorted(
        team_managed.behind_by_category(list(team_packages), config).items()
    ):
        failures.append(
            dtcommon.failure(
                "managed_packages_behind",
                "{} of yours behind with brew upgrade to close it: {}".format(
                    dtcommon.counted(len(names), "package"), ", ".join(sorted(names))
                ),
                category=category,
                count=len(names),
            )
        )
    mark = dtcommon.log_stage(
        "autopkg: team-managed packages",
        mark,
        "{} listed, {} blocking".format(
            len(team_packages),
            sum(
                entry["count"] for entry in failures if entry["reason"] == "managed_packages_behind"
            ),
        ),
    )
    # Every override autopkg resolves, hashed against its trust info: one autopkg refuses makes
    # every `autopkg run` through it fail, a recipe check's, an install row's or a pin audit's.
    # With autopkg missing in degraded mode nothing autopkg-shaped fails, as above. After the
    # team survey, because an override of a product munki manages here is set aside by its list
    # (decision *An override of a product munki manages on this Mac asks for nothing*).
    munki_items = override_munki.from_survey(
        team_packages, team_readings, munki_managed.mine_items(config)
    )
    surveyed = override_trust.survey(override_dirs)
    trust_verdicts, trust_skipped = override_munki.split(surveyed, munki_items)
    details.extend(override_trust.describe(trust_verdicts))
    skip_note = override_munki.note(trust_skipped, munki_items)
    if skip_note:
        details.append("  override trust: " + skip_note)
    if autopkg_usable:
        failures.extend(override_trust.failures(trust_verdicts))
    mark = dtcommon.log_stage("autopkg: override trust", mark)
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    # Build and tool caches, each against its own threshold; optional rows only, so nothing here
    # fails the light. Go, pip and npm are asked where their cache is only when their binary on
    # the PATH changed or a week passed (cache_locations); the report reads what this publishes.
    cache_surveys = build_caches.survey_all(config, support_dir, cli_tools.resolved_search_path())
    build_caches.publish(support_dir, cache_surveys)
    details.extend(build_caches.describe(cache_surveys))
    mark = dtcommon.log_stage(
        "autopkg: build caches",
        mark,
        "{} walked".format(sum(1 for surveyed in cache_surveys if surveyed["walked"])),
    )
    # autopkg's own cache, walked here and published for every report build to read: a report
    # build runs under the state lock on every light's publish, and only this light fills it.
    status_path = os.path.expanduser(str(config.get("status_path", "")))
    if status_path:
        survey_error = resolutions.publish_operator_cache_survey(config, status_path)
        if survey_error:
            # Report builds then show the previous walk, and past a day none.
            dtcommon.log("operator cache survey not published: " + survey_error)
        mark = dtcommon.log_stage("autopkg: operator cache", mark)
    # Apps autopkg has no .install for, asked of their own updater's feed. After every manager
    # has had its say, because only `no_install_recipe` and `no_recipe` entries are asked.
    # Resolved on the first app that needs them: the cache directory can come from autopkg's
    # preferences, and a pass with no undeclared updater has no reason to read them.
    offer_context: Dict[str, Any] = {}

    def offer(entry: Mapping[str, Any]) -> Dict[str, Any]:
        if not offer_context:
            autopkg_path = dependencies.resolve_path("autopkg", config)
            offer_context["autopkg"] = autopkg_path
            offer_context["cache"] = resolve_cache_dir(config)
            offer_context["core"] = (
                recipe_index.core_processors(autopkg_path) if autopkg_path else set()
            )
            offer_context["memo"] = version_memo.open_memo(
                support_dir, version_memo.mode_of(config)
            )
        return download_recipe_offer(
            entry,
            offer_context["autopkg"],
            offer_context["cache"],
            index,
            RECIPE_REPOS_ROOT,
            offer_context["core"],
            retry_policy,
            offer_context["memo"],
            gate,
            downloads,
        )

    updater_records = self_updaters.survey(
        entries,
        provenance["updaters"],
        provenance["sparkle_feeds"],
        platform.mac_ver()[0],
        support_dir,
        retry_policy,
        # A `.download` recipe answers only through autopkg.
        recipe_offer=offer if autopkg_usable else None,
        # Without autopkg an app with an `.install` recipe has no channel here but its own
        # updater, so its declared feed is asked like any app with no recipe.
        eligible_states=self_updaters.ELIGIBLE_STATES
        + (() if autopkg_usable else self_updaters.AUTOPKG_CHANNEL_STATES),
        # A curated service's newer release is held by the cooldown, as a recipe's is.
        holds=holds,
    )
    version_memo.save(offer_context.get("memo"))
    self_updaters.publish(support_dir, updater_records)
    details.extend(self_updaters.describe(updater_records))
    details.extend(release_holds.countdown_lines(updater_records, holds["now"], "app"))
    updaters_behind = self_updaters.blocking(updater_records)
    if updaters_behind:
        failures.append(
            dtcommon.failure(
                "apps_behind_own_updater",
                "{} behind their own updater: {}".format(
                    dtcommon.counted(len(updaters_behind), "app"),
                    ", ".join(str(record["app"]) for record in updaters_behind),
                ),
                category=self_updaters.CATEGORY,
                count=len(updaters_behind),
            )
        )
    mark = dtcommon.log_stage(
        "autopkg: self-updating apps",
        mark,
        "{} with an updater, {} behind".format(len(updater_records), len(updaters_behind)),
    )
    # Every app's staged Squirrel update against its installed copy, whoever installs the app:
    # ShipIt swaps the staged bundle in on quit whatever installed the one it replaces.
    staged_records, staged_skipped = staged_updates.survey(staged_updates.USER_CACHES)
    staged_updates.publish(support_dir, staged_records)
    details.extend(staged_updates.describe(staged_records, staged_skipped))
    staged_older = staged_updates.blocking(staged_records)
    if staged_older:
        failures.append(
            dtcommon.failure(
                "staged_update_older",
                "{} with a staged update older than the installed copy: {}".format(
                    dtcommon.counted(len(staged_older), "app"),
                    ", ".join(str(record["app"]) for record in staged_older),
                ),
                category=staged_updates.CATEGORY,
                count=len(staged_older),
            )
        )
    mark = dtcommon.log_stage(
        "autopkg: staged updates",
        mark,
        "{} staged, {} older than installed".format(len(staged_records), len(staged_older)),
    )
    # What removed apps left behind, ahead of the early return: a job whose program is gone is
    # registered whether or not any recipe is ready. Owners come from the cask hints fetched above.
    leftovers = app_leftovers.survey(app_paths, cask_hints.load(support_dir))
    app_leftovers.publish(support_dir, leftovers)
    details.extend(app_leftovers.describe(leftovers))
    leftovers_running = app_leftovers.blocking(leftovers)
    if leftovers_running:
        failures.append(
            dtcommon.failure(
                "app_leftover_running",
                "{} left by a removed app: {}".format(
                    dtcommon.counted(
                        len(leftovers_running),
                        "background job or helper",
                        "background jobs or helpers",
                    ),
                    ", ".join(str(record["owner"]) for record in leftovers_running),
                ),
                category=app_leftovers.CATEGORY,
                count=len(leftovers_running),
            )
        )
    mark = dtcommon.log_stage(
        "autopkg: app leftovers",
        mark,
        "{} listed, {} running".format(len(leftovers["leftovers"]), len(leftovers_running)),
    )
    # Ahead of the early return: an executable runs under Rosetta whether or not any app is ready.
    architecture_error = evidence["architecture_error"]
    if architecture_error:
        dtcommon.log(
            "autopkg: no Spotlight architectures ({}); header reads only".format(architecture_error)
        )
    architecture_records, architecture_counts, rosetta_note = rosetta.survey(
        entries,
        evidence["spotlight_architectures"],
        provenance,
        tools,
        tool_slices,
        override_stems,
        lookup,
        index,
        RECIPE_REPOS_ROOT,
        autopkg_usable=autopkg_usable,
    )
    rosetta.publish(support_dir, architecture_records, architecture_counts, rosetta_note)
    details.extend(rosetta.describe(architecture_records, architecture_counts, rosetta_note))
    failures.extend(rosetta_failures(architecture_records))
    mark = dtcommon.log_stage(
        "autopkg: architectures",
        mark,
        "{} needing Rosetta with a fix, {} with none, {} set to Rosetta, {} slimmable".format(
            architecture_counts[rosetta.STATE_FIXABLE],
            architecture_counts[rosetta.STATE_NO_FIX],
            architecture_counts[rosetta.STATE_FORCED],
            architecture_counts[rosetta.STATE_SLIMMABLE],
        ),
    )

    # osqueryi is not light 3's dependency and never fails it, so its gap is built here, from
    # what each reader said it could not do, rather than from the dependency table.
    coverage.extend(osqueryi_gap(osqueryi_ok, usage, managed, scope_check, len(app_paths), config))
    coverage.extend(munki_usage_gap(entries))
    if not autopkg_usable:
        # Published with no checks and a reason, so the artifact says *not measured* rather than
        # spelling *nothing to update* the way an empty list from a run that looked would.
        publish_recipe_checks(config, [], "", unmeasured="autopkg missing, no recipe was checked")
        recipe_feeds.publish(support_dir, [])
        details.extend(release_holds.finish(holds))
        details.extend(prune_private_cache(config, support_dir))
        coverage[:], withheld_note = coverage_without_autopkg(
            coverage,
            len(ready) + len(actionable),
            tools,
            receipt_records,
            architecture_records,
            receipt_error,
            cli_currency=bool(dtconfig.setting(config, "autopkg", "cli_currency_enabled")),
            receipt_currency=bool(dtconfig.setting(config, "autopkg", "receipt_currency_enabled")),
        )
        details.append(withheld_note)
        details.extend(download_gate.describe(downloads))
        dtcommon.log_stage("autopkg: triage", mark, "autopkg missing, no recipe checked")
        return finish_light(failures, details, coverage, provenance, "")

    if not ready:
        # Timed on the way out too, or this exit path reports nothing after classify and the
        # cheapest possible run looks the same in the log as a truncated one.
        dtcommon.log_stage("autopkg: triage", mark, "0 ready, nothing to run")
        # Published empty, because a previous pass's update-available check would otherwise keep
        # a recipe that is no longer ready blocking the light. No cache: nothing ran against one.
        publish_recipe_checks(config, [], "")
        recipe_feeds.publish(support_dir, [])
        audit_details, mark = refresh_pin_audits(config, downloads, gate, mark)
        details.extend(audit_details)
        # The CLI and receipt checks above ran against the private cache even with nothing ready.
        details.extend(release_holds.finish(holds))
        details.extend(prune_private_cache(config, support_dir))
        # What the download gate skipped above, said even here: unknown is not zero.
        details.extend(download_gate.describe(downloads))
        coverage.extend(download_gate.coverage_gap(downloads))
        # No category: nothing in the window closes this, because there is nothing to close -
        # it says the check could not verify anything, and only measuring again answers it.
        # Only while some still-used app is this light's to verify: a Mac whose apps are all
        # kept by somebody else (Apple, the App Store, munki, Toolbox, Downtimer's own updater)
        # has nothing a recipe check could verify, and an empty set is not a failure
        # (decision *Three binary lights, fail-closed*).
        if unverified_apps(by_state):
            failures.append(text_keys.failure("nothing_verified"))
        return finish_light(failures, details, coverage, provenance, NOTHING_TO_VERIFY)

    mark = dtcommon.log_stage("autopkg: triage", mark, "{} ready".format(len(ready)))
    # The only stage that shells out to autopkg, once per ready recipe, and the dominant cost of
    # light 3 by a wide margin. Unreachable when `ready` is empty, which is the cheap case. The
    # floor is whichever vendor's server answers slowest, not the number of workers.
    # The last run's records are read first, because a GitHub-backed check measured inside the
    # re-ask interval is not run at all: it keeps that measurement.
    previous, previous_stamp = previous_recipe_checks(config)
    cache_dir = resolve_cache_dir(config)
    to_run, kept, github_labels = plan_github_checks(ready, previous, cache_dir, gate)
    # Then the download gate, over what is left to run: a skipped check keeps its last result.
    to_run, skipped = plan_download_checks(to_run, cache_dir, downloads)
    outcomes, figures, check_seconds, check_cost = run_checks(
        to_run, config, retry_policy, gate=gate, github_labels=github_labels
    )
    # The span is the longest recipe's when they overlap, so the line names which ones it was,
    # and what the checks that ran downloaded and waited for the mount lock (T25's figures).
    slowest_checks = dtcommon.slowest(check_seconds)
    cost_summary = check_costs.summarize(check_cost)
    mark = dtcommon.log_stage(
        "autopkg: recipe checks",
        mark,
        "{}{}{}{}{}".format(
            dtcommon.counted(len(ready), "ready recipe"),
            ", {} GitHub-backed not asked".format(len(kept)) if kept else "",
            ", {} skipped {}".format(len(skipped), download_gate.reason_phrase(downloads))
            if skipped
            else "",
            "; " + slowest_checks if slowest_checks else "",
            "; " + cost_summary if cost_summary else "",
        ),
    )
    # Settled before anything is counted, so a refused check is counted as the verdict it keeps
    # and never as an error: GitHub's limit is lifted by waiting, which is no reason to fail.
    records = settle_recipe_checks(
        ready, outcomes + kept + skipped, previous, previous_stamp, figures
    )
    # Published as its own artifact rather than stamped onto the recipe map, because the map is
    # written before this stage runs - deliberately, so it exists even when an early return means
    # no recipe was ever checked. Without this the verdicts live only in the log's prose, and
    # anything wanting to say "these six are confirmed current" has to re-derive it from `ready`,
    # which is a statement about overrides rather than about versions.
    release_holds.apply_to_checks(holds, records)
    details.extend(release_holds.countdown_lines(records, holds["now"], "app"))
    publish_recipe_checks(config, records, cache_dir)
    # Each ready app's own update feed, beside its recipe's verdict: a recipe can read an older
    # feed than the bundle declares, and its check then calls a release behind the vendor current.
    feed_records = recipe_feeds.survey(
        ready,
        records,
        provenance["sparkle_feeds"],
        platform.mac_ver()[0],
        support_dir,
        retry_policy,
        index,
        RECIPE_REPOS_ROOT,
        holds=holds,
    )
    recipe_feeds.publish(support_dir, feed_records)
    details.extend(release_holds.countdown_lines(feed_records, holds["now"], "app"))
    feeds_stale = recipe_feeds.blocking(feed_records)
    mark = dtcommon.log_stage(
        "autopkg: recipe feeds",
        mark,
        "{} ready, {} with a feed, {} behind it".format(
            len(feed_records),
            sum(1 for record in feed_records if record["state"] != recipe_feeds.STATE_NO_FEED),
            len(feeds_stale),
        ),
    )
    # Both fail the light: each is a newer release `autopkg run` installs, and one whose version
    # could not be read is the download that changed against a warm cache, as every update was
    # read before versions were compared (decision *An app update is measured against the
    # installed copy, and an unread one blocks only on the run that downloads it*).
    check_details, check_failures = recipe_check_findings(records, feed_records, feeds_stale)
    details.extend(check_details)
    failures.extend(check_failures)

    # After the recipe checks, which have the first claim on GitHub's anonymous budget.
    audit_details, mark = refresh_pin_audits(config, downloads, gate, mark)
    details.extend(audit_details)
    # Last of everything that reads the private cache: every check this pass has read its receipt.
    details.extend(release_holds.finish(holds))
    details.extend(prune_private_cache(config, support_dir))
    # Every stage that can skip has run, so the count and the gap are this run's whole answer.
    details.extend(download_gate.describe(downloads))
    coverage.extend(download_gate.coverage_gap(downloads))
    return finish_light(failures, details, coverage, provenance, passing_summary(records))


def refresh_pin_audits(
    config: Dict[str, Any],
    downloads: Optional[download_gate.Gate],
    gate: Optional[github_budget.Gate],
    mark: float,
) -> Tuple[List[str], float]:
    """Rerun the Git light's pin audits whose reports are getting old (`pin_audits`).

    Detail lines only: no outcome here is a reason light 3 fails, and the Git light's own row
    hands over the audit's command once a report is old.
    """
    outcomes, why_none = pin_audits.refresh(
        config,
        dependencies.resolve_path("autopkg", config),
        # A lambda so autopkg's preferences are read only when an audit could run.
        lambda: (resolutions.operator_autopkg_cache(), AUTOPKG_HOME),
        downloads,
        gate,
    )
    mark = dtcommon.log_stage(
        pin_audits.STAGE,
        mark,
        why_none or ", ".join("{} {}".format(item["kind"], item["state"]) for item in outcomes),
    )
    return pin_audits.describe(outcomes, why_none), mark


def index_max_age(downloads: Optional[download_gate.Gate]) -> int:
    """How old the recipe index may be before a refetch: a day on a low data connection with the
    skip on, *Check anyway* included, since the index is not one of the skipped checks; else 6h."""
    if download_gate.low_data_reading(downloads):
        return recipe_index.LOW_DATA_INDEX_MAX_AGE_SECONDS
    return recipe_index.INDEX_MAX_AGE_SECONDS


class SessionEvidence(TypedDict):
    """What light 3's one osqueryi session read, and how far it could.

    `osqueryi_detail` says why `osqueryi_ok` is False; `architecture_error` why Spotlight gave
    no architectures; `unscanned` is the out-of-scope sweep's detail lines.
    """

    usage: app_usage.UsageIndex
    managed: munki_managed.ManagedIndex
    receipts: List[pkg_receipts.Receipt]
    receipt_source: str
    receipt_error: str
    spotlight_architectures: Dict[str, List[str]]
    architecture_error: str
    unscanned: List[str]
    osqueryi_ok: bool
    osqueryi_detail: str
    session_note: str


def scope_check_decision(config: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """(whether the out-of-scope sweep runs, the detail line when it waits for setup).

    `AutopkgScopeCheck` set either way decides. Unset, the sweep waits until the setup bar would
    be full, so a first run raises no Desktop, Downloads or network-volume prompt. Waiting is
    said in the details, because a light that said nothing would read as no app outside.
    """
    chosen = dtconfig.setting(config, "autopkg", "scope_check")
    if isinstance(chosen, bool):
        return chosen, []
    missing = dependencies.setup_missing(config)
    if not missing:
        return True, []
    return False, [
        "  out-of-scope app scan: waiting on setup, so apps outside app_dirs are not counted "
        "yet; it starts once {} {} present".format(
            ", ".join(missing), "is" if len(missing) == 1 else "are"
        )
    ]


def session_evidence(
    config: Dict[str, Any], app_paths: List[str], scope_check: bool
) -> SessionEvidence:
    """Every osquery-backed read light 3 makes, on one session torn down before it returns."""
    # Verified here, and only when one of the two readers below has something to ask: each would
    # otherwise spawn whatever sits at the path - missing, or refused by its pin. Usage and
    # munki's report verify for themselves.
    osqueryi_ok, osqueryi_detail = (
        dependencies.verify_dependency("osqueryi", config)
        if app_paths or scope_check
        else (True, "")
    )
    # One osqueryi for both osquery-backed reads, torn down before the autopkg checks start.
    session, atc_config_path, session_note = open_shared_session(config)
    osqueryi = dependencies.resolve_path("osqueryi", config)
    try:
        usage = app_usage.load_usage(config, session, atc_config_path, app_paths)
        managed = munki_managed.load_managed(config, session)
        # A stock table on the instance already open, so the receipts cost a query, not a spawn.
        receipts, receipt_source, receipt_error = pkg_receipts.read_receipts(session)
        # The indexer's answer, on the session already open; the provenance helper's header read
        # answers only for a bundle Spotlight has no value for.
        spotlight_architectures, architecture_error = (
            app_usage.query_spotlight_architectures(session, osqueryi, app_paths)
            if osqueryi_ok
            else ({}, dependencies.OSQUERYI_UNUSABLE + osqueryi_detail)
        )
        # The only check here that reaches outside the configured roots, and so the only one
        # that raises the Desktop, Downloads and network-volume consent prompts — three of the
        # four this tool asks for. It is reported and never failed over, so switching it off
        # costs the guard against `app_dirs` being too narrow and costs no verdict at all.
        unscanned = (
            unscanned_locations(session, osqueryi, set(app_paths))
            if scope_check and osqueryi_ok
            else []
        )
        if scope_check and not osqueryi_ok:
            unscanned = ["  out-of-scope app scan: not run ({})".format(osqueryi_detail)]
    finally:
        osquery_client.close_session(session)
        app_usage.remove_atc_config(atc_config_path)
    return {
        "usage": usage,
        "managed": managed,
        "receipts": receipts,
        "receipt_source": receipt_source,
        "receipt_error": receipt_error,
        "spotlight_architectures": spotlight_architectures,
        "architecture_error": architecture_error,
        "unscanned": unscanned,
        "osqueryi_ok": osqueryi_ok,
        "osqueryi_detail": osqueryi_detail,
        "session_note": session_note,
    }


def unreachable_override_notes(unreachable_override_dirs: List[str]) -> List[str]:
    """Reported rather than silently skipped: the files are there, somebody put them there,
    and the reason they do nothing is a preference autopkg reads and we do not set."""
    notes: List[str] = []
    for directory in unreachable_override_dirs:
        present = len(
            [
                name
                for name in (os.listdir(directory) if os.path.isdir(directory) else [])
                if resolution_model.override_stem(name)
            ]
        )
        notes.append(
            "  {} in {} {} unreachable: the directory is absent from "
            "autopkg's RECIPE_OVERRIDE_DIRS, so autopkg resolves none of them".format(
                dtcommon.counted(present, "override"),
                directory,
                dtcommon.plural_form(present, "is", "are"),
            )
        )
    return notes


def unverified_apps(by_state: Dict[str, List[MapEntry]]) -> List[MapEntry]:
    """Still-used apps whose currency is this light's to verify by a recipe check: those waiting
    on an override or a repo, and those with no usable recipe. Every other state is kept current
    by somebody else, or has nothing to patch."""
    # A list comprehension over the states a recipe check would answer for.
    return [
        entry
        for state in ACTIONABLE_STATES + UNRECIPEABLE_STATES
        for entry in by_state.get(state, [])
        if still_used(entry)
    ]


def classification_failures(
    stale_closable: List[cli_tools.CliTool],
    removal: List[MapEntry],
    actionable: List[MapEntry],
    by_state: Dict[str, List[MapEntry]],
    unrecipeable_fails: bool,
    autopkg_usable: bool,
    threshold_days: int,
) -> List[dtcommon.LightFailure]:
    """What the classification alone fails the light for.

    Stale closable CLI tools, unused apps, apps not ready for checking and, where
    `autopkg.unrecipeable_apps_fail` asks, apps with no recipe.
    """
    failures: List[dtcommon.LightFailure] = []
    if stale_closable:
        failures.append(
            dtcommon.failure(
                "cli_tools_behind",
                "{} behind upstream with a command that closes it: {}".format(
                    dtcommon.counted(len(stale_closable), "CLI tool"),
                    ", ".join(sorted(str(tool["name"]) for tool in stale_closable)),
                ),
                category="cli-tools",
                count=len(stale_closable),
            )
        )

    if removal:
        failures.append(
            dtcommon.failure(
                "apps_unused",
                # Both remedies, because opening one is as real a close as removing it: it is
                # what the disuse check measures, and the row hands over the command.
                "{} unused for over {}: unpatched code to remove, or open to keep".format(
                    dtcommon.counted(len(removal), "app"),
                    dtcommon.counted(threshold_days, "day"),
                ),
                category="unused-apps",
                count=len(removal),
            )
        )
    if actionable and autopkg_usable:
        # Closable today, so they block the light: this is the whole point of the light.
        needs_override = [entry for entry in actionable if entry["state"] == STATE_NEEDS_OVERRIDE]
        needs_repo = [entry for entry in actionable if entry["state"] == STATE_NEEDS_REPO]
        failures.append(
            dtcommon.failure(
                "apps_not_ready",
                ("{} not ready for checking ({} an override, {} a repo added)").format(
                    dtcommon.counted(len(actionable), "app"),
                    dtcommon.counted(len(needs_override), "needs", "need"),
                    dtcommon.counted(len(needs_repo), "needs", "need"),
                ),
                # Two categories close this one between them, and neither alone does - so it
                # names the override half and clears only when both are empty. See
                # `reconcile_light_verdict`, which treats a comma-separated list as all-of.
                category="autopkg-overrides,autopkg-repos",
                count=len(actionable),
            )
        )
    if unrecipeable_fails:
        # Unused ones already failed above as removals; counting them twice would double-bill
        # the same app for two different remedies.
        unrecipeable = [
            entry
            for state in UNRECIPEABLE_STATES
            for entry in by_state.get(state, [])
            if still_used(entry)
        ]
        if unrecipeable:
            failures.append(
                text_keys.failure(
                    "apps_unrecipeable",
                    category="autopkg-recipes",
                    count=len(unrecipeable),
                )
            )
    return failures


def suite_receipt_owners(
    entries: List[MapEntry], suites: Mapping[str, suite_components.Suite]
) -> Dict[str, str]:
    """{package id: the suite component's path} for every package of a suite an entry is part of.

    The suite's receipts are its component's row, as an app's own receipt is the app's: one
    product, one row.
    """
    # A dict comprehension over every suite component and its suite's packages.
    return {
        package_id: entry["path"]
        for entry in entries
        if entry["state"] == STATE_SUITE_COMPONENT
        for package_id in suites[entry["bundle_id"]]["package_ids"]
    }


def rosetta_failures(
    architecture_records: Sequence[Mapping[str, Any]],
) -> List[dtcommon.LightFailure]:
    """Rosetta installs with an arm64 build to switch to, and apps set to Open using Rosetta."""
    found: List[dtcommon.LightFailure] = []
    rosetta_blocking = rosetta.blocking(architecture_records)
    rosetta_fixable = [r for r in rosetta_blocking if r.get("state") == rosetta.STATE_FIXABLE]
    rosetta_forced = [r for r in rosetta_blocking if r.get("state") == rosetta.STATE_FORCED]
    if rosetta_fixable:
        found.append(
            dtcommon.failure(
                "rosetta_fixable",
                "{} running under Rosetta with an arm64 build to switch to: {}".format(
                    dtcommon.counted(len(rosetta_fixable), "install"),
                    ", ".join(str(record["name"]) for record in rosetta_fixable),
                ),
                category=rosetta.CATEGORY,
                count=len(rosetta_fixable),
            )
        )
    if rosetta_forced:
        found.append(
            dtcommon.failure(
                "rosetta_forced",
                "{} set to Open using Rosetta: {}".format(
                    dtcommon.counted(len(rosetta_forced), "app"),
                    ", ".join(str(record["name"]) for record in rosetta_forced),
                ),
                category=rosetta.CATEGORY,
                count=len(rosetta_forced),
            )
        )
    return found


def coverage_without_autopkg(
    coverage: List[dtcommon.CoverageGap],
    apps: int,
    tools: List[cli_tools.CliTool],
    receipt_records: List[pkg_receipts.ReceiptRecord],
    architecture_records: Sequence[Mapping[str, Any]],
    receipt_error: str = "",
    cli_currency: bool = True,
    receipt_currency: bool = True,
) -> Tuple[List[dtcommon.CoverageGap], str]:
    """The coverage with autopkg's gap counted from this run, and the detail line naming it.

    `apps` is the ready and actionable apps, each of which has an `.install` recipe. A kind this
    run could not count is left out of `would_add_detail` and makes `would_add_count` None: the
    receipts not reading leaves `receipt_records` empty, and an empty list counted is a zero the
    app would print as "0 more packages" when nothing was looked at.

    A kind whose check is turned off (`cli_currency` for AutopkgCliCurrency, `receipt_currency`
    for AutopkgReceiptCurrency) is left out too, and out of the count: installing autopkg would
    not check it, so the setup hint promising it would be a claim nothing backs.
    """
    rosetta_withheld = sum(1 for record in architecture_records if record.get("withheld_fix"))
    # Counted from this run's own classification: each is something the gap names.
    would_add = {"apps": apps}
    if cli_currency:
        would_add["cli_tools"] = sum(1 for tool in tools if cli_tools.has_download_recipe(tool))
    if receipt_currency and not receipt_error:
        would_add["packages"] = sum(
            1
            for record in receipt_records
            if record["disposition"] == pkg_receipts.DISPOSITION_COMPARED
        )
    # The dependency table's gap for autopkg, replaced by the same gap with this run's counts.
    counted = [
        dependencies.coverage_gap(
            LIGHT_KEY,
            "autopkg",
            blocks=False,
            count=None if receipt_currency and receipt_error else sum(would_add.values()),
            detail=dict(would_add, rosetta_fixes=rosetta_withheld),
        )
    ] + [gap for gap in coverage if gap["tool"] != "autopkg"]
    parts = ["{} with an .install recipe".format(dtcommon.counted(would_add["apps"], "app"))]
    if cli_currency:
        parts.append(
            "{} with a .download recipe".format(
                dtcommon.counted(would_add["cli_tools"], "CLI tool")
            )
        )
    if receipt_currency and receipt_error:
        parts.append("packages not counted ({})".format(receipt_error))
    elif receipt_currency:
        parts.append("{} with a recipe".format(dtcommon.counted(would_add["packages"], "package")))
    note = "  not checked without autopkg: {}".format(", ".join(parts)) + (
        ", and {} that run a recipe".format(
            dtcommon.counted(rosetta_withheld, "Rosetta fix", "Rosetta fixes")
        )
        if rosetta_withheld
        else ""
    )
    return counted, note


def recipe_check_findings(
    records: List[RecipeCheck],
    feed_records: List[recipe_feeds.FeedCheck],
    feeds_stale: Sequence[Mapping[str, Any]],
) -> Tuple[List[str], List[dtcommon.LightFailure]]:
    """The recipe checks' verdicts as detail lines, and what they fail the light for."""
    details: List[str] = []
    failures: List[dtcommon.LightFailure] = []
    # A list comprehension: the updates that block, which a cooling or withheld one does not.
    stale = [
        record
        for record in records
        if record["verdict"] in ("update-available", "update-unconfirmed")
        and not release_holds.is_cooling(record)
    ]
    unconfirmed = sum(1 for record in stale if record["verdict"] == "update-unconfirmed")
    seeded = [record for record in records if record["verdict"] == "seeded"]
    errored = [record for record in records if record["verdict"] == "error"]
    refused = [record for record in records if record["rate_limited"]]
    for record in records:
        details.append(
            "  {}: {}{}{}{}{}".format(
                record["target"],
                record["verdict"],
                " as measured " + record["carried_from_utc"] if record["carried_from_utc"] else "",
                " (" + record["not_asked"] + ")" if record["not_asked"] else "",
                " (" + record["skipped"] + ")" if record["skipped"] else "",
                " - " + record["note"] if record["note"] else "",
            )
        )
    if refused:
        details.append(describe_refused(refused))
    details.extend(recipe_feeds.describe(feed_records))

    if stale:
        carried = sum(1 for record in stale if record["carried_from_utc"])
        failures.append(
            dtcommon.failure(
                "updates_available",
                "{} available{}{}".format(
                    dtcommon.counted(len(stale), "update"),
                    " ({} as last measured)".format(carried) if carried else "",
                    " ({} not compared with the installed copy)".format(unconfirmed)
                    if unconfirmed
                    else "",
                ),
                category="autopkg-updates",
                count=len(stale),
            )
        )
    if feeds_stale:
        failures.append(
            dtcommon.failure(
                "recipe_feed_stale",
                "{} behind their own update feed while the recipe check says current: {}".format(
                    dtcommon.counted(len(feeds_stale), "app"),
                    ", ".join(str(record["app"]) for record in feeds_stale),
                ),
                category=recipe_feeds.CATEGORY,
                count=len(feeds_stale),
            )
        )
    if seeded:
        # Transient and self-resolving: the next scheduled run has a baseline to compare
        # against. Still not green, because nothing has actually been verified yet.
        # Transient and self-resolving, and no row exists for it: the next run has a baseline.
        failures.append(text_keys.failure("awaiting_baseline", count=len(seeded)))
    if errored:
        # Blocks, because the recipe, its override or its repo is somebody's to fix, and the
        # row names each failure with the run that reproduces it. A refusal never lands here.
        failures.append(
            text_keys.failure("check_errors", category="autopkg-checks", count=len(errored))
        )
    return details, failures


# The gap's `tool` for apps whose unused verdict an unread munki reading withheld. Not a
# dependency, so not in dependencies.COVERAGE: a condition of this run, as download_gate's are.
MUNKI_USAGE_GAP_TOOL = "munki catalog"
MUNKI_USAGE_UNSEEN_TEXT = "whether apps no munki catalog matched are unused"


def munki_usage_gap(entries: Sequence[MapEntry]) -> List[dtcommon.CoverageGap]:
    """A non-blocking gap counting the apps `refresh_map_entries` read as `unknown` rather than
    `unused` because munki's reading was unknown; [] for none. Without it the light passed with
    nothing saying that every unmatched unused app had been left out."""
    withheld = [entry for entry in entries if entry.get("usage_withheld")]
    if not withheld:
        return []
    return [
        {
            "tool": MUNKI_USAGE_GAP_TOOL,
            "tool_state": "unread",
            "unseen": ["unused_apps"],
            "unseen_text": MUNKI_USAGE_UNSEEN_TEXT,
            "text": "{}, so this light did not check whether {} unused".format(
                withheld[0]["usage_withheld"].split(", so ")[0],
                dtcommon.counted(len(withheld), "app is", "apps are"),
            ),
            "would_add_count": len(withheld),
            "would_add_detail": {"apps": len(withheld)},
            "blocks": False,
        }
    ]


def osqueryi_gap(
    osqueryi_ok: bool,
    usage: app_usage.UsageIndex,
    managed: munki_managed.ManagedIndex,
    scope_check: bool,
    app_count: int,
    config: Dict[str, Any],
) -> List[dtcommon.CoverageGap]:
    """The osqueryi gap, naming only what this run lost: a Mac with no munki usage database or
    report loses neither to a missing osqueryi, and then the gap is the scope sweep or nothing."""
    if osqueryi_ok:
        return []
    # A list comprehension over (check, whether this run lost it to osqueryi).
    unseen = [
        check
        for check, lost in (
            ("app_usage", str(usage["reason"]).startswith(dependencies.OSQUERYI_UNUSABLE)),
            ("munki_managed", str(managed["reason"]).startswith(dependencies.OSQUERYI_UNUSABLE)),
            ("out_of_scope_apps", scope_check),
        )
        if lost
    ]
    if not unseen:
        return []
    usage_lost = "app_usage" in unseen
    return [
        dependencies.coverage_gap(
            LIGHT_KEY,
            "osqueryi",
            blocks=False,
            # Every app's usage verdict stays unknown, so that is the count; the other two
            # checks have nothing countable until they run.
            count=app_count if usage_lost else None,
            detail={"apps": app_count} if usage_lost else {},
            unseen=unseen,
            tool_state="missing" if dependencies.tool_missing("osqueryi", config) else "unusable",
        )
    ]


def finish_light(
    failures: List[dtcommon.LightFailure],
    details: List[str],
    coverage: List[dtcommon.CoverageGap],
    provenance: app_provenance.ProvenanceIndex,
    passing: str,
) -> dtcommon.Light:
    """The verdict, with what this run did not check in the summary as well as in `coverage`."""
    if not provenance["available"]:
        # Surfaced in the summary, not just the details: without it every store and
        # munki-managed app is counted as an autopkg gap, and the menu shows only the summary.
        failures.insert(
            0,
            text_keys.failure("provenance_unavailable"),
        )
    # What autopkg's gap, the download gate's and munki's withheld usage left unchecked is in the
    # summary. For osqueryi's it is in the details, and the summary only names the tool. The gate's
    # reads `not checked: third-party recipe checks (low data connection)`, munki's `not checked:
    # whether apps no munki catalog matched are unused (munki catalog unread)`.
    summarized = ("autopkg", MUNKI_USAGE_GAP_TOOL) + download_gate.GAP_TOOLS
    unseen = dtcommon.coverage_summary([gap for gap in coverage if gap["tool"] in summarized])
    if failures:
        light = dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            False,
            dtcommon.partly_checked(coverage)
            + "; ".join(part for part in (dtcommon.failure_summary(failures), unseen) if part),
            details,
            failures,
        )
    else:
        light = dtcommon.make_light(
            LIGHT_KEY,
            LIGHT_LABEL,
            True,
            dtcommon.passing_summary(
                passing or ("Third-party apps current" if coverage else ""), unseen, coverage
            ),
            details,
        )
    light["coverage"] = coverage
    return light


def open_shared_session(config: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str, str]:
    """(session, ATC config path, note). All three reads share one osqueryi, or none do.

    Strictly an optimization, and one that cannot always be taken. osqueryi only starts an
    extension manager when an extension actually loads, so a session needs one to exist at all -
    even though every table read here (the ATC usage table, `processes`, `plist`) is stock. The
    macadmins extension is borrowed for that, since light 1 already verifies it, but it stays a
    soft dependency: without it, or without the vendored Thrift bindings, both readers fall back
    to an `osqueryi` spawn apiece and the light reports the same answer more slowly.

    The ATC config is returned rather than consumed because the caller owns its lifetime: it was
    handed to osqueryi at spawn time and has to outlive every query on the session.
    """
    usage_config = config.get("autopkg", {}).get("usage", {})
    db_path = os.path.expanduser(str(usage_config.get("db_path", "") or app_usage.MUNKI_USAGE_DB))
    if not osquery_client.available():
        return None, "", "osquery session: off (vendored bindings not importable)"
    extension_ok, extension_detail = dependencies.verify_dependency("macadmins_extension", config)
    if not extension_ok:
        return None, "", "osquery session: off ({})".format(extension_detail)

    atc_config_path = app_usage.write_atc_config(db_path) if os.path.exists(db_path) else ""
    osqueryi = dependencies.resolve_path("osqueryi", config)
    extension = dependencies.resolve_path("macadmins_extension", config)
    # `signature` and `file` used to be here too, for provenance; that moved to a Swift helper.
    # `mdls` and `apps` are core osquery tables, read in the session the macadmins extension
    # already needs, so the Spotlight dates and the out-of-scope cross-check cost nothing beyond
    # the query.
    required = ["processes", "plist", "mdls", "apps"]
    if atc_config_path:
        required.append(app_usage.ATC_TABLE)
    session, session_error = osquery_client.open_session(
        osqueryi, [extension], required, atc_config_path
    )
    if session_error or session is None:
        app_usage.remove_atc_config(atc_config_path)
        return None, "", "osquery session: off ({})".format(session_error)
    shared = dtcommon.counted(len(required), "table")
    return session, atc_config_path, "osquery session: on, {} shared".format(shared)


def survey_cli_tools(
    config: Dict[str, Any],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    managed: munki_managed.ManagedIndex,
    mark: float,
    runner: cli_tools.Runner = dtcommon.run,
    app_owners: Optional[Dict[str, str]] = None,
    receipt_families: Optional[Dict[str, cli_tools.ReceiptFamily]] = None,
    fetcher: nvm_mirror.Runner = dtcommon.run,
    autopkg_usable: bool = True,
    gate: Optional[github_budget.Gate] = None,
    downloads: Optional[download_gate.Gate] = None,
    download_pins: Optional[Dict[str, override_download.Pin]] = None,
    index: Optional[Dict[str, Any]] = None,
    repo_root: str = "",
) -> Tuple[List[cli_tools.CliTool], List[cli_tools.CliTool], float]:
    """(every tool, the ones behind with an install that closes them, the next stage mark).

    Two stages, timed apart. The inventory is local; the upstream half is one autopkg process per
    uncached tool and swings by an order of magnitude with how much of its cache has expired, so
    one timer over both cannot say which moved. The upstream line includes the asked count, taken
    from the calls that reached autopkg rather than from the records: a figure served from the
    cache and one fetched this run land on a tool identically. Unresolved asks are named because
    a `--check` that hits its timeout comes back empty, the likeliest way the stage costs minutes.
    """
    tools = cli_tools.inventory(
        config, lookup, managed, app_owners, receipt_families, index, repo_root
    )
    cli_tools.pin_downloads(tools, download_pins or {})
    mark = dtcommon.log_stage("autopkg: cli inventory", mark, "{} found".format(len(tools)))
    # On in dtconfig's defaults, which say why, and a config missing the key gets the same.
    if not dtconfig.setting(config, "autopkg", "cli_currency_enabled"):
        # Logged with nothing to time, so a run with currency off reads as a choice rather than
        # as a stage that was never reached - the two look identical when the line is absent.
        mark = dtcommon.log_stage("autopkg: cli upstream", mark, "currency off, nothing asked")
        return tools, [], mark
    if not autopkg_usable:
        # Every upstream figure here is a `.download` recipe's, so none is asked; the nvm mirror
        # still answers node, and a version manager's own update is the remedy it names.
        support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", "")))) or "."
        mirror_indexes = cli_tools.apply_mirror_index(tools, config, support_dir, fetcher)
        mark = dtcommon.log_stage(
            "autopkg: cli upstream",
            mark,
            "autopkg missing, no recipe asked; {} fetched".format(
                dtcommon.counted(mirror_indexes, "nvm mirror index", "nvm mirror indexes")
            ),
        )
        # A list comprehension: behind, with the version manager's own update to close it.
        closable = [
            tool
            for tool in tools
            if tool.get("currency") == cli_tools.CURRENCY_BEHIND
            and tool.get("owner") in cli_tools.VERSION_MANAGERS
            and resolutions.manager_update_command(
                tool, tools, cli_tools.command_mirror_for_record(tool.get("manager"), config)
            )
        ]
        return tools, closable, mark
    autopkg = dependencies.resolve_path("autopkg", config)
    cache_dir = resolve_cache_dir(config)
    # Empty, never ".": an empty support directory is how its writers spell "no cache and no
    # progress", and "." wrote both into whatever directory the process ran from.
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    asked: List[Tuple[str, ...]] = []
    asked_lock = threading.Lock()

    def counted(argv: List[str], timeout: int) -> Tuple[int, str, str]:
        # Runs on in_parallel's workers, which is why the append is locked. It touches no
        # result, so the order in_parallel preserves for check_upstream is unaffected.
        with asked_lock:
            asked.append(tuple(argv))
        return runner(argv, timeout)

    ask_seconds = cli_tools.check_upstream(
        tools,
        autopkg,
        cache_dir,
        counted,
        support_dir=support_dir,
        memo_mode=version_memo.mode_of(config),
        gate=gate,
        downloads=downloads,
    )
    # After the recipe's figure is in, so it is kept beside the mirror's on the record.
    mirror_indexes = cli_tools.apply_mirror_index(tools, config, support_dir, fetcher)
    invoked = set(asked)
    fetched: List[cli_tools.CliTool] = []
    remembered: List[cli_tools.CliTool] = []
    not_asked: List[cli_tools.CliTool] = []
    for tool in tools:
        if tool.get("currency") not in UPSTREAM_COMPARED:
            not_asked.append(tool)
        # Matched by the argv check_upstream builds for each tool, so a tool counts as fetched
        # only if its own invocation ran, rather than by subtracting one count from another.
        elif tuple(cli_tools.download_check_argv(tool, autopkg, cache_dir)) in invoked:
            fetched.append(tool)
        else:
            remembered.append(tool)
    # A refused ask is unresolved even when it kept an earlier figure: this run resolved nothing.
    unresolved = sum(
        1 for tool in fetched if not tool.get("upstream_version") or tool.get("upstream_refused")
    )
    refused = [tool for tool in fetched if tool.get("upstream_refused")]
    # Never invoked, so counted apart from both the asked and the cached: held by GitHub's gate,
    # or skipped by the download gate on a low data connection.
    held = [
        tool
        for tool in remembered
        if str(tool.get("upstream_refused", "")).startswith(github_budget.NOT_ASKED)
        and not download_gate.is_skip_note(str(tool.get("upstream_refused", "")))
    ]
    # A list comprehension: the tools the download gate skipped.
    low_data = [
        tool
        for tool in remembered
        if download_gate.is_skip_note(str(tool.get("upstream_refused", "")))
    ]
    kept = sum(1 for tool in refused if tool.get("upstream_carried_from_utc"))
    behind = sum(1 for tool in tools if tool.get("currency") == cli_tools.CURRENCY_BEHIND)
    # A tool that is behind *and* has a recipe that installs is closable work, so it blocks the
    # light on the same principle as needs_override: this is what the light is for. One with no
    # install path stays a report - there is no command to withhold.
    # Both conditions, and the second is the one that was missing: an `.install` recipe has to
    # exist *and* running it has to change what the shell finds. A tool whose own copy sits
    # earlier in the search order than the directory the recipe writes to is genuinely old, but
    # no single command closes it - so it is reported and no light fails over it. resolutions.py
    # splits the same set the same way; the two must agree or the light is red while every row
    # in the window says "optional".
    # No test for Apple's own binaries: check_upstream never compares one, so none can be marked
    # behind (decision 24). Repeating the exclusion here would imply otherwise.
    # A version manager's tool is closable by the manager's own update instead, the same test
    # resolutions' row applies, and never by a recipe: `install_takes_effect` is not asked.
    stale_closable = [
        tool
        for tool in tools
        if tool.get("currency") == cli_tools.CURRENCY_BEHIND
        and (
            resolutions.manager_update_command(
                tool, tools, cli_tools.command_mirror_for_record(tool.get("manager"), config)
            )
            if tool.get("owner") in cli_tools.VERSION_MANAGERS
            else tool.get("installable_types")
            and resolutions.install_takes_effect(
                tool, resolutions.CLI_INSTALL_DIR_DEFAULT, cli_tools.resolved_search_path()
            )
        )
    ]
    # Each ask's seconds under its tool's name, marked when it is counted unresolved above, since
    # a `--check` that ran to its timeout is the likeliest long pole and should say so.
    named_seconds: Dict[str, float] = {}
    for tool in fetched:
        if tool["name"] not in ask_seconds:
            continue  # shared another tool's ask, which is timed under that tool's name
        unresolved_ask = not tool.get("upstream_version") or tool.get("upstream_refused")
        label = tool["name"] + (" (unresolved)" if unresolved_ask else "")
        named_seconds[label] = ask_seconds[tool["name"]]
    slowest_asks = dtcommon.slowest(named_seconds)
    upstream_split = (
        "{} asked over the network ({} unresolved{}), {} from cache, {}{}{} with nothing to ask; "
        "{} behind{}{}"
    ).format(
        len(asked),
        unresolved,
        ", {} refused by GitHub's rate limit, {} of those kept an earlier figure".format(
            len(refused), kept
        )
        if refused
        else "",
        len(remembered) - len(held) - len(low_data),
        "{} not asked (GitHub rate limit), ".format(len(held)) if held else "",
        "{} not asked ({}), ".format(
            len(low_data),
            download_gate.REASON_TEXT[
                download_gate.note_reason(
                    [str(tool.get("upstream_refused", "")) for tool in low_data]
                )
            ],
        )
        if low_data
        else "",
        len(not_asked),
        behind,
        (
            "; {} fetched".format(
                dtcommon.counted(mirror_indexes, "nvm mirror index", "nvm mirror indexes")
            )
            if mirror_indexes
            else ""
        ),
        "; " + slowest_asks if slowest_asks else "",
    )
    mark = dtcommon.log_stage("autopkg: cli upstream", mark, upstream_split)
    return tools, stale_closable, mark


def group_by_state(entries: List[MapEntry]) -> Dict[str, List[MapEntry]]:
    grouped: Dict[str, List[MapEntry]] = {}
    for entry in entries:
        grouped.setdefault(entry["state"], []).append(entry)
    return grouped


def configured_repos(config: Dict[str, Any]) -> List[str]:
    """Repo names autopkg can already search, from both preference lists.

    RECIPE_REPOS is what `repo-update` iterates; RECIPE_SEARCH_DIRS is what recipe lookup walks.
    They drift, so a repo named in either is a candidate, but the directory must also exist.
    Trusting the preference alone is wrong: a stale entry naming a repo that was never restored
    after a migration would be reported as configured, so an app whose only `.install` recipe
    lives there lands in `needs_override` — promising that `make-override` will work against a
    recipe autopkg cannot find. Requiring the directory turns that into `needs_repo`, which
    has the `repo-add` that actually fixes it.
    """
    preferences = dtcommon.read_user_domain(
        AUTOPKG_PREFERENCES_DOMAIN, resolution_model.AUTOPKG_REPO_KEYS
    )
    candidates: List[str] = []
    for path_key in preferences.get("RECIPE_REPOS") or {}:
        candidates.append(str(path_key))
    for search_dir in preferences.get("RECIPE_SEARCH_DIRS") or []:
        candidates.append(str(search_dir))
    names: List[str] = []
    for candidate in candidates:
        base = os.path.basename(candidate)
        if not base.startswith(AUTOPKG_RECIPE_REPO_PREFIX):
            continue
        if not os.path.isdir(os.path.expanduser(candidate)):
            continue
        names.append(base.replace(AUTOPKG_RECIPE_REPO_PREFIX, ""))
    override_dirs = config.get("autopkg", {}).get("override_dirs", [])
    del override_dirs  # not repos; listed here only to make the omission deliberate
    return sorted(set(names))


def scan_installed_apps(
    app_dirs: List[str], max_depth: int = APP_SCAN_MAX_DEPTH
) -> Dict[str, InstalledApp]:
    """App display name -> the bundle facts, for every .app in the configured roots.

    Walks rather than listing one level, because a single `os.listdir` misses anything a vendor
    or Apple filed in a subfolder: `/Applications/Utilities` contains two apps on the machine this
    was written against, and `~/Applications/Chrome Apps.localized` contains Chrome's web-app shims.

    The walk stops at every `.app` it finds and never enters one. That boundary is the whole
    reason this is not simply "ask munki" or "ask Spotlight": munki's own ApplicationInventory
    lists 472 bundles here, 425 of them helpers *inside* other apps - Chrome's renderers, bundled
    login items, framework helpers - and Spotlight's index is similarly dominated by
    /System/Library agents. Neither is wrong; both answer "what bundles exist" where light 3 asks
    "what did somebody install". A helper inside Google Chrome is not separately installable and
    has no recipe of its own.

    Name collisions resolve to the first root that has one, which is why `app_dirs` order
    matters: /Applications before ~/Applications means a system-wide copy wins over a per-user
    one. The loser is logged rather than dropped silently.
    """
    installed: Dict[str, InstalledApp] = {}
    for app_dir in app_dirs:
        expanded = os.path.expanduser(app_dir)
        if not os.path.isdir(expanded):
            continue
        for app_path in sorted(find_app_bundles(expanded, max_depth)):
            app_name = os.path.basename(app_path)[: -len(".app")]
            if app_name in installed:
                dtcommon.log_debug(
                    "autopkg: {} superseded by {}, ignoring {}".format(
                        app_name, installed[app_name]["path"], app_path
                    )
                )
                continue
            info_plist = os.path.join(app_path, "Contents", "Info.plist")
            version, bundle_id = read_bundle_facts(info_plist)
            installed[app_name] = {
                "version": version,
                "bundle_id": bundle_id,
                "path": app_path,
            }
    return installed


def unscanned_locations(
    session: Optional[Dict[str, Any]], osqueryi: str, scanned: Set[str]
) -> List[str]:
    """Directories containing apps that a broader inventory sees and `app_dirs` does not.

    Reported, never failed on. The scan is deliberately scoped to configured roots, so this is the
    guard against that scope being wrong: a location nobody thought to configure is invisible
    otherwise, and invisible is the one thing a coverage check must not be.

    osquery's `apps` table is the broader source rather than the primary one, and measuring it is
    what settled that. Inside the configured roots our own walk is a strict superset - osquery
    found nothing we missed and missed two we found, `Nihongo.app` among them, which is an iPad app
    on Apple Silicon. Outside those roots it sees real installed software we do not scan at all:
    an updater under /Library/Application Support, an agent under /opt. Worth naming so somebody
    can decide whether to widen `app_dirs`.

    The filter is **System Integrity Protection, not a path list**, and that distinction earns
    its keep. Asking whether `app_dirs` should cover something Apple owns is a category error:
    the system volume has been sealed and read-only since Big Sur, so nothing on it was installed
    by anybody and nothing on it can be. But excluding `/System` by path missed
    `/Library/Apple/System/Library`, which lives on the *Data* volume, is writable in principle,
    and contains `XProtect.app` - a bundle light 1 already checks by version. Naming that as
    "consider widening app_dirs" is worse than noise, it is wrong.

    `SF_RESTRICTED` covers both without either being spelled out, and covers whatever Apple
    protects next. /private stays a path exclusion because build staging is not SIP-flagged; it
    is simply not installed software.
    """
    statement = (
        "SELECT apps.path FROM apps JOIN file ON file.path = apps.path "
        "WHERE apps.path NOT LIKE '%/Contents/%' "
        "AND file.bsd_flags NOT LIKE '%SF_RESTRICTED%' "
        "AND apps.path NOT LIKE '/private/%';"
    )
    rows, error = osquery_client.query_or_spawn(
        session, osqueryi, statement, timeout=OSQUERY_APPS_TIMEOUT
    )
    if error:
        return ["  out-of-scope app scan: unavailable ({})".format(error)]
    elsewhere: Dict[str, int] = {}
    for row in rows:
        app_path = str(row.get("path") or "").rstrip("/")
        if not app_path or app_path in scanned:
            continue
        parent = os.path.dirname(app_path)
        elsewhere[parent] = elsewhere.get(parent, 0) + 1
    if not elsewhere:
        return []
    ranked = sorted(elsewhere.items(), key=out_of_scope_first)
    lines = [
        "  {} outside app_dirs, per osquery; widen app_dirs to cover any that matter:".format(
            dtcommon.counted(sum(elsewhere.values()), "app")
        )
    ]
    for directory, count in ranked[:UNSCANNED_REPORT_LIMIT]:
        lines.append("    {} ({})".format(directory, count))
    if len(ranked) > UNSCANNED_REPORT_LIMIT:
        unlisted = len(ranked) - UNSCANNED_REPORT_LIMIT
        lines.append("    ... and {}".format(dtcommon.counted(unlisted, "more location")))
    return lines


def out_of_scope_first(item: Tuple[str, int]) -> Tuple[int, str]:
    """Sort key: busiest directory first, then alphabetical so the list is stable run to run."""
    return -item[1], item[0]


def find_app_bundles(root: str, max_depth: int) -> List[str]:
    """Every .app under root that is not inside another .app, to a bounded depth.

    Depth is bounded because an unbounded walk of a root somebody points at their home directory
    would be slow and would rediscover every bundled helper on the disk. Pruning `dirnames` in
    place is what keeps the walk cheap: os.walk never descends where it has been emptied.
    """
    found: List[str] = []
    base_depth = root.rstrip("/").count(os.sep)
    for dirpath, dirnames, _ in os.walk(root):
        if dirpath.count(os.sep) - base_depth >= max_depth:
            dirnames[:] = []
        for entry_name in list(dirnames):
            if entry_name.endswith(".app"):
                found.append(os.path.join(dirpath, entry_name))
                # Never walk into a bundle: everything in there ships with the app.
                dirnames.remove(entry_name)
    return found


def read_bundle_facts(info_plist: str) -> Tuple[str, str]:
    """(short version, bundle identifier). The identifier is what usage records are keyed by."""
    try:
        with open(info_plist, "rb") as plist_handle:
            contents = plistlib.load(plist_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return "", ""
    if not isinstance(contents, dict):
        return "", ""
    version = contents.get("CFBundleShortVersionString") or contents.get("CFBundleVersion") or ""
    return str(version), str(contents.get("CFBundleIdentifier") or "")


def normalize(name: str) -> str:
    """'1Password 7' and '1password7' collapse to the same key for matching purposes."""
    return NON_ALPHANUMERIC.sub("", name.lower())


def recipe_map_key(app: str, recipe: str) -> str:
    """The one key `load_recipe_map` files an entry under: `recipe_approvals.key`, so an answer
    the map still holds is found under the key the approvals file uses."""
    return recipe_approvals.key(app, recipe)


def load_recipe_map(map_path: str) -> Dict[str, MapEntry]:
    """The last map written, keyed by `recipe_map_key`.

    Read for two things: the `approved` answers a map written before the approvals file existed
    still holds, which `recipe_approvals.read` moves out once, and Toolbox's paths below.

    An entry with no recipe is kept too, under `app|`: a `toolbox_managed` entry names none, and
    `toolbox_owned_paths` reads exactly those when Toolbox's state.json will not. No lookup asks
    for an empty recipe, so keeping them approves nothing anywhere.
    """
    if not map_path or not os.path.exists(map_path):
        return {}
    try:
        with open(map_path) as map_handle:
            payload = json.load(map_handle)
    except (OSError, ValueError) as map_error:
        dtcommon.log("autopkg: ignoring unreadable recipe map {}: {}".format(map_path, map_error))
        return {}
    existing: Dict[str, MapEntry] = {}
    for entry in payload.get("entries", []):
        if isinstance(entry, dict) and entry.get("app"):
            # Our own artifact; the app we key on was just validated, and the recipe may be "".
            key = recipe_map_key(str(entry["app"]), str(entry.get("recipe") or ""))
            existing[key] = cast(MapEntry, entry)
    return existing


def toolbox_owned_paths(
    toolbox: jetbrains_toolbox.ToolboxState, existing: Dict[str, MapEntry]
) -> Set[str]:
    """The bundle paths Toolbox owns: its state.json's, or the last map's when that will not read.

    An unreadable state.json is not "Toolbox owns nothing". Taking it that way sends every IDE it
    installed to recipe matching, and the window asks for an override such as `PyCharm.install`
    that patches a different bundle. So the previous run's `toolbox_managed` paths stand in, and
    light 3 already reports that nothing was compared. An absent state.json owns nothing.
    """
    if toolbox["state"] != jetbrains_toolbox.STATE_UNREADABLE:
        return toolbox["paths"]
    # A set comprehension over the previous map: real paths of what it recorded as Toolbox's.
    return {
        os.path.realpath(str(entry.get("path", "")))
        for entry in existing.values()
        if entry.get("state") == STATE_TOOLBOX_MANAGED and entry.get("path")
    }


def refresh_map_entries(
    installed: Dict[str, InstalledApp],
    lookup: Dict[str, Dict[str, List[recipe_index.RecipeOption]]],
    answers: Mapping[str, bool],
    override_stems: Dict[str, Tuple[str, str]],
    usage: app_usage.UsageIndex,
    managed: munki_managed.ManagedIndex,
    provenance: app_provenance.ProvenanceIndex,
    extra_store_ids: Optional[Set[str]] = None,
    index: Optional[Dict[str, Any]] = None,
    repo_root: str = "",
    toolbox_paths: Optional[Set[str]] = None,
    suites: Optional[Mapping[str, suite_components.Suite]] = None,
    download_pins: Optional[Dict[str, override_download.Pin]] = None,
    answers_unreadable: bool = False,
) -> List[MapEntry]:
    """One entry per installed app, classified into exactly one state and one usage verdict.

    Re-derives every fact each run. `approved` is the one thing a human owns, read from `answers`
    (the approvals file, keyed by `recipe_approvals.key`) once the recipe is chosen; with
    `answers_unreadable` that file would not parse, and nothing is approved.
    Matching is exact-normalized first, then difflib above FUZZY_CUTOFF, mirroring how autopkg's
    own search tolerates the gap between an app's display name and a recipe's shortname.

    The usage verdict is orthogonal to the state: it is recorded on every entry regardless of how
    the app classified, so the map shows why one was routed to removal rather than asserting it.
    `suites` is suite_components.suites_by_bundle, asked only of an app no recipe name matched.
    `download_pins` is override_download.pins: an app whose recipe or `.download` has an override
    asks its version through that override's own `.download`, never the index's first option.
    """
    keys = list(lookup)
    entries: List[MapEntry] = []

    for app_name, bundle in sorted(installed.items()):
        normalized = normalize(app_name)
        matched: Optional[str] = normalized if normalized in lookup else None
        confidence = "exact"
        if matched is None:
            close = difflib.get_close_matches(normalized, keys, n=1, cutoff=FUZZY_CUTOFF)
            matched, confidence = (close[0], "fuzzy") if close else (None, "none")

        usage_verdict, days_idle = app_usage.classify(usage, bundle["bundle_id"], bundle["path"])
        # Spotlight's last-launch date gets a veto before anything downstream reads the verdict,
        # so a frozen usage database cannot condemn an app the indexer knows was opened.
        usage_verdict, days_idle = app_usage.apply_launch_guard(
            usage_verdict, days_idle, bundle["path"], usage
        )
        # Only ever applied where the app would otherwise have been condemned, so `managed` stays
        # a meaningful count rather than a label on most of /Applications.
        if usage_verdict == app_usage.VERDICT_UNUSED and munki_managed.is_managed(
            managed, app_name, bundle["path"]
        ):
            usage_verdict = munki_managed.VERDICT_MANAGED
        withheld = ""
        if usage_verdict == app_usage.VERDICT_UNUSED and munki_managed.ownership_unknown(managed):
            # A catalog or munki's report did not read, so an app no read catalog matched by
            # path or name may still be one munki enforces under another: unknown, never unused,
            # so it is neither a removal nor a reason the light fails, and `munki_usage_gap`
            # says how many.
            usage_verdict = app_usage.VERDICT_UNKNOWN
            withheld = munki_managed.unread_note(managed)
        entry: MapEntry = {
            "app": app_name,
            # Where the bundle is, so consumers can reveal it rather than guess from the name.
            "path": bundle["path"],
            "bundle_id": bundle["bundle_id"],
            "installed_version": bundle["version"],
            "state": STATE_NO_RECIPE,
            "recipe": "",
            "recipe_identifier": "",
            "recipe_note": "",
            "install_target": "",
            "install_target_note": "",
            "repo": "",
            "repo_configured": False,
            "available_types": [],
            "confidence": confidence,
            # Kept once a recipe is chosen, because the verdict is on that recipe.
            "approved": None,
            "override_path": "",
            "override_identifier": "",
            "trusted": False,
            "download_repo": "",
            "download_recipe": "",
            "usage": usage_verdict,
            "days_idle": days_idle,
            "days_until_unused": app_usage.days_until_unused(usage, usage_verdict, days_idle),
            "architectures": list(provenance["architectures"].get(bundle["path"], [])),
        }
        if withheld:
            entry["usage_withheld"] = withheld

        # Ahead of `covering_state`, because "who patches this" presumes there is code to patch.
        # Asked second, it would file a Safari web app as in-house on its adhoc signature.
        absence = executable_absence(bundle["path"])
        if absence:
            entry["state"] = STATE_NO_EXECUTABLE
            entry["recipe_note"] = absence
            if matched is not None:
                entry["available_types"] = sorted(lookup[matched])
            entries.append(entry)
            continue

        # Somebody else patches these, so autopkg coverage is the wrong question and asking it
        # only manufactures gaps nobody can close. Recorded as states rather than filtered out,
        # so every installed app still lands in exactly one.
        covered = covering_state(
            provenance, managed, app_name, bundle, extra_store_ids or set(), toolbox_paths
        )
        if covered:
            entry["state"] = covered
            if matched is not None:
                entry["available_types"] = sorted(lookup[matched])
            entries.append(entry)
            continue

        suite = (suites or {}).get(bundle["bundle_id"])
        if matched is None and suite is not None:
            suite_types = lookup[suite["recipe_key"]]
            install_needs = suite_install(
                suite["recipe"], suite_types, override_stems, index or {}, repo_root
            )
            entry["state"] = STATE_SUITE_COMPONENT
            entry["available_types"] = sorted(suite_types)
            entry["recipe_note"] = "{}; {}".format(suite_components.describe(suite), install_needs)
            entries.append(entry)
            continue
        if matched is None:
            entries.append(entry)
            continue

        by_type = lookup[matched]
        entry["available_types"] = sorted(by_type)
        download_option = preferred_option(by_type.get(DOWNLOAD_RECIPE_TYPE, []))
        entry["download_repo"] = download_option["repo"] if download_option else ""
        entry["download_recipe"] = download_option["identifier"] if download_option else ""
        options = by_type.get(INSTALL_RECIPE_TYPE, [])
        # The override's own `.download` where one is reached; otherwise the index's choice.
        pin = override_download.pinned(
            download_pins or {},
            [option["shortname"] for option in options]
            + ([download_option["shortname"]] if download_option else []),
        )
        if pin is not None and pin["download"]:
            entry["download_recipe"] = pin["download"]
            entry["download_repo"] = repo_of(pin["download"], index or {}) or entry["download_repo"]
        if not options:
            entry["state"] = STATE_NO_INSTALL_RECIPE
            entries.append(entry)
            continue

        # A deprecated recipe is not an option: make-override refuses it, so counting it as
        # reachable promises a one-command fix that does not exist - decision 43.
        usable, deprecations = partition_deprecated(options, index or {}, repo_root)
        if not usable:
            entry["state"] = STATE_NO_INSTALL_RECIPE
            entry["recipe_note"] = deprecations[0] if deprecations else ""
            entries.append(entry)
            continue
        # A recipe is accepted for what it installs, not for its name. One whose install step
        # copies a different bundle, or to a different place, cannot patch this one, so it is no
        # more an option than a deprecated one. No recipe is named on the entry, so neither
        # bootstrap nor a resolution can compose `make-override` from it.
        accepted, mismatches = partition_install_targets(
            usable, override_stems, index or {}, repo_root, bundle["path"]
        )
        if not accepted:
            entry["state"] = STATE_NO_INSTALL_RECIPE
            entry["install_target"] = recipe_index.INSTALL_TARGET_MISMATCH
            entry["install_target_note"] = "; ".join(mismatches)
            entry["recipe_note"] = entry["install_target_note"]
            entries.append(entry)
            continue
        # Prefer an option from a repo already present, so the cheapest path is the one offered.
        # The next() takes the first configured (option, verdict, note), else the first of all.
        preferred, target, target_note = next(
            (choice for choice in accepted if choice[0]["repo_configured"]), accepted[0]
        )
        shortname = "{}.{}".format(preferred["shortname"], INSTALL_RECIPE_TYPE)
        entry["recipe"] = shortname
        # Keyed by app and recipe: a lookup by app alone never matches, and the exact-match
        # default would then overwrite a veto.
        entry["approved"] = recipe_approvals.verdict(
            answers, recipe_approvals.key(app_name, shortname), confidence, answers_unreadable
        )
        entry["recipe_identifier"] = preferred["identifier"]
        entry["repo"] = preferred["repo"]
        entry["repo_configured"] = preferred["repo_configured"]
        entry["install_target"] = target
        entry["install_target_note"] = target_note
        if mismatches:
            # Named, so the map says why the recipe offered is not the one the name reached first.
            entry["install_target_note"] += "; passed over: " + "; ".join(mismatches)

        found_override = override_stems.get(normalize(shortname))
        if found_override is not None:
            entry["override_path"], entry["override_identifier"] = found_override
            entry["state"] = STATE_READY
            entry["trusted"] = True
        elif preferred["repo_configured"]:
            entry["state"] = STATE_NEEDS_OVERRIDE
        else:
            entry["state"] = STATE_NEEDS_REPO
        entries.append(entry)
    return entries


def repo_of(identifier: str, index: Dict[str, Any]) -> str:
    """The repo the index files `identifier` under, by its last path segment; "" when unlisted."""
    listed = (index.get("identifiers") or {}).get(identifier)
    return str(listed.get("repo", "")).split("/")[-1] if isinstance(listed, dict) else ""


def suite_install(
    recipe: str,
    by_type: Mapping[str, List[recipe_index.RecipeOption]],
    override_stems: Mapping[str, Tuple[str, str]],
    index: Dict[str, Any],
    repo_root: str,
) -> str:
    """What the suite's `.install` needs, in the words the pipeline's states use for an app."""
    usable, deprecations = partition_deprecated(
        list(by_type.get(INSTALL_RECIPE_TYPE, [])), index, repo_root
    )
    if not usable:
        return "{} has no usable .install recipe{}".format(
            recipe, " ({})".format(deprecations[0]) if deprecations else ""
        )
    preferred = preferred_option(usable) or usable[0]
    shortname = "{}.{}".format(preferred["shortname"], INSTALL_RECIPE_TYPE)
    if normalize(shortname) in override_stems:
        return "{} has an override".format(shortname)
    return "{} is in {}, {}".format(
        shortname,
        preferred["repo"],
        "which is added, and has no override" if preferred["repo_configured"] else "not added",
    )


def executable_absence(app_path: str) -> str:
    """Why the bundle has no executable of its own, or "" when it has one or that is unknown.

    "Its own" means the file CFBundle would launch: Contents/MacOS/<CFBundleExecutable>, or with
    that key absent, Contents/MacOS/<the bundle's name> - NSBundle falls back to that, so a
    missing key alone is not proof of nothing to run. Three shapes count as having none:

    * no key, and no file at the fallback name - a URL-scheme stub, a Safari web app;
    * a key naming a file that is not there, or a symlink to nothing. NSBundle reports no
      executable for either, and a key promises nothing a launch could use;
    * a symlink that resolves outside the bundle. Something runs, but its version is that other
      file's, and a recipe for the bundle would track a wrapper whose version never moves.

    An unreadable Info.plist answers "", like a bundle with an executable, because that keeps
    it in the recipe pipeline: an iPad app's plist lives in a wrapper, and excusing real code
    because a read failed is the direction that hides something.
    """
    info_plist = os.path.join(app_path, "Contents", "Info.plist")
    try:
        with open(info_plist, "rb") as plist_handle:
            contents = plistlib.load(plist_handle)
    except dtcommon.PLIST_READ_ERRORS:
        return ""
    if not isinstance(contents, dict):
        return ""
    declared = str(contents.get("CFBundleExecutable") or "")
    name = declared or os.path.splitext(os.path.basename(app_path.rstrip(os.sep)))[0]
    executable = os.path.join(app_path, "Contents", "MacOS", name)
    # exists() follows the link, so a symlink to nothing is absent here, as it is to NSBundle.
    if not os.path.exists(executable):
        if declared:
            return "CFBundleExecutable names {}, which is not in Contents/MacOS".format(declared)
        return "no CFBundleExecutable, and no Contents/MacOS/{}".format(name)
    target = os.path.realpath(executable)
    # Against the bundle's real path, not its listed one: /Applications/Safari.app is itself a
    # symlink into a cryptex, and its executable is inside the bundle that link resolves to.
    if not target.startswith(os.path.realpath(app_path) + os.sep):
        # Named by the link's first hop where there is one. `~/.local/bin/claude` is the name a
        # reader knows; the versioned file it resolves to changes with every self-update.
        shown = target
        try:
            hop = os.readlink(executable)
            shown = os.path.normpath(os.path.join(os.path.dirname(executable), hop))
        except OSError:
            pass  # not itself a link: a parent directory is, so the resolved path is the name
        return "Contents/MacOS/{} links to {}, outside the bundle".format(name, shown)
    return ""


def map_enforced_package_apps(
    managed: munki_managed.ManagedIndex, installed: Mapping[str, InstalledApp], support_dir: str
) -> List[str]:
    """Names of apps munki delivers only through an enforced package, added to `mapped_paths`.

    A payload pkg declares no `installs` path, so its app matches munki by neither path nor item
    name: `<vendor>_turbo` is `com.<vendor>.turbo`, whose 0.32.0 moved `Turbo.app` into
    `/Applications`, and the app was offered an override for software munki enforces. The
    package's bill of materials is the only link, read through `cli_tools.munki_package_owners`
    and its cache. Unknown leaves the index as it was, so nothing is exempted on a guess.
    """
    # A dict comprehension from each not-yet-mapped app's real path to (name, path as scanned).
    unmapped = {
        os.path.realpath(bundle["path"]): (name, bundle["path"])
        for name, bundle in installed.items()
        if not munki_managed.is_managed(managed, name, bundle["path"])
    }
    owners = cli_tools.munki_package_owners(set(unmapped), managed, support_dir)
    for real in owners:
        managed["mapped_paths"].add(unmapped[real][1])
    return sorted(unmapped[real][0] for real in owners)


def own_updates_disabled() -> bool:
    """`UpdatesDisabled` true in Downtimer's own domain, from any layer, as the app reads it."""
    values, _sources = dtcommon.effective_preferences((UPDATES_DISABLED_KEY,))
    return values.get(UPDATES_DISABLED_KEY) is True


def covering_state(
    provenance: app_provenance.ProvenanceIndex,
    managed: munki_managed.ManagedIndex,
    app_name: str,
    bundle: InstalledApp,
    extra_store_ids: Set[str],
    toolbox_paths: Optional[Set[str]] = None,
) -> str:
    """The state of whoever already patches this app, or "" when that is nobody but autopkg.

    Ordered by how direct the evidence is. A signing authority is a fact about the bundle on
    disk; Toolbox's state.json names the exact path it installed to and updates; munki
    membership is a fact about this Mac's manifest, and is checked after so that a store app
    someone also happens to list in munki still reads as a store app.
    """
    # Downtimer itself, in /Applications or ~/Applications: its updater's job, never a recipe's,
    # and muted when that updater is turned off.
    if bundle["bundle_id"] == DOWNTIMER_BUNDLE_ID:
        return STATE_UPDATES_OFF if own_updates_disabled() else STATE_UPDATES_ITSELF
    from_signature = app_provenance.classify(
        provenance, bundle["path"], bundle["bundle_id"], extra_store_ids
    )
    # First, ahead of munki too: a shim's owner is its browser whoever delivers the browser.
    if from_signature == app_provenance.PROVENANCE_BROWSER_WEB_APP:
        return STATE_BROWSER_WEB_APP
    if from_signature == app_provenance.PROVENANCE_APPLE:
        return STATE_APPLE_BUNDLED
    if from_signature == app_provenance.PROVENANCE_MAC_APP_STORE:
        return STATE_MAC_APP_STORE
    # Not a signature question, so it holds with the provenance helper unavailable too.
    if jetbrains_toolbox.manages(toolbox_paths or set(), bundle["path"]):
        return STATE_TOOLBOX_MANAGED
    if munki_managed.is_managed(managed, app_name, bundle["path"]):
        return STATE_MUNKI_MANAGED
    if from_signature == app_provenance.PROVENANCE_IN_HOUSE:
        return STATE_IN_HOUSE
    return ""


def partition_deprecated(
    options: List[Any], index: Dict[str, Any], repo_root: str
) -> Tuple[List[Any], List[str]]:
    """(options whose chain is not deprecated, the reasons the others were dropped).

    Only consulted for the install type, because that is the only one feeding either the light's
    verdict or the override pipeline; a deprecated `.pkg` or `.munki` has no reader here.
    """
    usable: List[Any] = []
    reasons: List[str] = []
    for option in options:
        reason = recipe_index.deprecated_reason(str(option.get("identifier", "")), index, repo_root)
        if reason:
            reasons.append(reason)
        else:
            usable.append(option)
    return usable, reasons


def partition_install_targets(
    options: List[recipe_index.RecipeOption],
    override_stems: Dict[str, Tuple[str, str]],
    index: Dict[str, Any],
    repo_root: str,
    app_path: str,
) -> Tuple[List[Tuple[recipe_index.RecipeOption, str, str]], List[str]]:
    """(options that may install this bundle, with verdict and note; why each other one cannot).

    Each option is read with its own override, because an override's Input can move a target
    that reads a variable. `unverified` stays an option, which is how light 3 treated every
    recipe before targets were read: a pkg's payload is not read, and refusing every pkg-based
    recipe for that would empty the pipeline over a question nothing here can answer.
    """
    accepted: List[Tuple[recipe_index.RecipeOption, str, str]] = []
    mismatches: List[str] = []
    for option in options:
        shortname = "{}.{}".format(option["shortname"], INSTALL_RECIPE_TYPE)
        found_override = override_stems.get(normalize(shortname))
        override_path = found_override[0] if found_override else ""
        verdict, note = recipe_index.install_target(
            option["identifier"], index, repo_root, app_path, override_path
        )
        described = "{} {}".format(shortname, note)
        if verdict == recipe_index.INSTALL_TARGET_MISMATCH:
            mismatches.append(described)
        else:
            accepted.append((option, verdict, described))
    return accepted, mismatches


def preferred_repo(options: List[recipe_index.RecipeOption]) -> str:
    """Who owns the recipe: a repo already configured if one has it, else the first that does.

    Named for the `.download` recipe specifically. Where no `.install` exists, the download is
    almost always paired with a `.pkg` in the same repo, so its owner is who would author the
    missing `.install` or whose repo has to be added first.
    """
    preferred = preferred_option(options)
    return preferred["repo"] if preferred else ""


def preferred_option(
    options: List[recipe_index.RecipeOption],
) -> Optional[recipe_index.RecipeOption]:
    """The option in a repo already configured if one has it, else the first; None for none."""
    if not options:
        return None
    return next((option for option in options if option["repo_configured"]), options[0])


# What autopkg falls back to when RECIPE_OVERRIDE_DIRS is unset, from `get_override_dirs()`.
# Hardcoding it is unavoidable and worth stating: the preference being absent does not mean no
# override dir, it means this one, and treating absent as empty would call every override
# unreachable.
def bootstrap_overrides(
    entries: List[MapEntry], override_dirs: List[str], config: Dict[str, Any]
) -> Tuple[int, List[str]]:
    """`autopkg make-override` for approved, still-used entries with no override yet.

    Skipping the unused ones is the point rather than an optimization: an override authored here
    is a recipe somebody then owns and keeps trusted forever, which is the opposite of what an
    app already failing as code-to-remove needs.
    """
    if not override_dirs:
        return 0, ["bootstrap: no override_dirs configured, nothing created"]
    target_dir = override_dirs[0]
    try:
        os.makedirs(target_dir, exist_ok=True)
    except OSError as directory_error:
        return 0, ["bootstrap: cannot use {}: {}".format(target_dir, directory_error)]

    autopkg = dependencies.resolve_path("autopkg", config)
    notes: List[str] = ["bootstrap: creating overrides in " + target_dir]
    created = 0
    skipped_unused = 0
    for entry in entries:
        if entry["approved"] is not True or entry["override_path"]:
            continue
        # Only a state that names an accepted recipe has one to override. `approved` is the
        # human's field and says nothing about what this run accepted: an `.install` found to
        # copy another bundle lands in `no_install_recipe`, and must never become an override.
        if entry["state"] not in ACTIONABLE_STATES:
            continue
        if entry["usage"] == app_usage.VERDICT_UNUSED:
            skipped_unused += 1
            continue
        # No --name: autopkg appends its own ".recipe", so passing "Foo.install.recipe" yields
        # "Foo.install.recipe.recipe". Its default naming is already <recipe>.recipe.
        override_path = os.path.join(target_dir, "{}.recipe".format(entry["recipe"]))
        if os.path.exists(override_path):
            entry["override_path"] = override_path
            continue
        code, stdout, stderr = dtcommon.run(
            [autopkg, "make-override", entry["recipe"], "--override-dir=" + target_dir],
            timeout=MAKE_OVERRIDE_TIMEOUT,
        )
        if code != 0 or not os.path.exists(override_path):
            notes.append(
                "  FAILED {}: {}".format(entry["recipe"], (stderr or stdout).strip()[:140])
            )
            continue
        entry["override_path"] = override_path
        created += 1
        notes.append("  created {}".format(override_path))
    if skipped_unused:
        skipped = dtcommon.counted(skipped_unused, "approved entry", "approved entries")
        notes.append("  skipped {} as unused".format(skipped))
    if created == 0 and len(notes) == 1:
        notes.append("  nothing to create: no approved entry lacks an override")
    return created, notes


def previous_recipe_checks(config: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], str]:
    """(the last run's records, when that run published them). Empty for anything unreadable."""
    directory = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    if not directory:
        return [], ""
    checks_path = os.path.join(directory, RECIPE_CHECKS_FILENAME)
    document, error = artifacts.load(checks_path, RECIPE_CHECKS_SCHEMA)
    found = document.get("checks") if not error else None
    if not isinstance(found, list):
        return [], ""
    stamp = str(document.get("generated_utc", ""))
    return [check for check in found if isinstance(check, dict)], stamp


def plan_github_checks(
    ready: List[MapEntry],
    previous: List[Dict[str, Any]],
    cache_dir: str,
    gate: Optional[github_budget.Gate],
    now: Optional[float] = None,
) -> Tuple[List[MapEntry], List[Tuple[str, str, str]], Set[str]]:
    """(the entries to check, outcomes settled without asking, every GitHub-backed label).

    A check is GitHub-backed when one of its receipts in the private cache lists
    GitHubReleasesInfoProvider, or when GitHub refused its last check. One measured less than
    `github_budget.MIN_GITHUB_REASK_SECONDS` ago, against the version installed now, is not run:
    it is settled `not-asked` and keeps that measurement, whatever it was. Otherwise a closed gate
    settles it `rate-limited`, as a refusal is. Anything else runs, including a GitHub-backed
    check with no measurement to keep.
    """
    earlier = {str(check.get("target", "")): check for check in previous if check.get("target")}
    to_run: List[MapEntry] = []
    settled: List[Tuple[str, str, str]] = []
    github_labels: Set[str] = set()
    for entry in ready:
        label = entry["override_identifier"] or entry["recipe"]
        last = earlier.get(label, {})
        if not (last.get("rate_limited") or github_budget.recipe_uses_github(cache_dir, label)):
            to_run.append(entry)
            continue
        github_labels.add(label)
        if (
            str(last.get("verdict", "")) in INTERVAL_CARRIED_VERDICTS
            and str(last.get("installed_version", "")) == entry["installed_version"]
        ):
            recent = github_budget.interval_note(str(last.get("measured_utc", "")), now)
            if recent:
                settled.append((label, VERDICT_NOT_ASKED, recent))
                continue
        closed = github_budget.closed_note(gate, now)
        if closed:
            settled.append((label, "rate-limited", closed))
            continue
        to_run.append(entry)
    return to_run, settled, github_labels


def plan_download_checks(
    to_run: List[MapEntry], cache_dir: str, downloads: Optional[download_gate.Gate]
) -> Tuple[List[MapEntry], List[Tuple[str, str, str]]]:
    """(the entries to check, outcomes the download gate settled without running them).

    On a low data connection a recipe whose last download in the private cache was over the
    threshold, or that has none recorded, is settled `skipped` with the gate's reason; a smaller
    one still runs. Anything runs when the gate does not skip.
    """
    if not download_gate.skips(downloads):
        return to_run, []
    running: List[MapEntry] = []
    settled: List[Tuple[str, str, str]] = []
    for entry in to_run:
        label = entry["override_identifier"] or entry["recipe"]
        last_bytes = download_gate.last_download_bytes(cache_dir, label)
        note = download_gate.skip_note(downloads, last_bytes)
        if not note:
            running.append(entry)
            continue
        download_gate.record_skip(downloads, RECIPE_CHECKS_STAGE, label)
        settled.append((label, VERDICT_SKIPPED, note))
    return running, settled


def settle_recipe_checks(
    ready: List[MapEntry],
    outcomes: List[Tuple[str, str, str]],
    previous: List[Dict[str, Any]],
    previous_stamp: str,
    figures: Optional[Dict[str, CheckFigures]] = None,
) -> List[RecipeCheck]:
    """What each ready recipe's `--check` concluded, with every refused check settled.

    A check GitHub refused keeps the verdict the last run recorded for the same target - but
    only `current` or `update-available`, and only when that verdict was measured against the
    version installed now. An upgrade since makes the old answer about a different bundle. Any
    other refusal is `unknown`, never `current`: nothing measured it, and an empty answer is how
    a pass is spelled. `previous_stamp` dates a record written before records had their own.
    `figures` are what each check compared, by label; a kept verdict keeps the figures it was
    decided against. A `not-asked` outcome keeps the last record's verdict, whichever it was,
    with `not_asked` saying why; `plan_github_checks` decided it had one worth keeping. A
    `skipped` outcome, from the download gate, keeps a `current` or `update-available` measured
    against the version installed now, as a refusal does, and is `not-checked` otherwise, with the
    last result in its note, so it fails nothing: a skip is a condition of the connection, which
    nobody has to act on. A kept update still blocks, because that update was measured.
    """
    now = dtcommon.utc_stamp()
    by_label: Dict[str, MapEntry] = {
        (entry["override_identifier"] or entry["recipe"]): entry for entry in ready
    }
    earlier = {str(check.get("target", "")): check for check in previous if check.get("target")}
    records: List[RecipeCheck] = []
    for label, verdict, note in sorted(outcomes):
        entry = by_label.get(label)
        compared = (figures or {}).get(label) or no_figures("")
        record: RecipeCheck = {
            # An outcome with no entry behind it means the label came back in a shape the
            # lookup has no entry for; reporting the label is better than dropping the row.
            "app": entry["app"] if entry else label,
            "recipe": entry["recipe"] if entry else "",
            "target": label,
            "installed_version": entry["installed_version"] if entry else "",
            "verdict": verdict,
            "note": note,
            "measured_utc": now,
            "rate_limited": False,
            "carried_from_utc": "",
            "refusal": "",
            "not_asked": "",
            "skipped": "",
            "path": str(entry.get("path", "")) if entry else "",
            "installed_build": compared["installed_build"],
            "offered_version": compared["offered_version"],
            "offered_build": compared["offered_build"],
            "offered_source": compared["offered_source"],
            "offered_path": compared["offered_path"],
            "offered_etag": compared["offered_etag"],
            "offered_size": compared["offered_size"],
            "offered_memo_utc": compared["offered_memo_utc"],
        }
        if verdict == VERDICT_NOT_ASKED:
            # `plan_github_checks` settles one only with a measured verdict to keep.
            # A refusal it once kept is not repeated: this run asked nothing to be refused.
            last = earlier.get(label, {})
            record["verdict"] = str(last.get("verdict", ""))
            record["note"] = str(last.get("note", "") or "")
            record["measured_utc"] = str(last.get("measured_utc") or previous_stamp)
            record["carried_from_utc"] = record["measured_utc"]
            record["not_asked"] = note
            keep_figures(record, last)
            records.append(record)
            continue
        if verdict == VERDICT_SKIPPED:
            settle_skipped(record, earlier.get(label, {}), note, previous_stamp)
            records.append(record)
            continue
        if verdict == "rate-limited":
            record["rate_limited"] = True
            record["refusal"] = note
            last = earlier.get(label, {})
            last_verdict = str(last.get("verdict", ""))
            last_version = str(last.get("installed_version", ""))
            if last_verdict in CARRIED_VERDICTS and last_version == record["installed_version"]:
                record["verdict"] = last_verdict
                # The verdict's own note, which an update row reads as the download's path.
                record["note"] = str(last.get("note", ""))
                record["measured_utc"] = str(last.get("measured_utc") or previous_stamp)
                record["carried_from_utc"] = record["measured_utc"]
                keep_figures(record, last)
            else:
                if not last:
                    why = "no earlier answer to keep"
                elif last_verdict not in CARRIED_VERDICTS:
                    why = "the earlier check reached no verdict either ({})".format(last_verdict)
                else:
                    why = "the earlier answer was for {}, not {}".format(
                        last_version or "an unknown version", record["installed_version"]
                    )
                record["verdict"] = "unknown"
                record["measured_utc"] = ""
                record["note"] = "{}; {}".format(
                    github_budget.carried_because(note, cli_tools.GITHUB_RATE_LIMIT_NOTE), why
                )
        records.append(record)
    return records


def settle_skipped(
    record: RecipeCheck, last: Mapping[str, Any], note: str, previous_stamp: str
) -> None:
    """A check the download gate skipped: its last verdict kept, or `not-checked` with it named."""
    record["skipped"] = note
    last_verdict = str(last.get("verdict", ""))
    last_measured = str(last.get("measured_utc") or previous_stamp) if last else ""
    if last_verdict in CARRIED_VERDICTS and (
        str(last.get("installed_version", "")) == record["installed_version"]
    ):
        record["verdict"] = last_verdict
        record["note"] = str(last.get("note", "") or "")
        record["measured_utc"] = last_measured
        record["carried_from_utc"] = last_measured
        keep_figures(record, last)
        return
    record["verdict"] = VERDICT_NOT_CHECKED
    record["measured_utc"] = ""
    record["carried_from_utc"] = ""
    if not last_verdict:
        record["note"] = "no earlier result"
    elif last_verdict in CARRIED_VERDICTS:
        record["note"] = "last result {}, measured {} against {}, not {}".format(
            last_verdict,
            last_measured,
            last.get("installed_version") or "an unknown version",
            record["installed_version"],
        )
    else:
        record["note"] = "last result {}, measured {}{}".format(
            last_verdict,
            last_measured,
            ": " + str(last.get("note")) if last.get("note") else "",
        )


def keep_figures(record: RecipeCheck, last: Mapping[str, Any]) -> None:
    """Give a kept verdict the figures it was decided against, from the record it came from."""
    record["installed_build"] = str(last.get("installed_build", "") or "")
    record["offered_version"] = str(last.get("offered_version", "") or "")
    record["offered_build"] = str(last.get("offered_build", "") or "")
    record["offered_source"] = str(last.get("offered_source", "") or "")
    record["offered_path"] = str(last.get("offered_path", "") or "")
    record["offered_etag"] = str(last.get("offered_etag", "") or "")
    record["offered_size"] = str(last.get("offered_size", "") or "")
    record["offered_memo_utc"] = str(last.get("offered_memo_utc", "") or "")


def publish_recipe_checks(
    config: Dict[str, Any], records: List[RecipeCheck], cache_dir: str, unmeasured: str = ""
) -> None:
    """Write the settled records, and the cache the checks ran against.

    Best effort: the verdicts are already decided, so a failure here costs the window its rows.
    `cache_dir` goes with them because the row reproducing a failed check has to run it against
    the same private cache: run against autopkg's own, a `--check` consumes the change it finds
    and the operator's next install of that recipe installs nothing. `unmeasured` says why no
    check ran, so an empty list from a run that could not look is not read as one that found
    nothing.
    """
    directory = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    if not directory:
        return
    payload: Dict[str, Any] = {"checks": records, "cache_dir": cache_dir}
    if unmeasured:
        payload["unmeasured"] = unmeasured
    artifacts.publish_or_log(
        os.path.join(directory, RECIPE_CHECKS_FILENAME),
        RECIPE_CHECKS_SCHEMA,
        payload,
        "recipe checks not published",
    )


def describe_refused(refused: List[RecipeCheck]) -> str:
    """The details line naming each refused check and the answer it kept."""
    return (
        "{} refused by GitHub's rate limit and not retried; each keeps its last "
        "answer and none fails the light: {}".format(
            dtcommon.counted(len(refused), "recipe check"),
            ", ".join(
                "{} ({}{}{})".format(
                    record["app"],
                    record["verdict"],
                    ", measured " + record["measured_utc"] if record["measured_utc"] else "",
                    "; " + record["refusal"]
                    if record["refusal"].startswith(github_budget.NOT_ASKED)
                    else "",
                )
                for record in refused
            ),
        )
    )


def passing_summary(records: List[RecipeCheck]) -> str:
    """A passing light's sentence. A kept, unknown or uncompared answer is never called current.

    Kept is any kind: a refused check's, a GitHub-backed one inside its re-ask interval, or one
    the download gate skipped on a low data connection or in Low Power Mode.
    """
    current = [record for record in records if record["verdict"] == "current"]
    fresh = sum(1 for record in current if not record["carried_from_utc"])
    kept = len(current) - fresh
    unknown = sum(1 for record in records if record["verdict"] == "unknown")
    unchanged = sum(1 for record in records if record["verdict"] == "unchanged")
    refused_count = sum(1 for record in records if record["rate_limited"])
    not_asked = sum(1 for record in records if record["not_asked"])
    not_checked = sum(1 for record in records if record["verdict"] == VERDICT_NOT_CHECKED)
    skipped = sum(1 for record in records if record["skipped"])
    skipped_phrase = download_gate.REASON_PHRASE[
        download_gate.note_reason([record["skipped"] for record in records if record["skipped"]])
    ]
    if not kept and not unknown and not unchanged and not not_checked:
        return "{} ready and current".format(dtcommon.counted(len(records), "app"))
    parts = ["{} current".format(fresh)]
    if kept:
        parts.append("{} current as last measured".format(kept))
    if unchanged:
        parts.append("{} unchanged upstream, installed copy not compared".format(unchanged))
    if unknown:
        parts.append("{} unknown".format(unknown))
    if not_checked:
        parts.append("{} not checked".format(not_checked))
    refused = (
        "; GitHub's rate limit refused {}".format(dtcommon.counted(refused_count, "check"))
        if refused_count
        else ""
    )
    interval = (
        "; {} GitHub-backed not asked, re-asked every {}h".format(
            not_asked, github_budget.MIN_GITHUB_REASK_SECONDS // 3600
        )
        if not_asked
        else ""
    )
    low_data = (
        "; {} skipped {}".format(dtcommon.counted(skipped, "check"), skipped_phrase)
        if skipped
        else ""
    )
    return "{} ready: {}{}{}{}".format(
        dtcommon.counted(len(records), "app"), ", ".join(parts), refused, interval, low_data
    )


def signing_teams(
    installed: Dict[str, InstalledApp], provenance: app_provenance.ProvenanceIndex
) -> Dict[str, List[str]]:
    """Team ID to the installed apps it signed, as the helper read them, for Settings.

    Settings → All Settings shows, beside each `AutopkgInHouseTeamIDs` entry, the apps the team
    signed, from this record rather than by reading signatures itself. Apps with no team (Apple's
    own, ad hoc, unsigned, unreadable) are left out: no team ID can name them.
    """
    teams: Dict[str, List[str]] = {}
    for name, app in sorted(installed.items()):
        team = provenance["teams"].get(app["path"], "")
        if team:
            teams.setdefault(team, []).append(name)
    return teams


def write_recipe_map(
    map_path: str,
    entries: List[MapEntry],
    installed: Dict[str, InstalledApp],
    teams: Optional[Dict[str, List[str]]] = None,
    munki_unread: str = "",
) -> None:
    """Written every run, with only what light 3 measured: never `approved`.

    `teams` is `signing_teams`' answer, written as `signing_teams` when given. `munki_unread` is
    `munki_managed.ownership_note` for this run's index: "" when which packages munki enforces
    was read, else why not, which `resolutions.attach_app_removals` withholds every receipt on.

    The operator's answers live in the approvals file beside this one (`recipe_approvals`),
    which nothing here writes, because a file this rewrites every run loses any hand edit that
    lands between one run's read and its rename. `approved` is left out of every entry, so a
    map is never mistaken for a place to answer.
    """
    if not map_path:
        return
    matched_apps = {entry["app"] for entry in entries}
    payload = {
        "schema": RECIPE_MAP_SCHEMA,
        "generated_utc": dtcommon.utc_stamp(),
        "note": (
            "Re-derived every run; edits here are replaced. Answer which recipe --bootstrap may "
            "turn into an override in {} beside this file. Only entries with trusted=true affect "
            'the light, and only those with usage other than "unused" can fail it.'
        ).format(recipe_approvals.APPROVALS_FILENAME),
        # A list comprehension: each entry without the verdict, which is the operator's file's.
        "entries": [
            {field: value for field, value in entry.items() if field != "approved"}
            for entry in entries
        ],
        "apps_without_candidate": sorted(set(installed) - matched_apps),
        "munki_unread": munki_unread,
    }
    if teams is not None:
        payload["signing_teams"] = teams
    parent = os.path.dirname(map_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    # Through `artifacts.publish`, like every other artifact this daemon owns - which this was
    # not, despite that module's own docstring naming it. A truncating write is visible to a
    # reader as an unreadable file, and the reader that matters is the *next run of this
    # light*: a map written before the approvals file existed still holds answers it moves out,
    # and Toolbox's paths stand in from it when Toolbox's own state will not read.
    error = artifacts.publish(map_path, RECIPE_MAP_SCHEMA, payload)
    if error:
        dtcommon.log("recipe map not written: " + error)


def describe_map(
    installed: Dict[str, InstalledApp],
    by_state: Dict[str, List[MapEntry]],
    map_path: str,
    index_source: str,
) -> List[str]:
    """The state breakdown, then the actionable apps named individually."""
    order = (
        (STATE_READY, "ready to check"),
        (STATE_NEEDS_OVERRIDE, "need make-override"),
        (STATE_NEEDS_REPO, "need repo-add first"),
        (STATE_NO_INSTALL_RECIPE, "no .install recipe upstream"),
        (STATE_NO_RECIPE, "no recipe anywhere in the org"),
        (STATE_MAC_APP_STORE, "Mac App Store, so light 1's problem"),
        (STATE_APPLE_BUNDLED, "Apple-signed and OS-bundled, so light 1's problem"),
        (STATE_TOOLBOX_MANAGED, "installed by JetBrains Toolbox, which updates it"),
        (STATE_MUNKI_MANAGED, "delivered by munki, so somebody else's autopkg"),
        (STATE_IN_HOUSE, "in-house, so no upstream recipe can exist"),
        (STATE_UPDATES_ITSELF, "Downtimer itself, which its own updater keeps current"),
        (STATE_UPDATES_OFF, "Downtimer itself, with its updater turned off"),
        (STATE_NO_EXECUTABLE, "no executable of its own, so nothing to patch"),
        (STATE_BROWSER_WEB_APP, "browser web-app shims, which their browser keeps"),
        (STATE_SUITE_COMPONENT, "one part of a suite the org has recipes for"),
    )
    lines = [
        "{} installed".format(dtcommon.counted(len(installed), "app")),
        "recipe index: {}".format(index_source),
        "recipe map: {}".format(map_path or "(disabled)"),
    ]
    for state, label in order:
        lines.append("  {}: {}".format(label, len(by_state.get(state, []))))
    usage_counts: Dict[str, int] = {}
    for group in by_state.values():
        for entry in group:
            usage_counts[entry["usage"]] = usage_counts.get(entry["usage"], 0) + 1
    lines.append(
        "  usage: {} in-use, {} running, {} depended-on, {} unused, {} unknown".format(
            usage_counts.get(app_usage.VERDICT_IN_USE, 0),
            usage_counts.get(app_usage.VERDICT_RUNNING, 0),
            usage_counts.get(app_usage.VERDICT_DEPENDED_ON, 0),
            usage_counts.get(app_usage.VERDICT_UNUSED, 0),
            usage_counts.get(app_usage.VERDICT_UNKNOWN, 0),
        )
    )
    for state, _ in order[1:3]:
        for entry in by_state.get(state, []):
            suffix = (
                "" if entry["repo_configured"] else " (repo {} not added)".format(entry["repo"])
            )
            lines.append(
                "    {} -> {}{}{}{}{}".format(
                    entry["app"],
                    entry["recipe"],
                    suffix,
                    " [fuzzy match]" if entry["confidence"] == "fuzzy" else "",
                    describe_target(entry),
                    describe_usage(entry),
                )
            )
    lines.extend(describe_no_install(by_state.get(STATE_NO_INSTALL_RECIPE, [])))
    if by_state.get(STATE_NO_RECIPE):
        named = [entry["app"] + describe_usage(entry) for entry in by_state[STATE_NO_RECIPE]]
        lines.append("    no recipe: " + ", ".join(named))
    for entry in sorted(by_state.get(STATE_NO_EXECUTABLE, []), key=app_name_key):
        lines.append("    no executable: {} ({})".format(entry["app"], entry["recipe_note"]))
    for entry in sorted(by_state.get(STATE_SUITE_COMPONENT, []), key=app_name_key):
        lines.append("    suite component: {} ({})".format(entry["app"], entry["recipe_note"]))
    return lines


def still_used(entry: MapEntry) -> bool:
    """Anything not *positively* known to be unused stays in the ordinary recipe pipeline."""
    return entry["usage"] != app_usage.VERDICT_UNUSED


def holds_own_code(entry: MapEntry) -> bool:
    """Whether the bundle has an executable of its own, the claim the removal reason makes.

    "Unpatched code to remove" is true of an unused app and false of an unused web app or URL
    stub, whose usage verdict is just as measured: there is no code in it to be unpatched, and a
    row may only claim what was measured. It stays confirmed under `no_executable` instead. A
    browser's web-app shim is excluded too: its executable is the browser's loader, and removing
    it is the browser's business, so it is reported nowhere (`STATE_BROWSER_WEB_APP`).
    resolutions.removal_candidates splits the map the same way, by the same states.
    """
    return entry["state"] not in NEVER_REMOVED_STATES


def app_name_key(entry: MapEntry) -> str:
    """Case-insensitive sort so `balenaEtcher` files with the b's, not after the Z's."""
    return entry["app"].lower()


def describe_no_install(entries: List[MapEntry]) -> List[str]:
    """A table, because the owner column is the actionable part and needs to line up.

    The `.download` owner is who to ask. An app with recipes but no `.install` almost always has
    a `.download` and a `.pkg` in one repo, and the missing piece is a thin `.install` on top of
    them - so the repo that already has the pair is where it would be authored.
    """
    if not entries:
        return []
    app_width = max(len(entry["app"]) for entry in entries)
    owner_width = max(len(entry["download_repo"] or "-") for entry in entries)
    lines = [
        "    {}  {}  {}".format(
            "APP".ljust(app_width), ".download owner".ljust(owner_width), "TYPES UPSTREAM"
        )
    ]
    for entry in sorted(entries, key=app_name_key):
        lines.append(
            "    {}  {}  {}{}".format(
                entry["app"].ljust(app_width),
                (entry["download_repo"] or "-").ljust(owner_width),
                ",".join(entry["available_types"][:6]) or "no types",
                describe_usage(entry),
            )
        )
        # Why an app with an `.install` upstream is in this table: deprecated, or it copies a
        # different bundle. Without the line the row reads as "no `.install` exists".
        if entry["recipe_note"]:
            lines.append("      {}".format(entry["recipe_note"]))
    return lines


def describe_target(entry: MapEntry) -> str:
    """The marker for a recipe whose install target was not read, so it never reads as checked."""
    if entry.get("install_target") == recipe_index.INSTALL_TARGET_UNVERIFIED:
        return " [install target not checked]"
    return ""


def describe_usage(entry: MapEntry) -> str:
    """The marker appended wherever an app is named, so the reclassification is never silent."""
    if entry["usage"] == app_usage.VERDICT_UNUSED:
        return " [unused: {}, remove rather than manage]".format(describe_idle(entry))
    if entry["usage"] == app_usage.VERDICT_RUNNING:
        return " [running now, despite {} in the usage db]".format(describe_idle(entry))
    if entry["usage"] == app_usage.VERDICT_DEPENDED_ON:
        return " [depended on despite {}, so not for removal]".format(describe_idle(entry))
    if entry["usage"] == app_usage.VERDICT_UNKNOWN:
        return " [usage unknown]"
    return ""


def describe_idle(entry: MapEntry) -> str:
    """Shared by the inline marker and the removal list so both phrase idleness identically."""
    if entry["days_idle"] is None:
        return "never launched"
    return "{}d idle".format(entry["days_idle"])


def idle_first(entry: MapEntry) -> int:
    """Sort key: longest idle first, so the most obviously abandoned app is named at the top."""
    return -(entry["days_idle"] or 0)


def describe_running(running: List[MapEntry]) -> List[str]:
    """Apps a live process rescued from the removal list, named so the override is auditable.

    Worth printing even though nothing acts on it: these are exactly the apps a reader would
    otherwise expect to see condemned, and silence about a suppressed finding reads as a miss.
    """
    lines = ["in use by a live process, outranking a usage record that says otherwise:"]
    for entry in sorted(running, key=idle_first):
        lines.append("    {} ({} in the usage db)".format(entry["app"], describe_idle(entry)))
    return lines


def describe_depended_on(depended: List[MapEntry]) -> List[str]:
    """Apps nobody opens that something else still needs where they are."""
    lines = ["nobody opens these, but something else depends on them in place:"]
    for entry in sorted(depended, key=idle_first):
        lines.append("    {} ({} since last opened)".format(entry["app"], describe_idle(entry)))
    return lines


def describe_approaching(approaching: List[MapEntry], threshold_days: int) -> List[str]:
    """Apps still fine today that a date will condemn shortly.

    Reported, never failed on - the whole value is that it arrives *before* the verdict changes.
    A light that turns red with no notice leaves no room to act deliberately; an app named here
    can still be opened, or removed on purpose, while doing either is a choice.
    """
    lines = [
        "{} still in use but nearing the {}-day threshold; opening or removing one is a "
        "decision while it is still yours to make:".format(
            dtcommon.counted(len(approaching), "app"), threshold_days
        )
    ]
    for entry in sorted(approaching, key=soonest_first):
        lines.append(
            "    {} ({}d idle, fails in {}d)".format(
                entry["app"], entry["days_idle"], entry["days_until_unused"]
            )
        )
    return lines


def soonest_first(entry: MapEntry) -> int:
    """Sort key: whatever crosses the threshold first, since that is what needs deciding first."""
    remaining = entry["days_until_unused"]
    return remaining if remaining is not None else 1 << 30


def describe_removal(removal: List[MapEntry], threshold_days: int) -> List[str]:
    """Named individually with the evidence, because each uninstall is a separate human call."""
    lines = [
        "unused for over {}, so failing as code to remove rather than code to "
        "manage; opening one keeps it, and an uninstall is deliberate, so no command here "
        "does that:".format(dtcommon.counted(threshold_days, "day"))
    ]
    for entry in sorted(removal, key=idle_first):
        lines.append(
            "    {} {} ({}, state was {})".format(
                entry["app"],
                entry["installed_version"] or "(no version)",
                describe_idle(entry),
                entry["state"],
            )
        )
    return lines


def resolve_cache_dir(config: Dict[str, Any]) -> str:
    """Our preference, then autopkg's own CACHE_DIR, then autopkg's documented default."""
    configured = str(config.get("autopkg", {}).get("cache_dir", ""))
    if configured:
        expanded = os.path.expanduser(configured)
        try:
            os.makedirs(expanded, exist_ok=True)
        except OSError as make_error:
            dtcommon.log("autopkg: cannot use private cache {}: {}".format(expanded, make_error))
            return os.path.expanduser(AUTOPKG_CACHE_DIR_DEFAULT)
        return expanded
    autopkg_preferences = dtcommon.read_user_domain(AUTOPKG_PREFERENCES_DOMAIN, ("CACHE_DIR",))
    from_autopkg = str(autopkg_preferences.get("CACHE_DIR", ""))
    if from_autopkg:
        return os.path.expanduser(from_autopkg)
    return os.path.expanduser(AUTOPKG_CACHE_DIR_DEFAULT)


def cache_is_warm(identifier: str, cache_dir: str) -> bool:
    """Whether autopkg already has a download for this recipe.

    This is what makes `--check` trustworthy. The flag reports "something changed since the last
    check", so the very first check of a recipe always downloads and always looks like an
    update. Knowing the cache was cold beforehand lets that be reported as a baseline being
    established rather than as evidence the installed copy is stale.
    """
    if not identifier:
        return False
    downloads = os.path.join(cache_dir, identifier, "downloads")
    try:
        return any(not name.startswith(".") for name in os.listdir(downloads))
    except OSError:
        return False


def run_checks(
    trusted: List[MapEntry],
    config: Dict[str, Any],
    retry_policy: Dict[str, Any],
    gate: Optional[github_budget.Gate] = None,
    github_labels: Optional[Set[str]] = None,
) -> Tuple[
    List[Tuple[str, str, str]],
    Dict[str, CheckFigures],
    Dict[str, float],
    Dict[str, check_costs.CheckCost],
]:
    """Fan out `autopkg run --check` across the trusted set; the slowest recipe sets the floor.

    Returns the outcomes, each recipe's figures, each recipe's own seconds by label, and each
    recipe's `check_costs` record by label. A check that raised has no seconds: its time was not
    measured, and 0.0 would rank it fastest. Its cost record stays `new_cost()`, unknown.

    The worker count is `max_parallel_checks`, which Essentials fixes at 6; the daemon's one-run
    `--max-parallel-checks` replaces it in the process's config to compare worker counts (T25).

    The default worker count is deliberately at least as large as a typical ready set, because
    the makespan here is dominated by one long recipe rather than by throughput: measured over
    seven runs, SuspiciousPackage finished last every single time at roughly 21-25s while the
    other five were done inside 11s. With fewer workers than recipes that long pole also starts
    late, paying its queue wait on top of its own cost. Each worker spawns a full autopkg process
    that may download, so this is bounded rather than unbounded.

    A check in `github_labels` reads `gate` as its worker starts it, so the first refusal any
    check meets settles every GitHub-backed check still queued as `rate-limited` unasked.
    """
    autopkg_config = config.get("autopkg", {})
    max_parallel = int(autopkg_config.get("max_parallel_checks", 6))
    override_dirs = [os.path.expanduser(item) for item in autopkg_config.get("override_dirs", [])]
    # Empty, never ".": an empty support directory is how its writers spell "no cache and no
    # progress", and "." wrote both into whatever directory the process ran from.
    support_dir = os.path.dirname(os.path.expanduser(str(config.get("status_path", ""))))
    results: List[Tuple[str, str, str]] = []
    figures_by_label: Dict[str, CheckFigures] = {}
    seconds_by_label: Dict[str, float] = {}
    # A dict comprehension: one unknown cost record per check, filled in by its worker.
    cost_by_label: Dict[str, check_costs.CheckCost] = {
        entry["override_identifier"] or entry["recipe"]: check_costs.new_cost() for entry in trusted
    }
    worker_count = max(1, min(max_parallel, len(trusted)))
    autopkg = dependencies.resolve_path("autopkg", config)
    cache_dir = resolve_cache_dir(config)
    # Where the operator's own runs leave receipts, read once rather than once per worker.
    operator_cache = resolutions.operator_autopkg_cache() if trusted else ""
    # One gate for the pass, so mounts are serialized and a stall stops the rest; None mounts
    # nothing, which is the default.
    mount_gate = (
        mounted_dmg.new_gate()
        if dtconfig.setting(config, "autopkg", "mount_disk_images_for_versions")
        else None
    )
    # One memo for the pass, saved once every worker is done and before the prune reads the cache.
    memo = version_memo.open_memo(support_dir, version_memo.mode_of(config)) if trusted else None

    def timed_check(entry: MapEntry) -> Tuple[str, str, CheckFigures, float]:
        """Timed inside the worker, so this is the recipe's own cost, not its queue wait."""
        started = dtcommon.stage_mark()
        label = entry["override_identifier"] or entry["recipe"]
        closed = github_budget.closed_note(gate) if label in (github_labels or set()) else ""
        if closed:
            cost_by_label[label] = check_costs.not_run()
            return "rate-limited", closed, no_figures(""), 0.0
        verdict, note, figures = check_one_recipe(
            entry,
            autopkg,
            override_dirs,
            retry_policy,
            cache_dir,
            operator_cache,
            mount_gate,
            memo,
            cost_by_label[label],
        )
        if verdict == "rate-limited":
            github_budget.note_refusal(gate, note)
        return verdict, note, figures, dtcommon.stage_mark() - started

    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
        futures = {pool.submit(timed_check, entry): entry for entry in trusted}
        completed = 0
        for future in concurrent.futures.as_completed(futures):
            completed += 1
            entry = futures[future]
            label = entry["override_identifier"] or entry["recipe"]
            took = ""
            try:
                verdict, note, figures, seconds = future.result()
                seconds_by_label[label] = seconds
                took = " in {:.1f}s".format(seconds)
            except Exception as check_error:  # noqa: BLE001 - one bad recipe cannot sink all
                verdict = "error"
                note = "{}: {}".format(type(check_error).__name__, check_error)
                figures = no_figures("")
            # The per-recipe figure is what identifies a long pole. The stage total cannot: once
            # these overlap it reports a wall-clock span, so a single slow recipe and six evenly
            # slow ones produce the same number. A check that raised states no time. Then what it
            # downloaded and how long it waited for the mount lock, unknown said as unknown.
            dtcommon.log(
                "autopkg: check {}/{} {} -> {}{}; {}".format(
                    completed,
                    len(trusted),
                    label,
                    verdict,
                    took,
                    check_costs.describe(cost_by_label[label]),
                )
            )
            results.append((label, verdict, note))
            figures_by_label[label] = figures
            # Same counter the log line uses, so the menu and the log can never disagree about
            # how far along this stage is.
            progress.publish(support_dir, LIGHT_KEY, RECIPE_STAGE, completed, len(trusted))
    version_memo.save(memo)
    return sorted(results), figures_by_label, seconds_by_label, cost_by_label


def check_one_recipe(
    entry: MapEntry,
    autopkg: str,
    override_dirs: List[str],
    retry_policy: Dict[str, Any],
    cache_dir: str,
    operator_cache: str = "",
    mount_gate: Optional[Dict[str, Any]] = None,
    memo: Optional[version_memo.Memo] = None,
    cost: Optional[check_costs.CheckCost] = None,
) -> Tuple[str, str, CheckFigures]:
    """The installed bundle against the version this run's recipe offered, download or none.

    A download alone says only that upstream changed since downtimer's private cache last had
    it, and the cache keeps that copy: so `current` and `update-available` are decided by the
    offered version on every run, including one that downloads nothing. Where no version could
    be read, a download into a warm cache is `update-unconfirmed`, one into a cold cache is
    `seeded`, and no download is `unchanged`: none of the three is a claim about the bundle.
    `operator_cache` is autopkg's own cache, where a full run of the override may have read the
    version of the same download; "" asks it nothing. `mount_gate` is the pass's
    `mounted_dmg.new_gate()` when `AutopkgMountDiskImagesForVersions` is on; None mounts nothing.
    `memo` is the pass's `version_memo`, None for none. `cost` is this check's `check_costs`
    record, filled in from the report and the mount lock; None records nothing, and a check that
    ends before its report is read leaves it unknown.
    """
    target = entry["override_identifier"] or entry["recipe"]
    was_warm = cache_is_warm(entry["override_identifier"], cache_dir)
    needed_dirs = override_dirs_for(entry, override_dirs)
    started = time.time()

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        return run_one_check(target, autopkg, needed_dirs, cache_dir)

    # A refusal is not retried: GitHub's window is an hour, and the two sets of retries spent
    # three to four minutes per refused recipe asking again inside it.
    report, error = dtcommon.retry_with_backoff(
        "autopkg-" + target, attempt, retry_policy, stop_on=refused_by_github
    )
    if error and refused_by_github(error):
        return "rate-limited", error, no_figures("")
    if error or report is None:
        return "error", str(error), no_figures("")
    check_costs.note_report(cost, report)

    summary = report.get("summary_results") or {}
    downloaded = [key for key in summary if key in DOWNLOAD_SUMMARY_KEYS]
    bundle_path = str(entry.get("path", ""))
    installed_short, installed_build = (
        self_updaters.installed_versions(bundle_path) if bundle_path else ("", "")
    )
    installed = installed_short or str(entry.get("installed_version", ""))
    figures, unread = read_offer(
        this_runs_receipt(cache_dir, target, started),
        str(entry.get("bundle_id", "")),
        target=target,
        operator_cache=operator_cache,
        mount_gate=mount_gate,
        memo=memo,
        cost=cost,
    )
    figures["installed_build"] = installed_build
    currency = recipe_feeds.offer_currency(dict(figures, installed_version=installed))
    offered = recipe_feeds.figure(figures["offered_version"], figures["offered_build"])
    # The source as the note names it, and when the memo answered, the date the file was read.
    named_source = figures["offered_source"] + (
        ", remembered from {}".format(figures["offered_memo_utc"])
        if figures["offered_memo_utc"]
        else ""
    )
    if currency == cli_tools.CURRENCY_BEHIND:
        return (
            "update-available",
            "installed {}; the recipe offers {} ({})".format(installed, offered, named_source),
            figures,
        )
    if currency == cli_tools.CURRENCY_CURRENT:
        return (
            "current",
            "the recipe offers {} ({})".format(offered, named_source),
            figures,
        )
    if not unread:
        unread = "installed {} and offered {} do not compare".format(installed or "?", offered)
    if not downloaded:
        return (
            "unchanged",
            "nothing new upstream since the cached download; installed {} not compared, "
            "because {}".format(installed or "?", unread),
            figures,
        )
    described = describe_download(summary, downloaded)
    if was_warm:
        return (
            "update-unconfirmed",
            "downloaded {}; installed {} not compared, because {}".format(
                described, installed or "?", unread
            ),
            figures,
        )
    return (
        "seeded",
        "first check; baseline cached ({}), verdict next run".format(described),
        figures,
    )


# An app's own updater is compared against its stable channel, and GitHubReleasesInfoProvider's
# defaults reach past it twice. It includes prereleases for any non-empty `include_prereleases`, so
# a recipe that spells "off" as the string "false" (VirtualBuddy, Tart, Bruno, YubicoAuthenticator
# among the local checkouts) reported VirtualBuddy 2.3-b2; only an empty value is off. And it takes
# the release posted last, so VirtualBuddy's "Version 2.1 (326)", posted after 2.2.1, was next;
# `latest_only` asks GitHub for the release it marks Latest instead, which answered 2.2.1. A recipe
# that sets either argument itself still wins, since a step's Arguments override `-k`.
STABLE_CHANNEL_INPUTS = ("INCLUDE_PRERELEASES=", "latest_only=1")


def download_recipe_offer(
    entry: Mapping[str, Any],
    autopkg: str,
    cache_dir: str,
    index: Dict[str, Any],
    repo_root: str,
    core: Set[str],
    retry_policy: Dict[str, Any],
    memo: Optional[version_memo.Memo] = None,
    gate: Optional[github_budget.Gate] = None,
    downloads: Optional[download_gate.Gate] = None,
) -> Dict[str, Any]:
    """{"version", "build", "source"} the app's `.download` recipe offers, or {"error": why}.

    For an app with no `.install` whose own updater declares no readable feed: the download
    recipe usually learns the release before it fetches anything (an info provider ahead of
    EndOfCheckPhase), so its `--check` answers what the feed would have. No override vouches for
    the recipe, so it runs only when it and every parent use autopkg's own processors
    (`recipe_index.core_only_chain`), and only as `--check` into downtimer's private cache, as
    every recipe check here does. Read with `read_offer`'s first two sources, which execute
    nothing; the operator's runs and a mount are not asked, because nobody ran this recipe.
    `memo` is the survey's `version_memo`, which answers for a download already read.
    A recipe whose receipts show it asks GitHub is not run while `gate` is closed; the error
    says why, and self_updaters keeps its last answer. One `downloads` skips on a low data
    connection is not run either, the same way.
    """
    identifier = str(entry.get("download_recipe", ""))
    if not identifier or not autopkg:
        return {"error": "no .download recipe" if autopkg else "autopkg is not installed"}
    refused = recipe_index.core_only_chain(identifier, index, repo_root, core)
    if refused:
        return {"error": "{} was not run: {}".format(identifier, refused)}
    closed = (
        github_budget.closed_note(gate)
        if gate is not None and github_budget.recipe_uses_github(cache_dir, identifier)
        else ""
    )
    if closed:
        return {"error": "{} was {}".format(identifier, closed)}
    last_bytes = download_gate.last_download_bytes(cache_dir, identifier)
    skipped = download_gate.skip_note(downloads, last_bytes)
    if skipped:
        download_gate.record_skip(downloads, UPDATER_OFFERS_STAGE, identifier)
        return {"error": "{} was {}".format(identifier, skipped)}
    started = time.time()

    def attempt() -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        return run_one_check(identifier, autopkg, [], cache_dir, STABLE_CHANNEL_INPUTS)

    report, error = dtcommon.retry_with_backoff(
        "autopkg-" + identifier, attempt, retry_policy, stop_on=refused_by_github
    )
    if error and refused_by_github(error):
        github_budget.note_refusal(gate, error)
    if error or report is None:
        return {"error": "{}'s check failed: {}".format(identifier, error or "no report")}
    figures, unread = read_offer(
        this_runs_receipt(cache_dir, identifier, started),
        str(entry.get("bundle_id", "")),
        memo=memo,
    )
    if unread:
        return {"error": "{}'s check named no version: {}".format(identifier, unread)}
    return {
        "version": figures["offered_version"],
        "build": figures["offered_build"],
        "source": figures["offered_source"],
    }


def no_figures(offered_path: str) -> CheckFigures:
    return {
        "offered_version": "",
        "offered_build": "",
        "offered_source": "",
        "offered_path": offered_path,
        "offered_etag": "",
        "offered_size": "",
        "offered_memo_utc": "",
        "installed_build": "",
    }


def this_runs_receipt(cache_dir: str, target: str, started: float) -> str:
    """The newest receipt autopkg wrote for `target` since `started`, or "" for none.

    autopkg writes one per run, `--check` and failures included, to
    `<CACHE_DIR>/<identifier>/receipts/<recipe>-receipt-<local time>.plist`. Chosen by mtime
    rather than by name, because the name's local time repeats an hour when the clock falls
    back. A target's checks never overlap, so the newest since the run began is this run's.
    """
    receipts = os.path.join(cache_dir, target, "receipts")
    newest, newest_mtime = "", started - 1
    try:
        names = os.listdir(receipts)
    except OSError:
        return ""
    for name in names:
        if not name.endswith(".plist"):
            continue
        try:
            mtime = os.path.getmtime(os.path.join(receipts, name))
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = os.path.join(receipts, name), mtime
    return newest


def read_offer(
    receipt_path: str,
    bundle_id: str,
    target: str = "",
    operator_cache: str = "",
    mount_gate: Optional[Dict[str, Any]] = None,
    memo: Optional[version_memo.Memo] = None,
    cost: Optional[check_costs.CheckCost] = None,
) -> Tuple[CheckFigures, str]:
    """(what the recipe offered, why no version was established, "" when one was).

    Four sources, and nothing executed to read any of them. First the download's own metadata,
    matched by the installed copy's identifier: the bundle inside a zip, or the bundle a flat
    package's Distribution or PackageInfo states (`download_versions`). Second the `version` a
    processor before EndOfCheckPhase output, which is the `%version%` the recipe goes on to use.
    A disk image is read by neither, so third the `version` the operator's own full run of
    `target` in `operator_cache` output after downloading the file the server identified as this
    one. With no `operator_cache` the third is not asked. Fourth, only with a `mount_gate` and
    only for a `.dmg`, the bundle inside the image, attached read-only (`mounted_dmg`).

    `memo` is the stage's `version_memo`, None for none. In live mode an entry for this exact
    download answers in place of the first or fourth source, in that source's position, and the
    file is neither opened nor mounted; `offered_memo_utc` is then the date it was read. `cost` is
    the recipe check's `check_costs` record, handed to the mount for its lock and mount seconds.
    """
    stated, download, receipt_unread = download_versions.offer_in_receipt(receipt_path)
    if receipt_unread:
        return no_figures(""), receipt_unread
    figures = no_figures(download)
    etag, size = download_versions.download_identity(receipt_path)
    figures["offered_etag"], figures["offered_size"] = etag, size
    key, remembered = version_memo.consult(memo, receipt_path, "bundle:" + bundle_id)
    if key and remembered.get("reader") == version_memo.READER_DOWNLOAD:
        version_memo.used(key, remembered)
        return from_memo(figures, remembered), ""
    # A mounted answer stands in for the mount only, so the sources ahead of it still go first,
    # and with mounting off it answers nothing. The file is not opened either way: under this
    # identity it was already read once and only a mount answered.
    mounted = remembered if key and remembered.get("reader") == version_memo.READER_MOUNT else {}
    if mounted:
        short = build = source = ""
        download_note = "{} is a disk image, which cannot be read without mounting it".format(
            os.path.basename(download)
        )
    else:
        short, build, source, download_note = download_versions.version_in_download(
            download, bundle_id=bundle_id
        )
        version_memo.settle(
            memo,
            key,
            version_memo.READER_DOWNLOAD,
            (short, build, recipe_feeds.OFFER_FROM_DOWNLOAD),
            download_note,
        )
    if source:
        figures["offered_version"], figures["offered_build"] = short, build
        figures["offered_source"] = recipe_feeds.OFFER_FROM_DOWNLOAD
        return figures, ""
    if stated:
        figures["offered_version"] = stated
        figures["offered_source"] = recipe_feeds.OFFER_FROM_RECIPE
        return figures, ""
    unread = "no recipe step output a version, and " + (
        download_note or "{} is not a zip or a package".format(os.path.basename(download))
    )
    if operator_cache:
        from_run, run_note = download_versions.version_from_operator_run(
            operator_cache, target, etag, size
        )
        if from_run:
            figures["offered_version"] = from_run
            figures["offered_source"] = recipe_feeds.OFFER_FROM_OPERATOR_RUN
            return figures, ""
        unread = "{}; {}".format(unread, run_note)
    if mount_gate is None or not download.lower().endswith(".dmg"):
        return figures, unread
    if key and mounted:
        version_memo.used(key, mounted)
        return from_memo(figures, mounted), ""
    short, build, mount_note = mounted_dmg.version_in_mounted_image(
        download, bundle_id, mount_gate, cost=cost
    )
    version_memo.settle(
        memo,
        key,
        version_memo.READER_MOUNT,
        (short, build, recipe_feeds.OFFER_FROM_MOUNTED_DMG),
        mount_note,
    )
    if short or build:
        figures["offered_version"], figures["offered_build"] = short, build
        figures["offered_source"] = recipe_feeds.OFFER_FROM_MOUNTED_DMG
        return figures, ""
    return figures, "{}; {}".format(unread, mount_note)


def from_memo(figures: CheckFigures, remembered: Dict[str, str]) -> CheckFigures:
    """`figures` with the memo's answer: the source it was first read from, and when."""
    figures["offered_version"] = remembered["version"]
    figures["offered_build"] = remembered["build"]
    figures["offered_source"] = remembered["source"]
    figures["offered_memo_utc"] = remembered["read_utc"]
    return figures


def refused_by_github(error: str) -> bool:
    """Whether a check's error is GitHub's rate limit, which only waiting or a token lifts."""
    return bool(cli_tools.github_refusal(error))


def override_dirs_for(entry: MapEntry, configured: List[str]) -> List[str]:
    """Only the directory that actually contains this target's override, or none at all.

    autopkg consults its O(1) recipe map only when the caller's override dirs match the
    preference baseline in normalized order — `_dirs_equal_prefs` in the `autopkg` binary, which
    guards it because a caller that adds or reorders dirs invalidates the winner the map baked
    in. Fail that test and autopkg scans every override dir and every configured repo on disk
    instead, recursively for each parent in the chain.

    That is not a small difference. Passing this machine's two configured override dirs took one
    `--check` from 7.5s to 19.9s, six times per pass, for a second directory that contained none of
    the targets being checked. Since the recipe map already records where each override lives,
    the invocation can name exactly the one directory it needs. An entry with no override is a
    plain repo recipe, so it names none and autopkg uses its own preferences.

    `configured` is still the fallback for an entry whose override path was never recorded, where
    guessing wrong would mean not finding the recipe at all - slow beats absent.
    """
    override_path = str(entry.get("override_path", ""))
    if override_path:
        return [os.path.dirname(override_path)]
    if entry["override_identifier"]:
        return configured
    return []


def run_one_check(
    target: str,
    autopkg: str,
    override_dirs: List[str],
    cache_dir: str,
    inputs: Sequence[str] = (),
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """--check is hard-coded: an `.install` recipe would otherwise install software.

    CACHE_DIR is passed per-invocation rather than set as a preference, so this never writes to
    the operator's own autopkg cache. `-k` seeds the recipe environment and autopkg reads
    CACHE_DIR from there, which was verified by watching a download land in the supplied
    directory while the default cache stayed untouched.
    """
    report_handle, report_path = tempfile.mkstemp(prefix="downtimer-report-", suffix=".plist")
    os.close(report_handle)
    # Held for the stop handler, which ends the process without running the `finally` below.
    child_usage.hold_temporary(report_path)
    argv = [autopkg, "run", "-q", "--check", target, "--report-plist=" + report_path]
    if cache_dir:
        argv.extend(["-k", "CACHE_DIR=" + cache_dir])
    for assignment in inputs:
        argv.extend(["-k", assignment])
    for override_dir in override_dirs:
        argv.append("--override-dir=" + override_dir)
    try:
        code, stdout, stderr = dtcommon.run(argv, timeout=CHECK_TIMEOUT)
        report, unreadable = load_report(report_path)
        # The installer bytes this check downloaded, 0 for "not modified" (transfer_bytes).
        footprint.note_transfer(
            "autopkg", None if unreadable else transfer_bytes.report_download_bytes(report)
        )
        failures = report.get("failures") or []
        if failures:
            first = failures[0] if isinstance(failures[0], dict) else {}
            return None, clip_failure(str(first.get("message", failures[0])))
        if code != 0:
            return None, clip_failure(stderr.strip() or stdout.strip())
        # A report with no download in it is how `current` is spelled, so a report that could
        # not be read would otherwise reach the same verdict: a clean exit that never wrote one
        # leaves mkstemp's empty file, and that verified nothing.
        if unreadable:
            return None, "autopkg exited 0 but its report was unreadable: " + unreadable[:100]
        return report, None
    finally:
        child_usage.release_temporary(report_path)
        if os.path.exists(report_path):
            os.unlink(report_path)


def clip_failure(message: str) -> str:
    """autopkg's failure, clipped for the log - or, when GitHub refused, the line saying so.

    Classified before clipping, because the override identifier leads autopkg's line and a long
    one would push `status code 403` past the clip, turning a refusal back into an error; curl's
    untrusted-chain line sits below a progress meter, further down still. A dmg failure's
    `hdiutil: … failed` line follows the dmg path and hdiutil's deprecation warning, past the clip.
    """
    message = HDIUTIL_DEPRECATION.sub("", message)
    hdiutil_failure = HDIUTIL_FAILURE.search(message)
    hdiutil_reason = hdiutil_failure.group(0) if hdiutil_failure else ""
    return (
        cli_tools.github_refusal(message)
        or download_versions.untrusted_chain(message)
        or hdiutil_reason
        or message[:FAILURE_CLIP]
    )


def load_report(report_path: str) -> Tuple[Dict[str, Any], str]:
    """(the report, "") or ({}, why it could not be read), because empty and unread differ."""
    try:
        with open(report_path, "rb") as report:
            loaded = plistlib.load(report)
    except dtcommon.PLIST_READ_ERRORS as report_error:
        return {}, "{}: {}".format(type(report_error).__name__, report_error)
    if not isinstance(loaded, dict):
        return {}, "its root is a {}, not a dict".format(type(loaded).__name__)
    return loaded, ""


def describe_download(summary: Dict[str, Any], downloaded_keys: Sequence[str]) -> str:
    """Pull the version/path autopkg reported so the menu beats 'something changed'."""
    notes: List[str] = []
    for key in downloaded_keys:
        block = summary.get(key)
        if not isinstance(block, dict):
            continue
        rows = block.get("data_rows")
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict):
                    notes.append(
                        row.get("version")
                        or row.get("download_path")
                        or json.dumps(row, default=str)
                    )
    return "; ".join(notes)[:200] if notes else "new download detected"


def prune_private_cache(config: Dict[str, Any], support_dir: str) -> List[str]:
    """`cache_prune` after this pass's checks, under the run lock this light holds."""
    return cache_prune.prune_after_checks(
        config,
        support_dir,
        LIGHT_KEY,
        # A lambda so autopkg's preferences are read only once the lock is known held.
        lambda: (resolutions.operator_autopkg_cache(), AUTOPKG_HOME),
        # Read for downloads to clone (decision *A product is cached once*), never written.
        operator_cache=resolutions.operator_autopkg_cache,
    )
