"""Settings resolution, shared by the daemon and by the standalone report tools.

Split out of downtimer.py so `resolutions.py` can resolve settings without importing the
orchestrator that imports it. FALLBACK_DEFAULTS is a read-only floor, not the customization
surface: the com.github.arubdesu.downtimer preference domain outranks it and config.json, so a
code-signed deployment never needs this file edited.
"""

import copy
import json
import os
from typing import Any, Dict, List, Optional, Tuple

import artifacts
import dtcommon
import pin_reports

SUPPORT_DIR = "~/Library/Application Support/Downtimer"
CONFIG_FILENAME = "config.json"
DEFAULT_CONFIG_PATH = SUPPORT_DIR + "/" + CONFIG_FILENAME
# The degraded-or-full choice a support directory's first run made, so later runs keep it.
CHECK_MODE_FILENAME = "check-mode.json"
CHECK_MODE_SCHEMA = 1

FALLBACK_DEFAULTS: Dict[str, Any] = {
    "status_path": SUPPORT_DIR + "/status.json",
    # Where coverage-gaps.md lives. Empty means "docs/coverage-gaps.md beside this checkout",
    # which is the only value that can be expressed without knowing where the checkout is - the
    # daemon runs from an app bundle as often as from a clone. Set it to an absolute path to
    # keep the one machine-specific document out of the repository tree entirely.
    "coverage_report_path": "",
    # Horizontal by default: the menubar is landscape, so a row fits where a column crowds.
    "icon_orientation": "horizontal",
    "splay_seconds": 0,
    # Whether a light whose tool is missing runs what it can and says what it did not check
    # (True), or fails for the missing tool (False). None means the choice recorded at the first
    # run in check-mode.json decides: degraded for a fresh install, full for a support directory
    # that already had status.json or config.json. Decision *A missing tool degrades a light on a
    # fresh install and fails it on an existing one*.
    "degraded_checks": None,
    # Whether the essentials settings, `ESSENTIALS_SETTINGS` below, are laid over every other
    # layer. On for a Mac where nobody set it: Essentials is the path the product is built and
    # tested on. False honors every key as set, and stays a supported mode.
    "essentials_settings": True,
    "tool_paths": {},
    "retry": dict(dtcommon.FALLBACK_RETRY_POLICY),
    # What each light costs, recorded in footprint.json on every run (footprint.py). Totals per
    # light and per stage are always recorded; these decide the per-child half. Decision *A
    # light records what it cost, per light and stage, and per child only when asked*.
    "footprint": {
        # Off: children's CPU comes free from getrusage, and their energy, disk and per-tool
        # figures cost measuring time (6.97s of the Git light's 48.6s in the 2026-12-17 measuring
        # run, under 1% for the other two); tools/footprint_run.py turns it on for its copy with
        # `--measure-children`.
        "measure_children": False,
        # The watchdog's limits, set well above what a check should take so only a runaway is
        # stopped: a recipe check's own CHECK_TIMEOUT already ends it at 300s, and the daemon
        # itself peaked at 336 MB in the 2026-11-04 profile of light 3. The wall-time limit
        # applies to every child of a light; CPU and memory need per-child readings, so only a
        # measured child is held to them. 0 turns a limit off.
        "watchdog_cpu_seconds": 600,
        "watchdog_memory_mb": 4096,
        "watchdog_wall_seconds": 1800,
    },
    # Build and tool caches, each against its own threshold in decimal gigabytes, as Finder counts;
    # 0 turns that cache's size lines off. Orphans (a Bazel output base whose checkout is gone,
    # a pre-commit config that is gone) are listed at any size whatever these say. Optional, like
    # AutoPkg's: a large cache fails no light. Defaults from the 2026-12-14 measurements on the
    # development Mac (T17): one Bazel workspace's output base is 1.4-3.8 GB, so 10 GB is about
    # three live workspaces; Go's cache was 1.4 GB after a clean and 19 GB the same morning, and
    # Go trims entries unused for days itself, so 5 GB is past steady use and well under the
    # growth seen; pip (1.5 GB) and npm (1.2 GB) never trim, so 2 GB, AutoPkg's figure, lists them
    # once they grow past what was measured; pre-commit's store was 497 MB and `gc` keeps what live
    # configs use, so 1 GB.
    "caches": {
        "bazel_threshold_gb": 10,
        "go_threshold_gb": 5,
        "pip_threshold_gb": 2,
        "npm_threshold_gb": 2,
        "precommit_threshold_gb": 1,
    },
    "apple": {
        "sofa_feed_url": "https://sofafeed.macadmins.io/v1/macos_data_feed.json",
        # Pre-release builds are absent from the release feed entirely. Empty disables the
        # fallback, in which case a beta build simply fails the light.
        "beta_feed_url": "https://sofa.macadmins.io/resources/apple_beta_feed.json",
        "scan_softwareupdate": True,
        "mac_app_store_country": "us",
        # Apple's lookup API omits some shipping titles outright (the bundled iWork apps among
        # them), so failing on an unresolved app would red-light this forever with no action
        # available. Reported in details either way; flip this to make it fail.
        "mac_app_store_unresolved_fails": False,
        # Days an App Store app may sit behind a release before it blocks the light, counted
        # from the release's `currentVersionReleaseDate`, for an app the App Store's update table
        # does not list as pending (one it lists blocks at once). The lookup lists a version the
        # moment Apple publishes it, before the CDN and storefront necessarily offer it, so inside
        # the window the app is reported and blocks nothing. 0 disables the window.
        "mac_app_store_grace_days": 1,
        # How long the machine may sit behind Apple's published XProtect data before the light
        # calls delivery stuck, counted from the later of Apple's release and the first time this
        # Mac was seen behind it. Behind is normal - Apple pushes config data in the background
        # and `softwareupdate` offers nothing - so the lag is reported and only an old one fails,
        # because only then is there something to do about it.
        "config_data_grace_days": 7,
    },
    "autopkg": {
        # Order matters: a name found in an earlier root shadows the same name in a later one,
        # so a system-wide install wins over a per-user copy. Only writable locations belong
        # here: the system volume is sealed, so nothing on it is installable software.
        "app_dirs": ["/Applications", "~/Applications"],
        "app_scan_max_depth": 3,
        # Bare binaries to track. A starting set rather than everything on the path, which would
        # be hundreds of entries and mostly noise.
        # Kept in step with cli_tools.TRACKED_DEFAULT by test_cli_tools; this copy is the one
        # actually consulted, because .get() finds the key here and never reaches the module's.
        "cli_tools": ["claude", "gh", "glab", "jq", "rg", "yq", "ffmpeg", "munkipkg"],
        # The list above is a floor, not a ceiling: every executable on the resolved search
        # path is inventoried too, because the tools worth knowing about are the ones
        # actually on the path and nobody maintains that list by hand. Apple's own
        # directories are excluded. Off falls back to the named set alone.
        "cli_discovery": True,
        # Off: reading a discovered binary's version by running it is a boundary the operator
        # moves deliberately, not one this daemon crosses on their behalf. When on, only
        # binaries signed with a Developer ID Team ID are run - adhoc and unsigned stay unread,
        # because the argument for executing something is that somebody can be held to it.
        # Measured here: it would answer 23 of 34 unknown versions, against 3 for the receipt
        # sweep that runs either way.
        "cli_execute_version_flag": False,
        # Off: attaching a cached disk image, read-only, to read the version of the app inside
        # it, for a recipe check whose download is a `.dmg` no other source answered. A mount
        # from the scheduled checks helper may ask the operator for removable-volume access,
        # which nobody has measured under that identity, so the operator turns it on and watches
        # the first scheduled run. Decision *A disk image is mounted to read its version only
        # when the operator turns it on*.
        "mount_disk_images_for_versions": False,
        # `live`: a download whose recipe, URL, strong ETag and exact length match a file already
        # read answers with the version read then, without opening or mounting it. `shadow`, for
        # when a vendor's or app's update hosting is flaky: every file is read as before and the
        # memo is only compared and logged. `off` neither reads nor writes it. Decision *A
        # download's version is remembered by the identity the server gave it*.
        "version_memo": "live",
        # Off: a release newer than the installed copy blocks as soon as a check finds it. On, it
        # waits between 16 and 72 hours, set per recipe by how often it releases, then blocks no
        # more than once a day and preferably on a Tuesday or Thursday. Decision *A release's
        # cooldown counts from when downtimer first saw it*.
        "cooldown": False,
        # Empty: no scanner verdict is read. A path names the JSON report the operator's own
        # AutoPkg processor writes with the organization's key (scanner_report.py has its format).
        "scanner_report_path": "",
        # Off: a clean verdict is shown and changes nothing, since anybody can submit a file
        # before releasing it. On, a clean verdict ends that release's cooldown wait.
        "scanner_ends_cooldown": False,
        # The sweep for applications outside `app_dirs`, the only check that reaches Desktop,
        # Downloads and mounted volumes, so three of the four consent prompts. None waits for
        # setup: it runs once `setup_complete` finds every tool the app's setup bar counts, so a
        # new Mac's first run asks for none of that access. True or False, set by the operator
        # or a profile, decides outright. Reported, never failed over. See docs/deployment.md.
        "scope_check": None,
        # On: the scheduled cost is accepted deliberately. A manual re-scan is free inside the
        # cache window; a scheduled pass always pays, and decision 36 records why a TTL under the
        # agent interval cannot change that.
        "cli_currency_enabled": True,
        # On: one request to JetBrains' public release feed per channel quality, at most once per
        # widest convergence window, compares each Toolbox-installed IDE with its channel's newest
        # release. Off still keeps those IDEs out of the recipe pipeline, which is local; only
        # the comparison, the one network call, is skipped.
        "toolbox_currency_enabled": True,
        # On: the installer packages the receipt database records, compared with what their
        # `.download` recipe resolves, one autopkg `--check` per package nothing else covers and
        # cached for the CLI survey's window. Off still reads the receipts and reports which
        # recipe owns each - local and cheap - and asks the network nothing.
        "receipt_currency_enabled": True,
        # Empty means "ask the shell", which is the only way to learn the order that decides
        # which of two copies actually runs. Inheriting is not an option - a launchd agent gets
        # /usr/bin:/bin:/usr/sbin:/sbin - and the list that used to sit here was a guess that put
        # ~/bin first, where this machine really has it 18th. Set it to override the shell.
        "cli_search_path": [],
        # nvm's own NVM_NODEJS_ORG_MIRROR, named after it: where `nvm install` downloads Node.
        # Empty means the login shell's export of that variable decides, and with neither nvm
        # downloads from nodejs.org. Set, node's upstream figure is the mirror's index and the
        # handed-over install sets the variable; it may include a read token, so it is redacted
        # everywhere but that one command. Settings → Dependencies writes it after a fetch of its
        # index succeeds.
        "nvm_nodejs_org_mirror": "",
        # Whether Settings stored the mirror's credential in the login keychain. The URL above
        # never holds one: the credential is a generic password the inventory helper reads for
        # the index fetch, and the handed-over command carries a placeholder the app fills when
        # it is copied (nvm_mirror's docstring).
        "nvm_nodejs_org_mirror_credential": False,
        # One entry, and autopkg's own default. A second directory is not a second place
        # to look so much as a second thing to keep true: autopkg resolves overrides only
        # from RECIPE_OVERRIDE_DIRS, so anywhere else has files it will not find by name.
        "override_dirs": ["~/Library/AutoPkg/RecipeOverrides"],
        "recipe_map_path": SUPPORT_DIR + "/autopkg-recipe-map.json",
        # A downtimer-owned cache, deliberately NOT autopkg's own. `--check` mutates whatever
        # cache it runs against: it consumes the "changed" signal, so a later hand-run of the
        # same recipe reports nothing new and an `.install` recipe silently skips installing.
        # Sharing a cache means this light quietly steals changes from the operator. Set to ""
        # to fall back to autopkg's CACHE_DIR preference and accept that coupling.
        "cache_dir": SUPPORT_DIR + "/autopkg-cache",
        # On: on a connection macOS reports as expensive (cellular, a personal hotspot) or
        # constrained (Low Data Mode), a `--check` whose last download was over
        # `low_data_skip_threshold_mb`, or that has none recorded, is not run, keeps its last
        # result and fails no light (download_gate.py). Munki's equivalent is off by default; these
        # checks run with nobody watching, so this one is on. Decision *On a low data connection,
        # the checks that download skip a recipe whose last download was large*.
        "skip_downloads_on_low_data": True,
        # Binary megabytes, as Finder's apparent size reads: below a typical Electron app's
        # ~250 MB, the apps that update most often. 0 skips every recipe with a download.
        "low_data_skip_threshold_mb": 200,
        # On: each third-party run asks GitHub, anonymously and once, which Homebrew casks
        # changed, and refetches only those matching an installed app, so an app's *Copy Full
        # Removal* can add the cask's `zap` paths that exist (cask_hints.py). Decision *A
        # Homebrew cask's paths are removal hints, used only for an exact match and kept
        # current by deltas*.
        "homebrew_cask_hints": True,
        # The size of autopkg's OWN cache, its CACHE_DIR, past which an optional row lists the
        # recipe folders to trim. Decimal gigabytes, as Finder counts; 0 turns it off and walks
        # nothing. Optional because a large cache is not a fault: it fails no light.
        "operator_cache_threshold_gb": 2,
        # Apps with no .install recipe upstream, or no recipe at all, need authoring or upstream
        # work no command can do. Reported either way; set this to make them fail too.
        "unrecipeable_apps_fail": False,
        "max_parallel_checks": 6,
        # Bundle IDs to treat as store-managed on top of those with a _MASReceipt. Only
        # needed where an app is patched by the store but was not installed from it, which the
        # receipt cannot show; a redistributed Xcode is the usual case.
        "store_managed_bundle_ids": [],
        # Signing teams whose apps are built here, so no upstream recipe can exist for them.
        # Ad-hoc and unsigned bundles are treated the same way without being listed. Empty: no
        # team is anybody's own until the deployment names it.
        "in_house_team_ids": [],
        # Whether an app is still used decides which way this light fails it: an unused app is
        # code to remove, not code to manage. See app_usage.py. These mirror that module's own
        # fallbacks, so a deployment can move the threshold from either side.
        "usage": {
            "enabled": True,
            "db_path": "/Library/Managed Installs/application_usage.sqlite",
            "unused_after_days": 90,
            # An app the usage monitor never recorded is unknown, not unused: background
            # agents never reach the window server. Flip it only where nothing runs headless.
            "unmonitored_apps_unused": False,
            # How far ahead of the threshold to warn. A light that turns red with no notice
            # leaves no room to act deliberately; 0 disables the warning entirely.
            "approaching_days": 14,
            # Munki-managed apps are exempt outright: munki keeps them patched, and deleting one
            # locally only holds until the next managedsoftwareupdate run puts it back.
            "exempt_munki_managed": True,
            "munki_report_path": "/Library/Managed Installs/ManagedInstallReport.plist",
            # Munki renames the live report into Archives at the start of every run, so it is
            # absent for the whole run. The newest archive stands in; past this many days it
            # does not, because a Managed Installs nobody maintains must not exempt forever.
            "munki_archive_dir": "/Library/Managed Installs/Archives",
            "munki_archive_max_age_days": 7,
            "munki_catalog_dir": "/Library/Managed Installs/catalogs",
            "munki_exempt_lists": [
                "managed_installs_list",
                "managed_updates_list",
                "managed_uninstalls_list",
            ],
        },
        # Settings → Managed Packages, one entry per package a team manages, each named
        # `<manager>:<name>` as team-managed.json names it. Every package is checked and the
        # team's until it is listed: unchecked ones are listed under their manager and not
        # compared, and Mine hands one to the user, with its commands and its blocking. A snooze
        # is `<manager>:<name>@<version>` and hides that newer version until another appears.
        "managed_packages_unchecked": [],
        "managed_packages_mine": [],
        "managed_packages_snoozed": [],
    },
    "git": {
        # The Git light is opt-in: off, no run checks it, scheduled or by hand, and the app draws
        # no square for it. A folder of repositories existing turns nothing on.
        # Decision *A setup state may take a shape other than a square*.
        "enabled": False,
        # The repos whose pre-commit hooks and Terraform providers are checked, by path, written
        # by Settings → Repositories' *Tools* column. Empty: no repo produces a `terraform` or
        # `pre-commit` row until it is ticked, and none of those rows fails a light either way.
        # Which repos a person cares about is theirs to say, so Essentials leaves it open.
        # Decision *Pre-commit and Terraform findings never fail a light, and a repo is checked
        # only when ticked*.
        "toolchain_repos": [],
        # Uncommitted changes touched within this many days are reported but do not fail the
        # light: work in progress is not rot. Decision *Recent uncommitted work is not rot*.
        "dirty_grace_days": 7,
        "executed_repos": [],
        # An external script that checks the CLI tools pre-commit configs invoke through
        # `entry:`, which the pin audit does not see. No default: no such script is standard,
        # and with none the cache row says those tools are unmeasured. Offered, never run.
        "precommit_checker_path": "",
        # Virtualenvs a `language: system` hook's tool is looked for in, after the repo's own
        # `.venv` and before the search path: a hook runs whatever the committing shell finds,
        # often an activated venv the daemon cannot see. Machine facts, so Essentials leaves it
        # open. Decision *A hook tool is looked for where its commit would find it*.
        "hook_tool_virtualenvs": [],
        # AutoPkg's recipe repos are git checkouts too, and they contain custom processor code
        # that executes on every `autopkg run`, so they belong in the same check as everything
        # else. They are managed by `autopkg repo-update` rather than by hand, so expect them
        # to sit clean on their default branch; drift there means repo-update has not run.
        # The only default: where anyone keeps their own repositories is theirs to say, and
        # Settings → Setup's *Add Location…* adds it. A root that is not a folder is a note in
        # the details, never a failure (decision *A setup state may take a shape other than a
        # square*, amended 2026-12-26).
        "roots": [
            "~/Library/AutoPkg/RecipeRepos",
        ],
        # Repos the git light does not inspect at all: parked on purpose, never failing it.
        # An entry with a `/` or a leading `~` is a path (what Settings → Repositories writes
        # when *Check* is unticked); any other entry is a folder name matched in every root.
        "ignore_repos": [],
        # Remotes you can push to: hosts, `host/org`, or any substring of a remote URL. What it
        # exists for is the other half of "is this checkout mine" - a repo whose remote is not
        # listed *and* where your configured identity has never authored a commit is reference
        # material, and a 10GB full clone of somebody else's project is a suggestion rather than
        # a fault. Empty means authorship alone decides, which is the conservative direction: a
        # repo you have committed to is never suggested.
        "own_remotes": [],
        # A reference clone is worth mentioning when either arm holds: pack files over this
        # floor, or initialized submodule history at any size. Either, not both - requiring both
        # meant a large clone with no submodules stayed silent however large it got, and that is
        # the plainer version of the same waste.
        "reference_clone_floor_mb": 200,
        # How long since your own last commit before a checkout stops counting as a working
        # repository. "Have I ever committed here" was the first test and it cannot tell one
        # from a project you sent a patch to years ago - osquery has a merged README fix of
        # this operator's from an upstream nobody here can push to.
        "own_commit_stale_days": 365,
        # Off. On, every repo not in `upstream_skip_repos` is fetched before it is inspected,
        # whatever `remote_tip_ttl_hours` and `ask_upstream` say, and that fetch is the repo's
        # upstream answer: it is recorded `asked`.
        "fetch_first": False,
        # Days before an unfetched AutoPkg recipe repo is worth mentioning. A proxy for
        # staleness, since `behind` needs a fetch to mean anything and this check does not
        # fetch. 0 disables it. Two days lands at roughly three checks a week.
        "recipe_repo_max_age_days": 2,
        # Hours a repo's remote tip is trusted before `git ls-remote` is asked again. 0
        # disables every `ls-remote`, recipe repos included, and they fall back to fetch age,
        # which is a fact about a clock rather than about the repo. It does not stop
        # `fetch_first`, which still fetches. The window decides how often the network cost is
        # paid, not the agent interval.
        "remote_tip_ttl_hours": 12,
        # Whether scheduled runs ask every repo's upstream with `git ls-remote`. On, because
        # a checkout silently behind is the larger risk: 19 of 22 behind repos read
        # `behind: 0` when only recipe repos were asked. Off leaves non-recipe repos'
        # upstream unknown on each row - never level, never failing - unless `fetch_first`
        # fetches them, while recipe repos stay under `remote_tip_ttl_hours`. A re-check of one
        # repo asks it either way, unless it is in `upstream_skip_repos`.
        "ask_upstream": True,
        # Absolute repo paths whose upstream is never asked, recipe repos and a single-repo
        # re-check included: set from the command line only, for a remote the operator does
        # not want this tool's git asking with their credentials. Such a
        # repo gets no "upstream unknown" row, because not asking was the operator's choice, and
        # is never clean, because nothing measured its upstream. Local checks still run.
        "upstream_skip_repos": [],
        # Absolute repo paths asked without their own credential helpers: their asks and
        # `fetch_first` fetches empty `credential.helper` and `core.askPass` and keep only the
        # system and global ones, so a repo-local helper never runs. Empty, because the default
        # is today's behavior: a repo's own helper runs and the pre-flight warns. What
        # Settings → Repositories writes when *Unsafe* is unticked. A repo that needed its own
        # helper then reads upstream not asked, with git's reason, never level.
        "override_repo_helpers": [],
        # On: one Git light run's asks and fetches over ssh share one login per host through
        # OpenSSH's ControlMaster, so an SSH agent such as Secretive is asked to sign once per
        # host per run rather than once per ask. While the run's shared login is open, any
        # program running as this user can reach that host through it without a signature
        # request. Off, every ask logs in on its own. Repos in `override_repo_helpers` never
        # share it either way. Decision *A run shares one SSH login per host*.
        "ssh_multiplex": True,
        # Remote names that mean "the project this checkout is a fork of", first match wins. A
        # repo with one is also asked for that remote's default branch, under every rule above,
        # and compared with its own default branch: a fork level with its `origin` is otherwise
        # filed clean while the project has moved on. A name that is the branch's own upstream
        # is not asked twice.
        "project_remotes": ["upstream"],
        # Whether a repo whose remote is on GitHub is asked of GitHub, anonymously, whether it
        # is a fork and how far its default branch trails the parent's. On: it counts what the
        # project question can only floor, and covers forks with no project remote at all.
        # Cached for `remote_tip_ttl_hours`, stopped by it at 0, never asked for a repo in
        # `upstream_skip_repos` or a recipe repo.
        "ask_fork_parent": True,
        # Toolchain pin currency, read from the JSON the arubdesu-recipes AutoPkg auditors
        # leave behind. A nested block, so a config.json that supplies it replaces it whole and
        # a key it leaves out is answered by the reader's fallback; the switch below is
        # pin_reports' constant for that reason, and test_config_layers checks every fallback
        # to this table.
        "pin_reports": {
            # On: the reports are read for the repos `toolchain_repos` names, and light 3 reruns
            # the audits while one is named. Nothing read here fails a light.
            "enabled": pin_reports.REPORTS_ENABLED_DEFAULT,
            "terraform_report": pin_reports.TERRAFORM_REPORT_DEFAULT,
            "precommit_report": pin_reports.PRECOMMIT_REPORT_DEFAULT,
            "max_report_age_hours": pin_reports.DEFAULT_MAX_REPORT_AGE_HOURS,
        },
    },
}

PREFERENCE_KEY_MAP: Dict[str, Tuple[str, ...]] = {
    "StatusPath": ("status_path",),
    "CoverageReportPath": ("coverage_report_path",),
    "IconOrientation": ("icon_orientation",),
    "SplaySeconds": ("splay_seconds",),
    "DegradedChecks": ("degraded_checks",),
    "EssentialsSettings": ("essentials_settings",),
    "PythonPath": ("tool_paths", "managed_python3"),
    "OsqueryiPath": ("tool_paths", "osqueryi"),
    "MacadminsExtensionPath": ("tool_paths", "macadmins_extension"),
    "AutopkgPath": ("tool_paths", "autopkg"),
    "ProvenanceHelperPath": ("tool_paths", "provenance_helper"),
    "GitPath": ("tool_paths", "git"),
    "RetryAttemptsPerSet": ("retry", "attempts_per_set"),
    "RetrySets": ("retry", "sets"),
    "RetryInitialBackoffSeconds": ("retry", "initial_backoff_seconds"),
    "RetryBackoffMultiplier": ("retry", "backoff_multiplier"),
    "RetryPauseBetweenSetsSeconds": ("retry", "pause_between_sets_seconds"),
    "FootprintMeasureChildren": ("footprint", "measure_children"),
    "FootprintWatchdogCPUSeconds": ("footprint", "watchdog_cpu_seconds"),
    "FootprintWatchdogMemoryMB": ("footprint", "watchdog_memory_mb"),
    "FootprintWatchdogWallSeconds": ("footprint", "watchdog_wall_seconds"),
    "SofaFeedURL": ("apple", "sofa_feed_url"),
    "SofaBetaFeedURL": ("apple", "beta_feed_url"),
    "ScanSoftwareUpdate": ("apple", "scan_softwareupdate"),
    "MacAppStoreCountry": ("apple", "mac_app_store_country"),
    "MacAppStoreUnresolvedFails": ("apple", "mac_app_store_unresolved_fails"),
    "MacAppStoreGraceDays": ("apple", "mac_app_store_grace_days"),
    "AppleConfigDataGraceDays": ("apple", "config_data_grace_days"),
    "AutopkgAppDirs": ("autopkg", "app_dirs"),
    "AutopkgAppScanMaxDepth": ("autopkg", "app_scan_max_depth"),
    "AutopkgCliTools": ("autopkg", "cli_tools"),
    "AutopkgCliSearchPath": ("autopkg", "cli_search_path"),
    "NvmNodejsOrgMirror": ("autopkg", "nvm_nodejs_org_mirror"),
    "NvmNodejsOrgMirrorCredential": ("autopkg", "nvm_nodejs_org_mirror_credential"),
    "AutopkgCliCurrency": ("autopkg", "cli_currency_enabled"),
    "AutopkgToolboxCurrency": ("autopkg", "toolbox_currency_enabled"),
    "AutopkgReceiptCurrency": ("autopkg", "receipt_currency_enabled"),
    "AutopkgOverrideDirs": ("autopkg", "override_dirs"),
    "AutopkgRecipeMapPath": ("autopkg", "recipe_map_path"),
    "AutopkgCacheDir": ("autopkg", "cache_dir"),
    "SkipDownloadsOnLowData": ("autopkg", "skip_downloads_on_low_data"),
    "LowDataSkipThresholdMB": ("autopkg", "low_data_skip_threshold_mb"),
    "AutopkgHomebrewCaskHints": ("autopkg", "homebrew_cask_hints"),
    "AutopkgOperatorCacheThresholdGB": ("autopkg", "operator_cache_threshold_gb"),
    "BazelCacheThresholdGB": ("caches", "bazel_threshold_gb"),
    "GoCacheThresholdGB": ("caches", "go_threshold_gb"),
    "PipCacheThresholdGB": ("caches", "pip_threshold_gb"),
    "NpmCacheThresholdGB": ("caches", "npm_threshold_gb"),
    "PreCommitCacheThresholdGB": ("caches", "precommit_threshold_gb"),
    "AutopkgUnrecipeableAppsFail": ("autopkg", "unrecipeable_apps_fail"),
    "AutopkgMaxParallelChecks": ("autopkg", "max_parallel_checks"),
    "AutopkgStoreManagedBundleIDs": ("autopkg", "store_managed_bundle_ids"),
    "AutopkgInHouseTeamIDs": ("autopkg", "in_house_team_ids"),
    "AutopkgUsageEnabled": ("autopkg", "usage", "enabled"),
    "AutopkgUsageDatabasePath": ("autopkg", "usage", "db_path"),
    "AutopkgUnusedAfterDays": ("autopkg", "usage", "unused_after_days"),
    "AutopkgApproachingDays": ("autopkg", "usage", "approaching_days"),
    "AutopkgUnmonitoredAppsUnused": ("autopkg", "usage", "unmonitored_apps_unused"),
    "AutopkgExemptMunkiManaged": ("autopkg", "usage", "exempt_munki_managed"),
    "AutopkgMunkiReportPath": ("autopkg", "usage", "munki_report_path"),
    "AutopkgMunkiArchiveDir": ("autopkg", "usage", "munki_archive_dir"),
    "AutopkgMunkiArchiveMaxAgeDays": ("autopkg", "usage", "munki_archive_max_age_days"),
    "AutopkgMunkiCatalogDir": ("autopkg", "usage", "munki_catalog_dir"),
    "AutopkgMunkiExemptLists": ("autopkg", "usage", "munki_exempt_lists"),
    "ManagedPackagesUnchecked": ("autopkg", "managed_packages_unchecked"),
    "ManagedPackagesMine": ("autopkg", "managed_packages_mine"),
    "ManagedPackagesSnoozed": ("autopkg", "managed_packages_snoozed"),
    "GitLightEnabled": ("git", "enabled"),
    "GitDirtyGraceDays": ("git", "dirty_grace_days"),
    "GitExecutedRepos": ("git", "executed_repos"),
    "GitRoots": ("git", "roots"),
    "GitIgnoreRepos": ("git", "ignore_repos"),
    "AutopkgCliExecuteVersionFlag": ("autopkg", "cli_execute_version_flag"),
    "AutopkgMountDiskImagesForVersions": ("autopkg", "mount_disk_images_for_versions"),
    "AutopkgVersionMemo": ("autopkg", "version_memo"),
    "AutopkgCooldown": ("autopkg", "cooldown"),
    "AutopkgScannerReportPath": ("autopkg", "scanner_report_path"),
    "AutopkgScannerEndsCooldown": ("autopkg", "scanner_ends_cooldown"),
    "GitOwnRemotes": ("git", "own_remotes"),
    "GitReferenceCloneFloorMB": ("git", "reference_clone_floor_mb"),
    "GitOwnCommitStaleDays": ("git", "own_commit_stale_days"),
    "GitFetchFirst": ("git", "fetch_first"),
    "GitRecipeRepoMaxAgeDays": ("git", "recipe_repo_max_age_days"),
    "GitRemoteTipTTLHours": ("git", "remote_tip_ttl_hours"),
    "GitAskUpstream": ("git", "ask_upstream"),
    "GitUpstreamSkipRepos": ("git", "upstream_skip_repos"),
    "GitOverrideRepoHelpers": ("git", "override_repo_helpers"),
    "GitSSHMultiplex": ("git", "ssh_multiplex"),
    "GitProjectRemotes": ("git", "project_remotes"),
    "GitAskForkParent": ("git", "ask_fork_parent"),
    "AutopkgCliDiscovery": ("autopkg", "cli_discovery"),
    "AutopkgScopeCheck": ("autopkg", "scope_check"),
    "GitPinReportsEnabled": ("git", "pin_reports", "enabled"),
    "GitTerraformReportPath": ("git", "pin_reports", "terraform_report"),
    "GitPreCommitReportPath": ("git", "pin_reports", "precommit_report"),
    "GitPreCommitCheckerPath": ("git", "precommit_checker_path"),
    "GitHookToolVirtualenvs": ("git", "hook_tool_virtualenvs"),
    "GitToolchainRepos": ("git", "toolchain_repos"),
    "GitMaxReportAgeHours": ("git", "pin_reports", "max_report_age_hours"),
}

# The keys Essentials leaves open, so a person or a profile still sets them while it is on: facts
# about this Mac nothing else can know, and the operator's answers on the review-01 form. Every
# other key in PREFERENCE_KEY_MAP except `EssentialsSettings` itself is fixed at its
# FALLBACK_DEFAULTS value, so a key added to the map is fixed until it is named here, and
# test_config_layers counts both sides so that happens on purpose.
ESSENTIALS_OPEN: Tuple[str, ...] = (
    # Where this Mac keeps things, and whether it has checkouts worth a light at all.
    "GitLightEnabled",
    "GitRoots",
    "GitIgnoreRepos",
    "AutopkgAppDirs",
    "AutopkgAppScanMaxDepth",
    "AutopkgCliTools",
    "AutopkgCliSearchPath",
    # Whose problem a thing is, and the operator's per-repo credential choice.
    "AutopkgInHouseTeamIDs",
    "AutopkgStoreManagedBundleIDs",
    "GitOwnRemotes",
    "GitExecutedRepos",
    "GitUpstreamSkipRepos",
    # Settings → Managed Packages: per-package choices about whose a package is and whether to
    # look, which no fixed value could make for a Mac Essentials has never seen.
    "ManagedPackagesUnchecked",
    "ManagedPackagesMine",
    "ManagedPackagesSnoozed",
    # Left open so a person can always untick YOLO: a lock that keeps a safety choice out of
    # reach costs more than the setting's complexity, and a beginner ignores Git until enabling it.
    "GitOverrideRepoHelpers",
    # Open for the same reason: turning the shared SSH login off is the stricter choice, and an
    # SSH agent user who wants a signature request per ask must be able to make it.
    "GitSSHMultiplex",
    # Tool paths, each verified against its pin before use.
    "PythonPath",
    "OsqueryiPath",
    "MacadminsExtensionPath",
    "AutopkgPath",
    "ProvenanceHelperPath",
    "GitPath",
    "GitPreCommitCheckerPath",
    # Where this Mac keeps the virtualenvs its pre-commit hooks run tools from.
    "GitHookToolVirtualenvs",
    # Which repos have their pre-commit hooks and Terraform providers checked: the person's own
    # choice per repo, off for every repo, and never one that fails a light.
    "GitToolchainRepos",
    # The app reads these itself, before it can read anything the daemon publishes: a fixed
    # `StatusPath` would put the app and the daemon in two different support directories.
    "IconOrientation",
    "StatusPath",
    # Left open by the operator: the out-of-scope sweep waits for setup on its own, a beginner
    # may need a disk image mounted until recipes improve,
    # and the cache threshold keeps the cost of a large AutoPkg cache visible to whoever pays it.
    "AutopkgScopeCheck",
    "AutopkgMountDiskImagesForVersions",
    "AutopkgOperatorCacheThresholdGB",
    # T17's thresholds, open for AutoPkg's reason: what a cache may cost is the call of whoever
    # pays for the disk.
    "BazelCacheThresholdGB",
    "GoCacheThresholdGB",
    "PipCacheThresholdGB",
    "NpmCacheThresholdGB",
    "PreCommitCacheThresholdGB",
    # The cooldown trades interruptions against how soon an update lands, which is the
    # person's call (review 05), and the scanner report is where this Mac's own processor
    # writes. Whether a clean verdict ends a wait stays fixed off: the stricter choice.
    "AutopkgCooldown",
    "AutopkgScannerReportPath",
)


def fallback_value(preference_key: str) -> Any:
    """FALLBACK_DEFAULTS' value for a preference key, copied so no caller can edit the table."""
    node: Any = FALLBACK_DEFAULTS
    for segment in PREFERENCE_KEY_MAP[preference_key]:
        node = node[segment]
    return copy.deepcopy(node)


# The essentials settings: each fixed key and the value `EssentialsSettings` lays over the domain,
# which is the key's FALLBACK_DEFAULTS value, so a setting keeps one default. A dict comprehension
# over the map minus the open keys and the selector. Its keys are published in dependencies.json
# as `essentials_keys`, which the Settings switch counts and the controls for fixed keys read.
ESSENTIALS_SETTINGS: Dict[str, Any] = {
    key: fallback_value(key)
    for key in PREFERENCE_KEY_MAP
    if key not in ESSENTIALS_OPEN and key != "EssentialsSettings"
}


def load_config(config_path: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """Resolve settings across every layer, lowest precedence first.

    FALLBACK_DEFAULTS, then config.json, then the preference domain. The domain is read via
    CFPreferences (managed_python3 ships pyobjc), so the full search order including any managed
    profile is resolved by macOS itself rather than by us guessing at plist paths. The preference
    domain is therefore always highest, which is the point: a code-signed deployment must be
    configurable without anyone touching the executable. config.json remains only for people who
    want settings in git.

    A missing layer is normal. A present-but-unparsable config.json is fatal, because silently
    ignoring settings someone deliberately wrote is worse than stopping.
    """
    merged = copy.deepcopy(FALLBACK_DEFAULTS)

    json_overrides, json_error = read_json_config(config_path)
    if json_error:
        return merged, json_error
    if json_overrides:
        apply_nested_overrides(merged, json_overrides)

    values, sources = dtcommon.effective_preferences(list(PREFERENCE_KEY_MAP))
    applied = apply_preference_layer(merged, values)
    dtcommon.log(
        "preferences via {}: applied {}{}".format(
            dtcommon.preferences_backend(),
            dtcommon.counted(len(applied), "key"),
            ": " + ", ".join("{}={}".format(key, sources.get(key, "?")) for key in applied)
            if applied
            else "",
        )
    )
    apply_essentials(merged, sources)
    return merged, None


def read_json_config(config_path: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """The portable layer, kept because it round-trips in git; preferences outrank it."""
    expanded = os.path.expanduser(config_path)
    if not os.path.exists(expanded):
        dtcommon.log("no config.json at {}".format(expanded))
        return {}, None
    try:
        with open(expanded) as config_handle:
            overrides = json.load(config_handle)
    except (OSError, ValueError) as config_error:
        return {}, "{}: {}".format(expanded, config_error)
    if not isinstance(overrides, dict):
        return {}, "{}: top level must be a JSON object".format(expanded)
    dtcommon.log("loaded config.json from {}".format(expanded))
    return overrides, None


def apply_nested_overrides(merged: Dict[str, Any], overrides: Dict[str, Any]) -> None:
    """One level of section merging, so a partial "apple" block keeps the other apple defaults."""
    for section_key, section_value in overrides.items():
        if isinstance(section_value, dict) and isinstance(merged.get(section_key), dict):
            merged[section_key].update(section_value)
        else:
            merged[section_key] = section_value


def apply_preference_layer(merged: Dict[str, Any], values: Dict[str, Any]) -> List[str]:
    """Map flat preference keys onto the nested settings; unknown keys are ignored, not fatal."""
    applied: List[str] = []
    for preference_key, path in PREFERENCE_KEY_MAP.items():
        if preference_key not in values:
            continue
        target = merged
        for segment in path[:-1]:
            target = target.setdefault(segment, {})
        target[path[-1]] = values[preference_key]
        applied.append(preference_key)
    return applied


def apply_essentials(
    merged: Dict[str, Any],
    sources: Dict[str, str],
    essentials: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Lay the essentials values over `merged` when it selects them, and return the keys replaced.

    An empty table changes nothing and says so, because a run that reported settings fixed when
    none were would be claiming what it did not do. Otherwise each value goes on top of every
    layer and every replaced key is logged by name. A key a configuration profile forces keeps
    the profile's value, and the log names it: an administrator who forces a value means it.
    Settings refuses to turn Essentials on while a profile forces one of its keys, so this case
    is a profile that started forcing one while Essentials was already on.
    """
    table = ESSENTIALS_SETTINGS if essentials is None else essentials
    if setting(merged, "essentials_settings") is not True:
        return []
    if not table:
        dtcommon.log(
            "essentials settings selected (EssentialsSettings), but the essentials table defines "
            "no values yet, so no setting was changed"
        )
        return []
    forced = sorted(key for key in table if sources.get(key) == "managed")
    replaced = apply_preference_layer(
        merged,
        # Every essentials value except those a configuration profile forces, each a copy so a
        # reader editing a list in `merged` cannot edit the table.
        {key: copy.deepcopy(value) for key, value in table.items() if key not in forced},
    )
    dtcommon.log(
        "essentials settings applied to {}: {}{}".format(
            dtcommon.counted(len(replaced), "key"),
            ", ".join(replaced) if replaced else "none",
            "; kept the managed value of " + ", ".join(forced) if forced else "",
        )
    )
    return replaced


def relocate_status(config: Dict[str, Any], status_path: str, move_cache: bool = False) -> None:
    """Point `config` at `status_path`, taking every path that lived beside the configured one.

    `--status` names a scratch support directory, and anything still read or written under the
    configured one is an edit of live state. The recipe map is the path that moves: it defaults
    to the support directory, and light 3 rewrites it every run, so a scratch run left at the
    configured map rewrote the live one and a scratch re-check read it. A map configured
    outside that directory is the operator's choice of place and stays where it is.

    The private cache does not move (where a scratch run should keep one is the operator's open
    question), so a moved run records the directory it left in `relocated_from`: the run lock it
    takes is in the scratch directory, and `cache_prune` refuses a cache that lock does not cover.
    `move_cache` (`--relocate-cache`, which tools/footprint_run.py passes) moves a cache inside the
    configured directory into the scratch one by the same rule as the map, so a measuring run
    against a copy writes nothing of the live support folder.
    """
    configured = str(config.get("status_path", ""))
    configured_dir = os.path.abspath(os.path.dirname(os.path.expanduser(configured)))
    target_dir = os.path.abspath(os.path.dirname(status_path))
    config["status_path"] = status_path
    if not configured or configured_dir == target_dir:
        return
    config["relocated_from"] = configured_dir
    autopkg_section = config.get("autopkg")
    if not isinstance(autopkg_section, dict):
        return
    for key in ("recipe_map_path", "cache_dir") if move_cache else ("recipe_map_path",):
        configured_path = str(autopkg_section.get(key, ""))
        if not configured_path:
            continue
        expanded = os.path.abspath(os.path.expanduser(configured_path))
        if os.path.commonpath([configured_dir, expanded]) == configured_dir:
            autopkg_section[key] = os.path.join(
                target_dir, os.path.relpath(expanded, configured_dir)
            )


def setting(config: Dict[str, Any], *path: str) -> Any:
    """The resolved value at `path`, or FALLBACK_DEFAULTS' value there when a layer dropped it.

    The fallback for a reader to use instead of writing its own. `apply_nested_overrides`
    merges one level deep, so a config.json that supplies a nested block replaces it whole, and a
    literal at the read site then decides with nothing holding it to this table. A path the
    table does not contain is a KeyError: a misspelled setting should fail, not read a default.
    """
    node: Any = config
    for segment in path:
        if not isinstance(node, dict) or segment not in node:
            fallback: Any = FALLBACK_DEFAULTS
            for default_segment in path:
                fallback = fallback[default_segment]
            # A copy, so a caller mutating a list it was handed cannot edit the table.
            return copy.deepcopy(fallback)
        node = node[segment]
    return node


def lights_off(config: Dict[str, Any]) -> List[str]:
    """The lights the operator switched off: the Git light while `GitLightEnabled` is not true.

    One answer for every surface that drops a light's work, so the run, the report and a
    re-check cannot disagree about whether the Git light is on.
    """
    return [] if setting(config, "git", "enabled") else ["git"]


def record_check_mode(config: Dict[str, Any]) -> str:
    """Decide the mode once, at a support directory's first run, and record it. Returns a log line.

    "Existing" is evidence on disk that predates this run: status.json, which every completed run
    publishes, or config.json beside it, which only a person writes. Neither changes after the
    decision is recorded, so a fresh install's second run does not flip to full mode because its
    first run wrote status.json. A preference set, a record already present or one that will not
    read are all left alone: an unreadable record reads as full mode and is not overwritten.
    """
    chosen = setting(config, "degraded_checks")
    if isinstance(chosen, bool):
        return "check mode: {} (DegradedChecks preference)".format("degraded" if chosen else "full")
    record_path = check_mode_path(config)
    if not record_path:
        return "check mode: full (no support directory to record a choice in)"
    if os.path.exists(record_path):
        degraded, basis = degraded_checks(config)
        return "check mode: {} ({})".format("degraded" if degraded else "full", basis)
    directory = os.path.dirname(record_path)
    # A list comprehension: which of the two files that mark an existing configuration exist.
    present = [
        name
        for name in (os.path.basename(str(config["status_path"])), CONFIG_FILENAME)
        if os.path.exists(os.path.join(directory, name))
    ]
    degraded = not present
    basis = (
        "decided at the first run: existing configuration ({} present)".format(", ".join(present))
        if present
        else "decided at the first run: fresh install (no status.json or config.json)"
    )
    publish_error = artifacts.publish(
        record_path, CHECK_MODE_SCHEMA, {"degraded": degraded, "basis": basis}
    )
    if publish_error:
        # Not recorded, so every reader falls back to full mode: the fail-closed direction.
        return "check mode not recorded, so full mode: " + publish_error
    return "check mode: {} ({})".format("degraded" if degraded else "full", basis)


def check_mode_path(config: Dict[str, Any]) -> str:
    """check-mode.json beside status.json, or "" with no status path to put it beside."""
    status_path = os.path.expanduser(str(config.get("status_path", "")))
    directory = os.path.dirname(status_path)
    return os.path.join(directory, CHECK_MODE_FILENAME) if directory else ""


def degraded_checks(config: Dict[str, Any]) -> Tuple[bool, str]:
    """(degraded, why). The preference first, then the mode the first run recorded, else full.

    Read-only: the record is written once, by `record_check_mode` at the start of a daemon run, so
    a resolver or a re-check reading the mode before any run has happened gets full mode - today's
    fail-closed behavior - rather than deciding a mode nobody recorded.
    """
    chosen = setting(config, "degraded_checks")
    if isinstance(chosen, bool):
        return chosen, "DegradedChecks preference"
    record_path = check_mode_path(config)
    if not record_path:
        return False, "no support directory, so full mode"
    record, record_error = artifacts.load(record_path, CHECK_MODE_SCHEMA)
    if record_error:
        return False, "no check mode recorded ({}), so full mode".format(record_error)
    recorded = record.get("degraded")
    if not isinstance(recorded, bool):
        return False, "check-mode.json records no mode, so full mode"
    return recorded, str(record.get("basis", "recorded at the first run"))
