# Configuration

Every preference key, its default and what it changes. The [README](../README.md) indexes every other document.

**Settings are read from the preference domain**, `com.github.arubdesu.downtimer`, read through CFPreferences so macOS resolves the whole search order — including any managed profile — rather than this daemon guessing at plist paths. It outranks everything else, which is the point: a code-signed deployment must be configurable without anyone editing the executable.

Two lower layers sit beneath it, and both are deliberately dull. `FALLBACK_DEFAULTS` in `dtconfig.py` is the read-only floor, not a place to change settings. `config.json` in the support folder is an optional layer for settings somebody wants in git; it is not created on install, nothing in the app writes it, and the domain overrides it key by key. Keeping it costs a `json.load` and one paragraph, which is why it is still here rather than removed. The precedence is therefore floor → `config.json` → preference domain → managed profile, lowest first.

**Every reader's fallback is the table's.** config.json merges one level deep, so a file that supplies `git.pin_reports` or `autopkg.usage` replaces that block whole, and the reader's fallback answers the keys it leaves out. Readers take that fallback from `dtconfig.setting(config, *path)` — or, in `pin_reports`, which `dtconfig` imports, from the constants `FALLBACK_DEFAULTS` takes from it — so the two cannot disagree; six did, and a partial `git.pin_reports` block silently turned one of them off. `test_config_layers.FallbacksAgree` fails on any `.get` fallback that disagrees; an empty fallback on a section-level key is allowed, because only a hand-built config reaches it.

**Every setting a person may change is in the Settings window**, on the *All Settings* tab, by light, with its preference key and the layer its value came from; the tool paths, the nvm mirror and the essentials switch keep their own tabs, and All Settings points there. What a field checks before it writes is about what can be verified rather than what is convenient: a path either passes the version floor and the signature pin or it does not, and `dependencies.py` answers that in a second, so the window can save and then show the verdict. A mirror is verified by reading its `index.tab`, the file nvm reads, with light 3's reader (`dependencies.py --verify-mirror`), which answers with the very figure light 3 reads from it; a mirror with no `index.tab` is refused, because nvm can resolve no version from it. The essentials switch takes a click to turn on only when the keys the daemon writes say its table fixes something and no profile forces one of them. A threshold is checked against its range and a feed URL only for being a well-formed URL, and a value nothing can check is written as typed with a gray line under its field saying it was not verified, so no field looks checked when it was not. Settings → All Settings below has the control flow.

Settings resolve across four layers, **lowest precedence first**:

1. `FALLBACK_DEFAULTS` in `daemon/dtconfig.py`
2. `~/Library/Application Support/Downtimer/config.json`
3. the `com.github.arubdesu.downtimer` preference domain, resolved by CFPreferences, which applies the whole search order itself including any managed (MDM) layer

The preference domain is therefore always highest. That is the entire point: this code is meant to be signed, so **nothing in it should ever need editing to configure a Mac**. `FALLBACK_DEFAULTS` is a read-only floor that makes an unconfigured Mac work — it is not where you edit to configure a Mac, and no `config.json` is ever created for you. It lives in `dtconfig.py`, split out so the report tools can resolve settings without importing the orchestrator that imports them. The JSON layer survives only for people who want settings in git.

```bash
defaults write com.github.arubdesu.downtimer IconOrientation -string vertical
defaults write com.github.arubdesu.downtimer GitIgnoreRepos -array pallucid
defaults write com.github.arubdesu.downtimer RetrySets -int 3
defaults read com.github.arubdesu.downtimer
```

Keys are flat so one `defaults write` reaches any setting, mapped onto the nested structure by `PREFERENCE_KEY_MAP`:

| Preference key | Setting |
| --- | --- |
| `StatusPath` | `status_path` |
| `CoverageReportPath` | `coverage_report_path` |
| `IconOrientation` | `icon_orientation` |
| `IndicatorPalette` | `indicator_palette` |
| `IconSize` | (app only, `regular` or `larger`, the menubar squares' size) |
| `SidebarEmoji` | (app only) |
| `TerminalBundleIdentifier` | (app only, the terminal *Open in Terminal* uses; empty uses the Mac's default terminal) |
| `ResolutionsHideQuiet` | (app only, written by the Resolutions window's *Hide*) |
| `ResolutionsExpert` | (app only, written by the Resolutions window's Expert switch) |

| `UpdateFeedURL` | (app only) |
| `UpdateAutoRestart` | (app only) |
| `UpdatesDisabled` | (app only) |
| `UpdateHandover` | (app only, recorded by the app after the one-time hand-over; nobody sets it) |
| `SplaySeconds` | `splay_seconds` |
| `DegradedChecks` | `degraded_checks` |
| `EssentialsSettings` | `essentials_settings` |
| `PythonPath` | `tool_paths.managed_python3` |
| `OsqueryiPath` | `tool_paths.osqueryi` |
| `MacadminsExtensionPath` | `tool_paths.macadmins_…` |
| `AutopkgPath` | `tool_paths.autopkg` |
| `ProvenanceHelperPath` | `tool_paths.provenance_helper` |
| `GitPath` | `tool_paths.git` |
| `RetryAttemptsPerSet` | `retry.attempts_per_set` |
| `RetrySets` | `retry.sets` |
| `RetryInitialBackoffSeconds` | `retry.initial_backoff_…` |
| `RetryBackoffMultiplier` | `retry.backoff_multiplier` |
| `RetryPauseBetweenSetsSeconds` | `retry.pause_between_sets_…` |
| `SofaFeedURL` | `apple.sofa_feed_url` |
| `SofaBetaFeedURL` | `apple.beta_feed_url` |
| `ScanSoftwareUpdate` | `apple.scan_softwareupdate` |
| `MacAppStoreCountry` | `apple.mac_app_store_country` |
| `MacAppStoreUnresolvedFails` | `apple.mac_app_store_unres…` |
| `MacAppStoreGraceDays` | `apple.mac_app_store_grace_days` |
| `AutopkgAppDirs` | `autopkg.app_dirs` |
| `AutopkgAppScanMaxDepth` | `autopkg.app_scan_max_depth` |
| `AutopkgOverrideDirs` | `autopkg.override_dirs` |
| `AutopkgRecipeMapPath` | `autopkg.recipe_map_path` |
| `AutopkgCacheDir` | `autopkg.cache_dir` |
| `SkipDownloadsOnLowData` | `autopkg.skip_downloads_on_low_data` |
| `LowDataSkipThresholdMB` | `autopkg.low_data_skip_threshold_mb` |
| `AutopkgHomebrewCaskHints` | `autopkg.homebrew_cask_hints` |
| `FootprintMeasureChildren` | `footprint.measure_children` |
| `FootprintWatchdogCPUSeconds` | `footprint.watchdog_cpu_seconds` |
| `FootprintWatchdogMemoryMB` | `footprint.watchdog_memory_mb` |
| `FootprintWatchdogWallSeconds` | `footprint.watchdog_wall_seconds` |
| `AutopkgOperatorCacheThresholdGB` | `autopkg.operator_cache_t…` |
| `BazelCacheThresholdGB` | `caches.bazel_threshold_gb` |
| `GoCacheThresholdGB` | `caches.go_threshold_gb` |
| `PipCacheThresholdGB` | `caches.pip_threshold_gb` |
| `NpmCacheThresholdGB` | `caches.npm_threshold_gb` |
| `PreCommitCacheThresholdGB` | `caches.precommit_threshold_gb` |
| `AutopkgUnrecipeableAppsFail` | `autopkg.unrecipeable_apps_…` |
| `AutopkgMaxParallelChecks` | `autopkg.max_parallel_checks` |
| `AutopkgStoreManagedBundleIDs` | `autopkg.store_managed_bund…` |
| `AutopkgInHouseTeamIDs` | `autopkg.in_house_team_ids` |
| `AutopkgCliTools` | `autopkg.cli_tools` |
| `AutopkgCliSearchPath` | `autopkg.cli_search_path` |
| `NvmNodejsOrgMirror` | `autopkg.nvm_nodejs_org_mirror` |
| `NvmNodejsOrgMirrorCredential` | `autopkg.nvm_nodejs_org_mirror_credential` |
| `AutopkgCliCurrency` | `autopkg.cli_currency_enabled` |
| `AutopkgToolboxCurrency` | `autopkg.toolbox_currency_enabled` |
| `AutopkgReceiptCurrency` | `autopkg.receipt_currency_enabled` |
| `AutopkgUsageEnabled` | `autopkg.usage.enabled` |
| `AutopkgUsageDatabasePath` | `autopkg.usage.db_path` |
| `AutopkgUnusedAfterDays` | `autopkg.usage.unused_after…` |
| `AutopkgApproachingDays` | `autopkg.usage.approaching_…` |
| `AutopkgUnmonitoredAppsUnused` | `autopkg.usage.unmonitored_…` |
| `AutopkgExemptMunkiManaged` | `autopkg.usage.exempt_munki…` |
| `AutopkgMunkiReportPath` | `autopkg.usage.munki_report…` |
| `AutopkgMunkiCatalogDir` | `autopkg.usage.munki_catalo…` |
| `AutopkgMunkiExemptLists` | `autopkg.usage.munki_exempt…` |
| `AutopkgMunkiArchiveDir` | `autopkg.usage.munki_archiv…` |
| `AutopkgMunkiArchiveMaxAgeDays` | `autopkg.usage.munki_archiv…` |
| `ManagedPackagesUnchecked` | `autopkg.managed_packages_unchecked` |
| `ManagedPackagesMine` | `autopkg.managed_packages_mine` |
| `ManagedPackagesSnoozed` | `autopkg.managed_packages_snoozed` |
| `GitLightEnabled` | `git.enabled` |
| `GitRoots` | `git.roots` |
| `GitIgnoreRepos` | `git.ignore_repos` |
| `AutopkgCliExecuteVersionFlag` | `autopkg.cli_execute_version_…` |
| `AutopkgMountDiskImagesForVersions` | `autopkg.mount_disk_images_…` |
| `AutopkgVersionMemo` | `autopkg.version_memo` |
| `AutopkgCooldown` | `autopkg.cooldown` |
| `AutopkgScannerReportPath` | `autopkg.scanner_report_path` |
| `AutopkgScannerEndsCooldown` | `autopkg.scanner_ends_cooldown` |
| `AppleConfigDataGraceDays` | `apple.config_data_grace_days` |
| `GitOwnRemotes` | `git.own_remotes` |
| `GitReferenceCloneFloorMB` | `git.reference_clone_floor_mb` |
| `GitOwnCommitStaleDays` | `git.own_commit_stale_days` |
| `GitFetchFirst` | `git.fetch_first` |
| `GitPinReportsEnabled` | `git.pin_reports.enabled` |
| `GitTerraformReportPath` | `git.pin_reports.terraform_…` |
| `GitPreCommitReportPath` | `git.pin_reports.precommit_…` |
| `GitPreCommitCheckerPath` | `git.precommit_checker_path` |
| `GitHookToolVirtualenvs` | `git.hook_tool_virtualenvs` |
| `GitMaxReportAgeHours` | `git.pin_reports.max_report…` |
| `GitRecipeRepoMaxAgeDays` | `git.recipe_repo_max_age_days` |
| `GitRemoteTipTTLHours` | `git.remote_tip_ttl_hours` |
| `GitAskUpstream` | `git.ask_upstream` |
| `GitUpstreamSkipRepos` | `git.upstream_skip_repos` |
| `GitOverrideRepoHelpers` | `git.override_repo_helpers` |
| `GitSSHMultiplex` | `git.ssh_multiplex` |
| `GitProjectRemotes` | `git.project_remotes` |
| `GitAskForkParent` | `git.ask_fork_parent` |
| `AutopkgCliDiscovery` | `autopkg.cli_discovery` |
| `AutopkgScopeCheck` | `autopkg.scope_check` |
| `GitToolchainRepos` | `git.toolchain_repos` |
| `GitDirtyGraceDays` | `git.dirty_grace_days` |
| `GitExecutedRepos` | `git.executed_repos` |

`EssentialsSettings` is a bool, on by default, that selects the essentials settings: each preference key in `PREFERENCE_KEY_MAP` except the selector itself and the 38 in `dtconfig.ESSENTIALS_OPEN` is fixed at its `FALLBACK_DEFAULTS` value. `ESSENTIALS_SETTINGS` is built from those two by `fallback_value`, so a fixed key has the one default it has everywhere, and a key added to the map is fixed until `ESSENTIALS_OPEN` names it. A test counts both sides (99 keys: 60 fixed, 38 open, the selector) so that sorting a new key is done on purpose. `AutopkgHomebrewCaskHints` is fixed on: the cask data is a few kilobytes a run after the first full list, Low Power Mode and the low data skip still apply to it, and it only ever adds paths that exist to *Copy Full Removal*. `SkipDownloadsOnLowData` (on) and `LowDataSkipThresholdMB` (200) are fixed: the person Essentials is for gets the protective default without a choice, and the status menu's one-time *Check anyway* runs the skipped checks without leaving Essentials. The four `Footprint*` keys are fixed too (per-child measuring off, watchdog limits 600 CPU seconds, 4096 MB, 1800 seconds): none is a fact about this Mac, and the operator's measuring run turns per-child measuring on with `--measure-children`, in that process only, as *Check anyway* does. The open keys are the facts about this Mac (the seven scope keys, the four ownership facts, `GitUpstreamSkipRepos`, the seven tool paths), `GitOverrideRepoHelpers`, left open so a person can always untick a repo's *YOLO* box, `GitSSHMultiplex`, left open for the same reason since off is the stricter choice, `IconOrientation` and `StatusPath`, which the app reads itself before it can read anything the daemon writes, so fixing `StatusPath` would put the app and the daemon in two support directories, the three the operator left open: `AutopkgScopeCheck` (the sweep waits for setup on its own), `AutopkgMountDiskImagesForVersions` and `AutopkgOperatorCacheThresholdGB`, `GitToolchainRepos`, the person's own choice of which repos' pre-commit hooks and Terraform providers are checked at all, and T13's `AutopkgCooldown`, the person's own trade of interruptions against how soon an update lands, and `AutopkgScannerReportPath`, where this Mac's own scanner processor writes, and T17's five cache thresholds (`BazelCacheThresholdGB`, `GoCacheThresholdGB`, `PipCacheThresholdGB`, `NpmCacheThresholdGB`, `PreCommitCacheThresholdGB`), open for the reason `AutopkgOperatorCacheThresholdGB` is: what a cache may cost is the call of whoever pays for the disk. `AutopkgScannerEndsCooldown` is fixed off, the stricter choice, since anybody can submit a file before releasing it. Among the fixed keys, `NvmNodejsOrgMirror` is empty (no mirror) and `NvmNodejsOrgMirrorCredential` off beside it and `AutopkgVersionMemo` is `live`. `load_config` calls `apply_essentials` after the preference layer. Off (`EssentialsSettings` false in the domain or config.json), it does nothing and every key is honored as set, a mode that stays supported. On, it lays each value over every layer through `apply_preference_layer`, each a deep copy so a reader editing a list cannot edit the table, and logs `essentials settings applied to N keys: …` by name, except a key a configuration profile forces (`sources` says `managed`), whose value is kept and named in the same line, `; kept the managed value of <key>`: an administrator who forces a value means it. Settings refuses to turn Essentials on while a profile forces one of its keys, so that line is reached when a profile starts forcing one while Essentials is already on, or on a new Mac where nobody set the switch. With the table empty it changes nothing and says so, once per load. A test fails if a key in the table is not in `PREFERENCE_KEY_MAP`, which would otherwise be dropped silently and read as applied.

The in-code fallbacks stay for the location settings. Twelve paths and lists (`StatusPath` in eight modules, `AutopkgRecipeMapPath`, `AutopkgCacheDir`, `AutopkgAppDirs`, `GitRoots`, `AutopkgOverrideDirs`, `AutopkgCliSearchPath`, `SofaFeedURL`, the usage database and the three munki paths) are read with an empty fallback rather than through `dtconfig.setting`, because a config without the key is a test's fixture, and empty is that reader's *not configured*. Reading them through `setting` was tried on 2026-12-16 and, in one run of the suite, pointed fixtures at the operator's support directory: 13 live artifacts there were overwritten with fixture data. `test_config_layers.FallbacksAgree` checks every other fallback against the table.

`IconOrientation` accepts `horizontal` (default) or `vertical`. Horizontal suits the landscape menubar: a row of three keeps each square at full size, where a column has to fit three inside the same 22pt bar.

`IconSize` accepts `regular` (default) or `larger`, in the domain only: config.json has no key for it, because the daemon never reads it. `larger` draws 7pt squares with 1.5pt gaps in a 24pt row, or 6pt squares touching in an 18pt column, where a failing square's fill stops 0.5pt inside its edge so two touching squares stay two shapes. An unknown value, in any case, draws `regular`. Decision *A larger icon keeps three squares in the 22pt bar, touching when stacked* has the reasoning.

`IndicatorPalette` accepts `accessible` (default), `monochrome` or `traffic`. It selects which colors reinforce the shapes, and nothing more — the shapes show the verdict on their own, so every value is equally readable. `accessible` draws passing in menubar ink (`labelColor`) and failing in orange; `traffic` restores green and red for anyone who prefers the familiar pairing and can separate it. macOS's own *Differentiate without color* setting overrides all three and forces `monochrome`, because somebody who asked the system for shapes-not-color has already answered this globally.

`managed_python3` ships pyobjc (12.1 at the time of writing), so the daemon reads settings the same way every other macOS consumer does: `CFPreferencesCopyAppValue` per key, letting macOS resolve the search order and merge any managed layer. `CFPreferencesAppValueIsForced` then distinguishes a value a profile is enforcing from one set locally, and `load_config()` logs that per key — `IconOrientation=managed` versus `=user` — which is the first thing worth knowing when a setting is not taking effect.

Values arrive as bridged Cocoa objects. `dtcommon.to_plain_python()` unwraps them recursively and coerces to true builtins, because pyobjc returns `str`/`int`/`float` *subclasses* (`pyobjc_unicode`, `OC_PythonLong`) that serialize fine but are not plain types.

There is a fallback for interpreters without pyobjc, which is what `--config`-driven runs under `/usr/bin/python3` use. `dtcommon.preference_layers()` reads the layers by hand in the same precedence order, and this is where the detail matters: `defaults export` covers only the user domain and ignores `/Library/Managed Preferences` entirely, so the managed layers are read as plists directly, and the user layer goes through `defaults export` rather than its plist because cfprefsd may not have flushed a recent write. `preferences_backend()` reports which path is live, and both were verified to round-trip strings, ints, floats, bools and arrays identically.

**Another app's domain is read a key at a time.** `dtcommon.read_user_domain(domain, keys)` answers only the keys a caller names, from the user layer alone — what `defaults export` prints, managed values excluded — because `com.github.autopkg` can contain a GitHub token in plain text. Under pyobjc it is `CFPreferencesCopyValue` for the current user and any host, with no spawn: about 0.8ms for a domain's first key and 7µs after, against 19ms for a `defaults export`. CFPreferences appears to fetch the whole domain into the process on that first read, so this narrows what Python keeps, not what the process does. Without pyobjc it is one `defaults export`, cut to the keys before it returns; a true per-key read there costs about 21ms a key, which is why it is not used. autopkg itself reads these keys with `CFPreferencesCopyAppValue`, which includes managed values, so where a profile manages one of them the two can disagree.

The Swift app resolves `IconOrientation` and `IndicatorPalette` the same way — domain, then config.json, then its built-in default — and reads `IconSize`, `SidebarEmoji`, `TerminalBundleIdentifier`, `PythonPath` and `StatusPath` from the domain alone. Settings → All Settings writes the first five, and a write rereads the look settings and repaints the menubar and the Resolutions window's categories at once. The Resolutions window reads and writes `ResolutionsHideQuiet` and `ResolutionsExpert` in the domain alone. `FootprintMenuEnabled` (false by default) is read from the domain alone and written by Settings → Setup → *Advanced* → *Show the Footprint menu*; like `IndicatorPalette` it changes what the app shows and nothing the daemon measures, so it is outside `PREFERENCE_KEY_MAP` and Essentials, and a profile that forces it disables the checkbox. Its bundle identifier *is* the preference domain, so `UserDefaults.standard` reads it and CFPreferences merges any managed layer for free. It writes which layer won to stderr at launch, which a copy started from a shell shows and a launchd or Finder start sends nowhere.
