# Design complexity

This counts what the app can be configured to do and what it can say — 80 settings, 38 ways a light fails, 26 categories, the states and row variants behind them — against the one idea it serves, and sketches a constrained set of essentials settings that would make the common path easier to use and to test. Every number is counted from the main tree on 2026-12-13, with the method in the last section, recounting the first count from `45656a9` on 2026-10-22; a number quoted from a decision or the README says so. The essentials settings are a sketch, and the decisions they need belong in [design-blockage-and-todos.md](design-blockage-and-todos.md).

## The idea all of it serves

Three squares — Apple, git, third-party — each failing or passing, and a window whose rows hand over the command that closes each finding. The app never runs that command. Two rules from [AGENTS.md](../AGENTS.md) decide what may appear: a light may fail only for something with a known resolution, and a row may state only what was measured.

Somebody using it needs four ideas: a square fails or passes; a finding blocks or does not; a command is copied; a re-check answers cleared, still open or could not verify. Everything counted below is a setting, a state or a variant that a reader needs beyond those four.

## What there is to configure and to read, counted

| What | Count | How it splits |
| --- | --- | --- |
| Daemon preferences (`PREFERENCE_KEY_MAP`) | 80 | third-party 32, git 24, Apple 7, tool paths 6, retry 5, top level 6 |
| Boolean switches among them | 22 | 13 on by default, 9 off; `DegradedChecks` is a boolean too, but its default is unset, which defers to the mode the first run recorded, so the by-type count does not see it |
| Values that switch behavior without being booleans | 9 | `off` turns off `AutopkgVersionMemo`; `0` turns off `AutopkgApproachingDays`, `GitRecipeRepoMaxAgeDays`, `GitRemoteTipTTLHours`, the `AutopkgMunkiArchiveMaxAgeDays` bound, the `MacAppStoreGraceDays` window and the `AutopkgOperatorCacheThresholdGB` walk; an empty `SofaBetaFeedURL` turns off the beta feed, an empty `AutopkgCacheDir` shares autopkg's own cache |
| App-only preferences | 11 | `IndicatorPalette`, `IconSize` (T14, 2026-12-18), `SidebarEmoji`, `TerminalBundleIdentifier` (T11, 2026-12-17), the Resolutions window's `ResolutionsHideQuiet`, `ResolutionsHideOptional`, `ResolutionsExpert` and `ResolutionsHiddenLights` (T48, 2026-12-20), and the updater's `UpdateFeedURL`, `UpdateAutoRestart` and `UpdatesDisabled`; the app also reads `IconOrientation`, `PythonPath` and `StatusPath`, writes the dependency tool paths, `GitIgnoreRepos`, `NvmNodejsOrgMirror`, `GitLightEnabled` and `GitRoots`, and records `LastRegisteredBuild` and `UpdateHandover` for itself, which nobody sets. Since 2026-12-17 Settings → All Settings has a field for 41 daemon keys and the first four app-only ones (`IconSize` since 2026-12-18), points to the tab that writes 12 more, and lists the other 34 by key |
| Categories | 26 | third-party 17, git 5, Apple 4 (`dependencies` is filed under Apple); 18 block by default, 8 do not; 3 have confirmed findings only; 8 decide blocking per finding |
| Re-check kinds | 5 | live 10 categories, artifact+disk 7, needs-light 5, narrowed 2, artifact 2 |
| Light failure reasons | 38 | Apple 16, third-party 16, git 4, dependencies 2; 20 name a category that closes them; 7 need a non-default value to fire, 3 of them only because the Git light is off by default; a check that raised, never ran or could not load the recipe index fails with no reason at all (`failed_light`, 3 sites) |
| App classification states | 12 | 2 block, 2 block only with `AutopkgUnrecipeableAppsFail`, 8 never; 5 usage verdicts supersede them, and a ready app's check ends in one of the 7 verdicts `recipe-checks.json` records |
| Repo remediation classes | 11 | 9 draw a row; `clean` and `upstream_declined` draw none |
| Upstream states | 4 | `asked`, `stale`, `not_asked`, `declined`, recorded twice for a fork, with 14 skip reasons |
| Files in the support directory | 37 | 35 written by the daemon, 2 by the app (`seen-findings.json`, and `snoozes.json` through `daemon/snoozes.py`) |
| Swift-visible variants | — | 3 square states in 3 palettes, 2 orientations and 2 sizes (`IconSize`, 2026-12-18); 26 sidebar categories × 6 verdicts; 8 outline row kinds; 4 detail buttons, one with 8 titles; 3 re-check verdicts drawn in 5 tones; 4 Settings tabs since 2026-12-17 (All Settings added) |
| Tests | 2,699 | 2,109 Python, 590 Swift, both counted rather than run (2026-12-13) |

**Changed since the 2026-10-22 count.** Settings: nine added, `AutopkgReceiptCurrency`, `NvmNodejsOrgMirror`, `GitPreCommitCheckerPath`, `AutopkgMountDiskImagesForVersions`, `GitAskForkParent`, `GitLightEnabled`, `AutopkgOperatorCacheThresholdGB`, `MacAppStoreGraceDays` and `DegradedChecks`, and two removed, `AutopkgPassWhenNoTrustedRecipes` and `AutopkgTrustedRecipeTypes`. Categories: eight added, `mac-app-store`, `autopkg-checks`, `recipe-feeds`, `pkg-receipts`, `self-updating`, `staged-updates`, `rosetta` and `autopkg-cache`, and none removed; the first two are inferred, because the old row's splits by light, default and re-check kind are only consistent with them being the new ones. Failure reasons: eight more on net. Seven can be named, `packages_behind`, `apps_behind_own_updater`, `recipe_feed_stale`, `rosetta_fixable`, `rosetta_forced`, `staged_update_older` and `dependency_missing`. The eighth is one more Apple reason, which the old count's figures do not identify. App states: `browser_web_app` added. App-only preferences: the three Resolutions window keys and the three updater keys added. The sidebar has one more verdict than the old count's 5, and Settings has one more tab (Setup, Dependencies, Repositories). Support-directory files: the old 20 had no written method, so the 37 here is a count of *What the support directory contains* in [support-files.md](support-files.md#what-the-support-directory-contains) table, not a recount by the old method, and cannot be compared entry for entry.

Three keys merged after that recount, on 2026-12-14: `AutopkgVersionMemo` (third-party, `live`, `shadow` or `off`), `GitOverrideRepoHelpers` (git, a list the Repositories tab's *Unsafe* column writes) and `EssentialsSettings` (top level, the boolean that selects the essentials settings). The essentials sketch below classifies the 77 keys counted before them; whether it pins or leaves open these three is not decided, so its 57 and 20 are unchanged.

No key in the 80 is unread. `AutopkgPassWhenNoTrustedRecipes`, the key the 2026-10-22 count found read nowhere, has been removed from the map.

Most keys are read in one place. Of the 70 that are neither a tool path nor `IconOrientation`, 39 are read at one site outside `dtconfig.py`, 15 at two, 15 at three or more and one at none. That one is `DegradedChecks`, which `dtconfig.degraded_checks` reads inside `dtconfig.py`, the file the method excludes. Three keys share the setting name `enabled` (`AutopkgUsageEnabled`, `GitLightEnabled`, `GitPinReportsEnabled`), so a grep counts each one's sites as all three's. A key read once can still turn a whole stage on or off, so this measures how far a knob's effect spreads, not how much it decides. 13 of the 70 are named in no test by preference or setting name. `test_config_layers.py` checks that every key's path into the settings exists and has a default; for those 13 the hop from the setting to the code that reads it is untested, though several of their behaviors are tested by passing the value as an argument.

## One cluster, measured: asking upstream

Five preferences decide whether and how a repo's upstream is asked — `GitAskUpstream`, `GitRemoteTipTTLHours`, `GitUpstreamSkipRepos`, `GitProjectRemotes`, `GitFetchFirst` — and two more decide what the answer does: `GitExecutedRepos` whether a measured `behind` blocks, and `GitRecipeRepoMaxAgeDays` what stands in for a recipe repo nobody asked. `GitAskForkParent` adds one more on the asking side: whether a GitHub remote is asked of GitHub, anonymously, how far the fork trails its parent (*A GitHub fork's lag is asked of GitHub, anonymously*). It is counted in the settings and the family table, but not in the combinations below: it is read in `annotate_forks`, outside the three functions the method reads them from, and folding it in would take a reading the method does not specify. The precedence, from `upstream_answers`, `inspect_repo` and `settle_upstream` in `checks_git.py`:

```mermaid
flowchart TD
  R["a repo the walk found<br/>not parked by GitIgnoreRepos"] --> S{"in GitUpstreamSkipRepos?"}
  S -->|"yes"| D["declined: never asked or fetched<br/>no upstream row"]
  S -->|"no"| T{"GitRemoteTipTTLHours is 0?"}
  T -->|"yes"| F{"GitFetchFirst?"}
  T -->|"no"| A{"GitAskUpstream on, a recipe repo,<br/>or the repo a re-check names?"}
  A -->|"no"| F
  A -->|"yes"| L["asked: ls-remote, or the cached tip inside the TTL<br/>GitProjectRemotes adds a second question for a fork<br/>GitFetchFirst fetches as well"]
  F -->|"yes"| FA["asked, by this pass's fetch"]
  F -->|"no"| ST["stale: an upstream-unknown row<br/>a recipe repo falls back to fetch age"]
  L --> E{"named in GitExecutedRepos?"}
  FA --> E
  E -->|"yes"| B["behind blocks the git light"]
  E -->|"no"| V["behind is reported, blocks nothing"]
```

A test author has to reason about 48 combinations per repo — skip list in or out (2); a TTL of zero, a cache hit or a miss (3); asking on or off (2); a project remote or none (2); fetching on or off (2) — across the three kinds of repo the code distinguishes on this path, so 144, and `GitExecutedRepos` doubles that to 288 for whether a measured `behind` blocks. Precedence collapses them into five policy branches before the network is involved, and the network then adds the 14 skip reasons. The two test files named for this cluster contain 209 Python tests (`test_upstream_state.py` 174, `test_project_upstream.py` 35), 9.9% of 2,109; `test_github_forks.py`, for the fork ask, has 34 more.

One interaction is easy to miss. `GitFetchFirst` outranks both off-switches: with `GitRemoteTipTTLHours` at 0 or `GitAskUpstream` off, a repo is still fetched and recorded `asked`, because `inspect_repo` fetches unless the repo is declined and `settle_upstream` takes this pass's fetch as a live answer. The `dtconfig.py` comment on `remote_tip_ttl_hours` says so: 0 disables every `ls-remote` and does not stop `fetch_first`.

## Two defaults per setting

`FALLBACK_DEFAULTS` is one default, and every reader's `.get("<setting>", fallback)` is a second. For no boolean or number do the two disagree now: the readers that disagreed on 2026-10-22 (`AutopkgCliCurrency`, `AutopkgToolboxCurrency`, `GitReportPinCurrency`, `GitPinReportStaleFails`, `GitPinReportsEnabled` and `GitReferenceCloneFloorMB`) read through `dtconfig.setting`, which falls back to `FALLBACK_DEFAULTS`, or through `pin_reports`' constants. 12 keys, all paths or lists, still have an empty literal fallback against a non-empty default, `StatusPath` in 8 files among them. `load_config` starts from a deep copy of `FALLBACK_DEFAULTS`, so a run reaches a fallback only when a layer replaces a nested block: `config.json` merges one level deep, and `config/config.example.json` now has every key of the nested blocks it supplies, so copying it as it stands no longer drops one. Tests reach the fallbacks routinely: the behavior tests build the slice of config they need — `{"git": {"report_pin_currency": True, "pin_reports": settings}}` in `test_git_and_pins.py` — and `FALLBACK_DEFAULTS` appears 24 times in 8 of 82 test files, mostly to assert a default's value. A test that omits a key takes the branch a default run does not. Removing those twelve behind `dtconfig.setting` was tried on 2026-12-16 and rejected: a config without the key is a test's fixture, and the table's real paths pointed fixtures at the live support directory (decision *One default per setting through `dtconfig.setting` for location settings — rejected*).

## The trade-off, drawn

Up means the knob exists because, without it, a light would fail for something with no resolution or a finding would state something unmeasured on a Mac like this one, and a decision or measurement says so. Down means it lets a light do one of those things, serves something other than the verdict, or does nothing. Right means more state space: it decides whether a failure reason applies, decides a category or whether a finding blocks, or changes what another knob means. The placement is a judgment against those criteria; the table gives the evidence, and its families account for all 77 keys.

```mermaid
quadrantChart
  title Preference families, model served against state space added
  x-axis Little state space --> Much state space
  y-axis Bends the model --> Serves the model
  quadrant-1 Earns its cost
  quadrant-2 Load-bearing and cheap
  quadrant-3 Plumbing
  quadrant-4 Costs more than it serves
  Scope: [0.35, 0.88]
  Ownership facts: [0.45, 0.8]
  Upstream asking: [0.88, 0.75]
  Windows: [0.25, 0.72]
  Tool paths: [0.15, 0.62]
  Version flag: [0.38, 0.5]
  Feature switches: [0.62, 0.45]
  Presentation: [0.05, 0.4]
  Rule off-switches: [0.52, 0.3]
  Feeds: [0.3, 0.3]
  Paths and plumbing: [0.18, 0.22]
  GitFetchFirst: [0.8, 0.18]
  Transport: [0.12, 0.15]
  Strictness opt-ins: [0.58, 0.12]
```

| Family | Keys | Why it exists | Verdict |
| --- | --- | --- | --- |
| Scope (7) | `GitLightEnabled`, `GitRoots`, `AutopkgAppDirs`, `AutopkgAppScanMaxDepth`, `GitIgnoreRepos`, `AutopkgCliTools`, `AutopkgCliSearchPath` | where this Mac keeps things, whether it has checkouts worth a light at all (`GitLightEnabled`, off by default, set with `GitRoots` in Settings → Setup), and which checkouts are parked on purpose (`GitIgnoreRepos`, the Repositories tab's *Check* box): the Terraform locks measured here are outside the `~/Documents/GitHub` both audit recipes default to (*A pin report fails light 2 only while the audit can be run*); `~/bin` is eighteenth on this PATH (*The search order is asked for, never assumed*); osquery saw 49 apps outside `app_dirs`, 13 in Downloads (README) | earns it: no default is right on another Mac |
| Ownership facts (4) | `AutopkgInHouseTeamIDs`, `AutopkgStoreManagedBundleIDs`, `GitOwnRemotes`, `GitExecutedRepos` | whose problem a thing is, which nothing on disk can say: an executed checkout looks like a read one (*A light is a boolean; the resolution window lists what does not block one*), and a merged README fix made osquery look like the operator's own repo (README) | earns it |
| Upstream asking (6) | `GitAskUpstream`, `GitRemoteTipTTLHours`, `GitUpstreamSkipRepos`, `GitProjectRemotes`, `GitRecipeRepoMaxAgeDays`, `GitAskForkParent` | 19 of 22 behind repos read `behind: 0` while only recipe repos were asked, 13 of 99 repos have an `upstream` remote, and the skip list is the operator's per-repo credential choice, set from the command line only (*Every repo's upstream is asked, and unknown is a state with its own finding*) | earns it, at 209 tests |
| Windows (10) | `GitDirtyGraceDays`, `AppleConfigDataGraceDays`, `MacAppStoreGraceDays`, `AutopkgUnusedAfterDays`, `AutopkgApproachingDays`, `GitOwnCommitStaleDays`, `GitReferenceCloneFloorMB`, `AutopkgOperatorCacheThresholdGB`, `GitMaxReportAgeHours`, `AutopkgMunkiArchiveMaxAgeDays` | rule 1 written as a number: an XProtect lag inside the window is delivery, not a fault; this week's edits are not rot (*Recent uncommitted work is not rot*) | cheap and load-bearing; the values are rarely the point |
| Tool paths (7) | `PythonPath`, `OsqueryiPath`, `MacadminsExtensionPath`, `AutopkgPath`, `ProvenanceHelperPath`, `GitPath`, `GitPreCommitCheckerPath` | five are dependency-manifest entries, verified against a signature pin before use and editable in Settings (*The Settings window writes only what the daemon can verify before it is written*); `ProvenanceHelperPath` is checked only for being executable, and Settings does not offer it; `GitPreCommitCheckerPath` has no default, and unset leaves the tools pre-commit configs invoke through `entry:` unmeasured | cheap |
| Version flag (2) | `AutopkgCliExecuteVersionFlag`, `AutopkgMountDiskImagesForVersions` | the measured lever, 23 of 34 unknown versions against 3 for the receipt sweep, behind a limit the operator moves (*A table may read a binary; only the daemon may run one*); mounting a disk image to read its version is the same kind of limit (*A disk image is mounted to read its version only when the operator turns it on*) | off by default for a reason; leave both off |
| Feature switches (9) | `AutopkgCliCurrency`, `AutopkgToolboxCurrency`, `AutopkgReceiptCurrency`, `AutopkgUsageEnabled`, `AutopkgCliDiscovery`, `AutopkgScopeCheck`, `ScanSoftwareUpdate`, `GitReportPinCurrency`, `GitPinReportsEnabled` | cost or consent: CLI currency is 3.8s per tool uncached (*Cache windows follow churn; light cadences follow awareness*), and the scope check is three of the four consent prompts ([deployment.md](deployment.md)); the two pin switches turn one feature on or off | between: each off narrows a light without the square saying so |
| Presentation (1) | `IconOrientation` | the menubar's layout; the palette and the emoji are the app's own keys | neutral: changes no verdict |
| Rule off-switches (3) | `GitPinReportStaleFails`, `AutopkgExemptMunkiManaged`, `DegradedChecks` | `GitPinReportStaleFails` off by default since 2026-12-15, on lets an unrefreshed audit fail the git light; `AutopkgExemptMunkiManaged` on by default, off turns every IT-managed app into a finding (*Software somebody else manages is out of scope, and the Mac says which*); `DegradedChecks` set overrides the mode the first run recorded, true letting a missing tool degrade a light rather than fail it (*A missing tool degrades a light on a fresh install and fails it on an existing one*) | escape hatches |
| Feeds (4) | `SofaFeedURL`, `SofaBetaFeedURL`, `MacAppStoreCountry`, `NvmNodejsOrgMirror` | relocation; an empty beta feed URL adds `beta_feed_disabled`, and an empty nvm mirror defers to the login shell's `NVM_NODEJS_ORG_MIRROR` | plumbing with one trap |
| Paths and plumbing (12) | `StatusPath`, `CoverageReportPath`, `AutopkgRecipeMapPath`, `AutopkgCacheDir`, `AutopkgOverrideDirs`, `AutopkgUsageDatabasePath`, `AutopkgMunkiReportPath`, `AutopkgMunkiArchiveDir`, `AutopkgMunkiCatalogDir`, `AutopkgMunkiExemptLists`, `GitTerraformReportPath`, `GitPreCommitReportPath` | other tools' fixed layouts; an empty `AutopkgCacheDir` brings back the cache sharing *downtimer keeps its own autopkg cache* exists to prevent | plumbing |
| GitFetchFirst (1) | `GitFetchFirst` | off by default; moves refs, outranks both upstream off-switches, and its fetch now passes `--upload-pack`, as `ls-remote` does | costs more than it serves |
| Transport (7) | the five `Retry` keys, `SplaySeconds`, `AutopkgMaxParallelChecks` | fleet tuning: splay exists because "a fleet installed together" would hit one upstream in the same second (*Splay the schedule; retry in sets, then resign*) | plumbing for one Mac |
| Strictness opt-ins (4) | `MacAppStoreUnresolvedFails`, `AutopkgUnrecipeableAppsFail`, `GitStalePinsFail`, `AutopkgUnmonitoredAppsUnused` | each makes a light fail over what the default only reports: Apple omits some titles from its lookup and authoring has no command (rule 1), an app the monitor never saw is unknown rather than unused (rule 2), and a stale pin is work to schedule | costs more than it serves: off by default, each with a reason key of its own |

## Where flexibility earns its cost

**The facts about this Mac earn it.** Scope and ownership are things only the operator knows. Most of them are backed by a measurement on this Mac, and the rest are lists that stay empty until somebody names something. They are also cheap: membership in a list, read in one or two places.

**The upstream cluster earns it, and is the most expensive thing here.** Asking every repo closed the largest measured blind spot the git light had, and the skip list is how the operator keeps credentials off a repo. It costs 288 combinations and 9.9% of the Python suite. Most of the combinations come from the two off-switches, `GitFetchFirst`, and the repo kinds those switches tell apart, rather than from asking itself: with all three fixed, the five keys leave 8 per repo.

**The opt-ins mostly do not.** Three of the four strictness opt-ins let a light fail for what rule 1 or rule 2 says it may not; the fourth, `GitStalePinsFail`, lets it fail for work the default treats as something to schedule. None is set by default, and each adds a reason key, a branch and tests. `GitFetchFirst` is the same kind of opt-in on the network side. Transport tuning was decided for a fleet, and this is one Mac.

**The feature switches are honest only half the way.** Each exists for cost or consent, and each is a real trade. Turning one off narrows what a light covers, and its square looks the same either way.

## An easier mode, sketched

*Essentials settings*, selected by one preference: a set of settings pinned in place, the facts about this Mac left open, and a primary path that the suite treats as the product.

**Built 2026-12-17, with different counts.** The sketch below is the 2026-12-13 draft. What shipped fixes 53 of 80 keys and leaves 26 open (55 fixed and 27 open of 83 since 2026-12-17, when T7 added `SkipDownloadsOnLowData` and `LowDataSkipThresholdMB`, both fixed, and T6 added `GitSSHMultiplex`, left open; 59 fixed and 27 open of 87 once T8 v1 added four fixed `Footprint*` keys the same day; 60 fixed and 29 open of 90 since 2026-12-18, when T13 added `AutopkgCooldown` and `AutopkgScannerReportPath`, left open, and `AutopkgScannerEndsCooldown`, fixed off; 60 fixed and 32 open of 93 once T15 added the three open `ManagedPackages*` keys; 61 fixed and 32 open of 94 once T16 added `NvmNodejsOrgMirrorCredential`, fixed off beside the mirror it belongs to; 61 fixed and 37 open of 99 once T17 added five cache thresholds, `BazelCacheThresholdGB`, `GoCacheThresholdGB`, `PipCacheThresholdGB`, `NpmCacheThresholdGB` and `PreCommitCacheThresholdGB`, left open for the reason `AutopkgOperatorCacheThresholdGB` is; 62 fixed and 37 open of 100 since T16's cask hints added `AutopkgHomebrewCaskHints`, fixed on; 63 fixed and 37 open of 101 once T43 added `AutopkgRolloutGraceDays`, fixed at 7; 63 fixed and 38 open of 102 once T35 added `GitHookToolVirtualenvs`, left open as a fact about where this Mac keeps its virtualenvs; 62 fixed and 38 open of 101 since 2026-12-19, when `AutopkgRolloutGraceDays` was removed, because its fixed 7-day grace broke the cooldown's 72-hour maximum and an update service's newer release now follows the cooldown instead, under decision *A release an update service names follows the same cooldown as a recipe's*): the operator left `AutopkgScopeCheck`, `GitStalePinsFail`, `AutopkgMountDiskImagesForVersions` and `AutopkgOperatorCacheThresholdGB` open, fixed `AutopkgVersionMemo`, left `GitOverrideRepoHelpers` open so the *YOLO* column stays a choice, and `StatusPath` stays open because the app reads it itself. The settings table in [configuration.md](configuration.md) and decision *Essentials fixes every setting it does not leave open, and a new Mac starts with it* have the result.

**What it pins.** 57 of the 77 keys: transport, feeds, paths and plumbing and the windows at today's defaults; the feature switches on; the upstream cluster at asking on, the fork parent asked, a 12-hour TTL, `upstream` as the project remote and fetching off; the strictness opt-ins and both version-flag keys off; the rule off-switches on, with `DegradedChecks` unset so the first run's record decides. Pinning the feeds pins `NvmNodejsOrgMirror`, which Settings writes today. Whether `AutopkgScopeCheck` is pinned on, for coverage, or off, for three fewer consent prompts, is open.

**What it leaves open.** 20 keys: the seven scope keys, the four ownership facts, `GitUpstreamSkipRepos`, the seven tool paths and `IconOrientation`. Eight of them the app already writes: five tool paths, `GitIgnoreRepos`, `GitRoots` and `GitLightEnabled`.

**What it hides.** The sidebar shows the 19 categories that can have a blocking row — the 18 that block by default, plus `duplicate-recipe-repos`, which decides per finding. The three confirmed-only categories (`apple-bundled`, `munki-managed`, `in-house`) and the four report-only ones (`reference-clones`, `autopkg-recipes`, `cli-tool-repos`, `autopkg-cache`) sit behind one disclosure that shows their counts, so nothing is dropped without being accounted for.

**What it refuses.** A domain value for a pinned key is ignored and logged by key, the way `load_config` already logs which layer supplied each applied key. That makes four failure reasons unreachable — `store_apps_unresolved`, `apps_unrecipeable`, `pins_behind`, `beta_feed_disabled` — and leaves 34 of 38. Those 34 are already the set a Mac with the defaults can reach once its Git light is on (31 with it off, as it ships), so Essentials removes no failure a Mac with the defaults shows; it turns a default into a guarantee. Eleven of the 34 are a check that could not look, which *Three binary lights, fail-closed* keeps with or without Essentials.

**How it maps onto the code.**

- `dtconfig.py` contains the essentials settings as data in the same form as `FALLBACK_DEFAULTS`, plus the tuple of keys it leaves open, and `load_config` lays the pinned values over the domain when the domain selects them. The domain still chooses, so *The preference domain is always highest precedence* is true in letter. Whether it is true in spirit, and whether a managed value for a pinned key should win, is open.
- The in-code fallbacks either go or agree, checked by a test that walks every `.get("<setting>", fallback)` against Essentials, the way `test_plist_read_errors.py` already walks the daemon's AST.
- Tests start from a fixture that copies the resolved essentials settings and sets only the facts about the Mac. Under the essentials settings the upstream cluster's 48 combinations per repo become 8 — skip list in or out, cache hit or miss, a project remote or none — and the three repo kinds collapse, since every repo not declined is asked. The other combinations keep their tests, as tests of the full set of settings rather than of the primary path.
- The sidebar filter needs to know which categories can block, which today only `categories.py` knows; `test_classification` is where the cross-language check would extend. `status.json` would name Essentials, so the menu can say which mode produced a verdict and a check Essentials turned off reads *not checked* rather than clean.

**What it costs on this Mac.**

- Of 34 CLI tools with no readable version, 23 stay unknown that the version flag would answer, per the measurement in `dtconfig.py`.
- `GitPinReportStaleFails` (off by default since 2026-12-15) pinned on would keep the cost *A pin report fails light 2 only while the audit can be run* records: a light can fail because an audit went a week without running, which light 3's rerun at half that age makes rare but not impossible (the Mac asleep or GitHub refusing), and Essentials removes the way to relieve it.
- On 2026-09-18 nothing blocked and all 16 rows were optional ([ux-status.md](ux-status.md)). Under the essentials settings, part of that work would sit behind the disclosure exactly when it was the only work, including osquery's 7,836 MB reference clone and the one-command `repo-add` rows.
- A threshold somebody wants moved, 60 days unused instead of 90, means leaving Essentials.
- The seven headless apps `AutopkgUnmonitoredAppsUnused` would name, Falcon first, are never named. That is rule 2 working, and it removes the option for a fleet where nothing runs headless.
- Stale pins never block. `GitStalePinsFail` is the one strictness opt-in no rule forbids, so refusing it is a judgment about notification fatigue rather than a rule.

**Amended 2026-12-21.** `GitStalePinsFail`, `GitPinReportStaleFails` and `GitReportPinCurrency` are gone, replaced by one per-repo list, `GitToolchainRepos`, left open by Essentials (99 keys: 60 fixed, 38 open, the selector). Pre-commit and Terraform findings never fail a light at all now, so the two bullets above about them describe a cost that no longer exists (decision *Pre-commit and Terraform findings never fail a light, and a repo is checked only when ticked*). The counts earlier in this file are as of their dates.

## How each number was counted

Run from the repository root. Python counts use the daemon's own modules or an AST walk; grep counts say so.

```bash
python3 -c 'import sys; sys.path.insert(0, "daemon"); import dtconfig; print(len(dtconfig.PREFERENCE_KEY_MAP))'   # 80
python3 -c 'import sys, collections; sys.path.insert(0, "daemon"); import categories as c; print(len(c.CATEGORIES), collections.Counter(e["recheck"] for e in c.CATEGORIES))'   # 26, re-check kinds
python3 -c 'import ast, glob; print(len({n.args[0].value for p in glob.glob("daemon/*.py") for n in ast.walk(ast.parse(open(p).read())) if isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "failure" and n.args}))'   # 38 reasons
grep -c '^STATE_[A-Z_]* = ' daemon/checks_autopkg.py   # 12 app states
grep -cE '^CLASS_[A-Z_]+ = ' daemon/checks_git.py   # 11 repo classes
grep -cE '^SKIP_[A-Z_]+ = ' daemon/checks_git.py   # 14 skip reasons
grep -rhoE 'func test[A-Za-z0-9_]*\(' app/Tests | wc -l   # 590 Swift tests, counted rather than run
python3 -c 'import ast, glob; print(sum(1 for p in glob.glob("tests/test_*.py") for c in ast.walk(ast.parse(open(p).read())) if isinstance(c, ast.ClassDef) for f in c.body if isinstance(f, ast.FunctionDef) and f.name.startswith("test")))'   # 2109 Python tests, counted rather than run
PYTHONPATH=daemon:tests /usr/bin/python3 -m unittest discover -s tests -t tests -q   # the 2026-10-22 count ran this (1203 tests); the 2026-12-13 recount did not, and counted instead
```

- **Booleans, kinds and sections:** the type of each value `PREFERENCE_KEY_MAP` reaches in `FALLBACK_DEFAULTS`.
- **Categories that decide blocking per finding:** the entries in `categories.py` whose comment says they have findings on both sides or answer per finding. An AST walk of `make_resolution`'s `blocks_light` argument finds more categories passing it per finding or as an expression (`pkg-receipts`, `mac-app-store`, `git-repos`, `terraform`, `pre-commit`, `dependencies` among them), so the 8 is the declared set, not everything that varies.
- **Reasons that are a check that could not look:** those with no `category` whose name says a feed or file could not be read: the five `*_unavailable` reasons, `sofa_unreachable`, `signal_unreadable`, `nothing_verified`, `awaiting_baseline`, `no_feed_knows_this_build` and `beta_build_uncomparable`.
- **Files in the support directory:** the rows of *What the support directory contains* in [support-files.md](support-files.md#what-the-support-directory-contains) table, the SOFA row counted as two files, `autopkg-cache/` and the per-light `progress-` and `run-` files as one each. The 2026-10-22 count gave no method for this row.
- **Read sites:** a grep for the quoted setting name in `daemon/*.py` other than `dtconfig.py`, excluding the tool paths, whose names are common words and which are read through `dependencies.resolve_path` or, for the provenance helper, `app_provenance.resolve_helper`.
- **Named in no test:** neither the preference name nor the quoted setting name appears in `tests/*.py`.
- **Fallbacks that disagree:** an AST walk of every two-argument `.get` whose first argument is a setting name and whose second is a literal, compared with `FALLBACK_DEFAULTS`.
- **Closing categories and conditional reasons:** the `category` argument of each `dtcommon.failure` call, and the condition around it.
- **Upstream combinations:** read from `upstream_answers`, `inspect_repo` and `settle_upstream`, not executed.
- **Swift variants:** the cases of `LightState`, `SidebarVerdict`, `OutlineNode`, `RecheckVerdict`, `RecheckTone` and `SettingsTab`, and the button titles assigned in `ResolutionWindow.swift`, including those the open button takes from `openTitle(for:)` and `PathRowButton.title`.
- **The unread key:** none on 2026-12-13; on 2026-10-22, `pass_when_no_trusted_recipes` appeared in `daemon/` only in `dtconfig.py`.
- **The nested-block replacement:** each nested block `config/config.example.json` supplies, compared key by key with the same block in `FALLBACK_DEFAULTS`; none is missing a key.
