"""Gaps that can be closed now, each with the command that closes it.

Everything here is derived from local state only: no network, and nothing that spends a
credential. Where the fix *does* need a credential or a privileged action, the entry says so
and includes the command for a human to run deliberately rather than running it itself.

Consumed by the app's Resolution window and by `resolutions.py --json`.
"""

import argparse
import contextlib
import json
import math
import os
import platform
import plistlib
import re
import shutil
import sys
import time
from typing import (
    Any,
    Callable,
    Dict,
    Generator,
    List,
    Mapping,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypedDict,
    cast,
)

import app_leftovers
import app_removal
import app_usage
import artifacts
import batch_handover
import binary_version
import build_caches
import cache_prune
import categories
import checks_apple
import checks_git
import child_usage
import cli_removal
import cli_tools
import dependencies
import download_gate
import download_versions
import dtcommon
import dtconfig
import footprint_store
import github_budget
import github_forks
import hold_rows
import jetbrains_toolbox
import munki_managed
import not_compared
import nvm_mirror
import operator_cache
import override_download
import override_munki
import override_trust
import pin_reports
import pkg_receipts
import recipe_approvals
import recipe_feeds
import recipe_index
import release_holds
import resolution_model
import rosetta
import self_updaters
import snoozes
import staged_updates
import team_managed
import toolchain_scope
from resolution_model import (  # noqa: F401  - BLOCKING_CATEGORIES is re-exported
    AUTOPKG_CACHE_DIR_DEFAULT,
    AUTOPKG_REPO_KEYS,
    BLOCKING_CATEGORIES,
    LIGHT_BY_CATEGORY,
    RECIPE_REPO_PREFIX,
    TIER_NEEDS_WORK,
    TIER_ONE_COMMAND,
    TIER_PER_ITEM,
    TIER_READ_OUTPUT,
    Resolution,
    ResolutionItem,
    Verification,
    cheapest_first,
    check_source,
    item,
    make_resolution,
    override_made_for,
    override_stem,
    read_autopkg_preferences,
    read_override_identifier,
    recount_title,
    shell_argument,
    shell_command,
)

# The git light's resolvers moved out whole; the report calls them by name and nothing else
# here reaches into them. Re-exported so `resolutions.resolve_git_repos` keeps working for the
# callers and tests that already know it - one name for a thing that has one implementation.
from resolvers_git import (  # noqa: F401
    GIT_CLASS_ORDER,
    GIT_RECORDS_FILENAME,
    RECHECK_WALK_SECONDS,
    autopkg_repo_argument,
    blocks_after_narrowing,
    claimed_paths,
    git_records_age_note,
    level_is_as_old_as_the_fetch,
    narrow_duplicate_rows,
    read_git_records,
    reference_clone_candidates,
    refiled_rows,
    repo_row_name,
    resolve_duplicate_recipe_repos,
    resolve_git_repos,
    resolve_precommit,
    resolve_precommit_cache,
    resolve_reference_clones,
    resolve_terraform,
    separate_optional,
)

AUTOPKG_PREFERENCES_DOMAIN = "com.github.autopkg"
# This file's own daemon, wherever its bundle was installed.
DAEMON_ENTRY_POINT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downtimer.py")
# The verdict as the recipe map records it. The report reads the map and never the live index;
# only a re-check of `unused-apps` asks `app_usage` again, through `rechecked_unused_apps`.
UNUSED_VERDICT = app_usage.VERDICT_UNUSED
MAC_APP_STORE_FILENAME = "mac-app-store.json"
# `open` before the URL, because the row has two audiences: the window's button parses the URL
# out of it, and a human pasting the line into a terminal needs something a shell will run. A
# bare `macappstore://` line does nothing at a prompt.
#
# `showUpdatesPage` is verified by hand on macOS 27 - it lands on the Updates list - and
# searching for it will not tell you that. The string appears nowhere in App Store.app, its
# resources, or any on-disk framework binary: `AppStoreKit` lives in the dyld shared cache, so
# whatever routes the host is not greppable. Confirming it needs the app launched, which is why
# it is written down here rather than left to the next person's `strings` run.
STORE_UPDATES_URL = "open macappstore://showUpdatesPage"
# The same two audiences, for what Software Update offers. The identifier is the CFBundleIdentifier
# of /System/Library/ExtensionKit/Extensions/SoftwareUpdateSettingsExtension.appex, and
# `x-apple.systempreferences` is the URL scheme System Settings.app registers - both read from
# disk on macOS 27.0.1. That the URL lands on the pane was not confirmed by opening it. Unquoted
# on purpose: `shlex.quote` leaves every character here alone, and the window's button reads the
# argument as a URL, which a quoted one is not.
SOFTWARE_UPDATE_URL = "open x-apple.systempreferences:com.apple.Software-Update-Settings.extension"
CLI_TOOLS_FILENAME = "cli-tools.json"
RESOLUTIONS_FILENAME = "resolutions.json"
# status.json's shape, checked when this module rewrites a light's verdict into it.
STATUS_SCHEMA = 1
# status.json's key while resolutions.json is an earlier pass's (`downtimer.publish_report`).
REPORT_NOT_REFRESHED_KEY = "report_not_refreshed"
# Which light each category belongs under, so the window groups by light without a second map.
# Prunes only entries whose directory is absent, leaving order and everything else intact.
# Written as one line so it is copy-pasteable from the Resolution window.
PRUNE_SEARCH_DIRS_COMMAND = (
    '/usr/local/bin/managed_python3 -c "import os,plistlib,subprocess as s;'
    "d=plistlib.loads(s.run(['/usr/bin/defaults','export','com.github.autopkg','-'],"
    "capture_output=True).stdout);"
    "k=[p for p in d.get('RECIPE_SEARCH_DIRS',[]) if os.path.isdir(os.path.expanduser(p))];"
    "s.run(['/usr/bin/defaults','write','com.github.autopkg','RECIPE_SEARCH_DIRS','-array']+k);"
    "print('kept',len(k))\""
)
# checks_apple formats each outdated App Store app as "  OUTDATED <name> <local> < <store>".
# That prefix is a contract between the two modules, not incidental formatting.
MAS_OUTDATED_PATTERN = re.compile(r"^\s*OUTDATED (?P<app>.+?) (?P<local>\S+) < (?P<store>\S+)\s*$")
# 2 since every removal command a row hands over reads submodules, retired git dirs, linked
# worktrees and munki's catalog first: the app refuses a schema 1 report, whose commands an
# older build composed, until the daemon writes this build's.
RESOLUTIONS_SCHEMA = 2
# The shape of the line `--outcome-json` ends stdout with. The window parses it, so a key added,
# dropped or retyped is a change on both sides at once; `test_recheck_outcome_json` pins it.
OUTCOME_SCHEMA = 1


def main(argv: List[str]) -> int:
    """`--recheck` answers for one category or item; `--json` prints the report; bare, it logs.

    The re-check's exit code is the window's whole answer - 0 cleared, 1 still open, 2 could not
    tell - so every way of failing to measure has to arrive as 2: an unreadable config, and an
    exception too. Python exits 1 on an uncaught exception, which the window renders as *Still
    open*, a claim about a row nothing looked at.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--config", default=dtconfig.DEFAULT_CONFIG_PATH, help="config JSON path")
    parser.add_argument("--status", default=None, help="the status.json whose directory to use")
    parser.add_argument("--recheck", default=None, metavar="CATEGORY", help="re-check a category")
    parser.add_argument("--path", default="", help="with --recheck, answer for this item alone")
    parser.add_argument(
        "--outcome-json",
        action="store_true",
        help="with --recheck, end stdout with one JSON object describing the outcome",
    )
    parser.add_argument("--json", action="store_true", help="print the whole report as JSON")
    parser.add_argument(
        "--verify-folder",
        action="store_true",
        help="with --recheck cli-tools --path, run the folder check for that tool's receipt first",
    )
    arguments = parser.parse_args(argv)
    loaded, config_error = dtconfig.load_config(arguments.config)
    # Honored, and put back into the config the way `downtimer.main` does: a scratch run that
    # read or wrote anything under the configured directory would be an edit of live state.
    status_path = os.path.expanduser(arguments.status or str(loaded["status_path"]))
    dtconfig.relocate_status(loaded, status_path)
    if arguments.recheck is None:
        if config_error:
            dtcommon.log("FATAL config: " + config_error)
            return 1
        report = build_report(loaded, status_path)
        if arguments.json:
            print(json.dumps(report, indent=2, sort_keys=True))
            return 0
        for row in report["resolutions"]:
            dtcommon.log("[{}] {}".format(row["category"], row["title"]))
            if row["command"]:
                dtcommon.log("    $ " + row["command"])
        return 0

    started = dtcommon.utc_now()
    if arguments.verify_folder and not config_error and arguments.path:
        # *Verify*: the check runs once and is recorded, then the re-check rebuilds the item,
        # which reads the record and shows the mark.
        passed, said = verify_folder(arguments.path, status_path)
        dtcommon.log("verify folder: {}: {}".format("passed" if passed else "not passed", said))
    if config_error:
        result = observed_result(arguments.recheck, status_path, "config: " + config_error)
    else:
        try:
            result = recheck_with_evidence(arguments.recheck, loaded, status_path, arguments.path)
        except Exception as unexpected:  # noqa: BLE001 - exit 1 would tell the window "open"
            result = observed_result(
                arguments.recheck,
                status_path,
                "{} while re-checking, so nothing was verified: {}".format(
                    type(unexpected).__name__, unexpected
                ),
            )
    dtcommon.log(
        "recheck: {}: {} ({:.1f}s)".format(
            result["outcome"], result["note"], (dtcommon.utc_now() - started).total_seconds()
        )
    )
    if arguments.outcome_json:
        # Last, and one line: everything above it is the log, which also goes to stdout.
        print(
            json.dumps(
                {
                    "schema": OUTCOME_SCHEMA,
                    "category": arguments.recheck,
                    "path": arguments.path,
                    "outcome": result["outcome"],
                    "note": result["note"],
                    "summary": result["summary"],
                    "items_cleared": result["items_cleared"],
                    "items_left": result["items_left"],
                    "open_rows": result["open_rows"],
                    "light": result["light"],
                    "light_reasons_open": result["light_reasons_open"],
                    "light_passed": result["light_passed"],
                    "checked_utc": dtcommon.utc_stamp(),
                },
                sort_keys=True,
            ),
            flush=True,
        )
    return {RECHECK_CLEARED: 0, RECHECK_OPEN: 1}.get(result["outcome"], 2)


def attach_app_removals(rows: List[Resolution], config: Dict[str, Any], status_path: str) -> None:
    """`app_removal.attach` over the app rows, munki's pkginfo read only when one exists."""
    if not any(row["category"] in app_removal.CATEGORIES for row in rows):
        return
    usage = (config.get("autopkg") or {}).get("usage") or {}
    catalog_dir = str(usage.get("munki_catalog_dir", "") or munki_managed.MUNKI_CATALOG_DIR)
    report_path = str(usage.get("munki_report_path", "") or munki_managed.MANAGED_INSTALL_REPORT)
    unread = recipe_map_munki_unread(config)
    # With ownership unread, a readable catalog's method would replace the removal withheld for
    # the unread one, and its note would never say why. The map is light 3's reading; a catalog
    # that stopped reading since is this build's (`munki_removals_read`), and withholds alike.
    munki, live_unread = (
        ({}, "") if unread else app_removal.munki_removals_read(catalog_dir, report_path)
    )
    app_removal.attach(rows, munki, os.path.dirname(status_path), unread or live_unread)


def recipe_map_munki_unread(config: Dict[str, Any]) -> str:
    """Why light 3 could not read which packages munki enforces, as the recipe map records it;
    "" when it could, or with no map configured. A map that does not read, or one written
    before the field, says unknown: an app no read catalog matched may then be one munki
    enforces under another name, and its receipt is not touched (`app_removal.attach`)."""
    map_path = os.path.expanduser(str((config.get("autopkg") or {}).get("recipe_map_path", "")))
    if not map_path:
        return ""
    payload, error = artifacts.load(map_path, RECIPE_MAP_SCHEMA)
    note = payload.get("munki_unread") if not error else None
    return note if isinstance(note, str) else munki_managed.UNREAD_CATALOG_NOTE


def verify_folder(path: str, status_path: str) -> Tuple[bool, str]:
    """`cli_removal.check_folders` for `path`, against the search path the inventory used."""
    inventory, error = artifacts.load(
        os.path.join(os.path.dirname(status_path), cli_tools.INVENTORY_FILENAME),
        cli_tools.INVENTORY_SCHEMA,
    )
    if error:
        return False, "the CLI inventory could not be read, so nothing was checked: " + error
    search_path = [str(entry) for entry in inventory.get("search_path") or []]
    return cli_removal.check_folders(path, os.path.dirname(status_path), search_path)


# Which categories can answer "is this cleared?" from live state, and how. The point of the
# distinction is that re-running a whole light is not re-checking a finding: light 3 spends minutes
# on `autopkg run --check` to answer a question the filesystem already knows.
# `checks_autopkg` owns both of these and cannot be imported here - it imports this module, so
# the dependency runs one way. `test_classification` pins these against their definitions.
RECIPE_CHECKS_SCHEMA = 2
RECIPE_MAP_SCHEMA = 2
# Every verdict `run_checks` can reach, split by what this module does with it. Declared rather
# than discovered, because the gap between them is what made a blocking light with an empty
# window: `current` built the reassurance rows, `update-available` was read by nothing at all,
# and neither module knew the other had stopped enumerating the same set.
RECIPE_VERDICTS_REPORTED = ("update-available", "update-unconfirmed", "unchanged", "error")
# Reported by the light in its own summary and deliberately not a row here: a seeded check has
# no verdict yet. `current` builds the reassurance row; `unknown` is only ever a check GitHub
# refused, and every refused check - whatever verdict it kept - reaches the window through its
# `rate_limited` flag rather than its verdict, on `resolve_recipe_checks`' row.
# `not-checked` is a check the download gate skipped with no verdict to keep, and every skipped
# check reaches the window through its `skipped` field, on `resolve_recipe_checks`' row.
RECIPE_VERDICTS_QUIET = ("current", "seeded", "unknown", "not-checked")
# What a kept figure or verdict says when GitHub refused this run's ask; one never asked says its
# own reason instead (`github_budget.carried_because`).
REFUSED_ASK = "GitHub refused this run's ask"
REFUSED_CHECK = "GitHub refused this run's check"
# Recipe-map states this module turns into rows, declared for the reason the verdicts are. The
# rest reach the window elsewhere: `ready` through recipe-checks.json, `toolbox_managed` through
# jetbrains_toolbox's own records, the confirmed states through VERIFIED_APP_STATES.
# `test_install_target` checks all four against the `STATE_` constants checks_autopkg writes.
MAP_STATES_REPORTED = ("needs_repo", "needs_override", "no_install_recipe", "no_recipe")
MAP_STATES_CHECKED_ELSEWHERE = ("ready", "toolbox_managed")
# Accounted for and deliberately no row at all, not even a confirmed one: a browser's web-app
# shim updates with its browser, so there is no resolution to hand over (rule 1). Light 3 counts
# it on its details line.
# Downtimer's own bundle is the same: its updater keeps it current, so it is never a recipe row.
MAP_STATES_UNREPORTED = ("browser_web_app", "updates_itself", "updates_off")
# Currency values a tool can have. `""` is "never compared" and belongs with the quiet set.
CURRENCY_REPORTED = (cli_tools.CURRENCY_BEHIND, cli_tools.CURRENCY_OTHER_LINE)
CURRENCY_QUIET = (
    cli_tools.CURRENCY_CURRENT,
    cli_tools.CURRENCY_UNKNOWN,
    cli_tools.CURRENCY_OS_OWNED,
    "",
)

# Re-exported so every caller keeps one name for these. `categories.py` owns the values
# because the table that uses them lives there.
RECHECK_LIVE = categories.RECHECK_LIVE
RECHECK_NARROWED = categories.RECHECK_NARROWED
RECHECK_ARTIFACT = categories.RECHECK_ARTIFACT
RECHECK_NEEDS_LIGHT = categories.RECHECK_NEEDS_LIGHT
RECHECK_ARTIFACT_AND_DISK = categories.RECHECK_ARTIFACT_AND_DISK
# Tri-state on purpose. "I could not check" must never render as "cleared" - that is the same
# mistake as reading silence as disuse, one layer up, and it would tell somebody a gap is closed
# on the strength of having not looked.
RECHECK_CLEARED = "cleared"
RECHECK_OPEN = "open"
RECHECK_UNKNOWN = "unknown"


# What each category's re-check reads and cannot re-measure: the file beside status.json, its
# schema, and the list it has to contain. A re-check whose input is missing or unreadable derives no
# rows, and no rows is how *cleared* is spelled - so a category is only re-checkable while this
# input reads cleanly, and answers *unknown* otherwise. Every category that reads an artifact is
# here, not only the disk-backed pair: `git-repos` rebuilds its rows from git-repos.json before
# narrowing them, and with that file gone it used to delete every git row and promote the light.
RECHECK_BACKING: Dict[str, Tuple[str, int, str]] = {
    "git-repos": (GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, "repos"),
    "duplicate-recipe-repos": (GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, "repos"),
    "reference-clones": (GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, "repos"),
    "cli-tools": (CLI_TOOLS_FILENAME, cli_tools.INVENTORY_SCHEMA, "tools"),
    "cli-tool-repos": (CLI_TOOLS_FILENAME, cli_tools.INVENTORY_SCHEMA, "tools"),
    "mac-app-store": (MAC_APP_STORE_FILENAME, checks_apple.STORE_RECORDS_SCHEMA, "apps"),
    jetbrains_toolbox.CATEGORY: (
        jetbrains_toolbox.RECORDS_NAME,
        jetbrains_toolbox.RECORDS_SCHEMA,
        "tools",
    ),
    pkg_receipts.CATEGORY: (pkg_receipts.RECORDS_NAME, pkg_receipts.RECORDS_SCHEMA, "packages"),
    self_updaters.CATEGORY: (self_updaters.RECORDS_NAME, self_updaters.RECORDS_SCHEMA, "apps"),
    recipe_feeds.CATEGORY: (recipe_feeds.RECORDS_NAME, recipe_feeds.RECORDS_SCHEMA, "apps"),
    staged_updates.CATEGORY: (
        staged_updates.RECORDS_NAME,
        staged_updates.RECORDS_SCHEMA,
        "updates",
    ),
    rosetta.CATEGORY: (rosetta.RECORDS_NAME, rosetta.RECORDS_SCHEMA, "installs"),
    app_leftovers.CATEGORY: (
        app_leftovers.RECORDS_NAME,
        app_leftovers.RECORDS_SCHEMA,
        "leftovers",
    ),
    # The build caches: the survey says a cache was looked at; its re-check walks it again.
    **{
        category: (build_caches.SURVEY_NAME, build_caches.SURVEY_SCHEMA, "caches")
        for category in build_caches.TOOL_BY_CATEGORY
    },
    "autopkg-updates": ("recipe-checks.json", RECIPE_CHECKS_SCHEMA, "checks"),
}
# Derived from the recipe map, which lives wherever `recipe_map_path` says rather than beside
# status.json, so it cannot be a row of the table above.
RECIPE_MAP_CATEGORIES = ("autopkg-repos", "autopkg-overrides", "autopkg-recipes", "unused-apps")
# The audit report each pin category re-reads: (setting under git.pin_reports, its default).
PIN_REPORT_SETTINGS = {
    "terraform": ("terraform_report", pin_reports.TERRAFORM_REPORT_DEFAULT),
    "pre-commit": ("precommit_report", pin_reports.PRECOMMIT_REPORT_DEFAULT),
}
# Categories one resolver derives together, where the remedy for one moves its entry into the
# other: `repo-add` turns an app that needed a repo into one that needs an override. Re-checking
# either re-derives and republishes both, because the reason they share - `apps_not_ready` -
# would otherwise close on the half that was looked at while the app still needs the override.
RECHECK_TOGETHER: Dict[str, Tuple[str, ...]] = {
    "autopkg-repos": ("autopkg-repos", "autopkg-overrides"),
    "autopkg-overrides": ("autopkg-repos", "autopkg-overrides"),
}
# Categories where the only thing measurable offline is that the app has gone. A row left
# standing says the recipe map still lists no usable recipe, which is light 3's index from its
# last run: a recipe authored upstream since is invisible until it rebuilds that, so a surviving
# row is *unknown* rather than *still open*.
ONLY_REMOVAL_IS_MEASURED = ("autopkg-recipes",)
# Categories whose item `path` is the thing the finding is about, so a path that has gone means
# the item is closed. `mac-app-store` is deliberately absent: its behind-the-store rows have a
# bundle identifier there, and `os.path.lexists` on `com.andadinosaur.Vinegar` is False, which
# would clear every row it was applied to.
PATH_IS_THE_SUBJECT = ("cli-tools",)


def rechecked_from_disk(
    category: str, config: Dict[str, Any], status_path: str, only_path: str
) -> Tuple[List[Resolution], Dict[str, str]]:
    """(rows, item path -> why it was not measured) for one artifact-plus-disk category.

    Two categories work this way and they read different things: a CLI tool's version comes
    from the binary, an App Store app's from the bundle the light checked. Both keep the
    upstream figure the light measured, because moving that is the half that needs the network.
    A store app whose bundle is on disk and will not read keeps its row at the version the light
    recorded, with the item path its row emits - the bundle identifier, or the bundle's path on
    a superseded row - marked unmeasured, so it reads as neither updated nor uninstalled.
    """
    if category == "mac-app-store":
        recorded = artifacts.rows(
            os.path.join(os.path.dirname(status_path), MAC_APP_STORE_FILENAME),
            checks_apple.STORE_RECORDS_SCHEMA,
            "apps",
        )
        # At the bundle the light checked, not whichever same-named copy app_dirs turns up.
        installed, unreadable = checks_apple.installed_versions_at_recorded_paths(recorded)
        # Under each item path a row emits for the app: its bundle identifier on a behind row,
        # its bundle path on a superseded one. A key no row emits marks nothing.
        unmeasured: Dict[str, str] = {}
        for app in recorded:
            bundle_id = str(app.get("bundle_id", ""))
            if str(app.get("app", "")) in unreadable and bundle_id not in installed:
                for key in (bundle_id, str(app.get("path", ""))):
                    if key:
                        unmeasured[key] = "bundle unreadable"
        rows = resolve_mac_app_store(status_path, installed=installed, unreadable=unreadable)
        return rows, unmeasured
    unmeasured_launchers: Dict[str, str] = {}
    rows = resolve_cli_tools(
        status_path,
        refresh_versions=True,
        refresh_path=only_path,
        unmeasured=unmeasured_launchers,
        config=config,
    )
    return rows, unmeasured_launchers


def recheck_scope(category: str) -> Tuple[str, ...]:
    """Every category a re-check of `category` re-derives and republishes, itself first."""
    return RECHECK_TOGETHER.get(category, (category,))


def backing_artifact(
    category: str, config: Dict[str, Any], status_path: str
) -> Tuple[str, int, str]:
    """(path, schema, list key) of what this category's re-check reads; schema 0 for nothing.

    The key is empty for a pin report, whose own reader knows its shape.
    """
    if category in PIN_REPORT_SETTINGS:
        # The light's own resolution, override included, so a re-check reads the report the
        # light read: an override writes under its own identifier's cache directory.
        override = pin_reports.find_audit_override(
            category, pin_reports.configured_override_dirs(config)
        )
        return (
            os.path.expanduser(pin_reports.report_path_for(category, config, override)),
            pin_reports.SUPPORTED_SCHEMA,
            "",
        )
    if category in RECIPE_MAP_CATEGORIES:
        configured = str(config.get("autopkg", {}).get("recipe_map_path", ""))
        return os.path.expanduser(configured), RECIPE_MAP_SCHEMA, "entries"
    if category in RECHECK_BACKING:
        filename, schema, key = RECHECK_BACKING[category]
        return os.path.join(os.path.dirname(status_path), filename), schema, key
    return "", 0, ""


def unreadable_backing(category: str, config: Dict[str, Any], status_path: str) -> str:
    """Why this category's re-check input cannot be read, or "" when it reads cleanly."""
    path, schema, key = backing_artifact(category, config, status_path)
    if not schema:
        return ""
    if not path:
        return "no path is configured for the artifact it reads"
    return unreadable_document(path, schema, key)


def unreadable_document(path: str, schema: int, key: str) -> str:
    """Why the artifact at `path` does not read with `schema` and its `key` list, or "". With no
    key it is a pin report, whose own reader knows its shape."""
    if not key:
        _, report_error = pin_reports.load_report(path)
        return "{}: {}".format(os.path.basename(path), report_error) if report_error else ""
    document, error = artifacts.load(path, schema)
    if error.startswith("no artifact"):
        return "{} is missing".format(os.path.basename(path))
    if error:
        return error
    if not isinstance(document.get(key), list):
        return "{} has no `{}` list".format(os.path.basename(path), key)
    if not all(isinstance(member, dict) for member in document[key]):
        return "{} has a `{}` member that is not an object".format(os.path.basename(path), key)
    return ""


def recheck_category(
    category: str,
    config: Dict[str, Any],
    status_path: str,
    only_path: str = "",
    refiled: Optional[Dict[str, Dict[str, Any]]] = None,
    measured: Optional[List[str]] = None,
    walked: Optional[List[operator_cache.Survey]] = None,
    walk_budget: Optional[checks_git.WalkBudget] = None,
) -> Tuple[List[Resolution], str, bool]:
    """Re-derive one category from live state.

    `walked` receives an autopkg-cache re-check's walk, for `publish_recheck` to publish under
    the lock with the rows, and only when it publishes them.

    `walk_budget` is what every attempt of one reference-clones Re-check may spend walking
    submodules together; see `recheck_with_evidence`.

    `refiled` receives the fresh record of each repo a git-repos re-check filed in another
    class, for `publish_recheck` to record; see `narrow_git_rows_measured`.

    `measured` receives the sentences a person reads about what this re-check looked at - the
    cache's new size, that a report was re-read rather than measured again - for the outcome
    line's `summary`. The returned note stays the log's.

    Returns (rows still open, human-readable note, whether anything was actually verified). The
    third value is what keeps "I could not look" from rendering as "it is fixed": an empty row
    list means cleared, and a check whose evidence was missing has an empty row list too. So
    every way of not looking - an unknown category, one that needs its light, an input that
    will not read, a remote that would not answer - returns False here, and nothing downstream
    publishes on it.

    Rows come back for every category in `recheck_scope`, so a caller merging a category-wide
    answer can republish the companions it re-derived alongside.

    This exists because "reload" and "re-check" are different questions and the window only ever
    answered the first. Reading resolutions.json again tells you what the daemon last thought;
    it cannot tell you whether the thing you just fixed is fixed.

    Re-running the light that produced a row is the obvious alternative and a bad one. Light 3
    spends minutes shelling out to `autopkg run --check` per override, to answer a question that
    for most of these categories is a `stat`: an override either exists on disk now or it does
    not. So each category declares how far it can be verified without one, and says so.
    """
    if category not in RECHECK_KINDS:
        return [], "{} is not a category this daemon knows".format(category), False
    owner = LIGHT_BY_CATEGORY.get(category, "")
    if owner in dtconfig.lights_off(config):
        # `build_report` publishes no rows of a light switched off, so the empty list a re-check
        # would derive from them reads as cleared while nothing was looked at.
        return (
            [],
            "{}: the {} light is off (GitLightEnabled is not true), so nothing was verified".format(
                category, owner
            ),
            False,
        )
    kind = RECHECK_KINDS[category]
    if kind == RECHECK_NEEDS_LIGHT:
        return (
            [],
            "{} cannot be re-checked offline; it needs a full light run".format(category),
            False,
        )
    unreadable = unreadable_backing(category, config, status_path)
    if unreadable:
        # The half this re-check cannot re-measure is unreadable, so nothing here can say the
        # row is closed. An empty result would be read as *cleared*, which is the one answer a
        # check that could not look may never give.
        return [], "{}: {}, so nothing was verified".format(category, unreadable), False
    if kind == RECHECK_ARTIFACT and not toolchain_scope.any_opted_in(config):
        # `build_report` derives no pin rows at all with no repo ticked, so the empty list below
        # would read as cleared when nothing was looked at.
        return (
            [],
            (
                "{}: no repo is ticked in the Tools column ({}), so nothing was verified".format(
                    category, toolchain_scope.PREFERENCE_KEY
                )
            ),
            False,
        )

    scope = recheck_scope(category)
    # Paths a disk re-read could not measure, kept on their rows rather than cleared.
    disk_unmeasured: Dict[str, str] = {}
    usage_note = ""
    if category == jetbrains_toolbox.CATEGORY:
        fresh, disk_unmeasured, not_looked = jetbrains_toolbox.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
    elif category == pkg_receipts.CATEGORY:
        fresh, disk_unmeasured, not_looked = pkg_receipts.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
    elif category == self_updaters.CATEGORY:
        fresh, disk_unmeasured, not_looked = self_updaters.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
    elif category == recipe_feeds.CATEGORY:
        fresh, disk_unmeasured, not_looked = recipe_feeds.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
    elif category == staged_updates.CATEGORY:
        fresh, staged_unmeasured, not_looked = staged_updates.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
        # Live, so the artifact+disk accounting below does not run: an older update whose bundles
        # no longer read keeps its row, and when every blocking item asked about is one of those,
        # nothing was measured and "still open" would be a claim too.
        asked = [
            str(entry.get("path", ""))
            for row in rows
            if row["blocks_light"]
            for entry in row["items"]
            if not only_path or str(entry.get("path", "")) == only_path
        ]
        if asked and all(path in staged_unmeasured for path in asked):
            return (
                [],
                "{}: {} could not be read or compared, so nothing was verified: {}".format(
                    category,
                    dtcommon.counted(len(asked), "staged update"),
                    ", ".join(
                        "{} ({})".format(path, staged_unmeasured[path]) for path in sorted(asked)
                    ),
                ),
                False,
            )
    elif category == rosetta.CATEGORY:
        fresh, rosetta_unmeasured, not_looked = rosetta.rechecked(status_path, config)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
        # Live, as staged updates are: a blocking install whose header or Rosetta preference no
        # longer reads keeps its row, and when every one asked about is such, nothing was measured.
        asked = [
            str(entry.get("path", ""))
            for row in rows
            if row["blocks_light"]
            for entry in row["items"]
            if not only_path or str(entry.get("path", "")) == only_path
        ]
        if asked and all(path in rosetta_unmeasured for path in asked):
            return (
                [],
                "{}: {} could not be read again, so nothing was verified: {}".format(
                    category,
                    dtcommon.counted(len(asked), "install"),
                    ", ".join(
                        "{} ({})".format(path, rosetta_unmeasured[path]) for path in sorted(asked)
                    ),
                ),
                False,
            )
    elif category == app_leftovers.CATEGORY:
        fresh, leftover_unmeasured, not_looked = app_leftovers.rechecked(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
        # Live, as staged updates are: a running leftover that can no longer be looked at keeps
        # its row, and when every one asked about is such, nothing was measured.
        asked = [
            str(entry.get("path", ""))
            for row in rows
            if row["blocks_light"]
            for entry in row["items"]
            if not only_path or str(entry.get("path", "")) == only_path
        ]
        if asked and all(path in leftover_unmeasured for path in asked):
            return (
                [],
                "{}: {} could not be looked at again, so nothing was verified: {}".format(
                    category,
                    dtcommon.counted(len(asked), "leftover"),
                    ", ".join(sorted(asked)),
                ),
                False,
            )
    elif category == "autopkg-updates":
        fresh, disk_unmeasured, not_looked = rechecked_autopkg_updates(status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = [row for row in fresh if row["category"] in scope]
    elif category == operator_cache.CATEGORY:
        # Walked live, and handed back to be written with the rows, so the next report build does
        # not restore what this cleared from light 3's older walk.
        cache_survey = operator_cache_survey(config, status_path)
        not_looked = (
            operator_cache.measured(cache_survey)
            if cache_survey["threshold_bytes"]
            else "AutopkgOperatorCacheThresholdGB is 0, so the cache is not measured"
        )
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        rows = operator_cache.resolve(cache_survey)
        if walked is not None:
            walked.append(cache_survey)
        if measured is not None:
            measured.append(operator_cache.standing_sentence(cache_survey))
    elif category in build_caches.TOOL_BY_CATEGORY:
        # Walked again from the location last asked; no tool is run. Its condition is the total,
        # as autopkg-cache's, so any line re-checks the whole category.
        rows, not_looked = build_caches.recheck(category, config, status_path)
        if not_looked:
            return [], "{}: {}, so nothing was verified".format(category, not_looked), False
        if measured is not None:
            measured.append(build_caches.recheck_sentence(category, status_path))
    elif category == "unused-apps":
        rows, usage_note, not_measured = rechecked_unused_apps(config, only_path)
        if not_measured:
            return [], "{}: {}, so nothing was verified".format(category, not_measured), False
    elif kind == RECHECK_ARTIFACT_AND_DISK:
        # Built from a fresh read of what is on disk rather than from the report, so a change
        # that landed between the light's run and this click is visible.
        fresh, disk_unmeasured = rechecked_from_disk(category, config, status_path, only_path)
        rows = [row for row in fresh if row["category"] in scope]
    else:
        rows = [
            row
            for row in build_report(
                config,
                status_path,
                live_categories=[category],
                live_path=only_path,
                walk_budget=walk_budget,
            )["resolutions"]
            if row["category"] in scope
        ]
        if category == build_caches.PRECOMMIT_CATEGORY:
            # The pin rows are the report's; the hook cache's `pre-commit gc` row is the store
            # read again, so running gc and pressing Re-check This clears it before light 3 runs.
            fresh_cache, _ = build_caches.recheck(category, config, status_path)
            rows = [row for row in rows if row["title_key"] != build_caches.GC_KEY] + fresh_cache
    if kind == RECHECK_ARTIFACT:
        if measured is not None:
            measured.append(artifact_recheck_sentence(category, config))
        return (
            rows,
            "{}: re-read the audit report; re-running the auditor {}".format(
                category,
                "reads a GitHub token" if category == "pre-commit" else "needs no credential",
            ),
            True,
        )
    if only_path:
        # The window highlights one row, so a re-check launched from it must answer for that
        # row and nothing else. Filtering here rather than in the caller keeps the exit code
        # meaning the same thing: open or cleared, for whatever was actually asked about.
        rows = [
            row
            for row in rows
            if row["category"] == category
            and any(str(entry.get("path", "")) == only_path for entry in row["items"])
        ]
        for row in rows:
            row["items"] = [
                entry for entry in row["items"] if str(entry.get("path", "")) == only_path
            ]
            row["count"] = len(row["items"])
            row["title"] = recount_title(row, row["count"])
    unmeasured: Dict[str, str] = {}
    unchecked_note = ""
    parked_note = ""
    if category in PARKABLE_CATEGORIES:
        # Parked since the light ran: the same rule the light uses drops it, so a re-check after
        # unticking *Check* closes the repo's item without inspecting it, and says why. A live
        # category's resolver has already dropped them, so only the names are read here.
        if kind == RECHECK_NARROWED:
            rows, parked = drop_parked_items(rows, config)
        else:  # reference-clones, the one parkable category that re-checks live
            _, parked = reference_clone_candidates(status_path, config)
            parked = [path for path in parked if not only_path or path == only_path]
        if parked:
            parked_note = "; {} cleared because {} {}: {}".format(
                dtcommon.counted(len(parked), "repo"),
                dtcommon.plural_form(len(parked), "it is", "they are"),
                checks_git.PARKED_DETAIL,
                ", ".join(sorted(os.path.basename(path) for path in parked)),
            )
    if kind == RECHECK_NARROWED:
        if category == "duplicate-recipe-repos":
            # Its own narrowing: a duplicate leaves its row when it no longer has work, which
            # is not the question `repo_standing` asks, and nothing upstream is asked at all.
            rows, unmeasured = narrow_duplicate_rows(rows, config, status_path)
            unchecked: List[str] = []
            not_measured = "could not be read"
        else:
            # The path goes along so the one repo it names may ask its upstream with the
            # preference off; a re-check of a whole row stays under the preference, and a
            # repo in GitUpstreamSkipRepos is not asked either way.
            rows, unmeasured, unchecked = narrow_git_rows_measured(
                rows, config, status_path, only_path, refiled
            )
            not_measured = "could not be compared with their remote"
        measured_open = [
            entry
            for row in rows
            for entry in row["items"]
            if str(entry.get("path", "")) not in unmeasured
        ]
        # Cleared without asking, which is the one clearance a re-check makes about upstream
        # without a measurement, so the note names it rather than leaving it to be inferred.
        unchecked_note = (
            "; {} cleared without asking, {}: {}".format(
                dtcommon.counted(len(unchecked), "repo"),
                checks_git.UNCHECKED_DETAIL,
                ", ".join(sorted(os.path.basename(path) for path in unchecked)),
            )
            if unchecked
            else ""
        )
        if unmeasured and not measured_open:
            # Everything still listed is listed only because its upstream could not be asked.
            # It stays on screen, and the answer is unknown: "still open" would be a claim too.
            return (
                [],
                (
                    "{}: {} {}, so nothing was verified: {}{}".format(
                        category,
                        dtcommon.counted(len(unmeasured), "repo"),
                        not_measured,
                        ", ".join(
                            "{} ({})".format(os.path.basename(path), reason)
                            for path, reason in sorted(unmeasured.items())
                        ),
                        unchecked_note + parked_note,
                    )
                ),
                False,
            )
    if kind == RECHECK_ARTIFACT_AND_DISK:
        if measured is not None:
            measured.append(
                "Installed versions were read from disk again. The newest versions are the ones "
                "the light found on its last run, since checking those needs the network."
            )
        if category in PATH_IS_THE_SUBJECT:
            rows = prune_vanished_items(rows)
        # Only the unmeasured paths still on a row, so one asked about elsewhere cannot turn a
        # measured answer for this item into unknown.
        kept = {
            str(entry.get("path", ""))
            for row in rows
            for entry in row["items"]
            if str(entry.get("path", "")) in disk_unmeasured
        }
        measured_open = [
            entry
            for row in rows
            if row["blocks_light"]
            for entry in row["items"]
            if str(entry.get("path", "")) not in kept
        ]
        kept_note = ", ".join(
            "{} ({})".format(os.path.basename(path), disk_unmeasured[path]) for path in sorted(kept)
        )
        if kept and not measured_open:
            # Everything still blocking is listed only because it could not be measured - its
            # bundle would not read, or nothing recorded what to compare it with - and "still
            # open" would be a claim too. Each item's own reason is in the note.
            return (
                [],
                "{}: {} could not be read or compared, so nothing was verified: {}".format(
                    category, dtcommon.counted(len(kept), "item"), kept_note
                ),
                False,
            )
        return (
            rows,
            (
                "{}: installed versions re-read from disk; the upstream figures are the ones the "
                "light last measured, since moving those needs the network{}".format(
                    category,
                    "; kept, not read or compared: " + kept_note if kept else "",
                )
            ),
            True,
        )
    if category in ONLY_REMOVAL_IS_MEASURED and any(row["category"] == category for row in rows):
        return (
            [],
            (
                "{}: every app it lists is still installed, and whether a recipe exists for one "
                "now is light 3's question - its recipe index is from its last run".format(category)
            ),
            False,
        )
    note = "{}: re-derived from live state{}{}{}".format(
        category, unchecked_note, parked_note, usage_note
    )
    if unmeasured:
        note += "; {} kept because {} could not be asked: {}".format(
            dtcommon.counted(len(unmeasured), "repo"),
            dtcommon.plural_form(len(unmeasured), "its upstream", "their upstreams"),
            ", ".join(
                "{} ({})".format(os.path.basename(path), reason)
                for path, reason in sorted(unmeasured.items())
            ),
        )
    return rows, note, True


def artifact_recheck_sentence(category: str, config: Dict[str, Any]) -> str:
    """What a pin category's re-check did, which is re-read the audit report and nothing more.

    The row's remedy edits a lock or a hook config, and the report it is checked against changes
    only when the audit runs again, so a pin moved a minute ago still reads as behind until then.
    """
    kind = pin_reports.KIND_TERRAFORM if category == "terraform" else pin_reports.KIND_PRECOMMIT
    summary = pin_reports.summarize_for(kind, config, checks_git.pin_audit_roots(config))
    return (
        "The audit report was read again, not measured again: a pin moved since the audit last "
        "ran shows here once it runs again ({}).".format(summary["refresh_command"])
    )


# Categories whose items are checkouts the git light walks, so `GitIgnoreRepos` parks them.
PARKABLE_CATEGORIES = ("git-repos", "duplicate-recipe-repos", "reference-clones")


def drop_parked_items(
    rows: List[Resolution], config: Dict[str, Any]
) -> Tuple[List[Resolution], List[str]]:
    """(rows without parked repos, the parked paths dropped), by the light's own matcher."""
    is_parked = checks_git.parked_matcher(config.get("git", {}).get("ignore_repos", []))
    dropped: List[str] = []
    kept: List[Resolution] = []
    for row in rows:
        # A list comprehension keeping the items whose path no GitIgnoreRepos entry names.
        remaining = [
            entry
            for entry in row["items"]
            if not (str(entry.get("path", "")) and is_parked(str(entry.get("path", ""))))
        ]
        dropped.extend(
            str(entry.get("path", "")) for entry in row["items"] if entry not in remaining
        )
        if not remaining:
            continue
        if len(remaining) != len(row["items"]):
            before = [str(entry.get("name", "")) for entry in row["items"]]
            after = [str(entry.get("name", "")) for entry in remaining]
            row["items"] = remaining
            row["count"] = len(remaining)
            row["title"] = recount_title(row, len(remaining))
            # The same exact replacement `narrow_git_rows_measured` makes, done here so the list
            # it replaces next is the one the detail still lists.
            row["detail"] = row["detail"].replace(", ".join(before), ", ".join(after), 1)
        kept.append(row)
    return kept, dropped


def prune_vanished_items(rows: List[Resolution]) -> List[Resolution]:
    """Drop items whose path is gone, and rows left with none.

    `lexists`, not `exists`: a dangling symlink is still a file somebody has to remove, and
    following it would report the row cleared while the link is still on the path.

    Only for rows whose item path *is* the subject - a copy to delete, a binary to replace. A
    category whose item path names somewhere a file should arrive would read backwards through
    this, which is why it is opted into per category rather than applied to every re-check.
    """
    kept: List[Resolution] = []
    for row in rows:
        still_there = [
            entry
            for entry in row["items"]
            if not str(entry.get("path", "")) or os.path.lexists(str(entry.get("path", "")))
        ]
        if row["items"] and not still_there:
            continue
        if len(still_there) != len(row["items"]):
            row["items"] = still_there
            row["count"] = len(still_there)
            row["title"] = recount_title(row, len(still_there))
        kept.append(row)
    return kept


def rechecked_unused_apps(
    config: Dict[str, Any], only_path: str = ""
) -> Tuple[List[Resolution], str, str]:
    """The `unused-apps` row with each app's usage measured now. (rows, note, why not measured).

    The map's `usage` is light 3's verdict from its last run, and opening an app - the remedy
    the row offers for one worth keeping - changes nothing in it, so re-deriving from the map
    handed the same row back to somebody who had just done what it asked. Removal is still read
    from disk first, by `recipe_map_entries`; only apps still there are measured, and only the
    one asked about when the re-check names an item. `build_report` never does this, which is
    why a clearance from here is recorded against the map (`CLEARANCE_CATEGORIES`).
    """
    candidates = removal_candidates(recipe_map_entries(config))
    asked = [
        entry for entry in candidates if not only_path or str(entry.get("path", "")) == only_path
    ]
    measured, error = app_usage.remeasure(
        config, [(str(entry.get("bundle_id", "")), str(entry.get("path", ""))) for entry in asked]
    )
    if error:
        return [], "", error
    still_unused: List[Dict[str, Any]] = []
    described: List[str] = []
    for entry in candidates:
        path = str(entry.get("path", ""))
        # Not asked about, so the light's verdict stands; the item filter drops it after.
        if path not in measured:
            still_unused.append(entry)
            continue
        verdict, days_idle = measured[path]
        described.append("{} {}".format(entry.get("app"), verdict))
        if verdict == UNUSED_VERDICT:
            still_unused.append(dict(entry, days_idle=days_idle))
    note = "; usage measured again: " + ", ".join(described) if described else ""
    return resolve_unused_apps(still_unused), note, ""


def narrow_git_rows(
    rows: List[Resolution], config: Dict[str, Any], status_path: str = "", only_path: str = ""
) -> List[Resolution]:
    """The rows `narrow_git_rows_measured` keeps, for callers with no use for what it could not
    measure or what it cleared without asking."""
    return narrow_git_rows_measured(rows, config, status_path, only_path)[0]


def recipe_repo_unmeasured(path: str, config: Dict[str, Any], tips: Dict[str, str]) -> bool:
    """Whether this repo's verdict rests on a remote tip nobody could fetch.

    Only while the light compares against remotes at all: with the TTL at 0 it judges a recipe
    repo by its fetch age instead, and so must the re-check, or `autopkg repo-update` - which is
    what moves a fetch date - could never clear a row the light filed for that reason.
    """
    return (
        checks_git.RECIPE_REPO_MARKER in path
        and checks_git.is_checkout(path)
        and not tips.get(path, "")
        and checks_git.remote_tip_ttl_hours(config) > 0
    )


def narrow_git_rows_measured(
    rows: List[Resolution],
    config: Dict[str, Any],
    status_path: str = "",
    only_path: str = "",
    refiled: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[List[Resolution], Dict[str, str], List[str]]:
    """Re-inspect only the repos a git finding names. (rows still open, unmeasured, unchecked).

    `refiled`, when given, receives the fresh record of every repo this re-check measured into
    a different class than the light recorded, under its path. Those repos are filed in the row
    that now describes them - pushed since the light ran, a repo leaves "commits that exist
    nowhere else" for the off-default row - and the caller records them so a republish agrees.

    The second is every repo kept open only because its upstream could not be asked, mapped to
    the reason. They stay in the rows - unmeasured is not fixed - and the caller decides whether
    what was left is an answer at all. The third is every repo that left a row it was in for its
    upstream because it is now named in GitUpstreamSkipRepos, so the caller can say that
    nothing was asked rather than let the clearance read as a measurement.

    `check_git` walks every root and took 8.6s over 84 repos here. A finding naming four repos
    needs four `git` calls, so the narrow path is the one worth offering per row.

    Driven by `items`, which have a name *and* an absolute path. The rows were built from
    git-repos.json precisely so nothing would have to read the light's prose - `resolve_git_repos`
    says so in its own docstring - and narrowing must not reintroduce that. Parsing names back
    out of the sentence silently mangles the last one as soon as anything is appended after the
    list, which `git_records_age_note` does the moment the evidence stops being fresh; the
    mangled name then matches no directory, counts as fixed, and the repo disappears from a
    finding that is written straight back to disk.

    Upstream is asked under the same settings the light uses, from the same cache with the same
    TTL, so a re-check inside the window costs nothing and one outside it costs the `ls-remote`
    the light would have paid anyway. `only_path`, set when the window re-checks one repo, may
    ask that repo with `GitAskUpstream` off: one repo chosen deliberately is a different risk
    from re-checking a row of them. A repo GitUpstreamSkipRepos names is asked by
    neither. A fork's project remote is asked beside its upstream under the same rules, so a
    fork filed behind its project clears only on the project's own answer.
    """
    git_path = dependencies.resolve_path("git", config)
    named = [str(entry.get("path", "")) for row in rows for entry in row["items"]]
    # From the path this re-check was actually given, falling back to the configured one. The
    # two disagree whenever `--status` points somewhere else, and re-deriving it from the
    # config meant a run aimed at a scratch directory read the live machine's cached tips.
    support_dir = os.path.dirname(
        os.path.expanduser(status_path or str(config.get("status_path", "")))
    )
    answers = checks_git.upstream_answers(named, git_path, support_dir, config, only_path)
    # What the light recorded about each repo, which is what says whether a repo that could not
    # be asked was in its row for something only its upstream can clear. Nothing at all when
    # there is no support directory, rather than a relative read of the working directory.
    records_path = os.path.join(support_dir, GIT_RECORDS_FILENAME)
    recorded_repos = read_json_list(records_path, "repos") if support_dir else []
    # Keyed by path, the same key the items have.
    recorded = {str(repo.get("path", "")): repo for repo in recorded_repos}
    # What blocking is decided from: the records, with each repo this re-check measured replaced
    # by what it measured. A repo kept for something that is not a problem - a dirty tree back
    # inside its grace window - stops its row blocking. One kept because its upstream could not
    # be asked was not looked at, and keeps its recorded standing.
    standing = dict(recorded)
    measured: Dict[str, Dict[str, Any]] = {}
    # Path to reason, for every repo kept open only because its upstream could not be asked.
    unmeasured: Dict[str, str] = {}
    unchecked: List[str] = []
    kept: List[Resolution] = []
    for row in rows:
        # Directory names, which is what the detail lists: an item's name includes what else is
        # true of the repo after a dash, and the list never matched once it did.
        before = [os.path.basename(str(entry.get("path", ""))) for entry in row["items"]]
        still_open: List[ResolutionItem] = []
        for entry in row["items"]:
            path = str(entry.get("path", ""))
            offends, unasked_reason = repo_standing(
                path, git_path, config, answers, recorded.get(path), measured
            )
            if offends and not unasked_reason and path in measured:
                standing[path] = measured[path]
            if offends:
                still_open.append(entry)
            if offends and unasked_reason:
                unmeasured[path] = unasked_reason
            elif unasked_reason == checks_git.SKIP_UNCHECKED and path not in unchecked:
                unchecked.append(path)
        if not still_open:
            continue
        after = [os.path.basename(str(entry.get("path", ""))) for entry in still_open]
        row["items"] = still_open
        row["count"] = len(still_open)
        row["title"] = recount_title(row, len(still_open))
        # Exact replacement of the list the row was built from, rather than splitting on a
        # delimiter that also occurs in prose. Both lists are in the same sorted order because
        # `resolve_git_repos` builds the sentence and the items from one sorted sequence.
        row["detail"] = row["detail"].replace(", ".join(before), ", ".join(after), 1)
        row["blocks_light"] = blocks_after_narrowing(row, standing)
        kept.append(row)
    # A row still blocking for one repo while this re-check found another no longer blocking
    # moves the second to a row that blocks nothing, as the report builds them.
    widened = cast(List[Dict[str, Any]], kept)
    separated = separate_optional(widened, standing)
    # A dict comprehension of the repos measured this time, which `standing` holds by identity.
    remeasured = {path: record for path, record in measured.items() if standing.get(path) is record}
    filed = refiled_rows(separated, recorded, remeasured, git_records_age(support_dir))
    if refiled is not None and filed is not separated:
        refiled.update(
            {
                path: record
                for path, record in remeasured.items()
                if record.get("remediation_class")
                != recorded.get(path, {}).get("remediation_class")
            }
        )
    return cast(List[Resolution], filed), unmeasured, unchecked


def git_records_age(support_dir: str) -> str:
    """The note `resolve_git_repos` appends about how old git-repos.json is; "" when unreadable."""
    payload = read_git_records(os.path.join(support_dir, GIT_RECORDS_FILENAME))
    return git_records_age_note(payload) if payload else ""


def repo_standing(
    path: str,
    git_path: str,
    config: Dict[str, Any],
    upstream: Optional[Mapping[str, checks_git.UpstreamAnswer]] = None,
    recorded: Optional[Dict[str, Any]] = None,
    measured: Optional[Dict[str, Dict[str, Any]]] = None,
) -> Tuple[bool, str]:
    """Whether the repo at `path` is still off default, dirty, unpushed, or behind, and why not
    measured when that is the only reason it stays.

    `measured`, when given, receives the repo's fresh record under its path whenever one was
    taken, so the caller can decide blocking from it rather than from the light's.

    The second value is the unasked reason, set for a repo kept open solely because its upstream
    could not be asked. That is what lets a re-check left with nothing else answer *could not
    tell* rather than *still open*: both keep the row, and only one is a measurement. Beside
    False it is `SKIP_UNCHECKED`, for a repo that left a row it was in for its upstream because it
    is now named in GitUpstreamSkipRepos: cleared without asking, which the note says.

    Takes the path the finding recorded rather than searching roots for a basename. Searching
    was wrong twice: it consulted `FALLBACK_DEFAULTS` instead of the configured roots, so a repo
    under an operator-set `GitRoots` was never found and every one of them read as fixed; and
    two roots can contain directories of the same name, where the first match wins arbitrarily.

    Every knob comes from the same config the light reads. Hardcoding them made the two
    contradict each other on the same repo: with `GitFetchFirst` on the light fetched and this
    did not, and with `GitRecipeRepoMaxAgeDays` at 7 the light called a repo fine while a
    re-check of the very same repo called it stale against a hardcoded 2.

    A repo that is gone counts as fixed, which is the one case where absence really is an answer.

    A repo whose upstream this re-check could not ask has nothing measured against it but may
    not clear on that: it stays in a row that only its upstream can close - `recorded`, the
    light's record of it, says which - and leaves one its local state has now closed. No record
    means no way to tell, and keeps it.

    A repo in GitUpstreamSkipRepos is the exception, because it has no upstream finding: the
    operator chose not to have the question asked, so there is nothing for asking to close. Its
    local state is inspected as for any repo, and only a repo with nothing local left clears.

    A fork is unknown when either question went unanswered, and the reason given back is the
    project's when its own upstream did answer: behind the project is cleared by the project
    alone, and could not ask is unknown, never cleared.
    """
    if not path or not checks_git.is_checkout(path):
        return False, ""
    answer = (upstream or {}).get(path)
    tip = answer["sha"] if answer else ""
    unasked = answer["skip_reason"] if answer and answer["skip_reason"] else "no answer"
    declined = answer is not None and answer["skip_reason"] in checks_git.DECLINED_SKIPS
    if not declined and recipe_repo_unmeasured(path, config, {path: tip}):
        # A recipe repo's row says it is behind its remote, and the remote's tip is the only
        # thing that says so. With no cached tip and no answer from the network, that question
        # is unmeasured - and an unmeasured question may not be answered "fixed". Kept open
        # here; `recheck_category` reports a re-check left with only these as unknown.
        return True, unasked
    # Every knob the light reads, from the one place both re-checks of a repo read them.
    record = checks_git.reinspect(path, git_path, config, answer)
    if measured is not None:
        measured[path] = record
    # Classified exactly as the light classifies it, rather than tested for `problems`. A repo
    # that is merely behind has no problem on purpose - being behind is advisory for a repo
    # nothing is run from - so `bool(problems)` called every one of them fixed and deleted the
    # whole "on the default branch but behind" finding on the first re-check.
    remediation = checks_git.classify_repo(record)
    if remediation == checks_git.CLASS_UPSTREAM_DECLINED:
        # Only reached with nothing local to report: a dirty or unpushed declined repo keeps
        # its local class and falls through below. The reason goes back only when the row it
        # leaves was kept open for its upstream, since otherwise a local change is what closed it.
        unchecked = recorded is None or checks_git.holds_upstream_finding(recorded)
        return False, checks_git.SKIP_UNCHECKED if unchecked else ""
    if remediation == checks_git.CLASS_UPSTREAM_UNKNOWN:
        held = recorded is None or checks_git.holds_upstream_finding(recorded)
        if record.get("upstream_state") == checks_git.UPSTREAM_ASKED:
            # Its own upstream answered, so what went unanswered is the fork's project.
            unasked = str(record.get("project_skip_reason") or unasked)
        return held, unasked if held else ""
    if (
        remediation == checks_git.CLASS_CLEAN
        and recorded is not None
        and checks_git.fork_local_behind(recorded)
        and (
            record.get("fork_state") != github_forks.STATE_ASKED
            or record.get("fork_carried_from_utc")
        )
    ):
        # Behind the project on GitHub's count, and GitHub not answering now: clean here is
        # only the absence of that count, so the row stays and says it could not tell. A count
        # kept from an earlier compare is not GitHub answering now either.
        return True, str(record.get("fork_skip_detail") or "GitHub was not asked")
    return remediation != checks_git.CLASS_CLEAN, ""


def repo_still_offends(
    path: str,
    git_path: str,
    config: Dict[str, Any],
    upstream: Optional[Mapping[str, checks_git.UpstreamAnswer]] = None,
    recorded: Optional[Dict[str, Any]] = None,
) -> bool:
    """`repo_standing`'s verdict alone, for callers with no use for why it was not measured."""
    return repo_standing(path, git_path, config, upstream, recorded)[0]


# App states that mean "somebody has this covered", and how to say so without implying work.
# Ordered as the window shows them: what this tool verified first, then what it deferred to.
# One category each, rather than a single "who patches what" bucket. The bucket collapsed four
# answers owned by two different lights into one sidebar row, so it could not be grouped under
# the light that owns it and its count meant nothing in particular.
VERIFIED_APP_STATES = (
    (
        "apple_bundled",
        "apple-bundled",
        "{} Apple signs as system software",
        "Signed with `macOS Software Signing`, the identity Apple reserves for its own system "
        "software, so keeping them current is Apple's job rather than anything autopkg can do. "
        "That signature is the entire test - not where the app sits, and not whether it arrived "
        "with the OS. Safari also has the SIP restricted flag; Feedback Assistant does not, "
        "because a beta seed app installs outside SIP protection, and requiring the flag is what "
        "used to send it to light 3 as software nobody patches.",
        "app",
    ),
    (
        "mac_app_store",
        "mac-app-store",
        "{} the App Store delivers",
        "A store receipt inside the bundle, a store signing authority, or a Spotlight adam ID - so "
        "the store is the update channel and autopkg is not. Delivery is the claim, not currency: "
        "this row is derived from where the app came from, while light 1 separately compares "
        "versions for the ones Apple will name a version for. It does not name one for every "
        "title, which is why that comparison covers fewer apps than this row counts.",
        "app",
    ),
    (
        "munki_managed",
        "munki-managed",
        "{} munki manages",
        "Present in munki's resolved manifest on this Mac, matched by a catalog-declared path or "
        "by item name. Membership is the claim: it makes them somebody else's to patch, which is "
        "why they are out of scope here - see decision 9. Whether that somebody is keeping up is a "
        "question about the fleet rather than about this machine, and nothing here checks it.",
        "app",
    ),
    (
        "in_house",
        "in-house",
        "{} with no upstream release to compare against",
        "Either signed by a team listed as in-house, or with no Developer ID at all - adhoc or "
        "unsigned. Both mean there is no published release to check a version against, which is "
        "the useful fact. It does *not* mean somebody here built them: decision 39 covers why a "
        "signature says who published a binary and never who built it, and adhoc release "
        "downloads are the counter-example that forced it.",
        "app",
    ),
    # Filed under the recipe category rather than one of its own: this is light 3's answer to
    # "does this need a recipe", and the window already shows a bundle there when it lacks one.
    (
        "no_executable",
        "autopkg-recipes",
        "{} with no executable of their own",
        "Nothing in these bundles runs as their own code: no executable is declared or present, "
        "or the one named links to a file elsewhere on disk. A URL-scheme stub or a Safari web "
        "app cannot be behind a version, so a recipe for it would be one that should never be "
        "written - out of scope for the same reason an Apple platform binary is. Where the "
        "executable is a link, the file it reaches is what has a version, and if it is on "
        "your shell's search path it is reported under CLI tools.",
        "bundle",
    ),
    # Under the recipe category for the same reason: a recipe for this app is the wrong ask.
    (
        "suite_component",
        "autopkg-recipes",
        "{} one part of a suite the org has recipes for",
        "Each was installed by a suite's installer rather than on its own: its package receipt "
        "is one of several from one vendor installed in the same second, and the org files that "
        "suite's recipes under the vendor's name, so a recipe for the app alone should never be "
        "written. Each item names the suite and what its `.install` needs. The app's version is "
        "not compared, because the suite's recipe offers the suite's release, which is not the "
        "app's version, and nothing here reads the suite's installed version yet.",
        "app",
    ),
)
# Confirmed states whose items name the map entry's `recipe_note`, because the row's prose cannot
# say which suite each app belongs to.
NOTED_APP_STATES = ("suite_component",)


def checked_categories(config: Dict[str, Any], status_path: str) -> List[str]:
    """Categories this pass actually looked at, whether or not it found anything.

    Without this, "no findings and no confirmations" is indistinguishable from "never examined",
    and the window has to guess. It guessed wrong in the obvious direction: every dependency is
    verified on every run and all of them passed, and the column reported that as *nothing
    checked* - labeling the reassuring answer as ignorance.

    Membership means the resolver had its input. A category whose artifact is missing is honestly
    unchecked, which is why this reads the files rather than listing resolvers - and why it asks
    whether the artifact was *written* rather than whether it contains anything. A machine with no
    repositories, no third-party tools or no autopkg writes a valid artifact with an empty list,
    and reading that as "never examined" labels the same good news as ignorance one layer down.
    """
    directory = os.path.dirname(status_path)
    checked: List[str] = ["dependencies"]  # verified in-process, so always examined

    # Each category by the artifact its own resolver reads, never by a neighbor's.
    if artifact_was_written(os.path.join(directory, "git-repos.json"), "repos"):
        checked += ["git-repos", "duplicate-recipe-repos", "reference-clones"]
    if artifact_was_written(os.path.join(directory, "cli-tools.json"), "tools"):
        checked += ["cli-tools", "cli-tool-repos"]
    if artifact_was_written(os.path.join(directory, "autopkg-recipe-map.json"), "entries"):
        checked += [
            "autopkg-repos",
            "autopkg-overrides",
            "autopkg-recipes",
            "unused-apps",
            "apple-bundled",
            "munki-managed",
            "in-house",
        ]
    # Written by a run that checked at least one recipe, which is what this category reports on.
    if artifact_was_written(os.path.join(directory, "recipe-checks.json"), "checks"):
        checked += ["autopkg-checks", "autopkg-updates"]
    if artifact_was_written(os.path.join(directory, MAC_APP_STORE_FILENAME), "apps"):
        checked.append("mac-app-store")
    if jetbrains_toolbox.examined(status_path):
        checked.append(jetbrains_toolbox.CATEGORY)
    if pkg_receipts.examined(status_path):
        checked.append(pkg_receipts.CATEGORY)
    if self_updaters.examined(status_path):
        checked.append(self_updaters.CATEGORY)
    if recipe_feeds.examined(status_path):
        checked.append(recipe_feeds.CATEGORY)
    if staged_updates.examined(status_path):
        checked.append(staged_updates.CATEGORY)
    if rosetta.examined(status_path):
        checked.append(rosetta.CATEGORY)
    if app_leftovers.examined(status_path):
        checked.append(app_leftovers.CATEGORY)
    checked += build_caches.examined(status_path)
    # The managers' own categories by their survey; munki's by the recipe map, above.
    if team_managed.examined(status_path):
        checked += [
            category
            for manager, category in team_managed.CATEGORY_BY_MANAGER.items()
            if manager != team_managed.MUNKI
        ]
    # The setting as well as the file: a scan switched off writes nothing, so the list from the
    # last scan it did run is still on disk and would otherwise read as this pass's answer.
    _, _, not_scanned = read_offered_updates(status_path)
    if dtconfig.setting(config, "apple", "scan_softwareupdate") and not not_scanned:
        checked.append("apple-updates")
    # Genuinely not examined with no repo ticked - which is the one case "not checked" was
    # always the right words for. `build_report` takes either out again when every item it found
    # was hidden, since an empty category reads as clean.
    if toolchain_scope.any_opted_in(config):
        checked += ["terraform", "pre-commit"]
    return sorted(set(checked))


def build_verifications(status_path: str) -> List[Verification]:
    """What the last pass confirmed is fine, grouped the same way findings are.

    A window that only ever lists problems makes the work look endless: close six things and it
    shows the four that are left, which reads as no progress. These rows are the other half of
    the same evidence, drawn from the artifacts already published rather than from a second pass,
    so they cost nothing and cannot disagree with the findings beside them.

    Collapsed by default in the window. The point is that they are *available* for a spot check,
    not that anybody reads them every time.
    """
    directory = os.path.dirname(status_path)
    found: List[Verification] = []

    repos = read_json_list(os.path.join(directory, "git-repos.json"), "repos")
    clean = [repo for repo in repos if repo.get("remediation_class") == "clean"]
    if clean:
        found.append(
            {
                "category": "git-repos",
                "title": "{} on their default branch, clean and level".format(
                    dtcommon.counted(len(clean), "repo")
                ),
                "count": len(clean),
                "detail": (
                    "Branch, upstream and working tree all checked. Nothing to do. "
                    + level_is_as_old_as_the_fetch(clean)
                ),
                "items": [
                    item(str(repo.get("name", "")), str(repo.get("path", "")))
                    for repo in sorted(clean, key=lambda entry: str(entry.get("name", "")))
                ],
            }
        )

    tools = read_json_list(os.path.join(directory, "cli-tools.json"), "tools")
    current = [tool for tool in tools if tool.get("currency") == "current"]
    # The tools no recipe compares whose package is at the newest release, named with it: the
    # roll-up counts them as compared, so they are confirmed here rather than left unaccounted.
    through = pkg_receipts.tools_compared_through_packages(status_path)
    # A list comprehension over the tools a current package installed, each carrying its id.
    current += [
        dict(tool, compared_through=package["package_id"])
        for tool in tools
        for package in [through.get(str(tool.get("path", "")))]
        if package
        and package["currency"] == cli_tools.CURRENCY_CURRENT
        and not_compared.classify(tool, through) == not_compared.THROUGH_PACKAGE
    ]
    if current:
        found.append(
            {
                "category": "cli-tools",
                "title": "{} at the newest release".format(
                    dtcommon.counted(len(current), "command-line tool")
                ),
                "count": len(current),
                "detail": (
                    "Read from the binary and compared against what its recipe resolves, or, "
                    "for a tool with no recipe of its own, compared through the package that "
                    "installed it, which Packages lists."
                ),
                "items": [
                    # A figure GitHub's refusal left standing is dated, since it is not this
                    # run's: "newest" is only as true as the day it was fetched.
                    item(
                        "{} {}{}{}".format(
                            tool.get("name"),
                            tool.get("version"),
                            " — compared through its package, {}".format(tool["compared_through"])
                            if tool.get("compared_through")
                            else "",
                            " (upstream as fetched {}; {})".format(
                                tool.get("upstream_carried_from_utc"),
                                github_budget.carried_because(
                                    str(tool.get("upstream_refused") or ""), REFUSED_ASK
                                ),
                            )
                            if tool.get("upstream_carried_from_utc")
                            else "",
                        ),
                        str(tool.get("path", "")),
                    )
                    for tool in sorted(current, key=lambda entry: str(entry.get("name", "")))
                ],
            }
        )

    provided = [tool for tool in tools if tool.get("currency") == cli_tools.CURRENCY_OS_OWNED]
    if provided:
        found.append(
            {
                "category": "cli-tools",
                "title": "{} Apple signs as part of macOS".format(
                    dtcommon.counted(len(provided), "command-line tool")
                ),
                "count": len(provided),
                # A verification rather than a finding, and deliberately claiming nothing about
                # the version. Listed at all so a tracked tool that vanished from the findings
                # is accounted for instead of leaving somebody to wonder where it went.
                "detail": (
                    "These resolve to a platform binary on the sealed system volume. Apple "
                    "builds them, Apple patches them through softwareupdate, and no version "
                    "comparison against a public release is made here because Apple's build is "
                    "not what that release tracks."
                ),
                "items": [
                    item(
                        "{} {}".format(tool.get("name"), tool.get("version")),
                        str(tool.get("path", "")),
                    )
                    for tool in sorted(provided, key=lambda entry: str(entry.get("name", "")))
                ],
            }
        )

    # Sourced from the check itself rather than from `ready`, which only says an override
    # exists. "Confirmed current" is a claim about a version, so it has to come from a run -
    # this one: a verdict a refused check kept is on the refusal row, dated, and not here.
    checks = read_json_list(os.path.join(directory, "recipe-checks.json"), "checks")
    # The app's own feed beside each verdict: one it is behind is a finding, not a confirmation.
    feeds = recipe_feeds.by_target(status_path)
    confirmed = [
        check
        for check in checks
        if check.get("verdict") == "current"
        and not check.get("rate_limited")
        # A kept verdict is dated on its own row, however it came to be kept.
        and not check.get("carried_from_utc")
        # Behind its own feed, blocking or held by the cooldown, is not confirmed current.
        and feeds.get(str(check.get("target", "")), {}).get("state") != recipe_feeds.STATE_STALE
    ]
    entries = read_json_list(os.path.join(directory, "autopkg-recipe-map.json"), "entries")
    if confirmed:
        # "Current" is a claim about this bundle only where the recipe was read to install it.
        targets = {str(entry.get("app", "")): entry.get("install_target") for entry in entries}
        unread = sorted(
            str(check.get("app", ""))
            for check in confirmed
            if targets.get(str(check.get("app", ""))) != recipe_index.INSTALL_TARGET_VERIFIED
        )
        found.append(
            {
                "category": "autopkg-recipes",
                "title": "{} confirmed current against upstream".format(
                    dtcommon.counted(len(confirmed), "app")
                ),
                "count": len(confirmed),
                "detail": (
                    "The override ran, and the installed bundle is at least the version its "
                    "recipe offered: the release's own bundle in the download where that is a "
                    "zip, or the version the recipe read from its feed. So the installed version "
                    "is verified against that feed rather than assumed. Each item says what the "
                    "app's own update feed said, where it has one: agreeing, not "
                    "read, or not cross-checked."
                    + (
                        " Whether the recipe installs this bundle was not checked for {}: "
                        "{}.".format(len(unread), ", ".join(unread))
                        if unread
                        else ""
                    )
                ),
                "items": [
                    item(
                        "{} {}".format(check.get("app"), check.get("installed_version", "")).strip()
                        + recipe_feeds.confirmation_suffix(feeds.get(str(check.get("target", "")))),
                        "",
                    )
                    for check in sorted(confirmed, key=lambda row: str(row.get("app", "")))
                ],
            }
        )

    for state, category, title, detail, noun in VERIFIED_APP_STATES:
        matching = [entry for entry in entries if entry.get("state") == state]
        if not matching:
            continue
        found.append(
            {
                "category": category,
                "title": title.format(dtcommon.counted(len(matching), noun)),
                "count": len(matching),
                "detail": detail,
                "items": [
                    item(
                        "{} {}".format(entry.get("app"), entry.get("installed_version", "")).strip()
                        + (
                            " - {}".format(entry.get("recipe_note"))
                            if state in NOTED_APP_STATES and entry.get("recipe_note")
                            else ""
                        ),
                        str(entry.get("path", "")),
                    )
                    for entry in sorted(matching, key=lambda entry: str(entry.get("app", "")))
                ],
            }
        )
    found.extend(jetbrains_toolbox.verifications(status_path))
    found.extend(pkg_receipts.verifications(status_path))
    found.extend(self_updaters.verifications(status_path))
    return found


# The schema each artifact this module reads is written at. Stated here rather than passed at
# every call site, so a reader and its writer can be compared by reading two lines.
ARTIFACT_SCHEMAS = {
    "git-repos.json": checks_git.GIT_RECORDS_SCHEMA,
    "cli-tools.json": cli_tools.INVENTORY_SCHEMA,
    "recipe-checks.json": RECIPE_CHECKS_SCHEMA,
    "autopkg-recipe-map.json": RECIPE_MAP_SCHEMA,
    MAC_APP_STORE_FILENAME: checks_apple.STORE_RECORDS_SCHEMA,
}


def read_json_rows(path: str, key: str) -> Tuple[List[Dict[str, Any]], bool]:
    """One artifact's list under `key`, and whether there was an artifact to read.

    The schema check is the part that was missing: an artifact from a future version used to be
    read as though it were the current one, which is how a v1 recipe map would have been
    accepted after the map moved to v2. An unknown schema now yields nothing and says so in the
    log, which is the same answer a missing file gives and a great deal easier to diagnose.

    The flag is the other half of that: *nothing to report* and *nothing was written* are the
    same empty list, and `checked_categories` is the caller that has to tell them apart.
    """
    schema = ARTIFACT_SCHEMAS.get(os.path.basename(path))
    if schema is None:
        # An artifact this module does not own. Read it the old way rather than inventing a
        # version for somebody else's file.
        try:
            with open(path) as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return [], False
        rows = payload.get(key) if isinstance(payload, dict) else payload
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            return [], False
        return rows, True
    return artifacts.rows_if_written(path, schema, key)


def read_json_list(path: str, key: str) -> List[Dict[str, Any]]:
    """One artifact's list under `key`, or [] when it is absent, unreadable or a shape we do
    not know. The half of `read_json_rows` most callers want.
    """
    return read_json_rows(path, key)[0]


def artifact_was_written(path: str, key: str) -> bool:
    """Whether a resolver's input is on disk and readable, whatever it contains."""
    return read_json_rows(path, key)[1]


def override_trust_verdicts(
    config: Dict[str, Any], status_path: str
) -> Tuple[List[override_trust.Verdict], str]:
    """Every override autopkg resolves, hashed against its trust info, and the skip note.

    Through `pin_reports.configured_override_dirs`, which asks autopkg's preferences only when
    override folders are configured, so a fixture config asks the host nothing. An override of a
    product munki manages here is left out, by the munki list light 3 published (decision *An
    override of a product munki manages on this Mac asks for nothing*), and the note says so.
    """
    surveyed = override_trust.survey(pin_reports.configured_override_dirs(config))
    # Only a refused or uncompared override makes a row or marks one, so with neither there is
    # nothing to skip, and a re-check reads no artifact before it takes the state lock.
    if not override_trust.refused(surveyed) and not override_trust.unknowns(surveyed):
        return surveyed, ""
    munki_items = override_munki.from_records(status_path, config)
    kept, skipped = override_munki.split(surveyed, munki_items)
    return kept, override_munki.note(skipped, munki_items)


def autopkg_withheld(config: Dict[str, Any]) -> bool:
    """Degraded checks with autopkg missing: light 3 fails for nothing autopkg would close."""
    return bool(dtconfig.degraded_checks(config)[0]) and dependencies.tool_missing(
        "autopkg", config
    )


def build_report(
    config: Dict[str, Any],
    status_path: str,
    verdicts: Optional[Dict[str, dependencies.Verdict]] = None,
    live_categories: Sequence[str] = (),
    live_path: str = "",
    walk_budget: Optional[checks_git.WalkBudget] = None,
) -> Dict[str, Any]:
    """Every resolver runs; a resolver that finds nothing contributes no rows.

    `live_categories` are those a Re-check asked about, whose resolver measures again what it
    otherwise reads from its light's record: only `reference-clones` has such a measurement.
    `live_path` narrows that measurement to the one item a Re-check was asked about, and
    `walk_budget` is what it may spend, shared by every attempt of one Re-check.

    Rows come back ordered by how much work they are, cheapest first, because that is the order
    somebody actually wants them: a spare twenty minutes should always be worth something. The
    Resolution window renders the array as given, so this sort *is* the menubar's ordering - it
    used to be the order these resolvers happened to be written in, which put whatever needed the
    most thought wherever it fell.
    """
    resolutions: List[Resolution] = []
    resolutions.extend(resolve_dependencies(config, status_path, verdicts))
    resolutions.extend(resolve_autopkg_repo_drift())
    resolutions.extend(resolve_autopkg_overrides(config))
    # Hashed live, as `override_made_for` reads the disk: `autopkg update-trust-info` is what
    # somebody does between light runs, and Re-check This has to see it.
    trust_verdicts, trust_note = override_trust_verdicts(config, status_path)
    resolutions.extend(
        override_trust.resolve(trust_verdicts, autopkg_withheld(config), note=trust_note)
    )
    resolutions.extend(resolve_apple_updates(status_path))
    resolutions.extend(resolve_mac_app_store(status_path))
    # Duplicates first, so the git classes can stand aside for them. A repo checked out twice
    # with uncommitted work belongs in one row, not two: "uncommitted changes" is true
    # but incomplete, and acting on it alone leaves the redundant checkout in place.
    duplicates = resolve_duplicate_recipe_repos(status_path)
    resolutions.extend(duplicates)
    resolutions.extend(resolve_git_repos(status_path, claimed_paths(duplicates)))
    resolutions.extend(resolve_cli_tools(status_path, config=config))
    resolutions.extend(
        resolve_reference_clones(
            status_path,
            config,
            live="reference-clones" in live_categories,
            live_path=live_path,
            walk_budget=walk_budget,
        )
    )
    resolutions.extend(resolve_autopkg_updates(status_path))
    resolutions.extend(resolve_recipe_checks(status_path))
    resolutions.extend(jetbrains_toolbox.resolve(status_path))
    resolutions.extend(pkg_receipts.resolve(status_path))
    resolutions.extend(self_updaters.resolve(status_path))
    resolutions.extend(recipe_feeds.resolve(status_path))
    resolutions.extend(staged_updates.resolve(status_path))
    resolutions.extend(rosetta.resolve(status_path))
    resolutions.extend(app_leftovers.resolve(status_path))
    resolutions.extend(team_managed.resolve(status_path, config))
    # Every app row's item gets its removals, composed from the disk as it is now.
    attach_app_removals(resolutions, config, status_path)
    # Each finding with fast-forward pull items gets the one line that hands them to the batch
    # tool; the git rows are all in by now, and no row added below has such an item.
    batch_handover.attach(cast(List[Dict[str, Any]], resolutions))
    # Both read from light 3's surveys, so a report build walks no cache and runs no tool.
    cache_survey = reported_operator_cache(config, status_path)
    resolutions.extend(operator_cache.resolve(cache_survey))
    resolutions.extend(build_caches.resolve(status_path, config))
    # Hidden items by category: a category whose every item was hidden is not called examined.
    toolchain_hidden: Dict[str, int] = {}
    if toolchain_scope.any_opted_in(config):
        terraform_rows, toolchain_hidden["terraform"] = resolve_terraform(config)
        precommit_rows, toolchain_hidden["pre-commit"] = resolve_precommit(config)
        resolutions.extend(terraform_rows + precommit_rows)
    # Last, once every row that can hand over an `autopkg run` is in, the pin audits' included.
    override_trust.mark_refused(cast(List[Dict[str, Any]], resolutions), trust_verdicts)
    # A category whose artifact is on disk and did not read shows one row saying so, never none,
    # in place of the rows read from it. Some resolvers read the same facts from elsewhere, or
    # read a foreign schema anyway, so a row is kept only when its key is not from the artifact.
    unreadable = unreadable_backing_rows(config, status_path)
    lost: Set[str] = set()
    if unreadable:
        lost = {row["category"] for row in unreadable}
        # A list comprehension of the rows not lost with their category's artifact.
        resolutions = [
            row
            for row in resolutions
            if row["category"] not in lost or row["title_key"] in ROWS_NOT_FROM_THEIR_ARTIFACT
        ] + unreadable
    # A category whose artifact did not read is not examined, whatever else examines it: munki's
    # by the recipe map, while its records are torn.
    checked = [
        category for category in checked_categories(config, status_path) if category not in lost
    ]
    # An empty category reads as checked and clean, which items found and not shown are not, so
    # it reads as not checked instead (decision *A pre-commit or Terraform item is shown only when
    # downtimer knows its fix*).
    checked = [
        category
        for category in checked
        if not toolchain_hidden.get(category)
        or any(row["category"] == category for row in resolutions)
    ]
    # Examined means light 3's last walk measured the total, which `measured` says.
    if cache_survey["threshold_bytes"] and not operator_cache.measured(cache_survey):
        checked = sorted(set(checked + [operator_cache.CATEGORY]))
    report: Dict[str, Any] = {
        "schema": RESOLUTIONS_SCHEMA,
        "generated_utc": dtcommon.utc_stamp(),
        "resolutions": sorted(resolutions, key=cheapest_first),
        "verifications": build_verifications(status_path)
        + team_managed.verifications(status_path, config),
        "checked": checked,
        CHECKS_OFF_KEY: checks_switched_off(config),
        not_compared.REPORT_KEY: build_not_compared(status_path, config),
    }
    drop_switched_off(report, config)
    return report


# Every category read from one artifact beside status.json or from the recipe map, which is what
# `unreadable_backing_rows` checks.
# Categories whose rows are read from an artifact their re-check does not read, so they are not
# in `RECHECK_BACKING`: (file beside status.json, schema, list key).
REPORT_ONLY_BACKING: Dict[str, Tuple[str, int, str]] = {
    "autopkg-checks": ("recipe-checks.json", RECIPE_CHECKS_SCHEMA, "checks"),
    # Each manager's category, whose rows `team_managed.resolve` reads from light 3's records.
    **{
        category: (team_managed.RECORDS_NAME, team_managed.RECORDS_SCHEMA, "packages")
        for category in team_managed.CATEGORY_BY_MANAGER.values()
    },
}
# Rows of those categories read from somewhere other than the category's artifact, kept when the
# artifact does not read: the search-directory row is read from autopkg's preferences, and the
# two trust rows from the overrides themselves, hashed live (`override_trust`).
ROWS_NOT_FROM_THEIR_ARTIFACT = (
    "autopkg-repos.search-path-gone",
    override_trust.DIFFERS_KEY,
    override_trust.UNKNOWN_KEY,
)
UNREADABLE_ROW_CATEGORIES: Tuple[str, ...] = tuple(
    sorted(set(RECHECK_BACKING) | set(RECIPE_MAP_CATEGORIES) | set(REPORT_ONLY_BACKING))
)


def unreadable_backing_rows(config: Dict[str, Any], status_path: str) -> List[Resolution]:
    """One row per category whose artifact is on disk and does not read: torn, not JSON, a
    schema this daemon does not know, or without its list. Its resolver reads that as no rows,
    and no rows is how *nothing to do* is spelled, while the light that wrote the artifact can
    still be failing for it. The re-check refuses the same input (`unreadable_backing`); this is
    the report saying it. A missing artifact is a light that has not run, which the window shows
    as not checked, and has no row.

    The row blocks when its light measured a failure for a reason in its category, snoozed or
    not (`snoozes.measured_failing`), so the reason stays open: with no blocking row left, a
    re-check of a sibling category would close it. A reason can name several categories,
    comma-joined. Each file is read once however many categories it
    backs, since this runs under the state lock on every publish."""
    status, _ = artifacts.load(status_path, STATUS_SCHEMA)
    failing: Set[str] = set()
    for light in status.get("lights") or []:
        # Measured, not `passed`: a snooze passes the light, and a row that stopped blocking
        # then would leave the snoozed reason with no blocking row to cover it.
        if isinstance(light, dict) and snoozes.measured_failing(light):
            # A set comprehension of the categories this failing light names in its reasons,
            # each comma-joined list split into its members.
            failing |= {
                part
                for reason in light.get("failures") or []
                if isinstance(reason, dict)
                for part in str(reason.get("category", "")).split(",")
            }
    rows: List[Resolution] = []
    # Why each file did not read, by path, so a file backing four categories is parsed once.
    read_once: Dict[str, str] = {}
    for unread_category in UNREADABLE_ROW_CATEGORIES:
        if unread_category in REPORT_ONLY_BACKING:
            filename, schema, key = REPORT_ONLY_BACKING[unread_category]
            path = os.path.join(os.path.dirname(status_path), filename)
        else:
            path, schema, key = backing_artifact(unread_category, config, status_path)
        if not path or not os.path.lexists(path):
            continue
        if path not in read_once:
            read_once[path] = unreadable_document(path, schema, key)
        why = read_once[path]
        if not why:
            continue
        rows.append(
            make_resolution(
                category=unread_category,
                tier=TIER_PER_ITEM,
                # Never in a category whose rows never block, whatever a reason names.
                blocks_light=unread_category in failing
                and unread_category not in categories.QUIET_CATEGORIES,
                actionable=False,
                key="report.backing-unreadable",
                title_args={"name": os.path.basename(path)},
                detail=(
                    "The findings in this category are read from {}, which did not read: {}. "
                    "Unknown is not nothing to do, so this row stands in for them until the "
                    "file reads again.".format(path, why)
                ),
                count=0,
                command="",
                command_note=(
                    "Nothing to run here. The next run of the light that writes it writes it "
                    "again; Re-check This refuses until then, because it reads the same file."
                ),
            )
        )
    return rows


def build_not_compared(status_path: str, config: Dict[str, Any]) -> List[not_compared.Rollup]:
    """The dimmed headings: what a check could not compare, by reason. CLI tools only, so far.

    Read from the inventory light 3 published, like `resolve_cli_tools`, and empty when it was
    never written: a category with no inventory reads as not checked in the window already, and a
    roll-up of nothing would claim an examination that did not happen.
    """
    path = os.path.join(os.path.dirname(status_path), CLI_TOOLS_FILENAME)
    tools, written = read_json_rows(path, "tools")
    if not written:
        return []
    # A tool whose package the receipt check compared is compared, through that package.
    found = not_compared.rollup(
        tools, config, pkg_receipts.tools_compared_through_packages(status_path)
    )
    return [found] if found else []


# The categories a setting switched off, by category key, each naming its preference key. The
# window keeps a category that was not checked in view under *Hide Complete*, because unknown is
# not nothing to do; one the person switched off is their choice, and this is how it tells them
# apart. Matched by the app (`ResolutionReport.checksOff`).
CHECKS_OFF_KEY = "checks_off"


def checks_switched_off(config: Dict[str, Any]) -> Dict[str, str]:
    """Each category whose check a setting turned off, mapped to that setting's preference key.

    The same two settings `checked_categories` reads, so a category is here exactly when that
    function leaves it out for a setting rather than for a missing artifact.
    """
    switched: Dict[str, str] = {}
    if not dtconfig.setting(config, "apple", "scan_softwareupdate"):
        switched["apple-updates"] = "ScanSoftwareUpdate"
    if not toolchain_scope.any_opted_in(config):
        switched["terraform"] = toolchain_scope.PREFERENCE_KEY
        switched["pre-commit"] = toolchain_scope.PREFERENCE_KEY
    return switched


def drop_switched_off(report: Dict[str, Any], config: Dict[str, Any]) -> bool:
    """Take the categories of every light switched off out of a report. True if it changed.

    A light switched off lists nothing: no finding, no confirmation, and no category called
    examined. Both writers of the report call this - a light's publish and a re-check's merge,
    which otherwise keeps every row of the categories it did not ask about. The artifacts stay
    on disk, so turning the light on again lists its work after its next run.
    """
    switched_off = categories.keys_of_lights(dtconfig.lights_off(config))
    changed = False
    for key, field in (
        ("resolutions", "category"),
        ("verifications", "category"),
        (not_compared.REPORT_KEY, "category"),
    ):
        entries = report.get(key)
        if not isinstance(entries, list):
            continue
        # Comprehension: the entries whose category belongs to a light that is on.
        kept = [
            entry
            for entry in entries
            if not (isinstance(entry, dict) and entry.get(field) in switched_off)
        ]
        changed = changed or len(kept) != len(entries)
        report[key] = kept
    examined = report.get("checked")
    if isinstance(examined, list):
        # Comprehension: the examined categories of lights that are on.
        kept_checked = [category for category in examined if category not in switched_off]
        changed = changed or len(kept_checked) != len(examined)
        report["checked"] = kept_checked
    off = report.get(CHECKS_OFF_KEY)
    if isinstance(off, dict):
        # Comprehension: the switched-off categories of lights that are on.
        kept_off = {key: value for key, value in off.items() if key not in switched_off}
        changed = changed or len(kept_off) != len(off)
        report[CHECKS_OFF_KEY] = kept_off
    return changed


# Declared next to the resolvers so adding one forces a decision about how it re-checks.
RECHECK_KINDS = {entry["key"]: entry["recheck"] for entry in categories.CATEGORIES}


def prune_rechecked_item(
    existing: List[Any],
    category: str,
    only_path: str,
    still_open: List[Resolution],
    status_path: str = "",
    unblocked: Optional[Set[str]] = None,
) -> List[Dict[str, Any]]:
    """Drop one item from its row when a single-item re-check cleared it, leaving the rest.

    An empty row is dropped with it. Every other row, and every other item inside this one,
    is kept with the provenance it already had, except a checkout row's blocking,
    which is taken again from the repos left in it - `unblocked` among them, the item when it
    stayed but this re-check found it no longer blocking.
    """
    cleared = not any(
        str(entry.get("path", "")) == only_path for row in still_open for entry in row["items"]
    )
    merged: List[Dict[str, Any]] = []
    for row in existing:
        if not isinstance(row, dict):
            continue
        if row.get("category") != category or not (cleared or unblocked):
            merged.append(row)
            continue
        removed = {only_path} if cleared else set()
        updated = row_without(row, removed, git_records_by_path(status_path), unblocked)
        if updated is not None:
            merged.append(updated)
    return separate_optional(merged, lowered_standing(status_path, unblocked or set()))


def git_records_by_path(status_path: str) -> Dict[str, Dict[str, Any]]:
    """git-repos.json's records keyed by path, or {} with no support directory or no file."""
    if not status_path:
        return {}
    records_path = os.path.join(os.path.dirname(status_path), GIT_RECORDS_FILENAME)
    # A dict comprehension keyed by the path every checkout item has.
    return {str(repo.get("path", "")): repo for repo in read_json_list(records_path, "repos")}


def lowered_standing(status_path: str, unblocked: Set[str]) -> Dict[str, Dict[str, Any]]:
    """git-repos.json's records by path, with each repo a re-check found not blocking cleared."""
    standing = git_records_by_path(status_path)
    for path in unblocked:
        standing[path] = dict(standing.get(path, {}), problems=[])
    return standing


def row_without(
    row: Dict[str, Any],
    paths: Set[str],
    recorded: Optional[Dict[str, Dict[str, Any]]] = None,
    unblocked: Optional[Set[str]] = None,
) -> Optional[Dict[str, Any]]:
    """`row` minus the items at `paths`; None when that leaves a row of items with none.

    `unblocked` is the repos a re-check kept in their row and found no longer blocking: their
    records' problems are set aside when the row's blocking is taken again.

    A row that never had items is returned as it is: nothing in it names a path to remove. A
    checkout row's blocking belongs to the repos left in it, as `blocks_after_narrowing` decides
    from `recorded`: the tab parks one repo with `--path`, which prunes here rather than narrows,
    and a row left with only live work would otherwise keep light 2 failing for a repo the
    light no longer looks at. A remaining repo with no record keeps the row's answer.
    """
    items = [entry for entry in row.get("items", []) or [] if isinstance(entry, dict)]
    kept = [entry for entry in items if str(entry.get("path", "")) not in paths]
    # A set comprehension: the repos that stay in this row and were found no longer blocking.
    lowered = {str(entry.get("path", "")) for entry in kept} & (unblocked or set())
    if len(kept) == len(items) and not lowered:
        return row
    if not kept:
        return None
    updated = dict(row)
    updated["items"] = kept
    updated["count"] = len(kept)
    # The count moved, so the sentence has to. Every other pruning path restamps the leading
    # number and this one did not, so clearing one of three left a row reading "3 apps..."
    # over two items - which looks exactly like a re-check that did nothing.
    title = str(updated.get("title", ""))
    if title:
        updated["title"] = recount_title(updated, len(kept))
    if row.get("category") in PARKABLE_CATEGORIES:
        # A cast: rows read back from the file are plain dicts, and this one came from a
        # checkout resolver, so it has the `items` and `blocks_light` the helper reads.
        standing = dict(recorded or {})
        for path in lowered:
            standing[path] = dict(standing.get(path, {}), problems=[])
        updated["blocks_light"] = blocks_after_narrowing(cast(Resolution, updated), standing)
    return updated


# How many times a re-check will measure before giving up on a quiet moment to publish in. Two:
# the first collision is ordinary - a scheduled light happened to land - and a second one in the
# same few seconds means something is writing continuously, which is not a state to merge into.
RECHECK_ATTEMPTS = 2


def published_generation(*paths: str) -> Tuple[Tuple[int, int, int], ...]:
    """A fingerprint of the published documents: (inode, mtime, size) each, zeros when absent.

    Cheap enough to take twice around a measurement, and it detects the thing that matters:
    `artifacts.publish` renames a new file into place, so any publish changes the inode even
    when the content and the second-resolution timestamp inside it are identical.
    """
    fingerprint: List[Tuple[int, int, int]] = []
    for path in paths:
        try:
            state = os.stat(path)
        except OSError:
            fingerprint.append((0, 0, 0))
            continue
        fingerprint.append((state.st_ino, state.st_mtime_ns, state.st_size))
    return tuple(fingerprint)


class RecheckResult(TypedDict):
    """What one re-check concluded, in the shape `--outcome-json` publishes.

    `open_rows` and `light_reasons_open` are -1 when the document they count could not be read:
    unknown is not zero, and a zero there would read as *nothing left*. `light_passed` is None
    whenever the light was not re-evaluated, which is every answer but *cleared* and *open*.

    `note` is the log's account, category key and all. `summary` is the person's: what moved,
    in words, then what was measured, with no category key and no internal note; the window
    shows it in place of `note`. `items_cleared` and `items_left` are the category's item
    rows gone and still listed after the merge, and -1 when nothing was published: a re-check
    that did not look cleared nothing and left nothing it can count.
    """

    outcome: str
    note: str
    summary: str
    items_cleared: int
    items_left: int
    open_rows: int
    light: str
    light_reasons_open: int
    light_passed: Optional[bool]


def recheck_and_merge(
    category: str, config: Dict[str, Any], status_path: str, only_path: str = ""
) -> Tuple[str, str]:
    """Re-check one category and rewrite only its rows in resolutions.json. (outcome, note).

    `recheck_with_evidence`, for callers that branch on the answer and log the note.
    """
    result = recheck_with_evidence(category, config, status_path, only_path)
    return result["outcome"], result["note"]


def recheck_with_evidence(
    category: str, config: Dict[str, Any], status_path: str, only_path: str = ""
) -> RecheckResult:
    """Re-check one category or item, merge the answer in, and say what it did to its light.

    Merging rather than republishing the whole file on purpose: a re-check answers one question
    and must not silently restate every other finding as though it had also just been verified.
    Rows of other categories pass through untouched, keeping their own provenance.

    **The measurement is the part that goes stale, and it cannot be taken under the lock.**
    Re-deriving a category walks the disk and, for git, re-inspects repositories; holding the
    shared lock across that would block every scheduled light for as long as it takes. So the
    lock is taken twice and the documents are fingerprinted either side of the measurement: if
    anything republished while this was looking, the measurement describes a machine that no
    longer exists and publishing it would delete a finding a scan had just written - and then
    promote the light on the strength of having deleted it. Optimistic rather than exclusive,
    because the collision is rare and the recovery is simply to look again.

    The artifact the measurement reads is fingerprinted with the two documents. A light
    rewriting git-repos.json while this was inspecting is as much a newer view as one that
    republished the report, and it is also the basis a recorded clearance is checked against.
    """
    target = os.path.join(os.path.dirname(status_path), RESOLUTIONS_FILENAME)
    # The line the window asked about, which the verdict answers for even when the category is
    # re-derived whole.
    asked_path = only_path
    if category == operator_cache.CATEGORY or category in build_caches.TOOL_BY_CATEGORY:
        # Its condition is the cache's total, not any one line: a line re-checked alone would
        # drop only itself, and once the total is under the threshold the lines left would go on
        # saying the cache is over it. So any line re-checks the whole category.
        only_path = ""
    backing, _, _ = backing_artifact(category, config, status_path)
    watched = [status_path, target] + ([backing] if backing else [])
    if category == operator_cache.CATEGORY:
        # Light 3 publishing its walk while this one ran is a newer view, as a republished report
        # is. Not a clearance basis: this category records none.
        watched.append(os.path.join(os.path.dirname(target), operator_cache.SURVEY_NAME))
    note = ""
    # One submodule walk budget for every attempt: a collision measures again, and two attempts
    # each given `RECHECK_WALK_SECONDS` would outlast the app's ceiling on the Re-check.
    walk_budget = (
        checks_git.WalkBudget(seconds=RECHECK_WALK_SECONDS)
        if category == "reference-clones"
        else None
    )
    for attempt in range(1, RECHECK_ATTEMPTS + 1):
        before = published_generation(*watched)
        refiled: Dict[str, Dict[str, Any]] = {}
        measured: List[str] = []
        walked: List[operator_cache.Survey] = []
        # Before the walk `recheck_category` takes, for `publish_operator_cache_survey`.
        attempt_started = time.time()
        rows, note, verified = recheck_category(
            category,
            config,
            status_path,
            only_path,
            refiled,
            measured,
            walked,
            walk_budget=walk_budget,
        )
        if not verified:
            return observed_result(category, status_path, note)
        attach_app_removals(rows, config, status_path)
        override_trust.mark_refused(
            cast(List[Dict[str, Any]], rows), override_trust_verdicts(config, status_path)[0]
        )
        result, retry = publish_recheck(
            category,
            status_path,
            target,
            rows,
            note,
            before,
            only_path,
            watched,
            refiled,
            asked_path,
            config,
            measured,
            # A partial over this attempt's walk, run under the lock once the rows will publish.
            rechecked_survey_steps(status_path, walked[0], attempt_started) if walked else None,
        )
        if not retry:
            return result
        dtcommon.log(
            "recheck: {} moved while {} was being measured (attempt {} of {}); "
            "measuring again".format(
                ", ".join(os.path.basename(path) for path in watched),
                category,
                attempt,
                RECHECK_ATTEMPTS,
            )
        )
    return observed_result(
        category,
        status_path,
        (note + "; the report kept changing while this was measuring, so nothing was published"),
    )


@contextlib.contextmanager
def undone_on_exception(steps: List[Callable[[], None]]) -> Generator[None, None, None]:
    """Runs each of `steps`, as they are by then, when the block raises, then raises again."""
    try:
        yield
    except BaseException:
        for step in steps:
            step()
        raise


def publish_recheck(
    category: str,
    status_path: str,
    target: str,
    rows: List[Resolution],
    note: str,
    before: Tuple[Tuple[int, int, int], ...],
    only_path: str = "",
    watched: Optional[List[str]] = None,
    refiled: Optional[Dict[str, Dict[str, Any]]] = None,
    asked_path: str = "",
    config: Optional[Dict[str, Any]] = None,
    measured: Optional[List[str]] = None,
    publish_first: Optional[Tuple[Callable[[], str], Callable[[], None]]] = None,
) -> Tuple[RecheckResult, bool]:
    """Merge one category's fresh rows in and reconcile its light. (result, retry).

    `publish_first` is (publish, restore) for what the measurement read: an autopkg-cache
    re-check's walk. Published under the lock before the rows, and put back when the rows then do
    not write, so the walk and the rows land together. A failed publish writes nothing and
    answers unknown, since a report build would otherwise restore the rows from the older walk.

    `asked_path` is the line the window asked about when the category was re-derived whole
    (`only_path` empty). The merge is the category's and the verdict is the line's: a line that
    is gone answers *cleared*, with the rest still open beside it. Answered for the category, a
    line gone reported *still open*, and the window could only call its own re-check a
    contradiction.

    `retry` is the optimistic half: the caller measured `rows` before the lock existed, and if
    the documents moved in between they are published by somebody who measured later than we
    did. Merging ours over theirs is the lost update this exists to prevent.

    `refiled` is each repo the re-check measured into another class, recorded with the
    clearance so a republish files it where the re-check did. A single-item merge keeps the
    other rows as published, so the category's git rows are filed again around the one repo.

    `config`, when given, takes the categories of a light switched off out of what is written
    (`drop_switched_off`), so a re-check never republishes rows a light's publish would not.

    `measured` is the re-check's own sentences for the person (`recheck_category`), placed in
    `summary` after the counts.
    """
    fingerprinted = watched or [status_path, target]
    light_key = LIGHT_BY_CATEGORY.get(category, "")
    # Everything from here on is a read-modify-write of the two published documents, and a
    # scheduled light can be doing the same thing at the same moment - the lights run from
    # LaunchAgents while this runs from the window's button.
    undo_on_exception: List[Callable[[], None]] = []
    # A stop signal is held until the documents are written or put back: the handler ends the
    # process without raising, so neither `undone_on_exception` nor a restore would run, and an
    # autopkg-cache re-check's walk was left published without its rows.
    with (
        artifacts.state_lock(status_path) as lock_error,
        child_usage.stop_signals_held(),
        undone_on_exception(undo_on_exception),
    ):
        if lock_error:
            # Nothing is published without the lock. The fingerprint below narrows the window
            # but cannot close it: with no mutual exclusion a scheduled light can publish in
            # the instant between the comparison and the write, and this would then merge over
            # it - deleting a blocking row and promoting the light for having deleted it. The
            # scheduled daemon treats the same failure as fatal, and refusing costs a message on
            # a button that already has a word for it, while proceeding risks the false green
            # this project ranks above every other failure.
            return observed_result(
                category,
                status_path,
                ("{}; nothing was published, so nothing was verified".format(lock_error)),
            ), False
        if published_generation(*fingerprinted) != before:
            return observed_result(category, status_path, note), True
        payload, load_error = artifacts.load(target, RESOLUTIONS_SCHEMA)
        if load_error:
            return observed_result(
                category, status_path, ("could not read {}: {}".format(target, load_error))
            ), False
        if publish_first is not None:
            first_error = publish_first[0]()
            if first_error:
                return observed_result(
                    category,
                    status_path,
                    "{}; nothing was published, so nothing was verified".format(first_error),
                ), False
            # Put back on an exception too, before the lock is let go: a resolver that raises
            # or a stop signal would otherwise leave the walk published without its rows.
            undo_on_exception.append(publish_first[1])
        status_before, _ = artifacts.load(status_path, STATUS_SCHEMA)

        # Widened to plain dicts deliberately: rows kept from the file were not
        # written by this code and may predate a field, so they are not Resolutions as far as
        # types go.
        existing = [row for row in payload.get("resolutions", []) if isinstance(row, dict)]
        held = held_blocking_work(category, existing, status_before)
        asked = [dict(row) for row in rows if row.get("category") == category]
        unblocked = unblocked_paths(category, existing, asked, only_path)
        if only_path:
            # Asked about one item, so only that item's evidence is fresh. Replacing the
            # category's rows would restate every other repo as though it had just been
            # verified too.
            merged = prune_rechecked_item(
                existing, category, only_path, rows, status_path, unblocked
            )
        else:
            scope = recheck_scope(category)
            merged = [row for row in existing if row.get("category") not in scope]
            merged += [dict(row) for row in rows]
        clearances = payload.get(CLEARANCES_KEY)
        # The artifact's fingerprint, unchanged since before the measurement by the check above.
        # Absent is (0, 0, 0), and a clearance recorded against no file would stand for ever.
        basis: List[int] = []
        if fingerprinted[2:]:
            basis = list(published_generation(fingerprinted[2])[0])
        records_clearance = (
            RECHECK_KINDS.get(category) in CLEARANCE_KINDS or category in CLEARANCE_CATEGORIES
        )
        if records_clearance and any(basis):
            before_paths = item_paths(
                [row for row in existing if row.get("category") == category], only_path
            )
            after_paths = item_paths(asked, only_path)
            reblocked = item_paths([row for row in asked if row.get("blocks_light")], only_path)
            clearances = recorded_clearances(
                clearances,
                category,
                before_paths - after_paths,
                after_paths,
                basis,
                (unblocked, reblocked),
                refiled,
            )
            if only_path:
                merged = refiled_by_clearances(merged, clearances, status_path)
        ordered = sorted(merged, key=cheapest_first)
        # After the merge, so a row the re-check narrowed hands over only the paths it still lists.
        batch_handover.attach(ordered)
        switched_off = False
        if config is not None:
            switched_off = drop_switched_off(payload, config)
            # Comprehension: the merged rows without those of a light switched off.
            off_keys = categories.keys_of_lights(dtconfig.lights_off(config))
            ordered = [row for row in ordered if row.get("category") not in off_keys]
        # A walk this re-check publishes with the rows (`publish_first`, autopkg-cache's) makes
        # its category examined as a report build reading that walk would: kept as the report
        # had it, with no walk to read then, the sidebar showed the cleared category as never
        # looked at until the next report build.
        examined_before = payload.get("checked")
        newly_examined = (
            publish_first is not None
            and isinstance(examined_before, list)
            and category not in examined_before
        )
        # A re-check that found nothing new leaves the file alone. The window re-reads on every
        # rename, and a second click on a row already cleared should change nothing on disk.
        # Compared without snooze marks: rows kept from the file include them and fresh rows do
        # not, and the marks are reapplied below whether or not this writes.
        if (
            canonical(snoozes.unmarked(ordered))
            != canonical(snoozes.unmarked(payload.get("resolutions")))
            or (canonical(clearances) != canonical(payload.get(CLEARANCES_KEY)))
            or switched_off
            or newly_examined
        ):
            payload["resolutions"] = ordered
            if newly_examined and isinstance(examined_before, list):
                payload["checked"] = sorted(set(examined_before) | {category})
            if clearances:
                payload[CLEARANCES_KEY] = clearances
            else:
                payload.pop(CLEARANCES_KEY, None)
            payload["rechecked_utc"] = dtcommon.utc_stamp()
            payload["rechecked_category"] = category
            error = artifacts.publish(target, RESOLUTIONS_SCHEMA, payload)
            if error:
                if publish_first is not None:
                    publish_first[1]()
                return observed_result(category, status_path, error), False
        # The rows are on disk, or already agreed with the walk, so the walk stays with them
        # from here: put back on a later exception, it brought a removed folder back.
        undo_on_exception.clear()
        # Reconciled whenever something was actually verified, not only when the category is
        # empty. What blocks a light is a *blocking* row, and the decision stays where it
        # belongs, in `reconcile_light_verdict`, which reads the whole remaining report and
        # closes only reasons whose categories have no blocking rows left.
        examined = payload.get("checked")
        note += reconcile_light_verdict(
            category,
            status_path,
            ordered,
            examined if isinstance(examined, list) else None,
            only_path,
        )
        snooze_error = snoozes.apply_published(status_path)
        if snooze_error:
            note += "; snoozes not applied: " + snooze_error
        status_after, _ = artifacts.load(status_path, STATUS_SCHEMA)
        reasons_open, passed = light_standing(status_after, light_key)

    answered_path = only_path or asked_path
    still_open = still_open_rows(asked, answered_path, held)
    left = still_open_rows([row for row in ordered if row.get("category") == category], "", held)
    if still_open:
        titles = [str(row.get("title", "")) for row in still_open]
        note += "; still open: {}{}".format(
            "; ".join(titles[:3]), " and {} more".format(len(titles) - 3) if len(titles) > 3 else ""
        )
    elif asked and not answered_path:
        note += "; {}, {}".format(
            dtcommon.counted(len(asked), "optional row remains", "optional rows remain"),
            dtcommon.plural_form(len(asked), "not blocking", "none of them blocking"),
        )
    elif answered_path and left:
        note += "; {} of {} still open beside it".format(
            dtcommon.counted(len(left), "row"), category
        )
    cleared_count, left_count, new_count = item_movement(
        [row for row in existing if row.get("category") == category],
        [row for row in ordered if row.get("category") == category],
    )
    return {
        "outcome": RECHECK_OPEN if still_open else RECHECK_CLEARED,
        "note": note,
        "summary": movement_summary(cleared_count, left_count, new_count, measured or []),
        "items_cleared": cleared_count,
        "items_left": left_count,
        "open_rows": len(left),
        "light": light_key,
        "light_reasons_open": reasons_open,
        "light_passed": passed,
    }, False


def item_identity(entry: Dict[str, Any]) -> str:
    """An item row's identity across a re-check: its path, or its name when it has none.

    The name alone moves with a size or a version in it, so a path is preferred whenever there
    is one.
    """
    return str(entry.get("path", "")) or "name:" + str(entry.get("name", ""))


def item_movement(
    before: List[Dict[str, Any]], after: List[Dict[str, Any]]
) -> Tuple[int, int, int]:
    """(item rows gone, item rows listed now, item rows new) for one category's rows.

    Counted by item, because a finding heading's count is its items. A category whose rows have
    no items is counted by row, each row its own one item.
    """

    def entries(rows: List[Dict[str, Any]]) -> List[str]:
        identities: List[str] = []
        for row in rows:
            items = [entry for entry in row.get("items", []) or [] if isinstance(entry, dict)]
            # A row with no items stands for itself, by its title.
            identities += [item_identity(entry) for entry in items] or [
                "row:" + str(row.get("title", ""))
            ]
        return identities

    was, now = entries(before), entries(after)
    # Comprehensions over identities, duplicates kept: two items sharing a path (the cache's
    # dry run and its clear-all) are two lines on screen and count as two.
    gone = [identity for identity in was if identity not in now]
    new = [identity for identity in now if identity not in was]
    return len(gone), len(now), len(new)


def movement_summary(cleared: int, left: int, new: int, measured: List[str]) -> str:
    """The outcome line's words: what moved, then what was measured. No category key."""
    moved = "{} cleared, {} left{}.".format(
        cleared, left if left else "none", ", {} new".format(new) if new else ""
    )
    return " ".join([moved] + measured)


def canonical(value: Any) -> str:
    """One spelling of a JSON value, for asking whether a merge changed anything."""
    return json.dumps(value, sort_keys=True)


def held_blocking_work(
    category: str, existing: List[Dict[str, Any]], status: Dict[str, Any]
) -> bool:
    """Whether this category was failing a light before the re-check: a blocking row, or a
    failing light naming it in a reason."""
    if any(row.get("category") == category and row.get("blocks_light") for row in existing):
        return True
    for light in status.get("lights", []) or []:
        if not isinstance(light, dict) or not snoozes.measured_failing(light):
            continue
        for reason in light.get("failures", []) or []:
            if isinstance(reason, dict) and category in str(reason.get("category", "")).split(","):
                return True
    return False


def still_open_rows(
    rows: List[Dict[str, Any]], only_path: str, held_blocking: bool
) -> List[Dict[str, Any]]:
    """The rows that make a re-check's answer *open* rather than *cleared*.

    For one item, any row still listing it, blocking or not: the window will show it under that
    row. For a category that was failing its light, only blocking rows - an optional leftover
    such as the superseded Apple apps must not make finished work read as unfinished. For a
    category that was failing nothing, every row: an optional row is the only finding it has,
    and calling it cleared while it is still on screen is the button lying.
    """
    if only_path:
        return [
            row
            for row in rows
            if any(str(entry.get("path", "")) == only_path for entry in row.get("items", []) or [])
        ]
    if held_blocking:
        return [row for row in rows if row.get("blocks_light")]
    return list(rows)


def light_standing(status: Dict[str, Any], light_key: str) -> Tuple[int, Optional[bool]]:
    """(reasons still open, passed) for one light; (-1, None) when there is no light to read.

    A failing light from before structured reasons counts as one open reason: it is failing for
    something, and zero would read as nothing.
    """
    light = next(
        (
            entry
            for entry in status.get("lights", []) or []
            if isinstance(entry, dict) and entry.get("key") == light_key
        ),
        None,
    )
    # Switched off, a light has no verdict to read, and counting it as one open reason would
    # say it is failing.
    if light is None or light.get("off"):
        return -1, None
    if light.get("passed"):
        return 0, True
    reasons = [entry for entry in light.get("failures", []) or [] if isinstance(entry, dict)]
    return max(len(reasons), 1), False


def observed_result(category: str, status_path: str, note: str) -> RecheckResult:
    """An *unknown* answer, with its counts read from what is already published.

    Nothing was merged and no light was re-evaluated, so the counts describe the documents as
    they stand and `light_passed` stays None.
    """
    light_key = LIGHT_BY_CATEGORY.get(category, "")
    payload, report_error = artifacts.load(
        os.path.join(os.path.dirname(status_path), RESOLUTIONS_FILENAME), RESOLUTIONS_SCHEMA
    )
    status, _ = artifacts.load(status_path, STATUS_SCHEMA)
    existing = [row for row in payload.get("resolutions", []) if isinstance(row, dict)]
    open_rows = len(
        still_open_rows(
            [row for row in existing if row.get("category") == category],
            "",
            held_blocking_work(category, existing, status),
        )
    )
    reasons_open, _ = light_standing(status, light_key)
    # The note without the leading category key, which is how most of them open; the rest of
    # it already says why nothing was verified, in words.
    prefix = category + ": "
    return {
        "outcome": RECHECK_UNKNOWN,
        "note": note,
        "summary": note[len(prefix) :] if note.startswith(prefix) else note,
        "items_cleared": -1,
        "items_left": -1,
        "open_rows": -1 if report_error else open_rows,
        "light": light_key,
        "light_reasons_open": reasons_open,
        "light_passed": None,
    }


# Re-checks whose measurement `build_report` does not repeat. It rebuilds these rows from the
# light's artifact, and every light republishes the whole report, so the next light to finish -
# any of the three - put a row a re-check had just cleared straight back, until the light that
# owns the artifact ran again. What such a re-check cleared is recorded against the artifact it
# measured past, and `publish` honors the record for exactly as long as that artifact is the one
# it measured past: rewritten, it is a newer measurement and the record is dropped.
CLEARANCE_KINDS = (RECHECK_NARROWED, RECHECK_ARTIFACT_AND_DISK)
# Live categories whose re-check still measures something `build_report` does not. The report
# reads light 3's usage verdicts out of the recipe map; `rechecked_unused_apps` asks again.
CLEARANCE_CATEGORIES = ("unused-apps",)
CLEARANCES_KEY = "recheck_clearances"
UNBLOCKED_KEY = "unblocked_paths"
REFILED_KEY = "refiled_records"


def item_paths(rows: List[Dict[str, Any]], only_path: str = "") -> Set[str]:
    """Every item path in `rows`, or just `only_path` if one of them lists it."""
    found = {
        str(entry.get("path", ""))
        for row in rows
        for entry in row.get("items", []) or []
        if isinstance(entry, dict) and entry.get("path")
    }
    return found & {only_path} if only_path else found


def recorded_clearances(
    existing: Any,
    category: str,
    cleared: Set[str],
    still_open: Set[str],
    basis: List[int],
    blocking: Optional[Tuple[Set[str], Set[str]]] = None,
    refiled: Optional[Dict[str, Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """The clearance records with this re-check's folded in: one per category.

    A path measured open again leaves the record, and a record made against an earlier
    version of the artifact is replaced rather than extended - its paths were cleared relative
    to a measurement the light has since redone. `blocking` is (unblocked, reblocked): repos
    still in their row that this re-check found no longer blocking it, recorded under their own
    key because a republish rebuilt from the light's records would otherwise raise the row
    again beside a light the re-check passed; and repos found blocking, which leave that key.

    `refiled` is each repo measured into another class than its record's, with the record that
    measured it, kept under `REFILED_KEY` for the same reason. A repo listed again without
    moving, or cleared, leaves it.
    """
    unblocked, reblocked = blocking or (set(), set())
    records = [entry for entry in existing or [] if isinstance(entry, dict)]
    others = [entry for entry in records if entry.get("category") != category]
    previous = next((entry for entry in records if entry.get("category") == category), {})
    same_basis = previous.get("basis") == basis
    carried = set(previous.get("paths", [])) if same_basis else set()
    paths = sorted((carried - still_open) | cleared)
    carried_lowered = set(previous.get(UNBLOCKED_KEY, [])) if same_basis else set()
    lowered = sorted(((carried_lowered - reblocked) | unblocked) - set(paths))
    carried_refiled = previous.get(REFILED_KEY, {}) if same_basis else {}
    # A dict comprehension: what earlier re-checks refiled and this one neither listed nor
    # cleared, then what this one refiled.
    moved = {
        path: record
        for path, record in (carried_refiled if isinstance(carried_refiled, dict) else {}).items()
        if path not in still_open and path not in paths
    }
    moved.update(refiled or {})
    if not paths and not lowered and not moved:
        return others
    if (
        same_basis
        and sorted(previous.get("paths", [])) == paths
        and sorted(previous.get(UNBLOCKED_KEY, [])) == lowered
        and canonical(previous.get(REFILED_KEY, {})) == canonical(moved)
    ):
        # Nothing new was learned, so the record keeps its own stamp: re-stamping it would
        # rewrite the report on a re-check that changed nothing.
        return records
    record: Dict[str, Any] = {
        "category": category,
        "basis": basis,
        "paths": paths,
        "measured_utc": dtcommon.utc_stamp(),
    }
    if lowered:
        record[UNBLOCKED_KEY] = lowered
    if moved:
        record[REFILED_KEY] = moved
    return others + [record]


def refiled_by_clearances(
    rows: List[Dict[str, Any]], clearances: List[Dict[str, Any]], status_path: str
) -> List[Dict[str, Any]]:
    """`rows` with the git-repos rows filed again by the repos the clearances say moved class."""
    entry = next((record for record in clearances if record.get("category") == "git-repos"), {})
    moved = entry.get(REFILED_KEY, {})
    if not isinstance(moved, dict) or not moved:
        return rows
    lowered = {str(path) for path in entry.get(UNBLOCKED_KEY, []) or []}
    return refiled_rows(
        rows,
        git_records_by_path(status_path),
        moved,
        git_records_age(os.path.dirname(status_path)),
        lowered,
    )


def unblocked_paths(
    category: str, existing: List[Dict[str, Any]], asked: List[Dict[str, Any]], only_path: str
) -> Set[str]:
    """Checkouts this re-check moved from a blocking row to one that does not block.

    Only a checkout category's narrowing lowers a row's blocking while keeping its repos, and it
    does so only when every repo left was measured without a problem, so the paths it reports
    are exactly what the re-check found. Recorded so the next republish agrees with it.
    """
    if category not in PARKABLE_CATEGORIES:
        return set()
    # Comprehensions over item paths: before, in a blocking row; now, only in rows that are not.
    was_blocking = item_paths(
        [row for row in existing if row.get("category") == category and row.get("blocks_light")],
        only_path,
    )
    now_blocking = item_paths([row for row in asked if row.get("blocks_light")], only_path)
    now_listed = item_paths(asked, only_path)
    return (was_blocking & now_listed) - now_blocking


def standing_clearances(
    existing: Any, status_path: str, config: Dict[str, Any]
) -> List[Dict[str, Any]]:
    """The records whose artifact is still the exact file the re-check measured past.

    Located the way the re-check located it, through `backing_artifact`, because the recipe map
    an `unused-apps` clearance is recorded against lives wherever `recipe_map_path` says rather
    than beside status.json.
    """
    standing: List[Dict[str, Any]] = []
    for entry in existing or []:
        if not isinstance(entry, dict):
            continue
        artifact, schema, _ = backing_artifact(str(entry.get("category", "")), config, status_path)
        if not schema:
            continue
        if list(published_generation(artifact)[0]) == entry.get("basis"):
            standing.append(entry)
    return standing


def without_cleared_items(
    rows: List[Dict[str, Any]], standing: List[Dict[str, Any]], status_path: str = ""
) -> List[Dict[str, Any]]:
    """`rows` minus every item a standing clearance names, and rows left with none."""
    cleared: Dict[str, Set[str]] = {}
    lowered: Dict[str, Set[str]] = {}
    for entry in standing:
        cleared.setdefault(str(entry.get("category", "")), set()).update(
            str(path) for path in entry.get("paths", []) or []
        )
        lowered.setdefault(str(entry.get("category", "")), set()).update(
            str(path) for path in entry.get(UNBLOCKED_KEY, []) or []
        )
    recorded = git_records_by_path(status_path)
    kept: List[Dict[str, Any]] = []
    for row in rows:
        paths = cleared.get(str(row.get("category", "")), set())
        unblocked = lowered.get(str(row.get("category", "")), set())
        updated = row_without(row, paths, recorded, unblocked) if paths or unblocked else row
        if updated is not None:
            kept.append(updated)
    separated = separate_optional(
        kept, lowered_standing(status_path, lowered.get("git-repos", set()))
    )
    return refiled_by_clearances(separated, standing, status_path)


def reconcile_light_verdict(
    category: str,
    status_path: str,
    remaining: List[Dict[str, Any]],
    examined: Optional[List[Any]] = None,
    only_path: str = "",
) -> str:
    """Clear the reasons a light is failing for that the window can show are closed.

    The sync this exists for: `status.json` and `resolutions.json` are written by different
    things, so closing the last finding used to leave the square failing until a whole light
    ran again. Retiring the verdict - drawing the square as unknown - was the first answer, and
    it was the honest one available while a light's reasons were a sentence. They are not any
    more: each has a key and, where a row could close it, the category that would.

    So this clears reason by reason. A reason whose category has no blocking rows left is
    closed; when every reason closes, the light passes, and that is a statement about named
    causes rather than an inference from an empty list. A reason with no category - `nothing
    verified`, a feed that could not be read - never clears here, because nothing in the window
    can close it and only measuring again answers it. That is the case decision 93 was built
    around, and it still behaves exactly as it did.

    Three limits keep "no blocking rows left" from being a guess:

    - **Only about categories somebody looked at.** A category this re-check verified, or one
      the report build examined (`examined`, the report's `checked`), unless status.json says
      that report is an earlier pass's (`REPORT_NOT_REFRESHED_KEY`); then a re-check of one item
      (`only_path`) closes nothing, since the category's other rows are that report's. Absent
      rows for anything else are not evidence - pin rows with no repo in `GitToolchainRepos`,
      update rows when recipe-checks.json would not read - and closing a reason over them is the
      false green.
    - **Blocking rows count whichever light files them.** `dependencies` rows sit under apple
      and back the dependency reasons git and third-party fail for, so filtering rows by this
      light's key closed git's "git is unusable" on any git re-check.
    - **Every light naming a verified category is reconciled**, not only the one that owns it,
      or a fixed dependency could never close the reason on the light that needed it.

    Returns a note for the log, empty when there was nothing to do.
    """
    owner = LIGHT_BY_CATEGORY.get(category, "")
    if not owner:
        return ""
    status, error = artifacts.load(status_path, STATUS_SCHEMA)
    if error:
        return "; status.json not updated: {}".format(error)
    verified = set(recheck_scope(category))
    # While the report is an earlier pass's, its `checked` says nothing about a failure this
    # pass found, so only what this re-check verified closes a reason.
    stale = REPORT_NOT_REFRESHED_KEY in status
    if stale and only_path:
        # One item verified, the category's other rows the stale report's: an empty category
        # then says nothing about the reason, so nothing closes.
        return ""
    closable = verified | (set() if stale else {str(entry) for entry in (examined or [])})
    blocking_categories = {
        str(row.get("category", "")) for row in remaining if row.get("blocks_light")
    }
    notes: List[str] = []
    for target in [light for light in status.get("lights", []) if isinstance(light, dict)]:
        light_key = str(target.get("key", ""))
        # A light passing only because its reasons are snoozed is still reconciled: a snoozed
        # reason whose work was then done is closed here like any other.
        if not snoozes.measured_failing(target):
            continue
        reasons = [entry for entry in target.get("failures", []) or [] if isinstance(entry, dict)]
        named = {part for reason in reasons for part in str(reason.get("category", "")).split(",")}
        if light_key != owner and not named & verified:
            continue
        if not reasons:
            # An older status.json, written before a light said why. Nothing to reconcile
            # against, so the verdict is retired rather than recomputed - and only once the
            # category it was asked about has nothing blocking.
            if light_key == owner and category not in blocking_categories:
                notes.append(retire_verdict(target, category))
            continue
        open_reasons = [
            reason
            for reason in reasons
            if not reason_is_closed(reason, blocking_categories, closable)
        ]
        if len(open_reasons) == len(reasons):
            continue
        target["failures"] = open_reasons
        # What the light could not verify (`caveat`) is no reason, so it stays said, as a snooze
        # keeps it (`snoozes.apply`).
        caveat = str(target.get("caveat", ""))
        partly = dtcommon.partly_checked(target.get("coverage") or [])
        if open_reasons:
            texts = [str(reason.get("text", "")) for reason in open_reasons]
            target["summary"] = partly + "; ".join(texts + ([caveat] if caveat else []))
            notes.append(
                "; {} light: {} cleared, {} left".format(
                    light_key,
                    dtcommon.counted(len(reasons) - len(open_reasons), "reason"),
                    len(open_reasons),
                )
            )
        else:
            target["passed"] = True
            target["summary"] = partly + "; ".join(
                ["every finding closed; re-scan to measure again"] + ([caveat] if caveat else [])
            )
            target.pop("verdict_superseded", None)
            notes.append(
                "; {} light passes: every reason it was failing for is closed".format(light_key)
            )
    if not notes:
        return ""
    refresh_all_pass(status)
    error = artifacts.publish(status_path, STATUS_SCHEMA, status)
    return "".join(notes) if not error else "; status.json not updated: {}".format(error)


def refresh_all_pass(status: Dict[str, Any]) -> None:
    """Keep the document's aggregate consistent with the lights it aggregates.

    `all_pass` is computed once by the daemon when a run publishes, and promoting a light here
    left it saying False beside three lights that all say True. The menubar reads the lights and
    never the aggregate, so nothing on screen was wrong - but a consumer that trusts the summary
    field, an osquery table most obviously, would read a contradiction as a verdict.
    """
    lights = [light for light in status.get("lights", []) if isinstance(light, dict)]
    status["all_pass"] = dtcommon.lights_all_pass(lights)


def reason_is_closed(
    reason: Dict[str, Any],
    blocking_categories: Set[str],
    closable: Optional[Set[str]] = None,
) -> bool:
    """Whether the window can show this reason is closed.

    A reason with no category cannot be: nothing in the window closes a feed that would not
    answer. A reason naming several categories - `autopkg-overrides,autopkg-repos` - needs all
    of them clear, because it is one sentence about two kinds of work and half an answer would
    read as a whole one. With `closable` given, every category named must also be one somebody
    looked at: an empty category nobody examined is silence, not an answer.
    """
    named = [part for part in str(reason.get("category", "")).split(",") if part]
    if not named:
        return False
    if closable is not None and not all(part in closable for part in named):
        return False
    return all(part not in blocking_categories for part in named)


def retire_verdict(target: Dict[str, Any], category: str) -> str:
    """Mark a verdict superseded without claiming to know what replaces it; the caller publishes.

    The fallback for a `status.json` that predates structured reasons: the light said why in
    prose, nothing can map that to a row, and inventing a pass from an empty finding list is
    the false green decision 93 refuses. The square draws as unknown and says a re-scan would
    settle it.
    """
    target["verdict_superseded"] = {
        "category": category,
        "at": dtcommon.utc_stamp(),
        "note": "last blocking finding cleared by a re-check; re-scan to confirm",
    }
    return "; {} light's verdict retired until a re-scan".format(target.get("key", ""))


def installable_dependency_recipes(status_path: str) -> Dict[str, str]:
    """Dependency name -> the `.install` recipe that would replace it, from the inventory.

    The two halves of "is this tool current" lived apart: `dependencies` knows the floor and
    the pin, `cli_tools` knows which recipe installs the thing, and neither said the other's
    half. So `autopkg` sat below its floor for weeks with the answer - `AutoPkg-Release.install`
    in the org's own `recipes` repo - recorded one artifact away and never mentioned.

    Read from the published inventory rather than the recipe index, because light 3 has already
    done that lookup and this runs on every report.
    """
    found: Dict[str, str] = {}
    inventory = os.path.join(os.path.dirname(status_path), cli_tools.INVENTORY_FILENAME)
    for tool in read_json_list(inventory, "tools"):
        recipe = str(tool.get("install_recipe", ""))
        if recipe and "install" in (tool.get("installable_types") or []):
            found[str(tool.get("name", ""))] = recipe
    return found


def resolve_dependencies(
    config: Dict[str, Any],
    status_path: str = "",
    measured: Optional[Dict[str, dependencies.Verdict]] = None,
) -> List[Resolution]:
    """A dependency below its floor or failing its signature pin, and how to close it.

    `measured` is a verdict per tool the caller already took; absent, each is verified here.
    """
    resolutions: List[Resolution] = []
    off = dtconfig.lights_off(config)
    # A dict comprehension: the caller's (ok, detail) per tool, or a fresh verification. A tool
    # only a light that is off reads is neither: the caller did not run it and nor does this, so
    # it has no verdict and no row, as that light's rows are dropped (`drop_switched_off`).
    verdicts = {
        dependency["name"]: (
            measured[dependency["name"]][:2]
            if measured is not None and dependency["name"] in measured
            else dependencies.verify_dependency(dependency["name"], config)
        )
        for dependency in dependencies.DEPENDENCIES
        if dependency["required_by"] not in off
        or (measured is not None and dependency["name"] in measured)
    }
    # Gated on the autopkg binary being *there*, not on it passing its own checks. A recipe is
    # not a remedy you can run through a tool that is missing - and `autopkg` is one of the
    # dependencies this loop judges - but a tool below its version floor runs perfectly well,
    # which is the exact case where `autopkg run AutoPkg-Release.install` is the answer.
    installers = (
        installable_dependency_recipes(status_path)
        if status_path and os.path.exists(dependencies.resolve_path("autopkg", config))
        else {}
    )
    degraded, _ = dtconfig.degraded_checks(config)
    for dependency in dependencies.DEPENDENCIES:
        name = dependency["name"]
        if name not in verdicts:
            continue
        ok, detail = verdicts[name]
        if ok:
            continue
        path = dependencies.resolve_path(name, config)
        install_recipe = installers.get(name, "")
        # A dependency no light consults cannot fail one, and must not block through the back
        # door either. `verify_for_light` already skips these - it compares `required_by`
        # against the light key - but this row is built from every dependency, and the
        # `dependencies` category blocks by default, so such a tool would block with
        # `codesign -dv` as its command: a way to see the problem, not a way to fix it. The
        # interpreter is that case, required by the daemon itself rather than by a light.
        # Reported either way; blocking only where a light depends on it.
        needed_by_a_light = dependency["required_by"] in categories.LIGHT_KEYS
        # Degraded mode runs a light without a missing tool rather than failing it, so the row
        # blocks nothing either; the light's coverage gap names what installing it would add.
        # A tool present and refused blocks in both modes, as it fails the light in both.
        degraded_away = degraded and dependencies.tool_missing(name, config)
        resolutions.append(
            make_resolution(
                category="dependencies",
                tier=TIER_READ_OUTPUT if needed_by_a_light else TIER_NEEDS_WORK,
                blocks_light=needed_by_a_light and not degraded_away,
                key="dependencies.not-usable",
                title_args={"name": name},
                detail="{}. Provider: {}. Needed by: {}.{}".format(
                    detail,
                    dependency["provider"],
                    dependency["required_by"],
                    ""
                    if needed_by_a_light and not degraded_away
                    else " Degraded checks are on, so the {} light runs without it and is not "
                    "failing for it; its coverage says what it did not check.".format(
                        dependency["required_by"]
                    )
                    if needed_by_a_light
                    else " No light consults this tool, so no light is failing for it.",
                ),
                count=1,
                command=(
                    shell_command(
                        "autopkg run", shell_argument("{}.install".format(install_recipe))
                    )
                    if install_recipe
                    else shell_command("codesign -dv --verbose=2", shell_argument(path))
                ),
                command_note=(
                    "The org publishes an `.install` recipe for this tool, so replacing it is "
                    "the same one command the CLI-tool rows offer. `codesign -dv --verbose=2 "
                    "{}` still shows the authority if the question is *why* it failed.".format(
                        shell_argument(path)
                    )
                    if install_recipe
                    else "Shows the actual signing authority, which is a diagnostic rather than "
                    "a fix: the remedy is to reinstall from {} or point {} at a copy that "
                    "passes the pin.".format(dependency["provider"], dependency["preference_key"])
                ),
            )
        )
    return resolutions


def idle_days_first(entry: Dict[str, Any]) -> int:
    """Sort key: longest idle first, so the most obviously abandoned app leads the list."""
    days_idle = entry.get("days_idle")
    return -days_idle if isinstance(days_idle, int) else 0


def describe_unused(entry: Dict[str, Any]) -> str:
    """`Tailscale (195d idle)`, or `never launched` where only the absence of a record dated it."""
    days_idle = entry.get("days_idle")
    idle = "{}d idle".format(days_idle) if isinstance(days_idle, int) else "never launched"
    return "{} ({})".format(entry.get("app"), idle)


# The label on an unused app's `open -a`, so the window's button does not call it an update.
OPEN_APP_LABEL = "open app"


def labeled(entry: Dict[str, Any]) -> ResolutionItem:
    """An unused app's item: `open -a` and its path, labeled as the open it is."""
    path = str(entry.get("path", ""))
    made = item(
        str(entry.get("app", "")),
        path,
        shell_command("open -a", shell_argument(path)) if path else "",
    )
    made["command_label"] = OPEN_APP_LABEL
    return made


def resolve_unused_apps(unused: List[Dict[str, Any]]) -> List[Resolution]:
    """Apps nobody has opened past the threshold: unpatched code, kept by opening, or removed.

    Two remedies. Opening an app is what the disuse check measures, so each item's command is
    `open -a <path>`, labeled `open app`, and a re-check of the row asks the usage sources again
    (`rechecked_unused_apps`). Removing one is the other: `app_removal.attach` adds *Copy Remove
    Command* and *Copy Full Removal* to every item afterwards, never as the row's command,
    because deleting an app is per-app and sometimes wrong even when the dates say otherwise - a
    seasonal tool, a license that is painful to re-issue. The dates are the argument, so each app
    has its own.

    There is no row command: each app is its own decision, and a line opening all of them would
    be a decision to keep all of them.
    """
    if not unused:
        return []
    named = sorted(unused, key=idle_days_first)
    return [
        make_resolution(
            category="unused-apps",
            tier=TIER_PER_ITEM,
            key="unused-apps.unused",
            detail=(
                "Unpatched executable code nobody has opened: "
                + ", ".join(describe_unused(entry) for entry in named)
                + ". Each closes one of two ways. To keep one, open it: munki's usage monitor "
                "records the launch, Spotlight dates it, and an app that is running counts as in "
                "use meanwhile, so Re-check This clears it as soon as it is open. Otherwise "
                "remove it, which ends the liability where a recipe would only manage it; that "
                "part is yours to do by hand."
            ),
            count=len(unused),
            items=[labeled(entry) for entry in named],
            command="",
            command_note=(
                "Each app's command is `open -a` and its path, which launches that application "
                "as double-clicking it in Finder would, and does nothing else. The window's "
                "Open App button does the same through Launch Services, and holding Option "
                "turns it into Reveal in Finder. The removal is each item's Copy Remove Command, "
                "which takes what runs, the app and its receipt's files and lists what it keeps, "
                "and Copy Full Removal, which also takes caches, preferences and data folders: "
                "deleting one is per-app, and the dates cannot tell a seasonal tool from an "
                "abandoned one."
            ),
        )
    ]


def describe_no_install(entry: Dict[str, Any]) -> str:
    """`Zed -> zed-recipes (download,pkg)`, or an explicit marker where no repo owns one.

    With the note where there is one: an app whose `.install` is deprecated, or copies a
    different bundle, is here too, and without it the row reads as "no `.install` exists".
    """
    owner = str(entry.get("download_repo") or "") or "no .download owner"
    types = ",".join(entry.get("available_types", [])[:4]) or "no types"
    note = str(entry.get("recipe_note") or "")
    return "{} -> {} ({}){}".format(entry.get("app"), owner, types, " - " + note if note else "")


# Authoring a recipe is remediation, and this window audits (decision *The window audits; recipe
# authoring is handed to Recipe Robot*): an app with no usable `.install`, or no recipe at all, is
# handed to the tool built to write one. Recipe Robot takes an app path, a Sparkle feed or a
# download URL as its one positional argument; its Mac app accepts no opened documents, only a
# drag onto its window, so the command is always the CLI - the one the app bundles, if that is
# what is installed.
RECIPE_ROBOT_CLI = "recipe-robot"
# Searched beside PATH because launchd hands the daemon /usr/bin:/bin:/usr/sbin:/sbin only.
RECIPE_ROBOT_EXTRA_PATH = ("/usr/local/bin",)
RECIPE_ROBOT_APP_PATHS = ("/Applications/Recipe Robot.app", "~/Applications/Recipe Robot.app")
RECIPE_ROBOT_BUNDLED_CLI = "Contents/Resources/scripts/recipe-robot"
RECIPE_ROBOT_RELEASES = "https://github.com/homebysix/recipe-robot/releases/latest"


def recipe_robot_cli() -> str:
    """The Recipe Robot command to hand over, or "" when it is not installed. Nothing is run."""
    search = os.pathsep.join([os.environ.get("PATH", "")] + list(RECIPE_ROBOT_EXTRA_PATH))
    on_path = shutil.which(RECIPE_ROBOT_CLI, path=search)
    if on_path:
        return on_path
    for app in RECIPE_ROBOT_APP_PATHS:
        bundled = os.path.join(os.path.expanduser(app), RECIPE_ROBOT_BUNDLED_CLI)
        if os.path.isfile(bundled) and os.access(bundled, os.X_OK):
            return bundled
    return ""


def recipe_robot_note(cli: str) -> str:
    """The row note's opening: what the item command does here, installed or not."""
    if cli:
        return (
            "Each item runs Recipe Robot on the installed app; it writes the recipes to its own "
            "output folder (~/Library/AutoPkg/Recipe Robot Output by default), not to autopkg's."
        )
    return (
        "Recipe Robot is not installed here (no `recipe-robot` on PATH or in /usr/local/bin, no "
        "Recipe Robot.app in /Applications or ~/Applications), so each item opens its releases "
        "page; once it is installed the items hand over the command itself."
    )


def unchecked_targets(entries: List[Dict[str, Any]]) -> str:
    """The sentence naming entries whose install target is not verified, or "" when all are.

    Anything but `verified` is named, an empty field included: a map written before targets
    were read has looked at nothing, and silence here would read as having checked.
    """
    notes = [
        str(entry.get("install_target_note") or "{} was not checked".format(entry.get("recipe")))
        for entry in entries
        if entry.get("install_target") != recipe_index.INSTALL_TARGET_VERIFIED
    ]
    if not notes:
        return ""
    return ". What the recipe installs is unverified for {}: {}".format(
        len(notes), "; ".join(notes)
    )


def stale_duplicates(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """(tool, copy) pairs where a copy that never runs is no newer than the one that does.

    An install creates these: putting 15.2.0 into /usr/local/bin leaves 15.1.0 in ~/bin, and the
    shell resolves the new one, so the finding clears while the old binary stays on disk. Nobody
    is harmed by it sitting there, which is why it never fails a light - but it is exactly the
    sort of thing somebody wants swept up once the real work is done.

    A copy that is *newer* than the one running is deliberately not here. That is a different and
    more interesting problem - the shell resolves an older binary than one already installed -
    and calling it a duplicate would bury it.

    A copy on the sealed system volume is not here either, whichever way the versions fall. It
    cannot be removed, it was not left behind by anything done here, and naming it in a list of
    things to sweep up would be offering work that does not exist.

    Nor is a copy the winner resolves to, through a symlink or a wrapper's `exec`
    (`cli_tools.runs_through`): that copy is the one that runs. Versions alone filed AppleGit's
    `/opt/apple-git/bin/git` here, behind the `/usr/local/bin/git` wrapper that execs it.
    """
    pairs: List[Dict[str, Any]] = []
    for tool in tools:
        running = dtcommon.version_key(str(tool.get("version", "")))
        live: Optional[Set[str]] = None
        for copy in tool.get("other_copies") or []:
            version = str(copy.get("version", ""))
            copy_path = str(copy.get("path", ""))
            if not version or on_system_volume(copy_path):
                continue
            if live is None:
                live = cli_tools.runs_through(str(tool.get("path", "")))
            if copy_path in live:
                continue
            if dtcommon.version_key(version) <= running:
                pairs.append({"tool": tool, "copy": copy})
    return pairs


def on_system_volume(path: str) -> bool:
    """Whether this path is one of the OS's own binary directories."""
    return os.path.dirname(path) in cli_tools.SYSTEM_BINARY_DIRS


# Said once, on every row that offers an `rm`, because both halves have bitten: a bulk command
# spanning several deletions is one nobody reads before running, and a copy outside a writable
# directory is a root decision rather than a tidy-up.
REMOVAL_LIMITS = (
    "No bulk command: these are separate decisions, and one `rm` spanning all of them is one "
    "nobody reads before running it. A copy in a directory you cannot write gets no command at "
    "all, because removing it needs root, which is not the same decision as tidying a home "
    "folder."
)


# What an install leaves beside a binary: a man page, and shell completions. Named after the
# tool and under the same prefix, so `~/bin/gh` reaches `~/share/man/man1/gh.1` and nothing
# shared. Listed literally rather than globbed - a removal command has to be a set of paths
# somebody can read before running it, not a pattern that might match somebody else's work.
COMPANION_TEMPLATES = (
    "share/man/man1/{name}.1",
    "share/man/man1/{name}.1.gz",
    "share/zsh/site-functions/_{name}",
    "share/bash-completion/completions/{name}",
    "share/fish/vendor_completions.d/{name}.fish",
)


def removal_command(binary_path: str, name: str) -> str:
    """`rm` for a copy of `name` at `binary_path`, or "" where removal must not be suggested.

    The judgment this encodes: a binary nothing runs, older than the copy that does and sitting
    later in the search order, is the least risky thing in the report to delete - the shell
    already resolves elsewhere, so removing it cannot change what any command does. That is
    worth a command rather than a paragraph saying somebody else should type one. Decision 92.

    Three cases get no command, because for each of them `rm` would be the wrong answer:

    - the sealed system volume, where it cannot be removed and nothing here put it;
    - a directory the user cannot write, where removal needs root and that is a different
      decision from tidying up a stale copy in a home folder;
    - a path that has stopped existing since the inventory was taken.

    A symlink is removed alone. It owns no man page, and following it to delete what it points
    at would be removing something this row never examined.
    """
    if not binary_path or on_system_volume(binary_path):
        return ""
    directory = os.path.dirname(binary_path)
    if not os.path.lexists(binary_path) or not os.access(directory, os.W_OK):
        return ""
    targets = [binary_path]
    if not os.path.islink(binary_path) and os.path.basename(directory) == "bin":
        prefix = os.path.dirname(directory)
        for template in COMPANION_TEMPLATES:
            companion = os.path.join(prefix, template.format(name=name))
            if os.path.isfile(companion):
                targets.append(companion)
    return shell_command("rm", *[shell_argument(target) for target in targets])


def newer_copies_not_running(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """(tool, copy) pairs where something newer is installed but earlier-path loses to it.

    Rarer and worth its own words: the machine already has the version somebody wanted and the
    shell is not using it, so the fix is a path question rather than an install. Not for a copy
    a version manager keeps: the manager put it first, and the row's advice is to remove it.
    """
    pairs: List[Dict[str, Any]] = []
    for tool in tools:
        if tool.get("owner") in cli_tools.VERSION_MANAGERS:
            continue
        running = dtcommon.version_key(str(tool.get("version", "")))
        for copy in tool.get("other_copies") or []:
            version = str(copy.get("version", ""))
            if version and dtcommon.version_key(version) > running:
                pairs.append({"tool": tool, "copy": copy})
    return pairs


def redundant_os_duplicates(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Tracked copies no newer than the OS's own copy of the same tool.

    Equal counts as redundant: identical version, and Apple's build is universal, SIP-protected
    and patched by somebody else. Strictly newer does not - installing a jq newer than the one
    macOS ships is a deliberate act, and reporting it as clutter would be second-guessing it.
    """
    return [
        tool
        for tool in tools
        if tool.get("os_bundled_at")
        and tool.get("os_bundled_version")
        # A version manager's copy wins because the manager put it first; it is not clutter.
        and tool.get("owner") not in cli_tools.VERSION_MANAGERS
        and dtcommon.version_key(str(tool.get("version", "")))
        <= dtcommon.version_key(str(tool.get("os_bundled_version", "")))
    ]


# autopkg's own answer to where it looks for overrides, and its default when the preference is
# unset. Read from autopkg's domain rather than from our config because the question is what
# *autopkg* will resolve when the command runs - a file in a directory it does not search is not
# an override. `checks_autopkg` answers a wider version of this and cannot be imported here: it
# imports this module, so the dependency only runs one way.
AUTOPKG_DOMAIN = "com.github.autopkg"
AUTOPKG_DEFAULT_OVERRIDE_DIR = "~/Library/AutoPkg/RecipeOverrides"


def resolvable_override_stems() -> Dict[str, str]:
    """Lower-cased `<Base>.<type>` for every override on disk, to what `autopkg run` should name.

    The value is the override's `Identifier`, or its exact file stem where that cannot be read.
    Membership is case-insensitive because a person types either case; the name handed over is
    not, because autopkg resolves names case-sensitively and a near miss runs the public recipe.
    """
    preferences = dtcommon.read_user_domain(AUTOPKG_DOMAIN, ("RECIPE_OVERRIDE_DIRS",))
    configured = preferences.get("RECIPE_OVERRIDE_DIRS") or [AUTOPKG_DEFAULT_OVERRIDE_DIR]
    if isinstance(configured, str):
        configured = [configured]
    stems: Dict[str, str] = {}
    for directory in configured:
        expanded = os.path.expanduser(str(directory))
        if not os.path.isdir(expanded):
            continue
        for entry_name in os.listdir(expanded):
            stem = override_stem(entry_name)
            if not stem:
                continue
            override_path = os.path.join(expanded, entry_name)
            identifier = read_override_identifier(override_path)
            stems[stem.lower()] = identifier or stem
    return stems


def added_recipe_repos() -> Set[str]:
    """Lower-cased names of every recipe repo autopkg can search right now, prefix stripped.

    `checks_autopkg.configured_repos`, which cannot be imported here; `test_recheck_guarantee`
    pins the two to the same answer. Named in either preference list *and* present on disk,
    because a preference naming a directory that was never restored is not a repo anybody can
    read a recipe from.
    """
    preferences = read_autopkg_preferences(AUTOPKG_REPO_KEYS)
    candidates = [str(key) for key in preferences.get("RECIPE_REPOS") or {}]
    candidates += [str(entry) for entry in preferences.get("RECIPE_SEARCH_DIRS") or []]
    # The directory name minus `com.github.autopkg.`, for each entry that exists on disk.
    return {
        os.path.basename(candidate)[len(RECIPE_REPO_PREFIX) :].lower()
        for candidate in candidates
        if os.path.basename(candidate).startswith(RECIPE_REPO_PREFIX)
        and os.path.isdir(os.path.expanduser(candidate))
    }


def closable_items(
    closable: List[Dict[str, Any]],
    override_stems: Mapping[str, str],
    anchors: Optional[Mapping[str, str]] = None,
    not_reread: Optional[Mapping[str, str]] = None,
    unmeasured: Optional[Dict[str, str]] = None,
) -> List[ResolutionItem]:
    """One item per command, because tools one install recipe ships close together.

    `aws` and `aws_completer` are one package and one `autopkg run`; as two items they read as
    two pieces of work and hand over the same command twice. The item keeps the first tool's
    path, or the path a narrowed re-check asked about where `anchors` ({install stem: path})
    names one, so the item it asked about is still found when the tool at that path cleared and
    a sibling did not. A re-check re-reads every tool in the group (`refresh_scope`), so the item
    clears only when each tool in it was measured current.

    `not_reread` is {tool path: why} from the re-check; an item every tool of which is in it goes
    into `unmeasured` under the item's path, and an item with one tool still measured behind
    does not, because that one is open on a measurement.
    """
    by_command: Dict[str, List[Dict[str, Any]]] = {}
    for tool in sorted(closable, key=lambda entry: str(entry.get("name", ""))):
        # Pinned to the release that cooled where light 3 kept a copy of it (`hold_rows`).
        command = hold_rows.pinned_command(cli_install_command(tool, override_stems), tool)
        by_command.setdefault(command, []).append(tool)
    found: List[ResolutionItem] = []
    for command, group in by_command.items():
        path = (anchors or {}).get(install_stem(group[0]), str(group[0].get("path", "")))
        # A list comprehension over the tools in this item that the re-check could not read.
        unread = [tool for tool in group if str(tool.get("path", "")) in (not_reread or {})]
        if unmeasured is not None and unread and len(unread) == len(group):
            names = [str(tool.get("name", "")) for tool in group]
            reason = (not_reread or {})[str(group[0].get("path", ""))]
            unmeasured[path] = (
                reason
                if names == [os.path.basename(path)]
                else "{}: {}".format(", ".join(names), reason)
            )
        found.append(grouped_cli_item(group, path, command))
    return found


def grouped_cli_item(group: List[Dict[str, Any]], path: str, command: str) -> ResolutionItem:
    """The item for the tools one command closes, its count said within the first few words.

    Naming each tool with its two figures and the download note made `aws ... (stated by the
    package its recipe downloads), aws_completer ...`, and the window's column cut it after the
    first tool, so the second was never seen and a heading counting 2 sat over one row reading
    as one tool. So the name counts the tools: `aws and aws_completer 2.44.3 -> 2.44.5` when
    every tool has the same two figures, `aws and 2 more 2.44.3 -> 2.44.5` for three or more,
    and `aws 2.44.3 -> 2.44.5 and 1 more` when their figures differ. The item's `detail` lists
    every tool with its own figures and states the download note once. One tool keeps the name
    it always had, and no `detail`. The path and command are untouched, and they are what
    selection, re-check and the struck-through history match an item by.
    """
    first = group[0]
    if len(group) == 1:
        return item(
            "{} {} -> {}".format(first.get("name"), first.get("version"), upstream_figure(first)),
            path,
            command,
        )
    # A set comprehension of each tool's installed and upstream figures, to see if they agree.
    figures = {(str(tool.get("version")), str(tool.get("upstream_version"))) for tool in group}
    movement = "{} -> {}".format(first.get("version"), first.get("upstream_version"))
    if len(figures) > 1:
        name = "{} {} and {} more".format(first.get("name"), movement, len(group) - 1)
    elif len(group) == 2:
        name = "{} and {} {}".format(first.get("name"), group[1].get("name"), movement)
    else:
        name = "{} and {} more {}".format(first.get("name"), len(group) - 1, movement)
    # A list comprehension: whether each tool's upstream figure is its download's statement.
    from_download = [upstream_from_download(tool) for tool in group]
    stated_once = all(from_download)
    # A generator over every tool, each with its two figures; the download note per tool only
    # when not all of them share it.
    listed = ", ".join(
        "{} {} -> {}".format(
            tool.get("name"), tool.get("version"), upstream_figure(tool, note=not stated_once)
        )
        for tool in group
    )
    made = item(name, path, command)
    made["detail"] = listed + (". " + DOWNLOAD_STATED_ALL if stated_once else "")
    return made


def cli_install_command(tool: Dict[str, Any], override_stems: Mapping[str, str]) -> str:
    """The command that actually advances this tool, which is not always `make-override`.

    `make-override` refuses to overwrite an existing override, so handing it over for a tool
    whose override was created months ago is handing over a command that errors. Both tools in
    this row on the machine this was written against - `GitHubCLI.install` and `git-lfs.install`
    - already had one, so the row offered two failures and described them as the fix.

    Where the override exists the run *is* the whole remediation, which is also why the row can
    be one command rather than two. Where it does not, creating it comes first, and the
    architecture edit belongs between the two steps rather than chained onto them.
    """
    # `install_recipe`, not `<recipe>.install`: the tool's key and the install recipe's name
    # are different strings the moment a tool is matched by its product name or through a
    # parent chain - `autopkg` is published as `AutoPkg-Release`, `ffmpeg` per architecture -
    # and composing the two offered `autopkg run autopkg.install`, which resolves to nothing.
    stem = install_stem(tool)
    # The run names the override's identifier, never the stem: autopkg matches names
    # case-sensitively, so a stem one letter off resolves to the public recipe and its defaults.
    if stem.lower() in override_stems:
        return shell_command("autopkg run", shell_argument(override_stems[stem.lower()]))
    return shell_command("autopkg make-override", shell_argument(stem))


# Only a tool the light actually judged may be re-judged here. Everything else in the inventory
# is *discovered* rather than tracked: the light read it with `buildinfo_only`, which never
# executes anything, and recorded no upstream figure to compare against. Re-reading those with
# the executing reader ran 40 binaries nobody asked to run - `gpg`, `terraform`, `aws`, `yt-dlp`
# among them - and invented findings out of junk comparisons, `gpg 2.4.7` against GPGSuite's
# `2023.3` being the clearest. `os-owned` is excluded for the same reason in reverse: macOS's
# own copy is deliberately never compared.
REFRESHABLE_CURRENCIES = (
    cli_tools.CURRENCY_BEHIND,
    cli_tools.CURRENCY_CURRENT,
    cli_tools.CURRENCY_OTHER_LINE,
)


# Said once under an item whose every tool's upstream figure is its download's statement.
DOWNLOAD_STATED_ALL = "Each upstream version is stated by the package its recipe downloads."


def upstream_from_download(tool: Mapping[str, Any]) -> bool:
    """Whether the check printed no version, so the figure is what its download's package states."""
    return str(tool.get("upstream_source", "")).startswith(cli_tools.DOWNLOAD_SOURCE_PREFIX)


def upstream_figure(tool: Mapping[str, Any], note: bool = True) -> str:
    """A tool's upstream version, dated when GitHub refused this run's ask and an old one stood.
    `note` False leaves out the download note, for a list that states it once."""
    figure = str(tool.get("upstream_version", ""))
    carried = str(tool.get("upstream_carried_from_utc") or "")
    if note and upstream_from_download(tool):
        figure += " (stated by the package its recipe downloads)"
    if not carried:
        return figure
    return "{} (as fetched {}; {})".format(
        figure,
        carried,
        github_budget.carried_because(str(tool.get("upstream_refused") or ""), REFUSED_ASK),
    )


def install_stem(tool: Mapping[str, Any]) -> str:
    """`<install recipe>.<type>`: the recipe one command runs, shared by every tool it ships."""
    return "{}.{}".format(
        tool.get("install_recipe") or tool.get("recipe"),
        (tool.get("installable_types") or [""])[0],
    )


def refresh_scope(tools: List[Dict[str, Any]], only_path: str) -> Set[str]:
    """The paths a re-check re-reads: every tool when `only_path` is empty, else that tool and
    every tool its install recipe also ships.

    A row's item stands for every tool one command closes - `aws` and `aws_completer` are one
    item under `aws`'s path - so re-reading the named path alone left the sibling at the light's
    figure while the item it belonged to was answered for.
    """
    if not only_path:
        return {str(tool.get("path", "")) for tool in tools}
    # A list comprehension over the asked tool's install stem; empty when the path names none.
    stems = [
        install_stem(tool)
        for tool in tools
        if str(tool.get("path", "")) == only_path and tool.get("installable_types")
    ]
    # A set comprehension: the asked path, and every installable tool sharing its stem.
    return {only_path} | {
        str(tool.get("path", ""))
        for tool in tools
        if stems and tool.get("installable_types") and install_stem(tool) in stems
    }


# Why a judged tool's installed version is kept rather than re-judged on a re-check.
NOT_REREAD = "no source the light reads it from answered again"


def refresh_installed_versions(
    tools: List[Dict[str, Any]],
    only_path: str = "",
    unmeasured: Optional[Dict[str, str]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Re-read installed versions from disk and re-derive currency, for the judged tools only.

    The half of a cli-tools finding that is answerable without the network, and the half
    somebody is asking about after running a recipe: the upstream figure needed a network call
    and stays as the light measured it, while the installed figure is a read of a file the
    install just replaced. Without this, a re-check after a successful
    `autopkg run git-lfs.install` compared the *old* version against upstream and reported the
    finding still open, which is the button appearing not to work.

    `only_path` narrows it to one binary and the tools its install recipe also ships, which is
    what the window sends when a row is highlighted; see `refresh_scope`. Empty means every
    judged tool, which is what a finding-level re-check needs.

    Read in the light's order and under its execution boundary, because a re-check that reads a
    tool another way answers a different question: build info, an app bundle, the `pkgutil
    --file-info` receipt and a path token first, running nothing; a tool the operator named in
    `AutopkgCliTools` then reaches its version flag, as `inventory` lets it; the receipt sweep
    of every bill of materials next, for whatever is still unanswered; and a discovered tool's
    version flag last, only under `AutopkgCliExecuteVersionFlag` and a Team ID signature, as
    `resolve_unknown_versions` allows. `aws_completer` is why the sweep is here: its package
    claims it only in the bill of materials and its `--version` prints nothing, so a re-check
    without the sweep kept it at the light's figure and called the finding still open after the
    install had fixed it. The sweep is not cached here, since a re-check exists to see the change.

    A tool that no source answers keeps its record, and its path goes into `unmeasured`: kept,
    not re-judged, which a re-check reports as *not verified* rather than *still open*.
    """
    settings = config or {}
    named = set(settings.get("autopkg", {}).get("cli_tools", cli_tools.TRACKED_DEFAULT))
    may_flag = bool(settings.get("autopkg", {}).get("cli_execute_version_flag", False))
    scope = refresh_scope(tools, only_path)
    eligible = [
        index
        for index, tool in enumerate(tools)
        if str(tool.get("path", ""))
        and os.path.exists(str(tool.get("path", "")))
        and str(tool.get("path", "")) in scope
        and str(tool.get("currency", "")) in REFRESHABLE_CURRENCIES
        and str(tool.get("upstream_version", ""))
    ]
    # A file that is gone is `prune_vanished_items`' question, not this one.
    readings: Dict[int, Tuple[str, str, str]] = {}
    for index in eligible:
        tool = tools[index]
        path = str(tool.get("path", ""))
        # A receipt the light refused as another package's stays refused: read past it, or the
        # wrapper's version comes back on the re-check and the row closes on a figure the light
        # already rejected.
        receipt_reader = cli_tools.no_receipt if tool.get("receipt_refused") else None
        if str(tool.get("name", "")) in named:
            readings[index] = cli_tools.read_version(path, receipt_reader)
        else:
            readings[index] = cli_tools.buildinfo_only(path, receipt_reader)
    # A bundle's version the light completed from its receipt (`cli_tools.adopt_receipt_builds`)
    # is completed again, from the same package only, or MacAdmins Python's 3.15.1 would read as
    # behind the 3.15.1.80795 the light found it current at.
    for index in eligible:
        recorded = str(tools[index].get("receipt_package", "") or "")
        bundle_version, source, _ = readings[index]
        if source != binary_version.SOURCE_BUNDLE or not recorded or not bundle_version:
            continue
        version, package_id = binary_version.receipt_for(
            str(tools[index].get("path", "")), dtcommon.run
        )
        if package_id == recorded and version.startswith(bundle_version + "."):
            readings[index] = (version, binary_version.SOURCE_RECEIPT, "")
    # A list comprehension: what nothing cheaper answered with a release, receipt not refused.
    unswept = [
        index
        for index in eligible
        if not binary_version.release_shaped(readings[index][0])
        and not tools[index].get("receipt_refused")
    ]
    if unswept:
        swept = binary_version.receipts_from_boms(
            [str(tools[index].get("path", "")) for index in unswept], dtcommon.run
        )
        for index in unswept:
            version, package_id = swept.get(str(tools[index].get("path", "")), ("", ""))
            recorded = str(tools[index].get("receipt_package", "") or "")
            # Only the package the light accepted for this file: another one is a package the
            # light never tested with `receipt_refusal`, so its figure is not taken on trust.
            if binary_version.release_shaped(version) and (not recorded or package_id == recorded):
                readings[index] = (version, binary_version.SOURCE_RECEIPT_BOM, "")
    refreshed = list(tools)
    for index in eligible:
        tool = tools[index]
        path = str(tool.get("path", ""))
        version, source, _ = readings[index]
        if (
            not version
            and may_flag
            and str(tool.get("name", "")) not in named
            and str(tool.get("signing", "")) not in cli_tools.UNATTRIBUTED_SIGNING
        ):
            version, source, _ = cli_tools.read_version(path, cli_tools.no_receipt)
        if not version:
            if unmeasured is not None:
                unmeasured[path] = NOT_REREAD
            continue
        updated = dict(tool)
        updated["version"] = version
        updated["version_source"] = source
        updated["currency"] = cli_tools.tool_currency(
            version, str(tool.get("upstream_version", "")), tool
        )
        refreshed[index] = updated
    return refreshed


def manager_figures(tool: Mapping[str, Any]) -> str:
    """Both figures of a version manager's tool, each with where it was read.

    With a mirror, the figure compared is the mirror index's and the recipe's stands beside it,
    so a mirror behind nodejs.org shows on the row; the mirror is named only redacted.
    """
    manager = tool.get("manager") or {}
    installed = "{} {} ({}, {} in {})".format(
        tool.get("name"),
        tool.get("version"),
        tool.get("version_source") or "no source",
        tool.get("owner"),
        manager.get("version_dir", ""),
    )
    if tool.get("upstream_source") != nvm_mirror.UPSTREAM_SOURCE:
        return "{} -> {} ({}'s check)".format(
            installed, upstream_figure(tool), cli_tools.check_target(tool)
        )
    recipe = str(manager.get("recipe_version") or "")
    return "{} -> {} ({}, at {}, from {}); nodejs.org states {} ({}'s check){}".format(
        installed,
        tool.get("upstream_version") or "unknown",
        nvm_mirror.INDEX_WORDS,
        manager.get("mirror"),
        MIRROR_SOURCE_WORDS.get(str(manager.get("mirror_source")), "?"),
        recipe or "nothing",
        cli_tools.check_target(tool),
        "; " + str(manager["mirror_note"]) if manager.get("mirror_note") else "",
    )


# How a row names where the mirror came from.
MIRROR_SOURCE_WORDS = {
    nvm_mirror.SOURCE_PREFERENCE: "downtimer's NvmNodejsOrgMirror setting",
    nvm_mirror.SOURCE_LOGIN_SHELL: "NVM_NODEJS_ORG_MIRROR in your login shell",
}
NO_MIRROR_SENTENCE = (
    "nvm here has no mirror configured - neither downtimer's NvmNodejsOrgMirror setting "
    "(Settings → Dependencies → nvm download mirror) nor NVM_NODEJS_ORG_MIRROR in your login "
    "shell - so `nvm install` downloads from nodejs.org."
)


def manager_update_command(
    tool: Mapping[str, Any], tools: Sequence[Mapping[str, Any]], mirror: Optional[str] = ""
) -> str:
    """The version manager's own update for a tool behind within its release line, or "".

    nvm is a shell function, so the line sources `nvm.sh` from the manager's own directory
    first. It installs the measured figure rather than the line's newest at run time, so the
    links re-pointed after it name a directory the install made; nvm's `default` alias names a
    line, not a version, and follows by itself. Every search-path link into the old version's
    directory is re-pointed, `npm`'s beside `node`'s, from all the tools kept there.

    `mirror` is `cli_tools.command_mirror_for_record`'s answer: the setting's mirror with
    `nvm_mirror.CREDENTIAL_PLACEHOLDER` for its credential, "" for a login shell's mirror or
    none, and None for no command. A record naming the setting's mirror with none handed in gets
    no command: without the variable the install would download from nodejs.org, which is the
    source the operator chose a mirror to avoid.
    """
    if tool.get("currency") != cli_tools.CURRENCY_BEHIND:
        return ""
    return nvm_install_command(tool, tools, str(tool.get("upstream_version", "")), mirror)


def manager_line_command(
    tool: Mapping[str, Any], tools: Sequence[Mapping[str, Any]], mirror: Optional[str] = ""
) -> str:
    """nvm's move to the mirror's newer release line, its `default` alias with it, or ""."""
    newer = str((tool.get("manager") or {}).get("mirror_newer_line") or "")
    return nvm_install_command(tool, tools, newer, mirror, move_default=True)


def nvm_install_command(
    tool: Mapping[str, Any],
    tools: Sequence[Mapping[str, Any]],
    target: str,
    mirror: Optional[str],
    move_default: bool = False,
) -> str:
    """Source nvm, install `target` reinstalling the global packages, re-point every link, and
    with `move_default` point nvm's `default` alias at `target`'s line."""
    manager = tool.get("manager") or {}
    if tool.get("owner") != "nvm" or not manager.get("version_dir") or not target:
        return ""
    if mirror is None:
        return ""
    if manager.get("mirror_source") == nvm_mirror.SOURCE_PREFERENCE and not mirror:
        return ""
    installed = cli_tools.version_shaped(str(tool.get("version", "")))
    upstream = cli_tools.version_shaped(target)
    version_dir = str(manager["version_dir"])
    next_dir = os.path.join(os.path.dirname(version_dir), "v" + upstream)
    steps = [
        shell_command(".", shell_argument(os.path.join(str(manager.get("home", "")), "nvm.sh"))),
        # A credential is never written: the setting's mirror carries the placeholder the app
        # fills at copy time, and a login shell's mirror is the paste shell's own export.
        shell_command(
            nvm_mirror.VARIABLE + "=" + shell_argument(mirror) if mirror else "",
            "nvm install",
            shell_argument(upstream),
            shell_argument("--reinstall-packages-from=" + installed),
        ),
    ]
    if move_default:
        steps.append(shell_command("nvm alias default", shell_argument(upstream.split(".")[0])))
    # A set comprehension over every link the tools in this version directory recorded.
    links = sorted(
        {
            (str(link["link"]), str(link["within"]))
            for other in tools
            if (other.get("manager") or {}).get("version_dir") == version_dir
            for link in (other.get("manager") or {}).get("links") or []
        }
    )
    for link, within in links:
        steps.append(
            shell_command(
                "ln -sfn", shell_argument(os.path.join(next_dir, within)), shell_argument(link)
            )
        )
    return " && ".join(steps)


def resolve_manager_tools(
    managed: List[Dict[str, Any]],
    tools: List[Dict[str, Any]],
    mirror_for: Optional[Callable[[Mapping[str, Any]], Optional[str]]] = None,
) -> List[Resolution]:
    """A version manager's tools that differ from upstream, with the manager's own update.

    Flagged whichever way they differ, both figures and their sources on the row: behind within
    the line the manager keeps blocks, because `manager_update_command` closes it; behind with
    no such command, on an older release line, or newer than the mirror's newest, is reported
    and blocks nothing. A mirror that could not be read is its own row, unknown and blocking
    nothing; a newer release line on the mirror is an optional row with nvm's move to it. No
    recipe command reaches any of them: an install would shadow the manager's copy or be
    shadowed by it.

    `mirror_for` answers the mirror a tool's install command sets,
    `cli_tools.command_mirror_for_record`'s answer; none means no record's mirror can be read
    back, so a mirrored tool gets no command rather than one without its mirror.
    """

    def raw(tool: Mapping[str, Any]) -> Optional[str]:
        if mirror_for:
            return mirror_for(tool)
        return None if (tool.get("manager") or {}).get("mirror_source") else ""

    found: List[Resolution] = []
    behind = [tool for tool in managed if tool.get("currency") == cli_tools.CURRENCY_BEHIND]
    closable = [tool for tool in behind if manager_update_command(tool, tools, raw(tool))]
    reported = [tool for tool in managed if tool not in closable and tool in behind] + [
        tool
        for tool in managed
        if tool.get("currency") == cli_tools.CURRENCY_OTHER_LINE
        or (
            tool.get("currency") == cli_tools.CURRENCY_CURRENT
            and tool.get("upstream_source") == nvm_mirror.UPSTREAM_SOURCE
            and mirror_disagrees(tool)
        )
    ]
    unread = [
        tool
        for tool in managed
        if tool.get("upstream_source") == nvm_mirror.UPSTREAM_SOURCE
        and tool.get("currency") == cli_tools.CURRENCY_UNKNOWN
    ]
    by_name = lambda entry: str(entry.get("name", ""))  # noqa: E731 - a sort key, used thrice
    if closable:
        mirrored = [tool for tool in closable if (tool.get("manager") or {}).get("mirror")]
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_READ_OUTPUT,
                # Closable by the command on each item, so it blocks as any closable behind does.
                blocks_light=True,
                key="cli-tools.behind-within-line",
                detail=(
                    "Each runs from a version manager's directory, so the manager decides which "
                    "copy your shell finds and the update is the manager's own: install the "
                    "newer version into it, reinstall the global packages, and re-point the "
                    "links on your search path that name the old version's directory. No "
                    "recipe is offered, because its install would sit beside the manager's copy "
                    "and one of the two would shadow the other. {}".format(
                        "The figure is your mirror's index.tab, the list nvm installs from. "
                        "A mirror from downtimer's setting is set by the command for its one "
                        "install, its credential shown masked and filled from your login "
                        "keychain when you copy it; a mirror from your login shell is not "
                        "named, because the shell you paste into exports it."
                        if len(mirrored) == len(closable)
                        else NO_MIRROR_SENTENCE
                    )
                ),
                count=len(closable),
                items=[
                    item(
                        manager_figures(tool),
                        str(tool.get("path", "")),
                        manager_update_command(tool, tools, raw(tool)),
                    )
                    for tool in sorted(closable, key=by_name)
                ],
                command="",
                command_note=(
                    "One line per tool, run in a terminal: it sources the manager, installs, "
                    "and re-points each link only if the install succeeded. " + REHASH_NOTE
                ),
            )
        )
    if reported:
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_PER_ITEM,
                # Reported, not failed: the line is the operator's choice, and no command here
                # moves it without making that choice for them.
                blocks_light=False,
                key="cli-tools.version-manager-differs",
                detail=(
                    "Each runs from a version manager's directory and differs from the newest "
                    "release it is compared with: behind where no manager command is known "
                    "here, on an older release line, which the manager keeps until you choose "
                    "another, or where your mirror's index and nodejs.org disagree, which the "
                    "item states with both figures. No recipe is offered: its install would "
                    "fight the manager for which copy runs."
                ),
                count=len(reported),
                items=[
                    item(manager_figures(tool), str(tool.get("path", "")))
                    for tool in sorted(reported, key=by_name)
                ],
                command="",
                command_note="No command: moving to another release line is your choice, made "
                "with the manager's own install, and a mirror's index that disagrees with "
                "nodejs.org is the mirror's to settle.",
            )
        )
    if unread:
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_PER_ITEM,
                # Unknown is not behind: nothing was measured, so nothing here can fail a light.
                blocks_light=False,
                key="cli-tools.mirror-not-compared",
                detail=(
                    "The mirror nvm installs from is configured, and its index did not answer "
                    "for the installed release line, so whether these are current is unknown. "
                    "nodejs.org's figure is not used in its place: it is not what nvm here can "
                    "install. Check the mirror's URL and token in Settings → Dependencies, or "
                    "NVM_NODEJS_ORG_MIRROR in your login shell, then re-check."
                ),
                count=len(unread),
                items=[
                    item(
                        "{}: {}".format(manager_figures(tool), tool.get("upstream_unread")),
                        str(tool.get("path", "")),
                    )
                    for tool in sorted(unread, key=by_name)
                ],
                command="",
                command_note="No command: the fix is the mirror's URL or token, which only you "
                "have.",
            )
        )
    moves = [tool for tool in managed if manager_line_command(tool, tools, raw(tool))]
    if moves:
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_READ_OUTPUT,
                # A newer line is a choice, not a fault: the installed line may be the one wanted.
                blocks_light=False,
                key="cli-tools.newer-line-on-mirror",
                detail=(
                    "Your mirror's index lists a newer major release than the line nvm keeps "
                    "here. Moving is your choice: projects pinned to the current line may not "
                    "run on the next. Each command installs the mirror's newest from it, points "
                    "nvm's default alias at the new line and re-points your search-path links."
                ),
                count=len(moves),
                items=[
                    item(
                        "{} {} -> {} on the mirror".format(
                            tool.get("name"),
                            tool.get("version"),
                            (tool.get("manager") or {}).get("mirror_newer_line"),
                        ),
                        str(tool.get("path", "")),
                        manager_line_command(tool, tools, raw(tool)),
                    )
                    for tool in sorted(moves, key=by_name)
                ],
                command="",
                command_note="One line per tool, run in a terminal, if you want the newer line. "
                + REHASH_NOTE,
            )
        )
    return found


def mirror_disagrees(tool: Mapping[str, Any]) -> bool:
    """Whether a current tool's mirror figure and nodejs.org's differ, or it is past the mirror."""
    manager = tool.get("manager") or {}
    recipe = cli_tools.version_shaped(str(manager.get("recipe_version") or ""))
    mirror = cli_tools.version_shaped(str(tool.get("upstream_version") or ""))
    return bool(manager.get("mirror_note")) or bool(recipe and mirror and recipe != mirror)


def resolve_cli_tools(
    status_path: str,
    refresh_versions: bool = False,
    refresh_path: str = "",
    unmeasured: Optional[Dict[str, str]] = None,
    config: Optional[Dict[str, Any]] = None,
) -> List[Resolution]:
    """Bare `$PATH` binaries: those behind upstream, and those we cannot check yet.

    These belong in the same bucket as an app with no `.install` override - work somebody has to
    do - so they are resolutions rather than detail lines. Reads the inventory the light
    publishes; nothing here re-runs autopkg.

    `refresh_versions` re-reads the installed side from disk first, which is what a re-check
    needs and what a report build must not do: the light's inventory is one consistent pass, and
    quietly re-reading versions while assembling it would make the report disagree with the
    artifact it was built from. `refresh_path` narrows that to one binary, so a re-check launched
    from a highlighted row touches nothing the row's item does not list. A re-check also re-reads
    each orphaned launcher, and fills `unmeasured` with the launchers and the items it could not
    read again: kept at the light's figure, and reported as not verified rather than open.
    """
    path = os.path.join(os.path.dirname(status_path), CLI_TOOLS_FILENAME)
    try:
        with open(path) as handle:
            inventory = json.load(handle)
    except (OSError, ValueError):
        return []
    tools = [tool for tool in inventory.get("tools", []) if isinstance(tool, dict)]
    found: List[Resolution] = []
    # Listings rather than comparisons, so neither waits on a tool being found.
    orphans = [entry for entry in inventory.get("orphans") or [] if isinstance(entry, dict)]
    if refresh_versions:
        orphans = orphans_still_there(orphans, refresh_path, unmeasured)
    found.extend(resolve_orphans(orphans))
    found.extend(resolve_path_duplicates(inventory.get("search_path_duplicates") or []))
    if not tools:
        return found
    # {tool path: why} for the judged tools a re-check could not read again.
    not_reread: Dict[str, str] = {}
    if refresh_versions:
        tools = refresh_installed_versions(tools, refresh_path, not_reread, config)
    # The asked path stands for its install recipe's item, whichever of its tools is still behind.
    # A dict comprehension from the asked tool's install stem to the path the window sent.
    anchors = {
        install_stem(tool): refresh_path
        for tool in tools
        if refresh_path and str(tool.get("path", "")) == refresh_path
    }

    install_dir = CLI_INSTALL_DIR_DEFAULT
    # The order the inventory resolved against, published beside the tools so this cannot drift
    # from it. Empty means the order is unknown, and everything then reads as not-closable.
    search_path = [str(entry) for entry in (inventory.get("search_path") or [])]
    # No filter for Apple's own binaries here: cli_tools never compares them, so none can
    # arrive marked behind. The sealed system volume is not this tool's business.
    artifacts.unhandled(
        "cli tool currency",
        [str(tool.get("currency", "")) for tool in tools],
        CURRENCY_REPORTED + CURRENCY_QUIET,
    )
    # A version manager's tools first: whatever recipe exists, its install would fight the
    # manager for which copy runs, so only the manager's own update is offered for them.
    managed = [tool for tool in tools if tool.get("owner") in cli_tools.VERSION_MANAGERS]
    # The raw mirror is read again from where the record says it came from, for the command
    # alone; with no config, none can be, and a mirrored tool gets no command.
    settings = config
    found.extend(
        resolve_manager_tools(
            managed,
            tools,
            (lambda tool: cli_tools.command_mirror_for_record(tool.get("manager"), settings))
            if settings is not None
            else None,
        )
    )
    behind = [
        tool
        for tool in tools
        if tool.get("currency") == cli_tools.CURRENCY_BEHIND and tool not in managed
    ]
    installable = [tool for tool in behind if tool.get("installable_types")]
    manual = [tool for tool in behind if not tool.get("installable_types")]
    found.extend(
        resolve_installable_behind(
            installable, install_dir, search_path, anchors, not_reread, unmeasured
        )
    )
    found.extend(resolve_stale_copies(tools))
    found.extend(resolve_os_redundant(tools))
    found.extend(resolve_behind_without_recipe(manual))
    unmanaged = resolve_unmanaged_cli_tools(tools, install_dir, search_path)
    if unmanaged:
        found.append(unmanaged)
    found.extend(resolve_unadded_recipe_repos(tools))
    # Composed here, from the disk as it is now, so a re-check hands over a command for what is
    # still installed rather than what the light saw. The config names the dependency paths a
    # removal must reset.
    cli_removal.attach_removals(
        found,
        tools,
        search_path,
        os.path.dirname(status_path),
        config=config,
        facts=team_managed.removal_facts(status_path, config or {}),
    )
    return found


def resolve_installable_behind(
    installable: List[Dict[str, Any]],
    install_dir: str,
    search_path: List[str],
    anchors: Dict[str, str],
    not_reread: Dict[str, str],
    unmeasured: Optional[Dict[str, str]],
) -> List[Resolution]:
    """Behind tools with an `.install` recipe, split on whether its install would change what runs.

    Fills `unmeasured` with the tools a re-check could not read that no closable item answers for.
    """
    found: List[Resolution] = []
    # Split on whether running the recipe would change what the shell runs. One that would not
    # is still a real finding - the tool is genuinely old - but it is not one command away, and
    # no light fails over work that cannot be closed by the step being offered. Same treatment
    # as the superseded Apple apps: report it, do not block a light for it.
    closable = [
        tool for tool in installable if install_takes_effect(tool, install_dir, search_path)
    ]
    blocked_by_order = [
        tool for tool in installable if not install_takes_effect(tool, install_dir, search_path)
    ]
    # A list comprehension each: the closable tools light 3's cooldown holds, reported in their own
    # row that blocks nothing, and the rest, which block as before.
    held = [tool for tool in closable if release_holds.is_cooling(tool)]
    closable = [tool for tool in closable if not release_holds.is_cooling(tool)]

    if blocked_by_order:
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_PER_ITEM,
                # Real work, but not work the offered step closes, so no light fails over it.
                blocks_light=False,
                key="cli-tools.behind-install-changes-nothing",
                detail=(
                    "An `.install` recipe exists for each of these and it writes to {}. Your "
                    "copy sits earlier in the search order, so your shell would keep finding "
                    "the old binary and the version reported here would not move. Two steps, "
                    "in this order: remove the earlier copy, then run the recipe. {}".format(
                        install_dir, arch_guidance()
                    )
                ),
                count=len(blocked_by_order),
                command="",
                command_note=(
                    "No command, because the first step removes a binary and that is not "
                    "something this tool does for you."
                ),
                items=[
                    item(
                        "{} {} -> {}".format(
                            tool.get("name"), tool.get("version"), upstream_figure(tool)
                        ),
                        str(tool.get("path", "")),
                    )
                    for tool in sorted(blocked_by_order, key=lambda t: str(t.get("name", "")))
                ],
            )
        )

    if closable:
        # Which command each tool needs depends on whether its override already exists, so the
        # directories autopkg searches are read once here rather than per tool.
        override_stems = resolvable_override_stems()
        ready_to_run = [
            tool
            for tool in closable
            if cli_install_command(tool, override_stems).startswith("autopkg run")
        ]
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_READ_OUTPUT,
                key="cli-tools.behind-installable",
                detail=(
                    "An `.install` recipe exists and it writes to {}, which your shell searches "
                    "no later than where each of these sits - so after the install, the copy "
                    "your shell finds is the new one, and an older copy elsewhere stays until "
                    "it is removed. "
                    "{} of {} already have an override, and for those the row hands over the "
                    "run itself, because that is the whole remediation. {}".format(
                        install_dir, len(ready_to_run), len(closable), arch_guidance()
                    )
                ),
                count=len(closable),
                items=closable_items(closable, override_stems, anchors, not_reread, unmeasured),
                command="",
                command_note=(
                    "A row reading `autopkg run` is one command and closes the gap. A row "
                    "reading `autopkg make-override` is the first of two: create it, set `ARCH` "
                    "as described, then `autopkg run <Recipe>.install`. The two steps are not "
                    "chained on purpose, because the architecture edit belongs between them. "
                    "`make-override` is offered only where no override exists - it refuses to "
                    "overwrite one, so offering it for a tool that already has one would hand "
                    "over a command that errors. No bulk command: each lands in whatever "
                    "directory its own recipe targets, and whether that takes effect depends on "
                    "where the current copy sits in your search order. " + REHASH_NOTE
                ),
            )
        )

    if held:
        held_stems = resolvable_override_stems()
        found.append(
            hold_rows.held_cli_row(
                [
                    hold_rows.held_item(
                        "{} {} -> {}".format(
                            tool.get("name"), tool.get("version"), upstream_figure(tool)
                        ),
                        str(tool.get("path", "")),
                        hold_rows.pinned_command(cli_install_command(tool, held_stems), tool),
                        tool,
                    )
                    for tool in sorted(held, key=lambda entry: str(entry.get("name", "")))
                ],
            )
        )

    if unmeasured is not None:
        # The unread tools no closable item stands for keep their own paths; a closable one was
        # answered for by `closable_items`, under its item's path.
        # A set comprehension of the tools a closable item lists, then a dict comprehension of
        # the unread tools outside it.
        listed = {str(tool.get("path", "")) for tool in closable + held}
        unmeasured.update(
            {path: reason for path, reason in not_reread.items() if path not in listed}
        )
    return found


def resolve_stale_copies(tools: List[Dict[str, Any]]) -> List[Resolution]:
    """Copies the shell does not run: superseded, beside Apple's, or newer than what runs."""
    found: List[Resolution] = []
    # Split by what wins, because the reason the loser can go is not the same reason. An install
    # leaving an old binary behind is clutter of this tool's own making; a copy sitting beside
    # the one macOS provides is a maintenance burden somebody volunteered for, and pointing out
    # that Apple already ships it is the more useful thing to say.
    duplicates = stale_duplicates(tools)
    superseded_by_install = [
        pair for pair in duplicates if pair["tool"].get("signing") != cli_tools.SIGNING_APPLE_OS
    ]
    duplicating_the_os = [
        pair for pair in duplicates if pair["tool"].get("signing") == cli_tools.SIGNING_APPLE_OS
    ]
    # Which copy each class is offering to remove, because it is not the same one. For the two
    # stale-duplicate classes it is the copy nothing runs; for the last it is the *older* copy
    # that wins the search order, which is a different proposition and has the rehash note.
    for pairs, key, detail, tier, removes, removal_note in (
        (
            superseded_by_install,
            "cli-tools.superseded-copies",
            "Your shell runs the newer one, so nothing is broken and no light fails over this. "
            "An install is what leaves these behind: the recipe writes to one directory and the "
            "copy it superseded stays where it was. Worth sweeping up once the real work is "
            "done, and worth checking each is not deliberate before removing it.",
            TIER_ONE_COMMAND,
            "copy",
            "Each row removes the copy your shell does not run, plus any man page or "
            "completions installed beside it under the same prefix. What runs is untouched, so "
            "no command changes behavior: the binary being deleted is already shadowed by a "
            "newer one earlier in the search order. Check it is not deliberate first - a "
            "version somebody pinned on purpose looks exactly like this from here.",
        ),
        (
            duplicating_the_os,
            "cli-tools.duplicates-os-copy",
            "Your shell already runs Apple's copy, so this one is doing nothing. It is worth "
            "removing rather than merely tidy: what stays behind is a universal, "
            "SIP-protected binary on the sealed system volume that Apple patches through "
            "softwareupdate, so deleting yours hands the upkeep to somebody else and ends the "
            "question of whether it is current. Check the two builds agree first - `jq -n "
            "'builtins|length'` on each is the quickest equivalence test, since a build can "
            "omit regex support - and keep yours if the difference matters to you.",
            TIER_ONE_COMMAND,
            "copy",
            "Each row removes your copy and any man page beside it. Apple's stays: universal, "
            "SIP-protected, on the sealed system volume, and patched by softwareupdate rather "
            "than by you. Run the equivalence check in the description before copying this - "
            "it is the one thing that can make keeping yours the right answer.",
        ),
        (
            newer_copies_not_running(tools),
            "cli-tools.newer-copy-not-run",
            "The version is already on this Mac and something earlier on the search order wins "
            "instead. That makes this a path question rather than an install: either remove the "
            "older copy that comes first, or reorder the search path so the newer one wins.",
            TIER_PER_ITEM,
            # Deliberately no removal here. The copy to remove would be the one that *runs*,
            # and this class is reached whenever the running copy's version could not be read
            # at all: `version_key("")` is `()`, so anything with a version outranks it.
            # `/usr/local/bin/gpg` is the live example - a root-owned symlink to MacGPG2 whose
            # version read fails - and offering `rm` for it would take gpg off the path
            # entirely on the strength of a comparison against nothing.
            "",
            "No command, and the reason is not squeamishness: the copy to remove here is the "
            "one your shell actually runs, and this row is also where a tool whose version "
            "could not be read ends up, since an unknown version sorts below every known one. "
            "Removing on that basis could take a working command off your path. Reordering the "
            "search path leaves both in place and is the reversible half of the choice. "
            + REHASH_NOTE,
        ),
    ):
        if not pairs:
            continue
        found.append(
            make_resolution(
                walkthrough="remove-shadowed-copy",
                category="cli-tools",
                tier=tier,
                # Neither is a fault. The shell runs a working binary in both cases.
                blocks_light=False,
                key=key,
                detail=detail,
                count=len(pairs),
                command="",
                command_note=(removal_note + " " + REMOVAL_LIMITS if removes else removal_note),
                items=[
                    item(
                        "{} {} at {} (running {} from {})".format(
                            pair["tool"].get("name"),
                            pair["copy"].get("version") or "?",
                            os.path.dirname(str(pair["copy"].get("path", ""))),
                            pair["tool"].get("version") or "?",
                            os.path.dirname(str(pair["tool"].get("path", ""))),
                        ),
                        str(pair["copy"].get("path", "")),
                        # Never a copy a version manager keeps: removing it is the manager's
                        # uninstall, and it may be the copy somebody chose.
                        removal_command(
                            str(pair[removes].get("path", ""))
                            if removes and not pair[removes].get("owner")
                            else "",
                            str(pair["tool"].get("name", "")),
                        ),
                    )
                    for pair in sorted(pairs, key=lambda entry: str(entry["tool"].get("name", "")))
                ],
            )
        )
    return found


def resolve_os_redundant(tools: List[Dict[str, Any]]) -> List[Resolution]:
    """Tracked copies that run instead of the copy macOS ships at the same version or newer."""
    found: List[Resolution] = []
    redundant = redundant_os_duplicates(tools)
    if redundant:
        found.append(
            make_resolution(
                walkthrough="remove-shadowed-copy",
                category="cli-tools",
                tier=TIER_ONE_COMMAND,
                # Hygiene: nothing is stale and nothing is broken, so no light fails over it.
                blocks_light=False,
                key="cli-tools.duplicates-os-binary",
                detail=(
                    "macOS ships these itself, at the same version or newer, and Apple patches "
                    "its own copy. The tracked copy is earlier on the search path, so it is what "
                    "a shell resolves and the OS copy never runs. Removing your copy leaves the "
                    "tool working from a universal, SIP-protected binary somebody else "
                    "maintains. Confirm the two builds agree first - `jq -n 'builtins|length'` "
                    "on each is the quickest equivalence check, since a vendor build can omit "
                    "regex support - and keep your copy if it is deliberately newer."
                ),
                count=len(redundant),
                command="",
                command_note=(
                    "No command is offered: removing a binary is not something this tool does "
                    "for you, and the per-item rows below have the path to remove by hand."
                ),
                items=[
                    item(
                        name="{} {} duplicates {}, which is {}".format(
                            tool["name"],
                            tool.get("version", "?"),
                            tool.get("os_bundled_at", ""),
                            tool.get("os_bundled_version", "?"),
                        ),
                        path=str(tool.get("path", "")),
                    )
                    for tool in sorted(redundant, key=lambda entry: str(entry["name"]))
                ],
            )
        )
    return found


def resolve_behind_without_recipe(manual: List[Dict[str, Any]]) -> List[Resolution]:
    """Behind tools with no recipe that installs: a report, since no command closes them."""
    found: List[Resolution] = []
    if manual:
        found.append(
            make_resolution(
                category="cli-tools",
                tier=TIER_PER_ITEM,
                # No install path exists, so decision 52 keeps this a report: light 3 does not
                # fail over a tool nobody can close with a command.
                blocks_light=False,
                key="cli-tools.behind-no-recipe",
                detail=(
                    "Read from each binary and compared against the version its `.download` "
                    "recipe resolves. The org publishes no `install` or `pkg` for these, so "
                    "there is nothing to run: replacing them means fetching the release by hand, "
                    "and replacing a binary a shell already resolves changes what every later "
                    "command runs. A tool that updates itself has its own verb below."
                ),
                count=len(manual),
                items=[
                    item(
                        "{} {} -> {}".format(
                            tool.get("name"), tool.get("version"), upstream_figure(tool)
                        ),
                        str(tool.get("path", "")),
                        str(tool.get("self_update", "")),
                    )
                    for tool in sorted(manual, key=lambda t: str(t.get("name", "")))
                ],
            )
        )
    return found


def resolve_unadded_recipe_repos(tools: List[Dict[str, Any]]) -> List[Resolution]:
    """Tools that cannot be compared because their `.download` recipe's repo is not added."""
    found: List[Resolution] = []
    # A copy macOS owns, such as /usr/bin/jq, is never compared (cli_tools leaves its upstream
    # unasked), so adding a repo for its recipe would enable nothing.
    blocked = [
        tool
        for tool in tools
        if str(tool.get("recipe_note", "")).startswith("repo not added")
        and tool.get("currency") != cli_tools.CURRENCY_OS_OWNED
        and tool.get("signing") != cli_tools.SIGNING_APPLE_OS
    ]
    if blocked:
        # `autopkg repo-add` is the row's command and it changes nothing in the inventory, so
        # whether it ran is asked of autopkg's preferences. Any one named repo is enough: light
        # 3 compares a tool through whichever of its download recipes it can reach.
        added = added_recipe_repos()
        blocked = [
            tool
            for tool in blocked
            if not any(
                repo.lower() in added for repo in repo_alternatives(str(tool["recipe_note"]))
            )
        ]
    if blocked:
        # Each note lists the repos containing one of the tool's `.download` recipes, any one of
        # which is enough. Joined whole they became one quoted argument per tool -
        # `autopkg repo-add 'NickETH-recipes, bnpl-recipes'` names a repo that does not exist -
        # so the alternatives are split, and the row adds the fewest repos that cover them all.
        alternatives = {
            str(tool.get("name", "")): repo_alternatives(str(tool["recipe_note"]))
            for tool in blocked
        }
        chosen = covering_repos(alternatives)
        repos = sorted(set(chosen.values()))
        names = sorted(str(tool.get("name", "")) for tool in blocked)
        found.append(
            make_resolution(
                category="cli-tool-repos",
                tier=TIER_ONE_COMMAND,
                key="cli-tool-repos.not-added",
                title_args={
                    "names": ", ".join(names),
                    "repos": dtcommon.counted(len(repos), "recipe repo"),
                },
                detail=(
                    "These tools are installed and their version was read, but the org's "
                    "`.download` recipe for them lives in a repo that is not on this machine - so "
                    "there is nothing to compare against. They report as *unknown* rather than "
                    "current, which is the honest answer and also a blind spot: one of them could "
                    "be years behind and nothing here would say so. Adding the repo is a clone "
                    "and a preference write; it installs no software and `autopkg repo-delete` "
                    "reverses it.\n\nRead the signing column before acting on the comparison it "
                    "enables. A binary with no Team ID did not come from the publisher whose "
                    "recipe it would be measured against, so the two may not be the same artifact "
                    "at all - `ffmpeg` here is a local build with `--enable-nonfree`, which no "
                    "redistributable build can have. Knowing it is behind is still worth knowing; "
                    "installing the recipe's build over it would lose capability."
                ),
                count=len(blocked),
                items=[
                    ResolutionItem(
                        name="{} {} needs {}{}".format(
                            tool.get("name", ""),
                            # `or`, not a default: an unread version is recorded as "".
                            tool.get("version") or "(version unread)",
                            "one of " if len(alternatives[str(tool.get("name", ""))]) > 1 else "",
                            ", ".join(alternatives[str(tool.get("name", ""))]),
                        ),
                        path=str(tool.get("path", "")),
                        command=shell_command(
                            "autopkg repo-add",
                            shell_argument(chosen[str(tool.get("name", ""))]),
                        ),
                    )
                    for tool in sorted(blocked, key=lambda entry: str(entry.get("name", "")))
                ],
                command=shell_command(
                    "autopkg repo-add", *[shell_argument(repo) for repo in repos]
                ),
                command_note=(
                    "Clones each repo into RECIPE_REPOS and adds it to the search path. Nothing "
                    "is installed or upgraded. The next third-party run then has a recipe to "
                    "resolve the upstream version from, and these tools move off *unknown*."
                ),
            )
        )
    return found


def orphans_still_there(
    orphans: List[Dict[str, Any]], only_path: str, unmeasured: Optional[Dict[str, str]]
) -> List[Dict[str, Any]]:
    """The recorded orphans that are orphans now, read again from disk; offline, as a re-check is.

    Gone is cleared, and so is a launcher whose target came back. One that will not read stays,
    and is named in `unmeasured`: not having looked is not the same as it being fixed.
    """
    kept: List[Dict[str, Any]] = []
    for orphan in orphans:
        path = str(orphan.get("path", ""))
        if only_path and path != only_path:
            kept.append(orphan)
            continue
        if not os.path.lexists(path):
            continue
        kind, target = cli_tools.orphan_verdict(path)
        if kind == cli_tools.ORPHAN_UNREAD:
            if unmeasured is not None:
                unmeasured[path] = "launcher unreadable"
            kept.append(orphan)
        elif kind:
            kept.append(dict(orphan, kind=kind, target=target))
    return kept


def resolve_orphans(orphans: List[Dict[str, Any]]) -> List[Resolution]:
    """Launchers on the search path whose target is gone: a dangling link, a wrapper to nothing.

    Nothing is behind, so no light fails over it, and the shell running one gets "no such file"
    either way. What the row hands over is the `rm`, one per item: removing a launcher whose
    target is absent cannot break a working command. A launcher in a directory the operator
    cannot write needs root to remove, which is said on the command rather than withheld.
    """
    if not orphans:
        return []
    rows: List[ResolutionItem] = []
    privileged = False
    for orphan in sorted(orphans, key=lambda entry: str(entry.get("path", ""))):
        path = str(orphan.get("path", ""))
        needs_root = not os.access(os.path.dirname(path), os.W_OK)
        privileged = privileged or needs_root
        rows.append(
            item(
                "{} {} {}".format(
                    os.path.basename(path),
                    "links to" if orphan.get("kind") == cli_tools.ORPHAN_DANGLING_LINK else "runs",
                    "{}, which does not exist".format(orphan.get("target") or "?"),
                ),
                path,
                shell_command("sudo rm" if needs_root else "rm", shell_argument(path)),
            )
        )
    return [
        make_resolution(
            walkthrough="remove-orphaned-launchers",
            category="cli-tools",
            tier=TIER_PER_ITEM,
            blocks_light=False,
            privileged=privileged,
            key="cli-tools.launcher-dangling",
            detail=(
                "Each is a symlink whose chain does not resolve, or a small wrapper script whose "
                "one command runs a path that is not there - usually because the app it pointed "
                'into was deleted and its launcher was not. Typing the name fails with "no such '
                'file" either way, so removing one cannot break a working command, and nothing '
                "is behind: no light fails over this. None is sent to a recipe or asked about "
                "upstream, since there is no software behind it to ask about."
            ),
            count=len(rows),
            command="",
            command_note=(
                "One `rm` per launcher, which removes the link or script and nothing it names. "
                "A launcher in a directory you cannot write, /usr/local/bin among them, needs "
                "`sudo`. No bulk command: one `rm` spanning all of them is one nobody reads "
                "before running it."
            ),
            items=rows,
        )
    ]


def resolve_path_duplicates(duplicates: List[Any]) -> List[Resolution]:
    """Directories the operator's PATH lists more than once, with how often and where.

    The shell resolves at the first hit, so a repeat changes nothing that runs, and the fix is
    an edit to a startup file that belongs to the operator: no command is handed over. The item
    path is left empty on purpose - a repeated entry is often a directory that does not exist,
    and a re-check reading a missing path as a removed item would clear a row nobody fixed.
    """
    # A list comprehension keeping the well-formed records, in the order the PATH lists them.
    entries = [entry for entry in duplicates if isinstance(entry, dict) and entry.get("entry")]
    if not entries:
        return []
    return [
        make_resolution(
            walkthrough="path-listed-twice",
            category="cli-tools",
            tier=TIER_NEEDS_WORK,
            blocks_light=False,
            key="cli-tools.search-path-repeated",
            detail=(
                "Your login shell's PATH names these directories more than once. The shell runs "
                "the first match, so nothing resolves differently because of it; what it shows "
                "is a startup file appending without checking whether the entry is already "
                "there, which is also how a directory ends up earlier or later in the order than "
                "intended. The fix is in your dotfiles, which are yours: no command is offered."
            ),
            count=len(entries),
            command="",
            command_note=(
                "No command: rewriting a shell startup file changes which binary every later "
                "command resolves to, and that is a decision about your own configuration."
            ),
            items=[
                item(
                    "{} listed {} times (positions {})".format(
                        entry.get("entry"),
                        entry.get("count"),
                        ", ".join(str(position) for position in entry.get("positions") or []),
                    ),
                    "",
                )
                for entry in entries
            ],
        )
    ]


def resolve_unmanaged_cli_tools(
    tools: List[Dict[str, Any]], install_dir: str, search_path: List[str]
) -> Optional[Resolution]:
    """Tools an `.install` recipe AutoPkg can reach would keep current, and no override does.

    Nothing here is measured as wrong, so the row blocks no light: rule 1 lets a light fail
    only for something with a known resolution, and "not yet managed" is a choice, not a fault.
    `session-manager-plugin` is the case it exists for - an install recipe, no override, and a
    download recipe that resolves no version, so currency is unknown and no other row says a
    word about it.

    Left out: a tool already behind, which the blocking rows above list with the same command;
    Apple's own, a self-updater and munki's, none of which `annotate_recipe` gives an install
    type; and one whose install would not change what the shell runs. Whether an override
    exists is asked the way `cli_install_command` asks it - the override's stem, which names
    the override's identifier - so this row and the behind rows can never disagree about it.
    Tools sharing one install recipe are one item, since one override covers them all: `aws`
    and `aws_completer` are both AWSCLI's.
    """
    candidates = [
        tool
        for tool in tools
        if tool.get("installable_types")
        and tool.get("currency") not in CURRENCY_REPORTED + (cli_tools.CURRENCY_OS_OWNED,)
        and tool.get("signing") != cli_tools.SIGNING_APPLE_OS
        and not on_system_volume(str(tool.get("path", "")))
        and not tool.get("self_update")
        and install_takes_effect(tool, install_dir, search_path)
    ]
    if not candidates:
        return None
    override_stems = resolvable_override_stems()
    # Grouped by the command itself, which already names the install recipe's own stem.
    by_command: Dict[str, List[Dict[str, Any]]] = {}
    for tool in sorted(candidates, key=lambda entry: str(entry.get("name", ""))):
        command = cli_install_command(tool, override_stems)
        if command.startswith("autopkg make-override"):
            by_command.setdefault(command, []).append(tool)
    if not by_command:
        return None
    count = sum(len(group) for group in by_command.values())
    return make_resolution(
        category="cli-tools",
        tier=TIER_PER_ITEM,
        blocks_light=False,
        key="cli-tools.recipes-without-override",
        title_args={
            "tools": dtcommon.counted(count, "command-line tool"),
            "recipes": dtcommon.counted(len(by_command), "install recipe"),
        },
        detail=(
            "Nothing here is measured as behind. Each of these has an `.install` recipe in a repo "
            "you have added and no override, so nothing keeps it current but whoever installed "
            "it, and a version that cannot be compared stays unknown with no other row to say "
            "so. Creating the override is the first step of putting it under AutoPkg; no light "
            "fails over it. {}".format(arch_guidance())
        ),
        count=len(by_command),
        items=[
            item(
                "{}.{} for {}".format(
                    group[0].get("install_recipe") or group[0].get("recipe"),
                    (group[0].get("installable_types") or [""])[0],
                    # A generator over the tools one override would cover, each with its version.
                    ", ".join(
                        "{} {}".format(tool.get("name"), tool.get("version") or "(version unread)")
                        for tool in group
                    ),
                ),
                str(group[0].get("path", "")),
                command,
            )
            for command, group in sorted(by_command.items())
        ],
        command="",
        command_note=(
            "Each row creates the override and installs nothing. The run that follows, "
            "`autopkg run <Recipe>.install`, replaces the copy on disk with the recipe's build, "
            "so read the signing column first: a local or ad hoc build may include something the "
            "recipe's does not. Set `ARCH` in the override between the two steps."
        ),
    )


def repo_alternatives(note: str) -> List[str]:
    """The repos a `repo not added: a, b` note names, any one of which would do, in its order.

    Only the note's first clause: cli_tools joins an `install recipe's repo not added: c` clause
    after a `; `, and that clause is about installing, not about the `.download` this row adds.
    """
    first_clause = note.split(";", 1)[0]
    # A list comprehension over the comma-separated names, dropping blanks.
    names = first_clause.replace("repo not added: ", "").split(",")
    return [repo.strip() for repo in names if repo.strip()]


def covering_repos(alternatives: Dict[str, List[str]]) -> Dict[str, str]:
    """{tool: the repo to add for it}, choosing the fewest repos that cover every tool.

    Greedy set cover: the repo that covers the most tools still uncovered goes first, ties broken
    by name so the command is the same on every run. A tool whose note names no repo is left out.
    """
    uncovered = {tool for tool, repos in alternatives.items() if repos}
    chosen: Dict[str, str] = {}
    while uncovered:
        # A dict comprehension counting, per candidate repo, the uncovered tools it would cover.
        reach = {
            repo: {tool for tool in uncovered if repo in alternatives[tool]}
            for tool in uncovered
            for repo in alternatives[tool]
        }
        best = min(reach, key=lambda repo: (-len(reach[repo]), repo.lower()))
        for tool in reach[best]:
            chosen[tool] = best
        uncovered -= reach[best]
    return chosen


def resolve_autopkg_repo_drift() -> List[Resolution]:
    """RECIPE_SEARCH_DIRS entries whose directory does not exist.

    An earlier version of this resolver had the remedy backwards. It read the same drift and
    offered `autopkg repo-add`, on the theory that a repo present in the search path but absent
    from RECIPE_REPOS would be skipped by `repo-update` and go stale. The repos are not stale —
    the *directories are gone*. They are migration leftovers: config copied across to a new
    machine where those checkouts were never restored. Cloning eleven repos nobody asked for is
    the opposite of the fix.

    `autopkg repo-delete` cannot clean these up either: it resolves paths through
    `get_repo_info`, which only consults RECIPE_REPOS, so a SEARCH_DIRS-only orphan errors with
    "Can't find an installed repo". Pruning the preference directly is the only route.
    """
    preferences = read_autopkg_preferences(("RECIPE_SEARCH_DIRS",))
    search_dirs = [str(path) for path in (preferences.get("RECIPE_SEARCH_DIRS") or [])]
    missing = [
        path
        for path in search_dirs
        if os.path.basename(path).startswith(RECIPE_REPO_PREFIX)
        and not os.path.isdir(os.path.expanduser(path))
    ]
    if not missing:
        return []
    names = sorted(os.path.basename(path).replace(RECIPE_REPO_PREFIX, "") for path in missing)
    return [
        make_resolution(
            walkthrough="prune-search-path",
            category="autopkg-repos",
            tier=TIER_ONE_COMMAND,
            key="autopkg-repos.search-path-gone",
            detail=(
                "RECIPE_SEARCH_DIRS points at directories that are not on this machine, so "
                "every recipe lookup walks paths that cannot match. Left over from a migration "
                "where these checkouts were not restored: " + ", ".join(names)
            ),
            count=len(missing),
            command=PRUNE_SEARCH_DIRS_COMMAND,
            command_note=(
                "Rewrites RECIPE_SEARCH_DIRS with only the directories that exist. "
                "`autopkg repo-delete` cannot do this — it resolves paths via RECIPE_REPOS, so "
                "a search-path-only entry is invisible to it. Run "
                "`autopkg repo-add <name>` afterwards for any you actually want back."
            ),
        )
    ]


def resolve_autopkg_overrides(config: Dict[str, Any]) -> List[Resolution]:
    """The a -> b -> c pipeline, one resolution per stage that still has work in it.

    Stages are emitted in dependency order: repos must be added before an override can be made
    from a recipe they contain, so `needs_repo` comes first.

    Entries marked unused are pulled out ahead of all three and get their own resolution. They
    still fail the light, but the remedy is an uninstall, so proposing a repo-add or a
    make-override for them would be offering to manage a liability instead of removing it. That
    resolution is emitted first, because deleting the app closes the gap outright where a recipe
    only keeps it current, and the stages that follow say how many they set aside.
    """
    entries = recipe_map_entries(config)
    if not entries:
        return []
    # The `autopkg-recipes` row still hands the map over, to pin a recipe by hand.
    map_path = os.path.expanduser(str(config.get("autopkg", {}).get("recipe_map_path", "")))
    # Every state and install target the map can contain is accounted for, so one added to the
    # light and forgotten here is a logged line rather than an app missing from the window.
    artifacts.unhandled(
        "recipe map states",
        [str(entry.get("state", "")) for entry in entries],
        MAP_STATES_REPORTED
        + MAP_STATES_CHECKED_ELSEWHERE
        + MAP_STATES_UNREPORTED
        + tuple(state for state, _, _, _, _ in VERIFIED_APP_STATES),
    )
    artifacts.unhandled(
        "recipe map install targets",
        [str(entry.get("install_target", "")) for entry in entries],
        recipe_index.INSTALL_TARGETS,
    )
    unused = removal_candidates(entries)
    # The same two facts light 3 decided on, so a row and the light agree: with autopkg missing in
    # degraded mode the light does not fail for a repo or an override, and neither row blocks.
    autopkg_withheld = dtconfig.degraded_checks(config)[0] and dependencies.tool_missing(
        "autopkg", config
    )
    withheld_note = (
        " autopkg is missing and degraded checks are on, so this blocks nothing until it is "
        "installed."
        if autopkg_withheld
        else ""
    )
    # Read only when something is waiting on a repo: without pyobjc it is a `defaults export`.
    added = (
        added_recipe_repos()
        if any(entry.get("state") == "needs_repo" for entry in entries)
        else set()
    )
    by_state: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        if entry.get("usage") == UNUSED_VERDICT:
            continue
        state = str(entry.get("state", ""))
        if state == "needs_repo" and str(entry.get("repo", "")).lower() in added:
            # `autopkg repo-add` is what the row asks for and it changes nothing in the map, so
            # the disk is asked instead. The recipe is reachable now, and what is left is the
            # override - the state light 3 would give it - unless that exists too.
            state = "needs_override"
            # Its recipe was not on disk when the light read install targets, so what it
            # installs is still unread - said as that, rather than as a stale "not on disk".
            entry = dict(
                entry,
                install_target=recipe_index.INSTALL_TARGET_UNVERIFIED,
                install_target_note="{} was not checked: its repo was added after the light "
                "last read recipes".format(entry.get("recipe")),
            )
        # `needs_override` is the one state the disk can contradict between light runs, and
        # `autopkg make-override` is precisely the thing somebody does between them - so the
        # row asking for it outlived the work every time, and *Re-check This* handed the same
        # row back because it re-derived from this same map. The category is declared `live`;
        # this is what makes that true. One listdir per override directory, and it respects
        # autopkg's own `RECIPE_OVERRIDE_DIRS`, because an override autopkg cannot find is not
        # an override.
        if state == "needs_override" and override_made_for(str(entry.get("recipe", "")), config):
            continue
        by_state.setdefault(state, []).append(entry)
    unused_note = (
        ". {} listed separately, as code to remove.".format(
            dtcommon.counted(len(unused), "unused app is", "unused apps are")
        )
        if unused
        else ""
    )

    resolutions: List[Resolution] = []
    resolutions.extend(resolve_unused_apps(unused))

    needs_repo = by_state.get("needs_repo", [])
    if needs_repo:
        repos = sorted({str(entry.get("repo", "")) for entry in needs_repo if entry.get("repo")})
        resolutions.append(
            make_resolution(
                category="autopkg-repos",
                tier=TIER_ONE_COMMAND,
                blocks_light=False if autopkg_withheld else None,
                key="autopkg-repos.needs-repo",
                detail="An .install recipe exists for each, in a repo you have not added: "
                + ", ".join(
                    "{} -> {} in {}".format(
                        entry.get("app"), entry.get("recipe"), entry.get("repo")
                    )
                    for entry in needs_repo
                )
                + unchecked_targets(needs_repo)
                + unused_note,
                count=len(needs_repo),
                command=shell_command(
                    "autopkg repo-add", *[shell_argument(repo) for repo in repos]
                ),
                command_note="Then re-run the check so these move to needing an override."
                + withheld_note,
            )
        )

    needs_override = by_state.get("needs_override", [])
    if needs_override:
        # The map holds no verdict, so the operator's answers are read where they live. Read,
        # never moved: only light 3 moves a map's own answers out (recipe_approvals.read).
        approvals = recipe_approvals.read(map_path, entries, move=False)
        approvals_unreadable = approvals["state"] == recipe_approvals.STATE_UNREADABLE
        # A list comprehension: the entries with neither an answer nor an exact match.
        pending = [
            entry
            for entry in needs_override
            if recipe_approvals.verdict(
                approvals["answers"],
                recipe_approvals.key(str(entry.get("app", "")), str(entry.get("recipe", ""))),
                str(entry.get("confidence", "")),
            )
            is None
        ]
        unapproved_note = (
            ". None is approved: {}, so --bootstrap creates nothing until it parses".format(
                approvals["error"]
            )
            if approvals_unreadable
            else (
                ". {} awaiting review because the name match was fuzzy.".format(len(pending))
                if pending
                else ""
            )
        )
        resolutions.append(
            make_resolution(
                category="autopkg-overrides",
                tier=TIER_READ_OUTPUT,
                blocks_light=False if autopkg_withheld else None,
                key="autopkg-overrides.no-override",
                detail="Recipe is in a repo you already have; bootstrap creates the override: "
                + ", ".join(
                    "{} -> {}".format(entry.get("app"), entry.get("recipe"))
                    for entry in needs_override
                )
                + unapproved_note
                + unchecked_targets(needs_override)
                + unused_note,
                count=len(needs_override),
                items=[
                    item(
                        str(entry.get("app", "")),
                        # The app bundle; the recipe is in the command beside it.
                        str(entry.get("override_path", "")) or str(entry.get("path", "")),
                        shell_command(
                            "autopkg make-override",
                            shell_argument(str(entry.get("recipe", ""))),
                        ),
                    )
                    for entry in needs_override
                ],
                # The daemon beside this file, wherever its bundle is: the build installs into
                # ~/Applications and the package into /Applications, so naming either is a guess.
                command=shell_command(
                    "managed_python3",
                    shell_argument(DAEMON_ENTRY_POINT),
                    "--only thirdparty --bootstrap --no-splay",
                ),
                command_note=(
                    "Only approved entries are created: those {} approves, and exact name "
                    "matches it does not refuse. Expect one failing run afterwards while "
                    "autopkg caches a baseline per recipe.".format(
                        approvals["path"] or recipe_approvals.APPROVALS_FILENAME
                    )
                    + withheld_note
                ),
            )
        )

    # One answer in two places, as `stale_pins_block` is for pins: light 3 fails over these only
    # under `unrecipeable_apps_fail`, and a reason naming a category that never has a blocking
    # row was closed by any third-party re-check while every one of these apps was still there.
    unrecipeable_block = bool(config.get("autopkg", {}).get("unrecipeable_apps_fail", False))
    no_install = by_state.get("no_install_recipe", [])
    # Apps here that have an updater of their own are also rows in `self-updating`, where Open
    # App hands the update to it; this row says so rather than leaving `autopkg search` as the
    # only thing on offer for an app that can update itself.
    status_path = os.path.expanduser(str(config.get("status_path", "")))
    self_updating = (
        {
            str(record.get("path", ""))
            for record in artifacts.rows(
                self_updaters.records_path(status_path), self_updaters.RECORDS_SCHEMA, "apps"
            )
        }
        if status_path
        else set()
    )
    robot = recipe_robot_cli() if no_install or by_state.get("no_recipe") else ""

    def authoring_item(entry: Dict[str, Any], aside: str, ignore_existing: bool) -> ResolutionItem:
        """Recipe Robot for the app, unless it updates itself, where that row is the remedy.

        The item's path is the app bundle, which is what the window reveals; `aside` - who owns
        the `.download`, or the bundle identifier - goes in its name.

        `recipe-robot [--ignore-existing] <app>`, or its releases page when it is not installed.
        `--ignore-existing` only where recipes exist already: without it Recipe Robot stops at
        the `autopkg search` hit, which for an app with a `.download` and no `.install` is every
        time. Composed here, in the item, so the quoting walk sees every argument quoted.
        """
        app = str(entry.get("app", ""))
        where = str(entry.get("path", ""))
        if where in self_updating:
            return item(app + " - updates itself; see Self-updating", where)
        return item(
            "{} ({})".format(app, aside) if aside else app,
            where,
            shell_command(
                shell_argument(robot),
                "--ignore-existing" if ignore_existing else "",
                shell_argument(str(entry.get("path", ""))),
            )
            if robot
            else shell_command("open", shell_argument(RECIPE_ROBOT_RELEASES)),
        )

    if no_install:
        resolutions.append(
            make_resolution(
                category="autopkg-recipes",
                tier=TIER_NEEDS_WORK,
                blocks_light=unrecipeable_block,
                key="autopkg-recipes.no-usable-install",
                detail="Only `.install` recipes are matched, so an app whose recipes are "
                "`.pkg`, `.munki` or anything else needs an `.install` authored. The "
                "`.download` owner is who to ask, since the .install would sit on top of the "
                "download/pkg pair their repo already contains: "
                + ", ".join(describe_no_install(entry) for entry in no_install)
                + unused_note,
                count=len(no_install),
                items=[
                    authoring_item(
                        entry,
                        "download from {}".format(entry["download_repo"])
                        if entry.get("download_repo")
                        else "no .download owner",
                        True,
                    )
                    for entry in no_install
                ],
                command=shell_command("open -t", shell_argument(map_path)),
                command_note=(
                    recipe_robot_note(robot) + " Review what it generates and keep the `.install` "
                    "variant, then contribute it upstream to the repo that owns the `.download` "
                    "(named beside each app), or to your own recipe repo. A recipe run without an "
                    'override warns "missing trust info"; `autopkg make-override` on the new '
                    "`.install` pins its parents' trust. The row's own command opens the map, to "
                    "pin a different recipe by hand instead."
                ),
            )
        )

    no_recipe = by_state.get("no_recipe", [])
    if no_recipe:
        resolutions.append(
            make_resolution(
                category="autopkg-recipes",
                tier=TIER_NEEDS_WORK,
                blocks_light=unrecipeable_block,
                key="autopkg-recipes.no-recipe-in-org",
                detail=(
                    "Apple-delivered, Mac App Store, in-house, or simply named differently "
                    "upstream than on disk - name matching cannot bridge every gap, so check "
                    "before assuming a recipe does not exist: "
                    + ", ".join(str(entry.get("app")) for entry in no_recipe)
                    + unused_note
                ),
                count=len(no_recipe),
                items=[
                    authoring_item(entry, str(entry.get("bundle_id", "")), False)
                    for entry in no_recipe
                ],
                command="autopkg search <app name>",
                command_note=(
                    recipe_robot_note(robot) + " Without --ignore-existing it first runs "
                    "`autopkg search` itself and stops if a differently-named recipe exists, so "
                    "it answers that question too. Review what it generates, then contribute the "
                    "recipes to a recipe repo - yours, or one in the AutoPkg org. The row's own "
                    "command is the search alone."
                ),
            )
        )
    return resolutions


def recipe_map_entries(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The map's entries whose bundle is still on disk; [] when the map is absent or unreadable.

    An app removed since the light ran needs no repo, no override and no recipe, and removal is
    one of the two remedies `unused-apps` offers - so re-deriving from the map alone handed the
    same row back after somebody did exactly what it asked. `lexists`, because a bundle path that
    is now a dangling link is still something on disk to deal with.
    """
    map_path = os.path.expanduser(str(config.get("autopkg", {}).get("recipe_map_path", "")))
    if not map_path or not os.path.exists(map_path):
        return []
    try:
        with open(map_path) as map_handle:
            payload = json.load(map_handle)
    except (OSError, ValueError):
        return []
    # A list comprehension: dict entries only, kept while their path is absent or still there.
    return [
        entry
        for entry in payload.get("entries", [])
        if isinstance(entry, dict)
        and (not str(entry.get("path", "")) or os.path.lexists(str(entry.get("path", ""))))
    ]


def removal_candidates(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The entries light 3 named unused that contain code of their own.

    A bundle with no executable of its own is never "unpatched executable code", however long it
    sits unopened, so it is not offered for removal: that row may only claim what was measured.
    It is confirmed under `no_executable` instead. A browser's web-app shim is not offered either,
    and is reported nowhere (MAP_STATES_UNREPORTED). checks_autopkg.holds_own_code is the light's
    half of this split and has to agree, or the light fails with no row to show.
    """
    # A list comprehension: unused entries outside the states never offered for removal.
    return [
        entry
        for entry in entries
        if entry.get("usage") == UNUSED_VERDICT
        and entry.get("state") not in ("no_executable",) + MAP_STATES_UNREPORTED
    ]


def read_status_lights(status_path: str) -> Dict[str, Dict[str, Any]]:
    try:
        with open(status_path) as status_handle:
            payload = json.load(status_handle)
    except (OSError, ValueError):
        return {}
    return {
        light["key"]: light
        for light in payload.get("lights", [])
        if isinstance(light, dict) and isinstance(light.get("key"), str)
    }


def resolve_apple_updates(status_path: str) -> List[Resolution]:
    """What Software Update offers, one item per update, from the artifact light 1 publishes.

    Built only while light 1 is failing for a reason naming this category, and blocking whenever
    it is built, so the window and the light agree in both directions by construction: a passing
    light owns no row here, and a failing one always has one. The list is what decides what the
    row says, never whether it exists. A list the artifact cannot supply - missing, from a scan
    that did not run, or emptied by a write that failed - still gets the row, naming no items,
    because the reason exists and a failing light beside an empty window is what this row is for.
    """
    apple = read_status_lights(status_path).get(checks_apple.LIGHT_KEY, {})
    # Comprehension over the light's reasons, keeping those that name this category.
    reasons = [
        reason
        for reason in apple.get("failures", []) or []
        if isinstance(reason, dict)
        and "apple-updates" in str(reason.get("category", "")).split(",")
    ]
    if not snoozes.measured_failing(apple) or not reasons:
        return []
    updates, running, not_listed = read_offered_updates(status_path)
    # Comprehension: an install in progress is recorded and fails nothing, so it is no item here.
    updates = [update for update in updates if not update.get("installing")]
    note = (
        "Opens Software Update in System Settings, where each update installs. {} is the "
        "command-line form; it asks for an administrator's password and restarts the Mac. The "
        "window runs neither."
    )
    if not updates:
        offered = max(int(reason.get("count") or 0) for reason in reasons)
        return [
            make_resolution(
                category="apple-updates",
                tier=TIER_PER_ITEM,
                blocks_light=True,
                key="apple-updates.offered-unlisted",
                detail=(
                    "softwareupdate offered {} on light 1's last run, and the list it "
                    "offered cannot be read from {} ({}), so they are not named here. Light 1's "
                    "details name them, and Software Update lists them.".format(
                        dtcommon.counted(offered, "update"),
                        checks_apple.OFFERED_UPDATES_NAME,
                        not_listed or "it is empty",
                    )
                ),
                count=offered,
                command=SOFTWARE_UPDATE_URL,
                command_note=note.format(
                    shell_command("softwareupdate", "--install", "--restart", "<label>")
                ),
            )
        ]
    labels = [str(update.get("label", "")) for update in updates]
    named = [offered_update_name(update) for update in updates]
    # Comprehension: one sentence per macOS update newer than SOFA's newest on its train.
    notes = [
        "SOFA lists {sofa} as the newest release, older than the {offered} Software Update "
        "offers: {offered} may be a beta or seed offered because this Mac is enrolled, or a "
        "release SOFA has not caught up with. Light 1 fails for it either way, because "
        "installing it closes the gap whichever it is.".format(
            sofa=update.get("sofa_latest"), offered=update.get("version")
        )
        for update in updates
        if update.get("beyond_sofa")
    ]
    # Comprehension: the `-` lines, which Apple offers without recommending.
    optional = [
        str(update.get("title") or update.get("label") or "")
        for update in updates
        if update.get("listed_as") == checks_apple.LISTED_AS["-"]
    ]
    if optional:
        notes.append(
            "Apple lists {} as not recommended, and gives no reason; light 1 fails for {} too, "
            "because each installs from Software Update the same way.".format(
                "; ".join(optional), "it" if len(optional) == 1 else "them"
            )
        )
    # Comprehension: a record whose attribute line was in a shape the light does not read.
    notes.extend(
        "softwareupdate described {} in a shape this check does not read ({}), so its title "
        "and version are not known here.".format(
            update.get("label"), "; ".join(str(line) for line in update["unparsed"])
        )
        for update in updates
        if isinstance(update.get("unparsed"), list)
        and update["unparsed"]
        and not (update.get("title") or update.get("version"))
    )
    return [
        make_resolution(
            category="apple-updates",
            tier=TIER_PER_ITEM,
            blocks_light=True,
            key="apple-updates.offered",
            title_args={"name": str(updates[0].get("title") or labels[0])},
            detail=" ".join(
                ["Software Update offers {}.".format("; ".join(named))]
                + (["This Mac runs macOS {}.".format(running)] if running else [])
                + notes
            ),
            count=len(updates),
            items=[item(name, label) for name, label in zip(named, labels)],
            command=SOFTWARE_UPDATE_URL,
            command_note=note.format(
                shell_command(
                    "softwareupdate",
                    "--install",
                    "--restart",
                    *[shell_argument(label) for label in labels],
                )
            ),
        )
    ]


def read_offered_updates(status_path: str) -> Tuple[List[Dict[str, Any]], str, str]:
    """(the updates light 1 last saw offered, the macOS it saw them on, why there is no list).

    The why is empty when the artifact contains a completed scan, whatever that scan offered.
    """
    path = os.path.join(os.path.dirname(status_path), checks_apple.OFFERED_UPDATES_NAME)
    document, error = artifacts.load(path, checks_apple.OFFERED_UPDATES_SCHEMA)
    if error:
        return [], "", "it is missing" if error.startswith("no artifact") else error
    running = str(document.get("running_macos", ""))
    if not document.get("scanned"):
        reason = document.get("error") or "no reason given"
        return [], running, "the scan did not run: {}".format(reason)
    updates = document.get("updates")
    if not isinstance(updates, list):
        return [], running, "it has no `updates` list"
    if not all(isinstance(entry, dict) for entry in updates):
        # `[null]` is no scan that found nothing, so the category is not examined.
        return [], running, "it has an `updates` member that is not an object"
    return updates, running, ""


def offered_update_name(update: Dict[str, Any]) -> str:
    """`macOS 27.2, restarts the Mac`: its title, its version if the title lacks it, and the
    restart when softwareupdate says one is needed."""
    name = str(update.get("title") or update.get("label") or "")
    version = str(update.get("version", ""))
    if version and version not in name:
        name = "{} {}".format(name, version)
    if update.get("listed_as") == checks_apple.LISTED_AS["-"]:
        name += ", not recommended by Apple"
    return name + (", restarts the Mac" if update.get("action") == "restart" else "")


def resolve_mac_app_store(
    status_path: str,
    installed: Optional[Dict[str, str]] = None,
    unreadable: Sequence[str] = (),
) -> List[Resolution]:
    """App Store apps behind the store, read from the artifact the apple light publishes.

    Per-app links rather than one Updates page, because the Updates page does not list every
    update: an app resolved by bundle ID is an app-bundle member - the Apple Creator Studio
    apps - and those never appear there. They nag inside the app instead, so the only working
    route is that app's own store page.

    `installed` is bundle identifier to the version on disk *now*, supplied by a re-check and
    absent on the light's own path. Updating in the App Store changes the bundle and nothing
    else, so re-reading it is the whole of the evidence needed to close one of these rows - the
    store figure beside it has not moved and asking Apple again is what needs the network. An
    app missing from that reading has been uninstalled, which closes the row for a different
    reason and is why the filter is by presence rather than by version alone. `unreadable` names
    bundles still on disk whose plist would not read: absent from `installed` but not removed, so
    each keeps the version the light recorded rather than closing.

    An app behind is split by the `store_hold` the light recorded, never decided again here. An
    update the App Store may not offer yet - released inside MacAppStoreGraceDays, or needing a
    newer macOS - goes on a row of its own that blocks nothing, because light 1 did not fail for
    it. Deciding again against the clock would turn one blocking once its window closed, under
    a light that had not failed for it, until light 1 next ran; a re-check cannot add a reason.
    """
    path = os.path.join(os.path.dirname(status_path), MAC_APP_STORE_FILENAME)
    # Through the shared reader, schema and list both: read here first, a root array or
    # `"apps": null` raised in build_report and the whole report kept its earlier copy. What
    # does not read gives no rows here and one `report.backing-unreadable` row in its place
    # (`unreadable_backing_rows`).
    if unreadable_document(path, checks_apple.STORE_RECORDS_SCHEMA, "apps"):
        return []
    payload, _ = artifacts.load(path, checks_apple.STORE_RECORDS_SCHEMA)
    apps = list(payload["apps"]) if isinstance(payload.get("apps"), list) else []
    grace = payload.get("grace_days")
    # Finite numbers only: `int()` of NaN, or of the infinity JSON reads 1e999 as, raised.
    grace_days = (
        int(grace)
        if isinstance(grace, (int, float)) and not isinstance(grace, bool) and math.isfinite(grace)
        else 0
    )
    running_macos = str(payload.get("running_macos", ""))
    if installed is not None:
        # Re-read where the bundle answered, kept as recorded where it is present but unreadable.
        apps = [
            dict(app, version=installed[str(app.get("bundle_id", ""))])
            if str(app.get("bundle_id", "")) in installed
            else app
            for app in apps
            if str(app.get("bundle_id", "")) in installed or str(app.get("app", "")) in unreadable
        ]
    behind = [
        app
        for app in apps
        if dtcommon.version_key(str(app.get("version", "")))
        < dtcommon.version_key(str(app.get("store_version", "")))
    ]
    superseded = [app for app in apps if app.get("via") == "superseded"]
    # Comprehensions partitioning `behind` by the hold the light recorded; any other value, an
    # empty one included, blocks.
    recent = [app for app in behind if app.get("store_hold") == checks_apple.HOLD_RELEASED_RECENTLY]
    newer_macos = [
        app for app in behind if app.get("store_hold") == checks_apple.HOLD_NEEDS_NEWER_MACOS
    ]
    # A Creator Studio edition is judged by the App Store's own update table, not the lookup.
    not_offered = [app for app in behind if app.get("store_hold") == checks_apple.HOLD_NOT_OFFERED]
    unconfirmed = [
        app for app in behind if app.get("store_hold") == checks_apple.HOLD_OFFER_UNCONFIRMED
    ]
    held = (
        checks_apple.HOLD_RELEASED_RECENTLY,
        checks_apple.HOLD_NEEDS_NEWER_MACOS,
        checks_apple.HOLD_NOT_OFFERED,
        checks_apple.HOLD_OFFER_UNCONFIRMED,
    )
    blocking = [app for app in behind if app.get("store_hold") not in held]
    found: List[Resolution] = []
    if superseded:
        found.append(
            make_resolution(
                walkthrough="remove-superseded-apple-app",
                category="mac-app-store",
                tier=TIER_PER_ITEM,
                # Residue, not a pending update: light 1 passes with these installed, so the row
                # must not present itself as the reason a light is red.
                blocks_light=False,
                key="mac-app-store.replaced-by-editions",
                detail=(
                    "Optional cleanup. Apple took these older copies off the App Store and lists "
                    "the replacement under a new name and bundle identifier - the classic iWork "
                    "apps' listings now return nothing, and the Creator Studio editions replace "
                    "them - so an older copy still installed will not be updated again. The "
                    "replacement beside it is the current version and needs nothing. Left "
                    "alone the old copy keeps its own icon, Spotlight entry and version. No "
                    "command is offered: deleting an app is destructive and these still open "
                    "files, so it is a decision per app. "
                    + ", ".join(
                        "{} {}, replaced by {}".format(
                            app.get("app"), app.get("version"), app.get("superseded_by")
                        )
                        for app in sorted(superseded, key=lambda e: str(e.get("app", "")))
                    )
                ),
                count=len(superseded),
                items=[
                    item(
                        "{} {}, no longer on the App Store; {} replaces it".format(
                            app.get("app"), app.get("version"), app.get("superseded_by")
                        ),
                        # The bundle the light found, not a guess at /Applications.
                        str(app.get("path", "")),
                        "",
                    )
                    for app in sorted(superseded, key=lambda e: str(e.get("app", "")))
                ],
                command="",
                command_note=(
                    "Deliberately none. Removing an app is irreversible from here and these "
                    "open documents; confirm nothing depends on the old copy first."
                ),
            )
        )
    if recent:
        found.append(
            make_resolution(
                category="mac-app-store",
                tier=TIER_PER_ITEM,
                # Rule 1: something to wait for, so light 1 does not fail for these.
                blocks_light=False,
                # Waiting is the whole remedy: the App Store offers it, or the window closes.
                actionable=False,
                key="mac-app-store.inside-grace",
                title_args={"days": dtcommon.counted(grace_days, "day")},
                detail=(
                    "Apple's lookup lists a version as soon as it is published, before the App "
                    "Store necessarily offers it here, and the App Store's own update table did "
                    "not show these as offered when light 1 read it. From the date beside it, "
                    "each blocks light 1 if this Mac is still behind; MacAppStoreGraceDays sets "
                    "the window. "
                    + ", ".join(
                        "{} {} -> {}, released {}, blocks from {}".format(
                            app.get("app"),
                            app.get("version"),
                            app.get("store_version"),
                            app.get("store_released_utc"),
                            app.get("store_blocks_from_utc"),
                        )
                        for app in sorted(recent, key=lambda entry: str(entry.get("app", "")))
                    )
                ),
                count=len(recent),
                items=[
                    item(
                        "{} {} -> {} (released {}, blocks from {})".format(
                            app.get("app"),
                            app.get("version"),
                            app.get("store_version"),
                            app.get("store_released_utc"),
                            app.get("store_blocks_from_utc"),
                        ),
                        str(app.get("bundle_id", "")),
                        store_page_url(str(app.get("store_adam_id", ""))),
                    )
                    for app in sorted(recent, key=lambda entry: str(entry.get("app", "")))
                ],
                command="",
                command_note=(
                    "None yet: these may not be offered. Each item opens its app's store page, "
                    "which shows whether the update is offered now."
                ),
            )
        )
    if newer_macos:
        found.append(
            make_resolution(
                category="mac-app-store",
                tier=TIER_NEEDS_WORK,
                # Rule 1: the App Store will not offer these here, so light 1 does not fail.
                blocks_light=False,
                key="mac-app-store.needs-newer-macos",
                detail=(
                    "This Mac runs macOS {}, and the App Store does not offer an update the "
                    "running macOS cannot install, so these wait on a macOS upgrade. ".format(
                        running_macos
                    )
                    + ", ".join(
                        "{} {} -> {} needs macOS {}".format(
                            app.get("app"),
                            app.get("version"),
                            app.get("store_version"),
                            app.get("store_minimum_os"),
                        )
                        for app in sorted(newer_macos, key=lambda entry: str(entry.get("app", "")))
                    )
                ),
                count=len(newer_macos),
                items=[
                    item(
                        "{} {} -> {} (needs macOS {})".format(
                            app.get("app"),
                            app.get("version"),
                            app.get("store_version"),
                            app.get("store_minimum_os"),
                        ),
                        str(app.get("bundle_id", "")),
                        "",
                    )
                    for app in sorted(newer_macos, key=lambda entry: str(entry.get("app", "")))
                ],
                command="",
                command_note=(
                    "None here: upgrading macOS is what makes these installable, and whether to "
                    "take a major upgrade is a decision. Light 1 reports a macOS update offered "
                    "on this Mac's own release train separately."
                ),
            )
        )
    for group, key, detail, note in (
        (
            not_offered,
            "mac-app-store.not-offered",
            "The public lookup lists a newer version, and the App Store's own update table, "
            "rewritten on every update check, has no offer for these: Apple is not offering "
            "this account the release the listing shows. Creator Studio editions are judged by "
            "that table rather than the lookup, because the two have disagreed for them: "
            "Keynote, Numbers and Pages 15.4 were listed at 15.4.2 for twelve days while every "
            "check received no update. ",
            "None: nothing is offered. Each item opens its store page; an offer appears in the "
            "App Store's Updates list, and the next light 1 run then fails over it.",
        ),
        (
            unconfirmed,
            "mac-app-store.offer-unconfirmed",
            "Listed newer than installed, and the App Store's update table could not answer "
            "whether it is offered: unreadable, a schema this does not know, or not rewritten "
            "since the release. Unknown is not current, and it is not a failure either. ",
            "Open the App Store's Updates list to see whether it is offered; the next light 1 "
            "run reads the table again.",
        ),
    ):
        if not group:
            continue
        ordered = sorted(group, key=lambda entry: str(entry.get("app", "")))
        found.append(
            make_resolution(
                category="mac-app-store",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                # Nothing is offered, or it could not be confirmed: either way there is nothing
                # to do until the App Store offers it, and then light 1 fails over it.
                actionable=False,
                key=key,
                detail=detail
                + ", ".join(
                    "{} {} -> {}: {}".format(
                        app.get("app"),
                        app.get("version"),
                        app.get("store_version"),
                        app.get("store_offer_note", ""),
                    )
                    for app in ordered
                ),
                count=len(group),
                items=[
                    item(
                        "{} {} -> {} ({})".format(
                            app.get("app"),
                            app.get("version"),
                            app.get("store_version"),
                            app.get("store_offer_note", ""),
                        ),
                        str(app.get("bundle_id", "")),
                        store_page_url(str(app.get("store_adam_id", ""))),
                    )
                    for app in ordered
                ],
                command="",
                command_note=note,
            )
        )
    if not blocking:
        return found
    in_a_bundle = [app for app in blocking if app.get("via") == "bundle-id"]
    detail = ", ".join(
        "{} {} < {}".format(app.get("app"), app.get("version"), app.get("store_version"))
        for app in sorted(blocking, key=lambda entry: str(entry.get("app", "")))
    )
    if in_a_bundle:
        detail += (
            ". {} of these belong to an App Store app bundle and will NOT appear on the Updates "
            "page - Apple nags inside the app instead. Use each app's own store page; the "
            "per-item links do that.".format(len(in_a_bundle))
        )
    found.append(
        make_resolution(
            category="mac-app-store",
            tier=TIER_PER_ITEM,
            key="mac-app-store.behind",
            detail=detail,
            count=len(blocking),
            items=[
                item(
                    "{} {} -> {}".format(
                        app.get("app"), app.get("version"), app.get("store_version")
                    ),
                    str(app.get("bundle_id", "")),
                    store_page_url(str(app.get("store_adam_id", ""))),
                )
                for app in sorted(blocking, key=lambda entry: str(entry.get("app", "")))
            ],
            # Only offered when every one of them would actually show up there.
            command="" if in_a_bundle else STORE_UPDATES_URL,
            command_note=(
                "No app here can be upgraded from a script: the App Store has no scriptable "
                "upgrade without the third-party `mas` CLI. These are links to the pages that "
                "do it, not commands."
                if in_a_bundle
                else "Opens the Updates page. The App Store has no scriptable upgrade without "
                "the third-party `mas` CLI, so this does not pretend to automate it."
            ),
        )
    )
    return found


# The step after a successful install that nothing was saying, and it looks like a failure.
# zsh resolves a command once per session and caches it, so a shell that ran the tool before the
# install keeps running the old binary afterwards - while `which` does a fresh lookup and reports
# the new path. The pair is baffling: `which rg` says /usr/local/bin/rg and `rg --version` says
# the old number. Reproduced deliberately: a copy appearing earlier on the path mid-session is
# ignored until `rehash`.
REHASH_NOTE = (
    "Afterwards, run `rehash` in any shell that already used the tool, or open a new terminal. "
    "zsh caches where it found a command, so an existing session keeps running the old binary "
    "even though `which` reports the new path - which reads as the install having silently "
    "failed."
)

# Where an `.install` recipe puts a command-line binary. Every one examined writes here through
# a pkgroot - GitHubCLI and ripgrep both copy to `%pkgroot%/usr/local/bin/` - but it is a
# convention rather than a guarantee, so it is a preference rather than a hard-coded fact.
CLI_INSTALL_DIR_DEFAULT = "/usr/local/bin"


def arch_guidance() -> str:
    """The step after `make-override` that nothing was saying, and that changes the outcome.

    A download recipe picks one architecture through an `ARCH` input, and the author chooses the
    default. `GitHubCLI` defaults to `amd64`; on Apple Silicon, running it as created replaces a
    native binary with an Intel one that needs Rosetta. Naming the machine's architecture is more
    use than naming the risk, because the fix is to write that value into the override.
    """
    machine = platform.machine()
    return (
        "Before running it, open the override and set `ARCH` in its `Input` to `{}` to match "
        "this Mac. Some recipes default to Intel - `GitHubCLI` is one - so an override used as "
        "created can replace a native binary with one that needs Rosetta.".format(
            "arm64" if machine == "arm64" else machine
        )
    )


def install_takes_effect(
    tool: Mapping[str, Any], install_dir: str, search_path: Sequence[str]
) -> bool:
    """Would installing win over the copy the shell resolves today?

    A comparison of *positions*, not of directory names. The earlier version tested whether the
    tracked copy already sat in the install directory, which answered a narrower question and got
    the common case backwards: `gh` lives in ~/bin and the recipe installs to /usr/local/bin, so
    equality said "no effect" - but /usr/local/bin is third in this machine's real PATH and
    ~/bin is eighteenth, so the install wins comfortably.

    Unknown positions are treated as not-winning. Claiming an install will take effect when the
    order cannot be established is the expensive direction to be wrong in: it promises a
    one-command fix and delivers a binary the shell never runs.
    """
    order = list(search_path)
    current = os.path.dirname(str(tool.get("path", "")))
    if install_dir not in order or current not in order:
        return False
    return order.index(install_dir) <= order.index(current)


def precedence_note(tool: Dict[str, Any], install_dir: str, search_path: Sequence[str]) -> str:
    """Why installing will not change what runs, in the plainest terms available.

    Deliberately spelled out rather than named. Calling this "shadowing" describes it to somebody
    who already knows, and explains nothing to anybody else.
    """
    name = str(tool.get("name", ""))
    directory = os.path.dirname(str(tool.get("path", "")))
    if install_takes_effect(tool, install_dir, search_path):
        return ""
    return (
        "your `{}` is {}/{}, and the recipe installs to {}/{}. Your shell finds {} first, so it "
        "would keep running the old one and the version here would not change. Remove {}/{} "
        "first, or accept that the update needs two steps".format(
            name, directory, name, install_dir, name, directory, directory, name
        )
    )


def store_page_url(adam_id: str) -> str:
    """A link to one app's store page, or "" when the adam ID is unknown.

    `macappstore://` opens the App Store app directly. Without an adam ID there is no page to
    point at, and an empty command is already how a finding says "no single command".
    """
    if not adam_id:
        return ""
    return shell_command("open", shell_argument("macappstore://apps.apple.com/app/id" + adam_id))


def resolve_autopkg_updates(
    status_path: str,
    checks: Optional[List[Dict[str, Any]]] = None,
    operator_cache: Optional[str] = None,
) -> List[Resolution]:
    """Overrides whose recipe offers a newer version than the one installed, and the uncompared.

    The gap this closes was the worst kind: light 3 failed with `2 updates available` and the
    window had nothing to click. So every verdict the light fails over has a blocking row here:
    `update-available`, measured against the installed bundle, and `update-unconfirmed`, a new
    download whose version could not be read. `unchanged` fails nothing and has a row too, so an
    app the check could not compare is named rather than counted as current.

    Each item runs the `target` the check ran - the override's identifier - and a record
    without one gets no command, because the shortname can resolve to the public recipe and its
    defaults instead of the override and the inputs set for this machine. An app behind whose
    package the operator's own last run already built at the offered version gets that
    package's `installer` line instead: `autopkg run` would download nothing and its Installer
    would skip, so the run closes nothing (`built_package`). `checks` is a re-check's fresh
    reading; absent, the light's artifact is read. `operator_cache` is autopkg's own cache, read
    from its preferences when absent.
    """
    if checks is None:
        directory = os.path.dirname(status_path)
        checks = read_json_list(os.path.join(directory, "recipe-checks.json"), "checks")
    artifacts.unhandled(
        "recipe checks",
        [str(check.get("verdict", "")) for check in checks],
        RECIPE_VERDICTS_REPORTED + RECIPE_VERDICTS_QUIET,
    )
    artifacts.unhandled(
        "offered version source",
        [str(check.get("offered_source", "")) for check in checks],
        recipe_feeds.OFFER_SOURCES,
    )
    feeds = recipe_feeds.by_target(status_path)
    behind_checks = [check for check in checks if check.get("verdict") == "update-available"]
    unchanged_checks = [check for check in checks if check.get("verdict") == "unchanged"]
    cache_dir = (
        operator_cache
        if operator_cache is not None
        else operator_autopkg_cache()
        if behind_checks or unchanged_checks
        else ""
    )
    # A dict comprehension: each behind check's target to (the package built at its offer, why
    # none was established), read from the operator's own cache.
    built = {
        str(check.get("target", "")): built_package(cache_dir, str(check.get("target", "")), check)
        for check in behind_checks
        if check.get("target")
    }

    def item_name(check: Mapping[str, Any], verdict: str) -> str:
        return (
            str(check.get("app") or check.get("recipe"))
            + " "
            + str(check.get("note") or check.get("installed_version", ""))
            # A verdict kept through a refused check is dated, so it never reads as this run's
            # measurement.
            + (
                " (as measured {}; {})".format(
                    check.get("carried_from_utc"), carried_check_reason(check)
                )
                if check.get("carried_from_utc")
                else ""
            )
            + (
                recipe_feeds.confirmation_suffix(feeds.get(str(check.get("target", ""))))
                if verdict == "unchanged"
                else recipe_feeds.update_suffix(feeds.get(str(check.get("target", ""))))
            )
        )

    def verdict_items(verdict: str, with_package: Optional[bool] = None) -> List[ResolutionItem]:
        # A list comprehension over the checks with this verdict, filtered by whether the
        # operator's cache already contains a package built at the offer when `with_package` asks.
        # A cooling or withheld update is left to the held row (`hold_rows`).
        matching = [
            check
            for check in checks
            if check.get("verdict") == verdict
            and (with_package is None or bool(package_for(check)[0]) == with_package)
            and not release_holds.is_cooling(check)
        ]
        rows: List[ResolutionItem] = []
        for check in sorted(matching, key=lambda entry: str(entry.get("app", ""))):
            package, unread = package_for(check)
            command = update_command(check, verdict, package)
            name = item_name(check, verdict)
            if with_package is False and unread:
                name += "; {}".format(unread)
            rows.append(item(name, autopkg_update_item_path(check), command, check_source(check)))
        return rows

    def package_for(check: Mapping[str, Any]) -> Tuple[str, str]:
        """`built`'s answer, except where light 3's hold installs an older release than the
        offer: the package was built at the newest release, which is still cooling."""
        hold = hold_rows.hold_of(check)
        if hold and hold.get("install_version") != check.get("offered_version"):
            return "", ""
        return built.get(str(check.get("target", "")), ("", ""))

    def update_command(check: Mapping[str, Any], verdict: str, package: str) -> str:
        """The install for one update: the built package, the checked download or a plain run,
        pinned to the kept copy of the release that cooled where light 3 kept one."""
        target = str(check.get("target") or "")
        if package:
            command = shell_command(
                "sudo /usr/sbin/installer -pkg", shell_argument(package), "-target /"
            )
        elif target and verdict != "unchanged" and checked_download(check):
            # The release the check already downloaded, so the run does not fetch it again.
            command = shell_command(
                "autopkg run --pkg",
                shell_argument(checked_download(check)),
                shell_argument(target),
            )
        elif target and verdict != "unchanged":
            command = shell_command("autopkg run", shell_argument(target))
        else:
            command = ""
        return hold_rows.pinned_command(command, check)

    install_note = (
        "One command per app rather than a bulk form: each installs software, and a single "
        "command spanning several is one nobody reads before running it. Each names the override "
        "by its identifier, the same target the check ran, so the run uses the inputs set for "
        "this machine - ARCH among them. The path on each row is the download the check resolved."
        " Where that download is still in downtimer's cache, unchanged since the check, `--pkg`"
        " hands it to the run, so the release is downloaded once rather than twice; autopkg"
        " copies it into its own cache and the recipe verifies and installs it as usual."
    )
    rows: List[Resolution] = []
    prebuilt = verdict_items("update-available", with_package=True)
    if prebuilt:
        rows.append(
            make_resolution(
                category="autopkg-updates",
                tier=TIER_READ_OUTPUT,
                privileged=True,
                key="autopkg-updates.behind-own-build",
                detail=(
                    "Each override's `--check` resolved a release newer than the installed bundle,"
                    " and the newest receipt in your own AutoPkg cache for that override is a run "
                    "that read that same version and built or downloaded this package. So "
                    "`autopkg run` would download nothing, and its Installer step skips an "
                    "unchanged download: the run reports success and leaves the app where it is. "
                    "Whatever that run's install did, the installed copy is older now - an "
                    "install that failed, or an app's own updater putting an older copy back. "
                    "Installing the package is what closes it."
                ),
                count=len(prebuilt),
                command="",
                command_note=(
                    "One `installer` line per app, the command autopkg's own install daemon runs "
                    "for an `.install` recipe. It needs an administrator's password. If the app "
                    "has a staged Squirrel update older than this release, remove that first "
                    "(the Staged updates row), or quitting the app puts the older copy back again."
                    " Re-check This re-reads the installed version from the bundle and compares it"
                    " with the version the light recorded."
                ),
                items=prebuilt,
            )
        )
    behind = verdict_items("update-available", with_package=False)
    if behind:
        rows.append(
            make_resolution(
                category="autopkg-updates",
                tier=TIER_READ_OUTPUT,
                key="autopkg-updates.behind-recipe",
                detail=(
                    "Each override's `--check` resolved a release, and the installed bundle is "
                    "older than it: the release's own bundle in the download where that is a zip, "
                    "the version the recipe read from its feed, or the version your own autopkg "
                    "run read from the same download. The release is in downtimer's "
                    "own cache. What is left is the install: one command per app, which downloads "
                    "into autopkg's cache and installs that. It installs only when that download "
                    "is new to your cache: where your own last run already fetched this release, "
                    "its install step skips and nothing changes. Each item says where your cache"
                    " did not establish that. Read the output rather than trusting the exit code -"
                    " an install can fail on a mounted volume or against a running application "
                    "while the run still reports success."
                ),
                count=len(behind),
                command="",
                command_note=install_note
                + " Re-check This re-reads the installed version from the bundle and compares it "
                "with the version the light recorded.",
                items=behind,
            )
        )
    # A list comprehension: the updates light 3's cooldown holds, in a row that blocks nothing.
    held_checks = [
        check
        for check in sorted(behind_checks, key=lambda entry: str(entry.get("app", "")))
        if release_holds.is_cooling(check)
    ]
    if held_checks:
        rows.append(
            hold_rows.held_app_row(
                [
                    hold_rows.held_item(
                        item_name(check, "update-available"),
                        autopkg_update_item_path(check),
                        update_command(check, "update-available", package_for(check)[0]),
                        check,
                    )
                    for check in held_checks
                ],
            )
        )
    unconfirmed = verdict_items("update-unconfirmed")
    if unconfirmed:
        rows.append(
            make_resolution(
                category="autopkg-updates",
                tier=TIER_READ_OUTPUT,
                key="autopkg-updates.download-version-unread",
                detail=(
                    "Each override's `--check` downloaded a release that differs from the one "
                    "downtimer's cache had, and nothing it wrote names that release's version: "
                    "no recipe step output one, the download is not a zip containing the app, and "
                    "no run in your own AutoPkg cache read a version from the same file. "
                    "So the installed copy was not compared with it. This fails the light on the "
                    "run that downloads it and not after, since the next check finds that copy "
                    "cached."
                ),
                count=len(unconfirmed),
                command="",
                command_note=install_note
                + " Re-check This cannot clear these, because there is no version to compare the "
                "bundle with; light 3's next run decides again.",
                items=unconfirmed,
            )
        )
    unchanged: List[ResolutionItem] = []
    for check in sorted(unchanged_checks, key=lambda entry: str(entry.get("app", ""))):
        target = str(check.get("target") or "")
        name = item_name(check, "unchanged")
        etag, size = str(check.get("offered_etag", "")), str(check.get("offered_size", ""))
        state, package, why = operator_run_of_download(cache_dir, target, etag, size)
        command = ""
        if not target:
            name += "; the check recorded no override identifier to run"
        elif state != OPERATOR_RUN_SAME:
            command = shell_command("autopkg run -v", shell_argument(target))
            name += "; running the override installs whatever it downloads, and downtimer did not"
            name += " read that version"
            if state == OPERATOR_RUN_UNKNOWN:
                name += (
                    ", nor whether your own cache already has that file ({}), in which case the"
                    " run installs nothing".format(why)
                )
        elif package:
            command = shell_command(
                "sudo /usr/sbin/installer -pkg", shell_argument(package), "-target /"
            )
            name += (
                "; your own last run of it downloaded this same file, so `autopkg run` would skip"
                " its install: this is the package that run built, at a version downtimer did not"
                " read"
            )
        else:
            name += (
                "; no command: your own last run of it downloaded this same file, so `autopkg run`"
                " would skip its install, and that run built no package to install instead"
            )
        unchanged.append(item(name, autopkg_update_item_path(check), command, check_source(check)))
    if unchanged:
        rows.append(
            make_resolution(
                category="autopkg-updates",
                tier=TIER_READ_OUTPUT,
                blocks_light=False,
                # Rule 2 keeps this from failing the light, since no version was compared; it is
                # still work wherever an item hands over a run that can install the release.
                actionable=any(entry["command"] for entry in unchanged),
                privileged=any(entry["command"].startswith("sudo ") for entry in unchanged),
                key="autopkg-updates.recipe-download-version-unread",
                detail=(
                    "Each override's `--check` found nothing newer than the download downtimer's "
                    "cache contains, and that download's version could not be read, so whether the "
                    "installed copy is at least that release was not measured. Nothing fails for "
                    "this: nothing shows the app is behind. Where the app's own update feed was "
                    "read, each item says what it said. To have downtimer read a disk image's "
                    "version instead, turn on `defaults write com.github.arubdesu.downtimer "
                    "AutopkgMountDiskImagesForVersions -bool true`: it is off by default because "
                    "security software can stall or refuse a mount."
                ),
                count=len(unchanged),
                command="",
                command_note=(
                    "One command per app, optional: `autopkg run -v` by the override's "
                    "identifier where your own AutoPkg cache has no run of it or its last run "
                    "downloaded a different file, so the run downloads and installs the current "
                    "release; the package your last run built where that run downloaded this same"
                    " file, since `autopkg run` would then skip its install. An item with no "
                    "command has no run that would change anything. A recipe whose `.download` "
                    "parent outputs a version, or downloads a zip, makes these comparable. "
                    "Re-check This cannot clear these, because there is no version to compare the "
                    "bundle with; light 3's next run decides again."
                ),
                items=unchanged,
            )
        )
    return rows


def checked_download(check: Mapping[str, Any]) -> str:
    """The file the check downloaded, when it is still the one it identified; else "".

    The check ran in downtimer's private cache, and the next check or the cache purge can replace
    or remove that file, so it is handed over only while its size and the ETag beside it in
    `<file>.info.json`, which autopkg's URLDownloader writes, match what the check recorded. Read
    on every report build, so a row never names a file that has changed under it. A stand-in the
    cache prune left passes both - it keeps the size, and the prune leaves the sidecar - so it is
    refused by its own test: handed over, autopkg copies the zeros into its own cache and fails
    to mount them.
    """
    path = str(check.get("offered_path") or "")
    etag, size = str(check.get("offered_etag") or ""), str(check.get("offered_size") or "")
    if not path or not etag or not size:
        return ""
    if download_versions.is_stand_in(path):
        return ""
    try:
        if str(os.path.getsize(path)) != size:
            return ""
        with open(path + ".info.json", encoding="utf-8") as handle:
            info = json.load(handle)
    except (OSError, ValueError):
        return ""
    headers = info.get("http_headers") if isinstance(info, dict) else None
    return path if isinstance(headers, dict) and str(headers.get("ETag", "")) == etag else ""


def autopkg_update_item_path(check: Mapping[str, Any]) -> str:
    """The download the check resolved, else the bundle: the key a re-check marks items by."""
    return str(check.get("offered_path") or check.get("path") or "")


def operator_autopkg_cache() -> str:
    """autopkg's own cache: its CACHE_DIR preference, else its default. Never downtimer's.

    The cache `autopkg run <target>` uses when nothing passes `-k CACHE_DIR=`, which is the
    command handed over; downtimer's private cache is where the checks ran, and contains only them.
    """
    configured = read_autopkg_preferences(("CACHE_DIR",)).get("CACHE_DIR")
    return os.path.expanduser(str(configured or AUTOPKG_CACHE_DIR_DEFAULT))


def built_package(cache_dir: str, target: str, check: Mapping[str, Any]) -> Tuple[str, str]:
    """(the package the operator's last run of `target` built at the offered version, why not).

    autopkg skips its Installer step when the download did not change and no new package was
    built (`Installer.install` in autopkglib), so once the operator's own cache contains the offered
    release, `autopkg run` installs nothing. That holds only for a cache whose newest receipt is a
    full run - a `--check` stops at EndOfCheckPhase and writes no Installer step - that read the
    offered version and gave its Installer a package still on disk and not rewritten since.
    The version is the last a step output before the Installer, a Versioner's or a release
    provider's, compared as text with the offer: equal is the only answer this needs.
    Anything less establishes nothing, and the second value says what was missing - except for
    a cache with no run of it at all, where the run's download is new and installs, so there
    is nothing to warn about and both values are empty.
    """
    offered = str(check.get("offered_version") or check.get("offered_build") or "")
    receipts = os.path.join(cache_dir, target, "receipts")
    try:
        names = [name for name in os.listdir(receipts) if name.endswith(".plist")]
    except FileNotFoundError:
        return "", ""
    except OSError as list_error:
        return "", "its receipts in your AutoPkg cache did not read ({})".format(
            type(list_error).__name__
        )
    newest, newest_mtime = "", -1.0
    for name in names:
        try:
            mtime = os.path.getmtime(os.path.join(receipts, name))
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = os.path.join(receipts, name), mtime
    if not newest:
        return "", ""
    try:
        with open(newest, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as receipt_error:
        return "", "its newest receipt did not read ({})".format(type(receipt_error).__name__)
    if not isinstance(steps, list):
        return "", "its newest receipt is not a list of steps"
    version, package = "", ""
    for step in [entry for entry in steps if isinstance(entry, dict)]:
        if str(step.get("Processor", "")).endswith("Installer"):
            given = step.get("Input")
            package = str(given.get("pkg_path", "") or "") if isinstance(given, dict) else ""
            break
        output = step.get("Output")
        stated = str(output.get("version", "") or "") if isinstance(output, dict) else ""
        if stated and binary_version.release_shaped(stated):
            version = stated
    if not package:
        return "", "your last run of it in your AutoPkg cache gave no package to an Installer step"
    if not offered or version != offered:
        return "", "your last run of it read {}, not the offered {}".format(
            version or "no version", offered or "(none)"
        )
    try:
        package_mtime = os.path.getmtime(package)
    except OSError:
        return "", "the package your last run of it built is gone"
    if package_mtime > newest_mtime:
        return "", "the package your last run of it built was rewritten after that run"
    return package, ""


def operator_cache_survey(
    config: Dict[str, Any], status_path: str, derive: bool = True
) -> operator_cache.Survey:
    """autopkg's own cache measured against its threshold; nothing is walked when that is 0.

    The protected paths are gathered here because both are this module's: the package an *already
    built* row hands over (`built_package`, from the light's recipe checks) and the pin reports
    light 2 reads. Clearing the cache removes them, so the row names those inside it.

    `derive` False walks without the held paths and the overrides' folders, for light 3's
    published walk: every report build derives both again (`reported_operator_cache`), so
    deriving them for the walk as well spent them twice.
    """
    threshold = operator_cache.threshold_bytes(config)
    if not threshold:
        return operator_cache.survey("", 0, set())
    started = time.monotonic()
    cache_dir = operator_autopkg_cache()
    if derive:
        protected = protected_cache_paths(config, status_path, cache_dir)
        found = operator_cache.survey(cache_dir, threshold, protected, cache_download_pins(config))
    else:
        found = operator_cache.survey(cache_dir, threshold, set())
    unmeasured = operator_cache.measured(found)
    dtcommon.log(
        "operator cache: {:.2f}s ({}, threshold {}{}{})".format(
            time.monotonic() - started,
            cache_prune.size_text(found["total_bytes"]),
            cache_prune.size_text(threshold),
            ", {} held".format(len(found["held"])) if derive else "",
            "; not measured: " + unmeasured if unmeasured else "",
        )
    )
    return found


def publish_operator_cache_survey(config: Dict[str, Any], status_path: str) -> str:
    """Light 3: walk autopkg's cache now and publish the walk for report builds to read. Returns
    an error, "" when published or when a newer walk is already there.

    Walked outside the state lock, published under it, and only when the walk on disk did not
    start after this one (`operator_cache.published_start`): a re-check that cleared the cache
    while this was walking published a walk taken after this one's start, and replacing it would
    bring the cleared total back. Compared by start, not by when the file was written, so a
    re-check that started first and published while this walked does not refuse this later walk.
    Written every run even when unchanged, so its date says the walk is current
    (`operator_cache.SURVEY_MAX_AGE_SECONDS`)."""
    started = time.time()
    found = operator_cache_survey(config, status_path, derive=False)
    support_dir = os.path.dirname(os.path.expanduser(status_path))
    with artifacts.state_lock(status_path) as lock_error:
        if lock_error:
            return lock_error
        if operator_cache.published_start(support_dir) > started:
            dtcommon.log("operator cache: a newer walk was published while this one ran; kept it")
            return ""
        return operator_cache.publish(support_dir, found, started)


def rechecked_survey_steps(
    status_path: str, found: operator_cache.Survey, started: float
) -> Tuple[Callable[[], str], Callable[[], None]]:
    """(publish, restore) for the re-check's walk, both run under the state lock its caller holds.

    `publish` writes the walk unless the stored one is the same, younger than
    `operator_cache.SURVEY_REFRESH_SECONDS` and started no earlier than this re-check, so a walk
    that matches an old one still renews its date and the stored start is never older than the
    re-check that agrees with it; it returns an error. `restore` puts back the
    file `publish` replaced, for a re-check whose rows then did not publish: the walk and the rows
    land together or neither does. Its bytes hold the walk's start, and its modification time is
    kept too, which is what a light's walk is compared with for a file written before walks were
    stamped (`operator_cache.published_start`): a new one refused that walk."""
    support_dir = os.path.dirname(os.path.expanduser(status_path))
    path = os.path.join(support_dir, operator_cache.SURVEY_NAME)
    # The file's bytes and (atime, mtime) in nanoseconds; None for no file.
    replaced: List[Optional[Tuple[bytes, Tuple[int, int]]]] = []

    def publish() -> str:
        stored, _ = operator_cache.published(status_path)
        age = dtcommon.age_seconds(stored["surveyed_utc"]) if stored is not None else None
        if stored is not None:
            stored["surveyed_utc"] = ""
        # Skipped only while the stored walk started no earlier than this one: kept with an
        # earlier start, a light walk that started before this re-check could replace it.
        if (
            stored == found
            and age is not None
            and age < operator_cache.SURVEY_REFRESH_SECONDS
            and operator_cache.published_start(support_dir) >= started
        ):
            return ""
        try:
            with open(path, "rb") as handle:
                previous: Optional[Tuple[bytes, Tuple[int, int]]] = (
                    handle.read(),
                    (os.fstat(handle.fileno()).st_atime_ns, os.fstat(handle.fileno()).st_mtime_ns),
                )
        except OSError:
            previous = None
        error = operator_cache.publish(support_dir, found, started)
        if not error:
            replaced.append(previous)
        return error

    def restore() -> None:
        if not replaced:
            return
        previous = replaced[0]
        try:
            if previous is None:
                os.unlink(path)
                return
            error = artifacts.write_atomically(path, previous[0])
            if error:
                dtcommon.log("operator cache survey not restored: " + error)
                return
            os.utime(path, ns=previous[1])
        except OSError as restore_error:
            if previous is not None:
                dtcommon.log("operator cache survey not restored: {}".format(restore_error))

    return publish, restore


def reported_operator_cache(config: Dict[str, Any], status_path: str) -> operator_cache.Survey:
    """Light 3's last walk of autopkg's cache, for a report build: today's threshold, and the held
    paths derived again, since a package an *Updates ready* row hands over can postdate the walk."""
    threshold = operator_cache.threshold_bytes(config)
    # Lambdas, so the protected paths are gathered only once the survey names a root, and the
    # overrides' folders only once it has two folders to group.
    return operator_cache.reported(
        status_path,
        threshold,
        lambda root: protected_cache_paths(config, status_path, root),
        operator_autopkg_cache,
        lambda: cache_download_pins(config),
    )


def cache_download_pins(config: Dict[str, Any]) -> Dict[str, override_download.Pin]:
    """Each reachable override and its chain, for naming the folder of a product in use.

    The index is the copy light 3 cached beside the recipe map, read and never fetched: without
    it a chain is walked through the recipes beside each child, and an override's own parent is
    still named.
    """
    override_dirs, _ = resolution_model.reachable_override_dirs(config)
    map_path = os.path.expanduser(str(config.get("autopkg", {}).get("recipe_map_path", "")))
    index_cache = os.path.join(os.path.dirname(map_path), "autopkg-search-index.json")
    index = recipe_index.read_index_file(index_cache) if map_path else None
    repo_root = os.path.expanduser(pkg_receipts.RECIPE_REPOS_ROOT)
    return override_download.pins(override_dirs, index or {}, repo_root)


def protected_cache_paths(config: Dict[str, Any], status_path: str, cache_dir: str) -> Set[str]:
    """Paths in autopkg's cache another row or light reads, which clearing it would remove."""
    directory = os.path.dirname(status_path)
    checks = read_json_list(os.path.join(directory, "recipe-checks.json"), "checks")
    # A set comprehension of the package each behind app's *already built* row would hand over.
    protected = {
        built_package(cache_dir, str(check.get("target", "")), check)[0]
        for check in checks
        if check.get("verdict") == "update-available" and check.get("target")
    }
    override_dirs = pin_reports.configured_override_dirs(config)
    for kind in (pin_reports.KIND_TERRAFORM, pin_reports.KIND_PRECOMMIT):
        override = pin_reports.find_audit_override(kind, override_dirs)
        protected.add(os.path.expanduser(pin_reports.report_path_for(kind, config, override)))
    return {path for path in protected if path}


OPERATOR_RUN_NONE = "none"
OPERATOR_RUN_OTHER = "other-file"
OPERATOR_RUN_SAME = "same-file"
OPERATOR_RUN_UNKNOWN = "unknown"


def operator_run_of_download(
    cache_dir: str, target: str, etag: str, size: str
) -> Tuple[str, str, str]:
    """(whether your last run of `target` fetched this file, the package it built, why unknown).

    URLDownloader sets `download_changed` false for a file already in the cache, and both
    `Installer` and `InstallFromDMG` then skip, so `autopkg run` installs nothing once the
    operator's own cache contains the check's download. Same file means the newest receipt's
    download has the ETag and length the server named for the check's, as
    `download_versions.version_from_operator_run` compares them. The package is that run's
    Installer input, only while it is on disk and not rewritten since; "" otherwise.
    """
    if not cache_dir or not target:
        return OPERATOR_RUN_UNKNOWN, "", "no autopkg cache of your own was named"
    receipts = os.path.join(cache_dir, target, "receipts")
    try:
        names = [name for name in os.listdir(receipts) if name.endswith(".plist")]
    except FileNotFoundError:
        return OPERATOR_RUN_NONE, "", ""
    except OSError as list_error:
        return (
            OPERATOR_RUN_UNKNOWN,
            "",
            "its receipts did not read ({})".format(type(list_error).__name__),
        )
    newest, newest_mtime = "", -1.0
    for name in names:
        try:
            mtime = os.path.getmtime(os.path.join(receipts, name))
        except OSError:
            continue
        if mtime >= newest_mtime:
            newest, newest_mtime = os.path.join(receipts, name), mtime
    if not newest:
        return OPERATOR_RUN_NONE, "", ""
    if not etag or not size:
        return OPERATOR_RUN_UNKNOWN, "", "the server named no ETag and length for the download"
    try:
        with open(newest, "rb") as handle:
            steps = plistlib.load(handle)
    except dtcommon.PLIST_READ_ERRORS as receipt_error:
        return (
            OPERATOR_RUN_UNKNOWN,
            "",
            "its newest receipt did not read ({})".format(type(receipt_error).__name__),
        )
    identity: Optional[Tuple[str, str]] = None
    package = ""
    listed = steps if isinstance(steps, list) else []
    # A list comprehension keeping the receipt's steps that are dicts.
    for step in [entry for entry in listed if isinstance(entry, dict)]:
        output = step.get("Output")
        if isinstance(output, dict) and output.get("pathname"):
            identity = (str(output.get("etag", "")), str(output.get("file_size", "")))
        given = step.get("Input")
        if str(step.get("Processor", "")).endswith("Installer") and isinstance(given, dict):
            package = str(given.get("pkg_path", "") or "")
    if identity is None:
        return OPERATOR_RUN_UNKNOWN, "", "its newest run in your AutoPkg cache downloaded nothing"
    if identity != (etag, size):
        return OPERATOR_RUN_OTHER, "", ""
    try:
        if package and os.path.getmtime(package) > newest_mtime:
            package = ""
    except OSError:
        package = ""
    return OPERATOR_RUN_SAME, package, ""


def rechecked_autopkg_updates(status_path: str) -> Tuple[List[Resolution], Dict[str, str], str]:
    """(rows from a fresh read of each behind bundle, item paths kept unread, why nothing was).

    Offline: the install rewrites the bundle, and the offered version is the one the light's check
    read, compared by `recipe_feeds.offer_currency` as the check compared it. A bundle that is gone
    was removed, which closes its item. One that will not read, or whose figures no longer
    compare, is not measured and stays. An `update-unconfirmed` item has no version to compare
    with, so it always stays and is named.
    """
    document, error = artifacts.load(
        os.path.join(os.path.dirname(status_path), "recipe-checks.json"), RECIPE_CHECKS_SCHEMA
    )
    if error:
        return [], {}, error
    refreshed: List[Dict[str, Any]] = []
    unmeasured: Dict[str, str] = {}
    for check in [entry for entry in document.get("checks") or [] if isinstance(entry, dict)]:
        verdict = check.get("verdict")
        path = str(check.get("path", ""))
        if verdict == "update-unconfirmed":
            unmeasured[autopkg_update_item_path(check)] = "no offered version to compare with"
            refreshed.append(check)
            continue
        if verdict != "update-available":
            refreshed.append(check)
            continue
        if path and not os.path.lexists(path):
            continue
        short, build = self_updaters.installed_versions(path) if path else ("", "")
        if not short and not build:
            unmeasured[autopkg_update_item_path(check)] = "bundle unreadable"
            refreshed.append(check)
            continue
        fresh = dict(check, installed_version=short or build, installed_build=build)
        currency = recipe_feeds.offer_currency(fresh)
        if currency == cli_tools.CURRENCY_CURRENT:
            fresh["verdict"] = "current"
        elif currency != cli_tools.CURRENCY_BEHIND:
            unmeasured[autopkg_update_item_path(check)] = (
                "installed and offered figures do not compare"
            )
            refreshed.append(check)
            continue
        else:
            fresh["note"] = "installed {}; the recipe offers {} ({})".format(
                fresh["installed_version"],
                recipe_feeds.figure(check.get("offered_version"), check.get("offered_build")),
                check.get("offered_source"),
            )
        refreshed.append(fresh)
    return resolve_autopkg_updates(status_path, refreshed), unmeasured, ""


def resolve_recipe_checks(status_path: str) -> List[Resolution]:
    """Recipe checks that reached no verdict this run: refused by GitHub, or failed.

    Two rows in `autopkg-checks`, each answering for itself. A refused check blocks nothing:
    only waiting or a token lifts GitHub's limit, so a light failing over it would mean *wait*
    (decision: a rate limit is not a failure). The row names what each kept and when that was
    measured. A failed check blocks, as the light's `check_errors` does, and each item hands over
    the run that reproduces it: the same `--check`, verbose, against the same private cache.
    A third, non-blocking row names the GitHub-backed checks kept inside their re-ask interval
    (`not_asked`), each with the verdict it kept and when that was measured; a kept failure is
    still on the failed row, dated. A fourth, non-blocking row names the checks the download gate
    skipped on a low data connection (`skipped`), each with its last result and why, and a fifth
    the checks it postponed in Low Power Mode.
    """
    checks_path = os.path.join(os.path.dirname(status_path), "recipe-checks.json")
    document, error = artifacts.load(checks_path, RECIPE_CHECKS_SCHEMA)
    found = document.get("checks") if not error else None
    listed = found if isinstance(found, list) else []
    checks = [check for check in listed if isinstance(check, dict)]
    by_app = sorted(checks, key=lambda entry: str(entry.get("app", "")))
    refused = [check for check in by_app if check.get("rate_limited")]
    deferred = [check for check in by_app if check.get("not_asked")]
    skipped = [check for check in by_app if check.get("skipped")]
    # Split by the reason the gate wrote, so each row says why its checks did not run.
    low_power_skipped = [
        check
        for check in skipped
        if download_gate.note_reason([str(check.get("skipped", ""))])
        == download_gate.REASON_LOW_POWER
    ]
    low_data_skipped = [check for check in skipped if check not in low_power_skipped]
    failed = [check for check in by_app if check.get("verdict") == "error"]
    cache_dir = str(document.get("cache_dir", "")) if not error else ""
    rows: List[Resolution] = []
    if refused:
        rows.append(
            make_resolution(
                walkthrough="github-rate-limit",
                category="autopkg-checks",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                # The limit resets on its own within the hour; nobody has anything to do.
                actionable=False,
                key="autopkg-checks.rate-limited",
                detail=(
                    "GitHub refused the API request each of these recipes makes, and the check was "
                    "not retried: the limit lasts up to an hour, and asking again inside it only "
                    "costs time. Each keeps the verdict its last check measured against the version"
                    " installed now, dated, or is unknown where there is none. None of them fails "
                    "the light. A kept update is still on the Updates ready row and still fails it,"
                    " because that update was measured."
                ),
                count=len(refused),
                command="",
                command_note=(
                    "Nothing to run: the limit resets within the hour, and the next third-party "
                    "run asks again. Without a token GitHub allows 60 API requests an hour from "
                    "one address. AutoPkg sends a GitHub token when one is set - its "
                    "`GITHUB_TOKEN` preference, or the file `~/.autopkg_gh_token` - which raises "
                    "that limit. Nothing here writes one: keeping a token is your decision."
                ),
                items=[
                    item(
                        "{} {}: {}".format(
                            check.get("app"),
                            check.get("installed_version", ""),
                            "{}, measured {}{}".format(
                                check.get("verdict"),
                                check.get("measured_utc"),
                                "; " + str(check.get("refusal"))
                                if str(check.get("refusal", "")).startswith(github_budget.NOT_ASKED)
                                else "",
                            )
                            if check.get("carried_from_utc")
                            else "{} ({})".format(check.get("verdict"), check.get("note", "")),
                        ),
                        source=check_source(check),
                    )
                    for check in refused
                ],
            )
        )
    if deferred:
        rows.append(
            make_resolution(
                walkthrough="github-rate-limit",
                category="autopkg-checks",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                actionable=False,
                key="autopkg-checks.not-asked",
                detail=(
                    "These recipes ask GitHub's API for their release, and a check that asks GitHub"
                    " runs at most every {} hours, so the 60 requests GitHub allows an hour without"
                    " a token last. Each keeps the verdict its last check measured, dated, and is "
                    "counted as that verdict: a kept update still fails the light on the Updates "
                    "ready row, and a kept failure on the failed row. A release GitHub publishes "
                    "is noticed up to {} hours later.".format(
                        github_budget.MIN_GITHUB_REASK_SECONDS // 3600,
                        github_budget.MIN_GITHUB_REASK_SECONDS // 3600,
                    )
                ),
                count=len(deferred),
                command="",
                command_note=(
                    "Nothing to run: the next third-party run past each date asks again. A manual "
                    "re-scan keeps the same interval."
                ),
                items=[
                    item(
                        "{} {}: {}, measured {}; {}".format(
                            check.get("app"),
                            check.get("installed_version", ""),
                            check.get("verdict"),
                            check.get("measured_utc"),
                            check.get("not_asked"),
                        ),
                        source=check_source(check),
                    )
                    for check in deferred
                ],
            )
        )
    if low_data_skipped:
        rows.append(
            make_resolution(
                category="autopkg-checks",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                # A connection is nobody's to fix, and Check anyway is in the status menu.
                actionable=False,
                key="autopkg-checks.low-data",
                detail=(
                    "macOS reported the connection as expensive (cellular or a personal hotspot) "
                    "or constrained (Low Data Mode), and each of these recipes last downloaded more"
                    " than LowDataSkipThresholdMB, or has no recorded download, so its check, which"
                    " can download the whole installer, did not run. Each keeps its last result "
                    "with its date. None fails the light for the skip; a kept update is still on "
                    "the Updates ready row and still fails it, because that update was measured. A"
                    " recipe under the threshold still checks, and its new installer can still be "
                    "far bigger than its last one."
                ),
                count=len(low_data_skipped),
                command="",
                command_note=(
                    "Nothing to run: the next third-party run on another connection checks them. "
                    "Check anyway in the status menu runs them once now on this connection, "
                    "downloads included, and the next scheduled run skips them again. "
                    "`defaults write com.github.arubdesu.downtimer SkipDownloadsOnLowData -bool "
                    "false` turns the skip off."
                ),
                items=[
                    item(
                        "{} {}: {}; {}".format(
                            check.get("app"),
                            check.get("installed_version", ""),
                            "{}, measured {}".format(
                                check.get("verdict"), check.get("measured_utc")
                            )
                            if check.get("carried_from_utc")
                            else "{} ({})".format(check.get("verdict"), check.get("note", "")),
                            check.get("skipped"),
                        ),
                        source=check_source(check),
                    )
                    for check in low_data_skipped
                ],
            )
        )
    if low_power_skipped:
        rows.append(
            make_resolution(
                category="autopkg-checks",
                tier=TIER_PER_ITEM,
                blocks_light=False,
                # Low Power Mode is the person's own choice, and Check anyway is in the menu.
                actionable=False,
                key="autopkg-checks.low-power",
                detail=(
                    "Low Power Mode was on, on battery or on the power adapter, so the checks "
                    "that can download a whole installer were postponed, whatever their size. Each"
                    " keeps its last result with its date. None fails the light for the "
                    "postponement; a kept update is still on the Updates ready row and still fails"
                    " it, because that update was measured."
                ),
                count=len(low_power_skipped),
                command="",
                command_note=(
                    "Nothing to run: the next third-party run after Low Power Mode is off checks "
                    "them. Check anyway in the status menu runs them once now."
                ),
                items=[
                    item(
                        "{} {}: {}; {}".format(
                            check.get("app"),
                            check.get("installed_version", ""),
                            "{}, measured {}".format(
                                check.get("verdict"), check.get("measured_utc")
                            )
                            if check.get("carried_from_utc")
                            else "{} ({})".format(check.get("verdict"), check.get("note", "")),
                            check.get("skipped"),
                        ),
                        source=check_source(check),
                    )
                    for check in low_power_skipped
                ],
            )
        )
    if failed:
        rows.append(
            make_resolution(
                category="autopkg-checks",
                tier=TIER_PER_ITEM,
                blocks_light=True,
                key="autopkg-checks.failed",
                detail=(
                    "Each override's `--check` failed on every retry, so nothing established "
                    "whether these apps are current, and the light fails until a check passes. The "
                    "usual causes are an override input the recipe no longer accepts, a parent "
                    "recipe whose repo was removed or never added, trust information that no longer"
                    " matches, or a recipe broken upstream. Each row names autopkg's error."
                ),
                count=len(failed),
                command="",
                command_note=(
                    "Each command runs the check that failed, at `-vv`. It keeps `--check`, so an "
                    "`.install` recipe stops before it installs anything, and downtimer's own "
                    "cache, so it cannot consume a download your next `autopkg run` needs. Read "
                    "the output, fix the override, the recipe or its repo, then re-scan "
                    "third-party apps: only a check that passes clears this."
                ),
                items=[
                    item(
                        "{}: {}{}".format(
                            check.get("app"),
                            check_failure(str(check.get("note", ""))),
                            " (as measured {}; {})".format(
                                check.get("carried_from_utc"), carried_check_reason(check)
                            )
                            if check.get("carried_from_utc")
                            else "",
                        ),
                        "",
                        shell_command(
                            "autopkg run -vv --check",
                            shell_argument(str(check.get("target", ""))),
                            *(
                                ["-k", shell_argument("CACHE_DIR=" + cache_dir)]
                                if cache_dir
                                else []
                            ),
                        )
                        if check.get("target")
                        else "",
                        check_source(check),
                    )
                    for check in failed
                ],
            )
        )
    return rows


def carried_check_reason(check: Mapping[str, Any]) -> str:
    """Why a recipe check's verdict was kept: not asked this run, or refused by GitHub."""
    return str(
        check.get("not_asked")
        or github_budget.carried_because(str(check.get("refusal") or ""), REFUSED_CHECK)
    )


def check_failure(note: str) -> str:
    """autopkg's own error out of a failed check's note: the error a resignation wraps, line one.

    The resignation is the retry arithmetic around the error, which the light's details keep;
    the row is for what to fix.
    """
    error = note.split(dtcommon.RESIGNATION_LAST_ERROR, 1)[-1].strip()
    return error.splitlines()[0] if error else note


def publish(
    status_path: str,
    config: Dict[str, Any],
    verdicts: Optional[Dict[str, dependencies.Verdict]] = None,
) -> Optional[str]:
    """Write resolutions.json beside status.json. Returns an error string, or None.

    Called by every light, under the state lock, so the previous report read here is the one a
    re-check may have just merged into. Its standing clearances are kept and applied:
    without them, the next light to publish rebuilt a cleared row from an artifact the re-check
    had already measured past. `verdicts` is the pass's own dependency measurement, when the
    caller took one, so no tool is verified again inside the lock.
    """
    report = build_report(config, status_path, verdicts)
    target = os.path.join(os.path.dirname(status_path), RESOLUTIONS_FILENAME)
    previous, _ = artifacts.load(target, RESOLUTIONS_SCHEMA)
    standing = standing_clearances(previous.get(CLEARANCES_KEY), status_path, config)
    if standing:
        report["resolutions"] = without_cleared_items(report["resolutions"], standing, status_path)
        report[CLEARANCES_KEY] = standing
    # Snoozes are applied to the report before it is written and to status.json just after, so
    # the two agree on what is snoozed. status.json was written moments ago by the same pass, so
    # a snoozed light draws failing only until the app's settle delay has seen both writes.
    status, status_error = artifacts.load(status_path, STATUS_SCHEMA)
    status_before = canonical(status)
    # A light's flaky notices also go on the rows whose verdict rests on that source. From the
    # status.json this pass just wrote, so the row and the light name the same notices.
    footprint_store.attach_row_notices(report["resolutions"], status)
    snoozes.apply_documents(status_path, status, report)
    error = artifacts.publish(target, RESOLUTIONS_SCHEMA, report)
    if not error and not status_error and canonical(status) != status_before:
        # The report landed, so this is no report error: returned as one, the pass marked the
        # new report not refreshed. The light draws without its snooze until the next pass.
        snooze_error = artifacts.publish(status_path, STATUS_SCHEMA, status)
        if snooze_error:
            dtcommon.log("status.json snooze marks not written: " + snooze_error)
    return error or None


if __name__ == "__main__":
    # Its children run in sessions of their own, so a stop meant for this process stops them too.
    child_usage.stop_children_on_signals()
    sys.exit(main(sys.argv[1:]))
