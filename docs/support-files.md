# The support directory and its contracts

What the daemon writes to its support directory, and the contracts of `status.json`, `dependencies.json` and `resolutions.json`, which the app reads. The [README](../README.md) indexes every other document.

## What the support directory contains

Everything the daemon writes lives beside `status.json` in `~/Library/Application Support/Downtimer/`. Three files there contain the person's own decisions and are worth backing up: `config.json`, the settings, if the person made one; `autopkg-recipe-approvals.json`, the recipe approvals; and `snoozes.json`, whose deletion ends every snooze the next time the report is written. The others are re-derived on the run that owns them, so deleting one costs one pass, with three costlier exceptions: deleting `autopkg-cache/` makes AutoPkg download each installer again, deleting `kept-releases/` removes the copies a cooldown's blocking row hands to `autopkg run --pkg`, and deleting `release-first-seen.json` restarts each cooldown's history. `kept-releases/` follows `StatusPath`, as the other files here do.

| File || Written by | Contains |||
| --- | --- | --- |
| `config.json` | the person (`dtconfig.CONFIG_FILENAME`) | an optional settings layer beneath the preference domain, read on every run (see *Settings are read from the preference domain*). Absent until the person makes one, and never written by the daemon |
| `status.json` | orchestrator | the three verdicts; the only file the app needs to draw the icon |
| `status.json.lock` | every status write (`artifacts.status_lock`) | empty: the `flock` each write takes so two runs never write `status.json` at once. Named after `status.json`, so a moved `StatusPath` moves it |
| `checks.lock` | every check process, from before its start delay until it exits (`artifacts.CHECKS_LOCK_FILENAME`) | nothing: a shared `flock` each check process holds, which the updater's install takes exclusively, without waiting, so it defers while any check waits to start or runs |
| `run-apple.lock`, `run-git.lock`, `run-thirdparty.lock` | each light's run (`artifacts.RUN_LOCK_TEMPLATE`) | the holder's process ID and start time, `{"pid": …, "since": …}`, written in place by the run that takes the `flock` that keeps two runs of one light apart. The updater also takes the `flock` before a swap and writes nothing |
| `resolutions.json` | `resolutions.publish` | every closable gap, cheapest first |
| `dependencies.json` | orchestrator | what each light demanded of which tool, for Preferences |
| `dependency-verdicts.json` | orchestrator | each accepted tool verdict with the file it was taken of, its real path, device, inode, size, mode, mtime and ctime (and the dispatched file's for the `/usr/bin/git` and `/usr/bin/python3` shims), and each refusal with the probe's start, kept so an older acceptance cannot replace it and never reused, schema 3, accepted verdicts reused for up to 24 hours while they match (see *Daemon control flow*, step 9). A schema 1 or 2 file reads as none, and every tool is measured again |
| `operator-cache.json` | light 3, and the `autopkg-cache` re-check | light 3's last walk of autopkg's own cache, which every report build reads instead of walking it. Schema 1 |
| `check-mode.json` | first light run | whether a missing tool degrades a light or fails it, decided once: `degraded` and the `basis` it was decided on (see *When a tool is missing: degraded checks*). Deleting it makes the next run decide again, as an existing configuration if `status.json` is there |
| `git-repos.json` | light 2 | one record per repo walked |
| `batch-pull.json` | `sidecar/batch_pull.py` | the batch tool's last 20 runs: `started_utc`, `finished_utc`, `dry_run`, `pause_seconds`, `stopped_by` (the refusal line, or "") and each selected item's `path`, `category`, `command`, `verdict`, `note`, `host`, `pull`, `exit_code` and the last 2,000 characters of its `output`. Absent until the tool first runs |
| `remote-tips.json` | light 2 | cached `ls-remote` tip per repo, with the question it answered (`<remote> <ref>`), expiring per entry |
| `reflog-patch-matches.json` | light 2 | which reflog-only commits a remote has a copy of, `matches` keyed by the SHA-256 of `PATCH_COMPARISON_LIMIT`, the sorted commits and the sorted remote-tracking tips (`patch_match_key`), each the sorted commits found. Contains only the last run's answers and is rewritten only when they change. Schema 1 |
| `github-forks.json` | light 2 | GitHub's answers about each GitHub remote: its parent and both default branches for 7 days, and the fork-against-parent compare for between three quarters of `GitRemoteTipTTLHours` and all of it, by fork, each entry expiring on its own epoch; `limit` is the reset light 3 also waits for |
| `cask-hints.json` | light 3 | Homebrew's casks reduced to an index (per token, the bundle names it installs, the bundle ids its stanzas name, whether variations replace its artifacts), the `trash` and `delete` paths and ETag of each installed app's exactly matched cask, the last homebrew-cask commit seen, when the full list was last fetched, the last run's bytes, and `stale` with the reason when the last refresh failed or was skipped |
| `autopkg-recipe-map.json` | light 3 | one entry per installed app, with its state, and never `approved`; `signing_teams`, each team ID with the apps it signed, which Settings → All Settings shows beside `AutopkgInHouseTeamIDs` |
| `autopkg-recipe-approvals.json` | the operator; light 3 creates it once | the operator's `approved` answers, one per app and recipe, beside the recipe map wherever that is. Light 3 creates it only while it is absent, from the answers an older map held, and never writes it again. Schema 1 |
| `build-caches.json` | light 3, and a build cache's re-check | one survey per build or tool cache (Bazel, Go, pip, npm, pre-commit): its root, the binary asked, why its location is unknown, the total and unread entries, each entry with its size and, for Bazel, its workspace and state (`live`, `orphan`, `in-use`, `deleting`, `shared`, `unknown`), and pre-commit's gone configs. Schema 1 |
| `cache-locations.json` | light 3 | where Go, pip and npm said their cache is: the binary asked, its real path, inode and mtime, when it was asked, and the answer or why there is none. Read between asks instead of running anything. Schema 1 |
| `team-managed.json` | light 3 | one record per package munki, carafe, Workbrew or a Brewfile puts back: manager, what puts it back, installed and newer version (or why the newer one is unknown), and each manager's reading. Schema 1 |
| `autopkg-search-index.json` | `recipe_index` | the org's recipe index, cached with a sentinel |
| `footprint.json` | orchestrator, after each light | what each light cost: its last 50 runs, its last run's stages, one total per UTC day for 457 days, the watchdog's denylist (see *What a light costs*) |
| `cli-tools.json` | light 3 | the `$PATH` tool inventory resolvers read instead of the light's prose |
| `recipe-checks.json` | light 3 | what each ready recipe's `--check` concluded, so "confirmed current" comes from a run rather than from an override existing, and the `target` it ran — the override's identifier — which is what the update finding's command runs. A shortname is not safe there: autopkg matches names case-sensitively, and on 2026-10-21 `JetBrainsToolbox.install` missed the override filed as `JetbrainsToolbox.install` and ran the public recipe's Intel default. Each record also has `path`, the bundle the verdict is about, and `installed_build`, its `CFBundleVersion` as the check read it; `offered_version`, `offered_build`, `offered_source` (`download`, `recipe`, `operator-run`, `mounted-dmg` or empty, `recipe_feeds.OFFER_SOURCES`) and `offered_path`, what the recipe offered and the download this run resolved, which is the update finding's item path; `offered_etag` and `offered_size`, the ETag and length the server named for that download, which the unread-download finding compares with the operator's own last run; `offered_memo_utc`, when the file was read for an offer `version-memo.json` answered without opening it, else empty; `measured_utc`, when its verdict was measured; `rate_limited`, `refusal` and `carried_from_utc` for a check GitHub refused (see *GitHub's rate limit*), which keeps the offered figures of the verdict it keeps; `not_asked`, the reason a GitHub-backed check was not run this pass (see *GitHub's budget*), `""` for one that ran, beside the kept verdict's `carried_from_utc`; `skipped`, the download check's reason on a low data connection, `""` for one that ran, beside a kept `current` or `update-available`'s `carried_from_utc` or the verdict `not-checked` with its last result in `note`; and the file has `cache_dir`, the private cache the checks ran against, which the failed-check finding's reproduce command names. A pass with nothing ready writes an empty `checks` list and no `cache_dir`, because the previous pass's `update-available` records would otherwise keep a recipe that is no longer ready blocking the light. `unmeasured`, at the top, says why no recipe was checked when `autopkg` is missing, so the empty list is not read as nothing to update. Schema 2: a schema 1 record's `current` meant only that nothing downloaded, and is not read as the installed copy being current |
| `autopkg-cache/` | light 3's autopkg checks | downtimer's private autopkg cache (`AutopkgCacheDir`): `<identifier>/downloads/` and `<identifier>/receipts/` per recipe, and for each pin audit override light 3 runs, `<identifier>/terraform-lock-report.json` or `<identifier>/pre-commit-pin-report.json` (`pin_reports.REPORT_FILENAMES`) beside the `.attempt.json` each run writes first (`pin_audits.ATTEMPT_SUFFIX`), pruned at the end of every light 3 run to the newest three receipts and the downloads they name (see *Pruned at the end of every run* under Light 3). Deleting it costs every recipe a cold check and its download again |
| `apple-updates.json` | light 1 | what the last `softwareupdate --list` offered: per update its `label`, `listed_as` (`recommended` for a `*` line, `not recommended` for a `-` one), `title`, `version`, `action`, `recommended`, `product_key`, `attributes_from` (`preferences`, `text` or empty), `unparsed` (attribute lines not read), and the `sofa_latest` and `beyond_sofa` light 1 decided; at the top, `scanned`, the `error` when it did not scan, `running_macos`, `preferences_not_used` and `preferences_unmatched` |
| `mac-app-store.json` | light 1 | per-app store comparison, including the adam ID a per-app link needs, the listing's `store_released_utc`, `store_minimum_os` and `store_kind`, and the `store_hold` and `store_blocks_from_utc` light 1 decided; at the top, the `grace_days` and `running_macos` it decided them with. A pass that finds no store apps writes an empty `apps` list, so a record from when an app was installed cannot keep its finding blocking after the app is gone; one that found none but skipped a wrapper whose metadata would not read writes nothing and keeps the previous records, because an app nobody read is not an empty inventory |
| `sofa-macos-feed.json`, `sofa-beta-feed.json` | light 1 | cached feed bodies, each with an ETag sidecar |
| `mac-app-store-versions.json` | light 1 | store listing per adam ID, successes only: version, `released_utc`, `minimum_os` and `kind`, each empty where Apple gave none or the entry predates recording it |
| `version-memo.json` | light 3 | what each download said its version was, one entry per recipe identifier and the copy it was matched to (`match`, `bundle:<id>` or `package:<id>`), with the key that says the file is the same one (`url`, the URLDownloader step's `url` input; `etag`, strong only; `size`, exact), the answer (`version`, `build`, `source`, and `reader`, `download` or `mount`) and `read_utc`, when the file was read; and `unanswered`, one record per recipe and match whose last read established nothing, with its `url`, `etag`, `size`, `reason` and `read_utc`. Schema 1, written through `artifacts.publish` by `version_memo.save` at the end of each stage that reads downloads; a file that does not read or has another schema is not used, and that stage's reads replace it. Unused and unwritten with `AutopkgVersionMemo` `off`. Deleting it costs every download one more read |
| `release-first-seen.json` | light 3 | per recipe identifier (the private cache folder a check ran in), and per `update-service/<bundle id>` for a curated update service, its newest 12 releases (a service's with `sha256` and `file` empty), each with `version`, `sha256`, `first_seen_utc` (the cooldown's clock), `version_first_seen_utc` (the history W reads), `file`, `identity` (device, inode, size and mtime of the file last hashed), `seeded`, `restarted_from_sha256`, `restarted_utc` and `kept`, plus `block_started_utc` and `blocking`. Schema 1, written through `artifacts.publish` by `release_holds.finish` before every prune, whether or not `AutopkgCooldown` is on. Deleting it restarts every clock from the private cache's newest downloads, a service's from its next answer, and forgets the gap |
| `kept-releases/` | light 3 | `<recipe identifier>/<sha256>/<file name>`: an APFS clone (`clones.clone_new`, `clonefile` only, so only on the private cache's volume: on another volume no copy is made and the note reads `no kept copy (clonefile: …)`) of each recorded download, kept only with `AutopkgCooldown` on and only while a hold may hand it to `autopkg run --pkg`; `first_seen.prune_kept` removes the rest under the run lock |
| `autopkg-cache/memo-stand-ins.json` | `cache_prune` | the real paths of the stand-ins only the version memo vouches for (`stand_ins`), so the next prune withdraws each one the memo stops covering. Schema 1, written through `artifacts.publish` at the cache root, beside the recipe folders, so removing the cache removes it too. A record that does not read makes every stand-in need the memo for that prune |
| `cli-upstream-versions.json` | light 3 | newest-upstream per tool and where it was read (`upstream_source`), so a repeat re-scan costs nothing |
| `jetbrains-toolbox.json` | light 3 | one comparison per Toolbox-installed IDE: installed version and where it was read from (the bundle or Toolbox's `state.json`), the channel's newest release and its date, and `current`, `behind` or `unknown` with the reason |
| `jetbrains-releases.json` | light 3 | newest release per feed type and product code, successes only, expiring per entry |
| `pkg-receipts.json` | light 3 | one record per third-party package receipt: its version, install date and receipt path, its disposition (`munki-managed`, `it-delivered`, `covered-by-app`, `covered-by-cli`, `orphaned`, `no-recipe`, `name-match`, `compared`), the recipe it matched and on what evidence, the upstream figure, `currency`, the command its finding hands over and whether it `blocks`, and `tools`, the CLI inventory paths its payload lists; `error` set when the receipts could not be read. Schema 2: a schema 1 file, written before an unread munki reading withheld every command, may contain `pkgutil --forget` for a package munki enforces, so it is refused and read as empty until the next light run |
| `rosetta.json` | light 3 | one record per app or tool that is not plainly native: `kind`, `name`, `path`, `executable` (the file read), `architectures` and `architecture_source` (`spotlight` or `header`), `state` (`slimmable`, `fixable`, `no_fix`, `forced`, `unread`), `fix` (`input`, `sibling`, `setting`), the architecture input with its value, its arm64 value and `value_source` (`recipe` or `convention`), the override and the `target` its run names, the arm64 `sibling` recipe, `x86_64_bytes` for a slimmable one, `withheld_fix`, the recipe fix a `no_fix` record would have had with `autopkg` present, and a `note`; at the top, `counts`, one per state including `native` and `universal`, which are counted and not recorded, and `rosetta_preference_note`, set when Launch Services' preference did not read. `autopkg-recipe-map.json` entries and `cli-tools.json` tools also have `architectures`, the header's answer |
| `self-updaters.json` | light 3 | one record per app with no autopkg `.install` that has an updater or a curated feed: installed and feed versions, the feed asked, and its state (`behind`, `current`, `held`, `unknown`, `not_declared`), and on a `behind` one behind a curated service with the cooldown on, the `release_hold` light 3 decided |
| `self-updater-feeds.json` | light 3 | each feed's parsed answer and when it was fetched, trusted for 12 hours and kept, labeled, when a later fetch fails; shared by the self-updater survey and the recipe feed cross-check |
| `recipe-feeds.json` | light 3 | one record per ready app: the recipe check's verdict, the app's declared feed and its newest, the state (`stale`, `agrees`, `held`, `unread`, `update_confirmed`, `update_unconfirmed`, `not_compared`, `no_feed`), and for a stale one the recipe's feed, where it is set and its newest, and, behind a curated service with the cooldown on, the `release_hold` light 3 decided |
| `xprotect-first-behind.json` | light 1 | per XProtect feed block this Mac is behind (`XProtectPlistConfigData`, `XProtectPayloads`), the local version and `first_behind_utc`, the first time it was seen behind at that version; a block that is current has no record |
| `staged-updates.json` | light 3 | one record per pending Squirrel request whose staged bundle and target are on disk: the ShipIt folder, both bundle paths, the staged update's folder when it sits inside the ShipIt folder, both bundles' versions and builds, and the state (`older`, `newer`, `same`, `unknown`) |
| `app-leftovers.json` | light 3 | `leftovers`, one record per leftover: `kind` (`data`, `job`, `helper`), `location` (`Containers`, `Group Containers`, `Preferences`, `Application Support`, `Caches`, or `launchd`), `path` (the folder, file or plist), `owner` (the bundle id or label), `source` (what names the owner), `domain` and `program` for a job, and `size_bytes` (null when not read or unreadable), `size_complete` and `size_note`; `locations`, each Library folder with `read` and the `error` when it did not list; `not_attributed`, per location, the names that matched no installed id and had no exact owner; and `notes`, what the launchd pass did not judge |
| `receipt-recipes.json` | light 3 | which local recipe files name which package id, keyed by a digest of the ids and each recipe repo's and override's mtime |
| `nvm-mirror-index.json` | light 3 | per nvm mirror, keyed by a digest of its URL and this Mac's tarball, the newest release per major its `index.tab` lists, with the mirror redacted, schema 4 (an earlier schema's entries may be `index.json` answers, or answers to a request nvm does not make, and are not read), under the CLI cache's window |
| `receipt-upstream-versions.json` | light 3 | newest-upstream per package id, kept apart from `cli-upstream-versions.json` because each cache is scoped to what it is handed; `unresolved` lists the asks that resolved nothing, each kept six hours as unknown |
| `receipt-versions.json` | light 3 | installed version and owning package id per tool path from the receipt sweep, keyed by a receipts token and the mtime each answer was read from |
| `receipt-file-versions.json` | light 3 | each tool's `pkgutil --file-info` answer and the package id behind it, empty ones included, kept while the receipts token, the resolved path and the file's mtime all match |
| `munki-tool-packages.json` | light 3 | each tool's real path and the package munki enforces that laid it down, empty answers included, kept while the receipts token and munki's enforced package ids are unchanged |
| `cli-removal-receipts.json` | every report build | which packages list each CLI item's path, with the real file it was read for, and each owning package's files, directories and the paths another receipt also lists, kept while the receipts token matches |
| `cli-removal-folders.json` | *Verify* on a command-line tool's removal (`cli_removal.FOLDER_CHECKS_FILENAME`) | per receipt as installed (package id, version, install time), the last folder check: the `folders` checked, whether it `passed`, up to fifty `unlisted` items, up to five `reasons`, and `checked_utc`. A report rebuild reads it and never runs a check, and an updated package is asked again. Schema 1 |
| `progress-<light>.json` | each light | how far the stage in flight has got; deleted when the light lands |
| `run-<light>.lock` | each light | the light's run lock: `flock`ed from the light's start until its status is written, so a second run of the same light does nothing. Contains the holder's `pid` and `since`, for the second run's log line and for the app to follow; neither decides whether the light is held, and a lock left by a dead process holds nothing |
| `churn.jsonl` | orchestrator | append-only, one line per light per *change* — what cadence should be set from |
| `seen-findings.json` | **the app** | which findings have been looked at; the only file the daemon does not write |
| `snoozes.json` | **the app**, through `daemon/snoozes.py` | every snooze the operator took: `id`, `light`, `category`, the finding's title and that title with its numbers collapsed, the `item` key for an item snooze, the `evidence` it was taken against, `period`, `snoozed_utc` and `until_utc` (empty until the evidence changes), schema 1. Read every time the report is written; see *Snoozing a finding* |

Two kinds of these are caches rather than records and are governed by decision 85's convergence windows: the SOFA bodies, and the version caches — the three above and `jetbrains-releases.json`. The rest are the current answer, rewritten each run.

Every file here except `churn.jsonl`, which is appended under a lock, `seen-findings.json`, which is the app's, and `run-<light>.lock`, whose holder overwrites its few bytes in place, is replaced atomically through `artifacts.write_atomically`. A lock is not a record: what matters is the `flock` on `status.json.lock` or `run-<light>.lock`, the kernel drops it when the holder exits, and the file can sit there for ever. A writer killed mid-write leaves a `<file>.tmp.<thread>.<pid>` behind, and `sweep_abandoned` removes it at the end of the next full run once that pid is gone. A `recipe-repo-remotes.json` left by an older install is read by nothing and can be deleted.

`progress-<light>.json` is the one exception to all of that: it is not an answer and not a cache, nothing derives a verdict from it, and losing it costs a number on a menu row. One file per light because the three lights are three processes, and three atomic replaces need no lock between them. A reader ignores one older than three minutes, so a process killed mid-stage cannot leave a count that reads as work in flight. A config with no `status_path` has no support directory, and `progress.publish` and the CLI upstream cache treat the empty path as off; `run_checks` and `survey_cli_tools` once fell back to `"."` instead, which left `progress-thirdparty.json` in whatever directory the test suite ran from.

`--status` relocates all of it, not just `status.json`: `dtconfig.relocate_status` puts the effective path back into the config so every cache derives from the same directory, in both `downtimer.py` and `resolutions.py`. Without that a test pointed at a scratch path still wrote caches into the real one. `autopkg.recipe_map_path` moves with it when it lies under the configured `status.json`'s directory, which is where it defaults: light 3 rewrites the map every run, so a scratch light run left at the configured map rewrote the live one, and a scratch re-check of an autopkg category read it. A map configured outside that directory (`AutopkgRecipeMapPath`) is the operator's choice of place and stays. `autopkg.cache_dir` does not move: it is autopkg's download cache, and a scratch light 3 with an empty one downloads every recipe again. A moved run records the directory it left as `relocated_from` in the config, which is how the cache prune knows its run lock is the scratch one and refuses a cache outside it (see *Refusals, in order* under *Pruned at the end of every run*).

## status.json contract

Written atomically under the lock, read by the app. Array order is icon order and always contains all three keys.

```json
{
  "schema": 1,
  "generated_utc": "2026-08-27T08:30:45Z",
  "duration_seconds": 13.8,
  "all_pass": false,
  "lights": [
    {
      "key": "apple",
      "label": "Apple / OS updates",
      "passed": false,
      "summary": "XProtect config 5356 < 5357",
      "details": ["Running macOS 27.0 (26A5421a)", "..."],
      "checked_utc": "2026-08-27T08:30:45Z",
      "duration_seconds": 9.8,
      "verdict_superseded": {
        "category": "cli-tools",
        "at": "2026-08-27T09:02:11Z",
        "note": "last blocking finding cleared by a re-check; re-scan to confirm"
      }
    }
  ]
}
```

Each `failures` entry is one reason the light is failing: a stable `reason` key, registered in `text_keys.REASONS`, the English `text` it shows (the app shows the catalog's `reason.<reason>` entry for the count instead when it has one, which in English is the same sentence), the `category` whose findings would close it, and a `count`. The key is the stable half — rewording a summary changes nothing that matches on it — and an **empty category means nothing in the window closes this**, which is the case somebody most needs to see. A feed that would not answer and a check that verified nothing both land there, and the light's submenu says so beside them.

A light the operator switched off has `"off": true`, `passed` false and empty `failures`, and states no verdict: `all_pass` leaves it out, and the app draws it as unknown wherever it draws it at all, which for the Git light is nowhere. A light that is on has no `off` key.

Each light also has `coverage`, a list of the tools it ran without and what it therefore did not check, in the keys under *When a tool is missing: degraded checks*. An empty list means nothing was skipped for a missing tool. An entry with `blocks: false` fails nothing and is never a reason. One with `blocks: true` is the coverage behind a `dependency_missing` reason. A light kept from an earlier run is given an empty list if it predates the key.

That field is what keeps the menubar and the window in step. `resolutions.reconcile_light_verdict` clears reason by reason: a reason whose category has no blocking rows left is closed, and a light whose every reason is closed **passes**. Two categories in one reason (`autopkg-overrides,autopkg-repos`) need both clear, because half an answer presented as a whole one is the failure this exists to prevent.

A snooze adds keys rather than removing any (see *Snoozing a finding*): a reason whose every blocking finding is snoozed stays in `failures` with `"snoozed": true` and `snoozed_until_utc` (empty until the evidence changes), every other reason of a light with a snooze has `"snoozed": false`, and the light's `snoozed` counts the snoozed reasons. `passed` is true when every reason left is snoozed, so a reader asking what a light *measured* reads `passed` false or `snoozed` above zero. A light that never had a snooze has none of these keys.

A light with a request that failed in several recent runs (`footprint_store.flaky_notices`) has `notices`, a list of `{"source", "text", "kept_result_utc"}` (see *What a light costs*). It is advice: no reason counts it, it never fails the light, and a light without one has no key. The same notices go on the `resolutions.json` findings whose verdict rests on that request, as the finding's `notices`, matched by category or by an item's `source` (step 10 of *What a light costs*); they change no finding's `blocks_light`.

When a pass could not write `resolutions.json`, or has not written it yet, the document has `report_not_refreshed`, `{"error", "report_generated_utc"}`: why, and when the report still on disk was written (`""` when none reads). The menu says the findings are not refreshed, with their age. Every pass's first status write has the key, with `"pending": true` when no earlier mark is kept, and a pass takes it off once its report lands; the app hides a pending mark while a daemon holds `status.json.lock` (see *Daemon control flow*, step 9).

`verdict_superseded` remains for one case: a `status.json` written before lights said why. There is nothing to map to a finding, so the verdict is retired — the square draws unknown and the submenu says a re-scan would settle it — rather than a pass being invented from an empty finding list. That refusal is decision 93; a light that names its reasons never reaches it.

## dependencies.json contract

Written beside `status.json` after every run, inside the same critical section as the status write and still best effort — a failure to write it must not cost the status write. The Settings window is its only consumer, and it also has it rewritten: after saving a tool path, `DependenciesModel.runPreflight` runs `dependencies.py --publish`, which loads the layered config with `dtconfig.load_config`, measures every tool and writes the manifest through `artifacts.publish` under the state lock, so the reload after it shows the path just saved rather than the manifest from before it. Both writers measure outside the lock, so either can finish last; `as_of_epoch` is when the writer's config was loaded, and `publish_manifest` refuses to replace a manifest whose `as_of_epoch` is later, logging it and returning no error. A daemon run that loaded its config before the save therefore cannot put the old path back over `--publish`'s manifest, and `--publish` refused that way means a manifest measured against a config loaded after the save is already there. A manifest with no readable `as_of_epoch` refuses nothing. The read costs about 31 µs for a 4.7 KB manifest. `resolutions.json`'s dependency findings still come from the daemon's own measurement, which is the one its lights ran against. One run goes at a time. A save while one is running is recorded rather than dropped, since that run may have read the preferences before the write, and one more run starts when it finishes; further saves in the meantime coalesce into that run, because every run reads every key. The table is rebuilt and *Dependency check re-run* shown only after the last run, and only when that run exited 0, a manifest loads afterwards, and it is a different publication from the one loaded when that run started. Two manifests are the same publication when their `publication_id` matches, if both have one; otherwise when their `generated_utc` matches, which has whole-second resolution and so reads two publications in one second as one. `manifest_report` stamps every manifest it builds with a fresh `uuid4` hex as `publication_id`. A non-zero exit says `--publish` wrote nothing, and the status line says so with the exit status; a manifest that is missing, unreadable or of another schema afterwards is reported with that reason; the same publication means `--publish` kept the file, and the status line says the table is from before the save. The bare `dependencies.py` checks the defaults and writes nothing. `found_version` is the version the verification itself read: a binary refused by its signature pin is never executed and reports none, and an accepted one is run once. `essentials_values` is how many settings `dtconfig.ESSENTIALS_SETTINGS` fixes, and `essentials_keys` which, sorted. The switch counts the keys and checks each for a profile, and the controls for a fixed key read the list. Absent, they read as unknown, which turns nothing on and fixes nothing. Adding them left the schema at 1, because a reader of schema 1 that does not know them ignores them. `default_path` is this Mac's default: for git, the Command Line Tools' copy when it exists, else `/usr/bin/git` (`dependencies.default_path`), and `path_overridden` compares with it, so a Mac using the tools' git without a `GitPath` reads as not overridden.

```json
{
  "schema": 1,
  "generated_utc": "2026-08-27T08:56:47Z",
  "publication_id": "3f1c9a0e5b7d4e2a8c6f0b1d9e3a7c5f",
  "as_of_epoch": 1788425807.12,
  "preferences_domain": "com.github.arubdesu.downtimer",
  "preferences_backend": "CFPreferences",
  "essentials_values": 55,
  "essentials_keys": ["AppleConfigDataGraceDays", "AutopkgApproachingDays", "…"],
  "tools": [
    {
      "name": "managed_python3",
      "minimum_version": "3.14.5",
      "found_version": "3.14.5",
      "signature_pinned": true,
      "resolved_path": "/usr/local/bin/managed_python3",
      "path_overridden": false,
      "preference_key": "PythonPath",
      "required_by": "the daemon itself",
      "ok": true,
      "measured": true
    }
  ]
}
```

`measured` is false for a tool the pass did not run because only a light that is off reads it, git with the Git light off; its `ok` is then false and means unknown, and the Settings window shows *NOT CHECKED*. A manifest written before the key reads as measured.

## resolutions.json contract

Written beside `status.json` after every run, inside the same critical section as the status write and still best effort. The Resolution window is its only consumer, and the category re-check is its other writer — see *Re-checking one finding* for how the two avoid publishing over each other.

```json
{
  "schema": 1,
  "generated_utc": "2026-08-27T09:06:09Z",
  "resolutions": [
    {
      "category": "autopkg-repos",
      "title": "11 recipe repos in the search path, no longer on disk",
      "title_key": "autopkg-repos.search-path-gone",
      "title_args": {},
      "detail": "RECIPE_SEARCH_DIRS points at directories not on this …",
      "count": 11,
      "command": "managed_python3 -c \"import os,plistlib,subprocess …\"",
      "command_note": "autopkg repo-delete cannot do this — it resolves …",
      "spends_credentials": false,
      "privileged": false,
      "tier": 1,
      "light": "thirdparty",
      "blocks_light": true,
      "items": [{"name": "…", "path": "…", "command": ""}]
    }
  ],
  "verifications": [
    {"category": "jetbrains-toolbox", "title": "…", "count": 4, "detail": "…", "items": []}
  ],
  "checked": ["dependencies", "git-repos", "jetbrains-toolbox", "…"],
  "checks_off": {"terraform": "GitToolchainRepos", "pre-commit": "GitToolchainRepos"},
  "not_compared": [
    {
      "category": "cli-tools",
      "light": "thirdparty",
      "title": "71 CLI tools not compared",
      "count": 71,
      "detail": "18 of 96 CLI tools on the search path were compared with their newest release, …",
      "compared": 18,
      "out_of_scope": 5,
      "groups": [
        {
          "reason": "version_unreadable",
          "label": "Version unreadable without running it",
          "meaning": "The newest version is known, and the installed one could not be read …",
          "remedy": "Turn on the AutopkgCliExecuteVersionFlag setting. …",
          "excluded": false,
          "count": 3,
          "items": [{"name": "gpg — newest 2.5", "path": "/usr/local/MacGPG2/bin/gpg", "command": ""}]
        }
      ]
    }
  ]
}
```

`not_compared` contains the dimmed headings, one per category that has one (CLI tools only so far), built by `not_compared.rollup` from `cli-tools.json` inside `build_report` and empty when that inventory was never written. `count` sums the groups whose `excluded` is false; `compared`, every group's `count` (excluded included) and `out_of_scope` always add up to the inventory's tools, which `test_not_compared.py` checks. A light switched off drops its entries with its findings (`drop_switched_off`). A re-check keeps the entry the last light wrote: it re-reads installed versions, not what was compared. The app decodes `category`, `light`, `title`, `count`, `detail` and `groups`, and `test_not_compared.py` reads `ResolutionModel.swift` to check those names against the daemon's.

`checks_off` names each category a setting switched off, with that setting's preference key, so the window tells a check switched off from one that could not run. A category in neither `checked` nor `checks_off` was not examined. `test_classification` reads `ResolutionReport.CodingKeys` from the Swift and fails when the report has a key the app does not decode.

`category` is a key from `categories.py`, and `light` the light that owns it. `title` is the English sentence and stays the fallback; `title_key` is the finding's identity and the app's catalog key for its title, and `title_args` the values the title names besides `count` (see *A finding is recognized by its key, not its wording*). An item is `{name, path, command}`; a `cli-tools` or `cli-tool-repos` item naming a tool on disk also has `remove_command`, the command that removes the tool the way it was installed or "" when there is none, and `remove_note`, what it does or why there is none (`cli_removal`), and an app finding's item has both from `app_removal` with `remove_full_command` and `remove_full_note` beside them. An override autopkg refuses on trust has `retrust_command`, its `autopkg update-trust-info` (`override_trust.refused_item`). A collapsed package's item has `remove_check`: `{state, symbol, text, accessible, checked_utc, folders, unlisted}`, `state` one of `unverified`, `verified`, `failed`. A reader missing any of them treats the item as having none. `title_forms` is the title in each CLDR plural category with `{count}` for the number, empty for a title with no counted noun. A reader missing it identifies the finding by its masked title. A finding whose items include fast-forward pulls (`git -C <path> pull --ff-only`, optionally `<remote> HEAD`) has `batch_command`, the line *Copy Batch Command* copies: `managed_python3 <sidecar>/batch_pull.py --path <path> …` with each value quoted (`batch_handover.attach`, run by `build_report` and by the re-check's merge, so a narrowed finding names only the paths it still lists). A reader missing it shows no batch button. `blocks_light` is decided per finding, and a reader missing it treats the finding as blocking. `actionable` is too, and a reader missing it treats the finding as actionable. `verifications` and `checked` are optional to a reader, which treats them as empty, so an older daemon's report reads as nothing confirmed and nothing examined.

Snooze marks are written by `snoozes.apply` every time the report is written and removed before each write: a finding may have `snoozed`, `snoozed_until_utc` and `snooze_ids` (snoozed as a whole) or `snoozed_items` (a list of `{name, path, until_utc, id}`, items snoozed one by one). The report's `snoozes` lists every recorded snooze with its `state` — `active`, `expired`, `evidence_changed` or `no_finding` — and `snooze_error` says why `snoozes.json` could not be read, in which case nothing is snoozed. A reader missing any of these treats the report as having no snoozes.

A re-check that changed something stamps `rechecked_utc` and `rechecked_category`, and may have `recheck_clearances`: a list of `{category, basis, paths, measured_utc}`, with `unblocked_paths` when a checkout re-check lowered a finding's blocking without removing its repos and `refiled_records` (path to the fresh record in `git-repos.json`'s format) when a `git-repos` re-check measured a repo into another class, where `basis` is the `(inode, mtime_ns, size)` of the artifact the paths were cleared against. The window ignores all three; `publish` reads the last.
