# Open-sourcing: what other projects should get from this one

Every outstanding contribution to another project lives here: bug reports, patches, docs fixes, feature requests, and changes to recipes that would make downtimer's checks work with less effort. Other docs point here instead of repeating the text. When a build or a measurement finds something another project should fix, it goes in this file with its target, its evidence and its status, and nothing is filed, pushed or sent without the operator's go-ahead.

**Status words.** *Not started*: nothing written beyond this entry. *Drafted*: the text to send exists (here, or where the entry says). *Filed*: an issue or PR exists, linked. *Merged* or *declined*: the outcome, linked. Line numbers in another project's code are as of the date given and move; cite functions by name when filing.

**Published so far:** the pin-audit recipes, into `autopkg/arubdesu-recipes` on 2026-10-19 (`docs/common-downtime-tasks.md`, the pin-audit tasks). Merged into other recipe repositories:

- [rtrouton-recipes#266](https://github.com/autopkg/rtrouton-recipes/pull/266), 2026-11-05: `ChatGPT.install`
- [jc0b-recipes#32](https://github.com/autopkg/jc0b-recipes/pull/32), 2026-11-18: `glab.install` and `Pique.install`
- [nstrauss-recipes#142](https://github.com/autopkg/nstrauss-recipes/pull/142), 2026-11-24: an AWS Session Manager plugin `.install`
- [hjuutilainen-recipes#350](https://github.com/autopkg/hjuutilainen-recipes/pull/350), 2026-11-27: Kaleidoscope's v7 feed (D4)
- [smithjw-recipes#97](https://github.com/autopkg/smithjw-recipes/pull/97), 2026-12-06: `Zed`, `node` and `desktoppr` `.install` recipes
- [kevinmcox-recipes#33](https://github.com/autopkg/kevinmcox-recipes/pull/33), 2026-12-28: `Tart.install`

| # | Target | What | Kind | Status |
| --- | --- | --- | --- | --- |
| A1 | autopkg/autopkg | Trust verification bypasses `recipe_map.json` | bug | drafted (below) |
| A2 | autopkg/autopkg | `autopkg_results.plist` is world-readable and contains `GITHUB_TOKEN` | bug | not started |
| A3 | autopkg/autopkg wiki | `FAQ.md` recommends the `public_repo` scope for a read-only token | docs | not started |
| A4 | autopkg/autopkg | `Installer` decides on download state, not installed state | bug | not started |
| A5 | autopkg/autopkg | `DmgMounter` puts hdiutil's macOS 27 deprecation warning in its errors | feature | not started |
| A6 | autopkg/autopkg | Info providers give no publication date | feature | not started |
| A7 | autopkg/autopkg | `GitHubReleasesInfoProvider` prereleases and version-only use | bug | not started |
| B1 | macadmins/osquery-extension | Munki tables read the newest archived report during a run | patch | drafted (branch `munki_archive`) |
| B2 | macadmins/osquery-extension | SOFA cache file names are swapped | bug | not started |
| B3 | macadmins/osquery-extension | Read more tools' versions in the home-toolchain table | feature | not started |
| B4 | macadmins/osquery-extension | Go ports of the supply-chain tables | feature | in progress in `../osquery-extension` |
| C1 | arubdesu-recipes (ours) | The pin auditors' other defects | bug | not started |
| C2 | arubdesu-recipes (ours) | A processor for hook tools' upstream releases | feature | not started |
| C3 | arubdesu-recipes (ours) | `PreCommitPinAuditor` keeps `published_at` | feature | not started |
| C4 | arubdesu-recipes (ours) | The scanner processor | feature | not started |
| D1 | rtrouton, novaksam, kevinmcox | A version provider before the download in three `.download` recipes | PR | drafted |
| D2 | homebysix, jc0b, jaharmi | `version_script` for GitHubCLI, glab and ripgrep | PR | not started |
| D3 | homebysix-recipes | GitHubCLI defaults `ARCH` to amd64 | feature | not started |
| D4 | hjuutilainen-recipes | Kaleidoscope reads the old v3 Sparkle feed | PR | merged, #350 |
| D5 | jaharmi-recipes | Secretive has only a deprecated `.install` | PR | not started |
| D6 | kevinmcox-recipes | `Tart.download` asks `github_repo: cirruslabs/tart`, which works only through GitHub's redirect since the repo moved to `openai/tart` | PR | not started |
| D7 | autopkg/novaksam-recipes | `HandBrake/` and `Handbrake/` are two folders that differ only in case | PR | not started |
| D10 | homebysix-recipes | Recipes for the `xcodes` command-line tool | PR | drafted |
| D8 | smithjw-recipes | A `Mac_Admins_Python.install` recipe that works without Rosetta 2 | PR | filed, #99 |
| D9 | wegotoeleven, smithjw | `INCLUDE_PRERELEASES: "false"` turns prereleases on | PR | not started |
| E1 | `future` (PyPI) | Invalid escape sequences in 1.0.0's backports | bug | not started |

## A. autopkg/autopkg

### A1 · Trust verification bypasses the recipe map

**Status:** drafted 2026-12-18; found by T25. **Evidence:** in autopkg 3.0.0, `get_trust_info` loads each parent with `load_recipe(p_recipe_path, override_dirs=[], recipe_dirs=search_dirs)`. `load_recipe` derives its map scope from `_dirs_equal_prefs(recipe_dirs, override_dirs)`, and an explicit empty `override_dirs` never equals the configured override dirs, so `map_safe` is False and `find_recipe` skips `recipe_map.json` for every parent lookup, falling through to `find_recipe_by_identifier_on_disk`, which globs and parses recipes in `RECIPE_SEARCH_DIRS` order until the identifier matches. The same line is on `dev` (`Code/autopkg`, line 1656 on 2026-12-18), and nothing in autopkg/autopkg reported it then. Measured on this Mac (38 search dirs, about 11,900 recipes, every parent present in `recipe_map.json`): parents in the 6th search dir, 1.9s per `autopkg run --check`; the 32nd, 6.9s; the 35th and 37th, 11.7s, where cProfile puts 17.3s of 18.0s in `verify_parent_trust` with 34,805 calls to `get_identifier_from_recipe_file`. Checks running at once contend on the scan: the same two overrides take 27 to 80s each with 4 to 10 in parallel. T25's worker-count decision waits on this fix.

Draft title: `verify_parent_trust bypasses the recipe map, so trust checks scan every search dir on disk`

Draft body:

> In AutoPkg 3.0.0, `get_trust_info` loads each parent with `load_recipe(p_recipe_path, override_dirs=[], recipe_dirs=search_dirs)` (Code/autopkg, line 1656 on dev). `load_recipe` derives `_map_safe_scope` from `_dirs_equal_prefs(recipe_dirs, override_dirs)`, and an explicit empty `override_dirs` never equals the configured override dirs, so `map_safe` is False and `find_recipe` skips `recipe_map.json` for every parent lookup. It falls through to `find_recipe_by_identifier_on_disk`, which globs and parses recipes in `RECIPE_SEARCH_DIRS` order until the identifier matches.
>
> The cost scales with how late the parent's repo appears in RECIPE_SEARCH_DIRS. On a Mac with 38 search dirs and about 11,900 recipes, all parents present in recipe_map.json: parents in the 6th search dir, `autopkg run --check` takes 1.9s; in the 32nd, 6.9s; in the 35th and 37th, 11.7s, and cProfile shows 17.3s of 18.0s in verify_parent_trust, with 34,805 calls to get_identifier_from_recipe_file. Several checks run at once contend on that scan: the same two overrides take 27-80s each when 4-10 run in parallel.
>
> Expected: parent lookups during trust verification use the recipe map when the search dirs match the preferences, since skipping overrides should not change whether the map is safe for the search dirs. One option is passing `_map_safe_scope=_dirs_equal_prefs(search_dirs, None)` (or the equivalent search-dir-only comparison) from get_trust_info.

### A2 and A3 · The results cache's permissions, and the FAQ's scope advice

Moved from to-do T30, which now points here. One issue and one wiki edit; the wiki edit is the smaller and more valuable of the two.

- **Status:** not started — ordinary contributions, not urgent
- **Re-confirmed 2026-09-21 against v3.0.0RC5**, the newest tag, published that morning and installed here at 15:03:52 JST. Both halves are unchanged: `Code/autopkg` still writes the results plist with a bare `open(..., "wb")` into a directory made `0o755` and no `chmod` within twenty lines either side, at the two write sites; `plist_serializer` and the two `pprint.pprint(self.env)` calls are still the only three serialization points; and the wiki's `FAQ.md:81` still reads "you can set the scope (or permission) for your new token to `public_repo`". The file on this Mac is `-rw-r--r--`, 44,138 bytes, written 15:03:52, containing `GITHUB_TOKEN` twice. The same code is on `master`, so this is not an RC-only state.
- **Ships as:** Upstream: autopkg writes its results cache `0600`, and the FAQ stops recommending a write scope for a read-only job.
- **Where:** `autopkglib/__init__.py` and the wiki's `FAQ.md` — someone else's project, so both are proposals
- **Nobody did anything wrong here, and the framing matters.** This is a **normal bug report and a docs correction**, not a security disclosure. The local configuration was correct — arguably better than correct, since the token has no scopes where the project's own FAQ suggests `public_repo`. Nothing about this puts the autopkg project or its users' repositories at risk: the file is local, readable only by someone already on that computer, and contains whatever token that computer's operator chose. There is no remote exploit, no privilege escalation in autopkg, and nothing to embargo. A public issue or PR is the right channel.
- **The defect.** Every run serializes the recipe environment into `~/Library/AutoPkg/Cache/autopkg_results.plist`, `GITHUB_TOKEN` included, via a plain `open(..., "wb")` with no `chmod`, into a directory created `0o755`. The file lands `-rw-r--r--`. Confirmed on this Mac: the key is present, the mode is as described.
- **Why this one is different** from the other two upstream defects: those are misleading names, this one writes a credential at permissions the operator did not choose, on every run. Still a defect in the code rather than in anyone's setup.
- **Severity, measured rather than assumed.** The token on this Mac authenticates — it has not expired, and as a classic `ghp_` with no expiration header it will not — but `x-oauth-scopes` is **empty**. A zero-scope PAT reads already-public data and lifts the rate limit from 60 to 5,000 an hour; it cannot reach a private repo or write anything. The realistic worst case is a borrowed rate limit. It was first written up here as the defect to act on first, which inferred reach from the token's presence; the scope list is what actually decides that.
- **Why the token exists at all**, confirmed from the wiki rather than guessed: `FAQ.md` says a PAT is for "hitting GitHub's API rate limit, which can sometimes happen when executing automated searching", and `searchcmd.py:78` bears that out — `autopkg search` fetches the index from a *public* repo's contents API, and the token is only there for the rate limit. So a scopeless token is exactly right for this purpose.
- **The wiki actually recommends more scope than is needed.** `FAQ.md:81`: "If you're only planning to use the token for `autopkg search foo`, you can set the scope to `public_repo`". But `public_repo` is **read/write** on public repositories — it can push code and open issues. A leaked `public_repo` token is a write credential; a leaked scopeless one is a rate limit. Suggesting the FAQ drop that recommendation is a smaller, more valuable upstream contribution than the permissions fix.
- **Three candidate fixes, and only one addresses the real tension.** The tension is that a secret must stay out of persisted output while still being *diagnosable* at high verbosity:
  1. **`os.chmod(path, 0o600)` after the write.** Minimal, and there is precedent in the same codebase — `github/__init__.py` already chmods `~/.autopkg_gh_token` to `0o600` when it creates it. So autopkg protects this token in one place and not the other, which makes the inconsistency the whole argument. Fixes the file, does nothing for `-vvv` on a terminal or in a captured CI log.
  2. **Stop serializing the environment into the results.** Cleanest, but it is a behavior change for anything reading that plist, and the same data reaches `--report-plist`.
  3. **Redact by key name where the values are serialized**, which is the one that resolves the tension. `plist_serializer` and the two `pprint.pprint(self.env)` calls are the only sites — `autopkglib/__init__.py:2175`, `:1776` and `:1862` as of v3.0.0RC5, and the write itself is `Code/autopkg:2642` and `:2770`. Cite them by name rather than by line when filing: they have moved twice already. Replace values whose key matches `*_TOKEN`, `*_PASSWORD`, `*_SECRET`, `*_API_KEY` with a fingerprint — `ghp_...a1b2 (40 chars, from com.github.autopkg)`.
- **Why a fingerprint rather than a flat `[redacted]`.** Everything anyone actually debugs about a token is answerable without the value: *is one being found* (present), *which one won* (pref versus file, which autopkg resolves in that order), and *is it the one I think it is* (first four and last four characters, or a short digest). The secret itself is never the diagnostic. That gets `-vvv` its purpose back while making the value unloggable — and it fixes stdout, the results plist and `--report-plist` in one change, which none of the other options do.
- **Rotation is optional and separate**, given the empty scope list — a local cleanup, not part of the upstream work, and a judgment for the operator. What is not optional is the ordering if the token ever *does* have scopes: rotating before the write permissions are fixed just puts a fresh credential in the same world-readable file.

**`autopkg` persists `GITHUB_TOKEN` to a world-readable file.** Every run writes `~/Library/AutoPkg/Cache/autopkg_results.plist`, and the recipe environment goes in with the results — including `GITHUB_TOKEN` in plaintext. The write is a plain `open(current_run_results_plist, "wb")` with no `chmod`, into a cache directory created `0o755`, so the file lands `-rw-r--r--`: readable by every process running as any user on the computer, and by anything that can read the home directory. Confirmed on this Mac — the key is present and the mode is as described.

This is not cosmetic, unlike the SOFA cache names above, but the severity is a property of the token rather than of the bug — and it is a defect in autopkg's code, not in anyone's configuration. Nothing here is remotely exploitable and nothing about it endangers the autopkg project or other people's repositories: the file is local, readable by someone already on the computer, and contains whatever token that computer's operator configured. Checked on this Mac: the configured token authenticates (so it has not expired, and being a classic `ghp_` with no expiration header, it will not) — but `x-oauth-scopes` comes back **empty**. A zero-scope classic PAT reads public data that is already public and raises the rate limit from 60 to 5,000 requests an hour. It cannot read a private repo or write anything. That is precisely what autopkg wants a token for, so the realistic worst case here is somebody borrowing a rate limit.

The bug is still worth fixing, because the next operator's token may have scopes and the file is rewritten on every run at permissions nobody chose. The minimal fix upstream is `os.chmod(path, 0o600)` after the write, or `os.open` with `0o600` up front; the better fix is not serializing the environment into the results at all, since nothing downstream reads it. It is also why decision *Reading an upstream version out of autopkg without hanging or leaking* pins autopkg verbosity at `-vv` — `-vvv` would copy the same token into *our* log file too.

**How to assess one of these rather than assume.** Presence of a token says nothing about reach; the scope list is the severity. `curl -D - -H @headerfile https://api.github.com/user` returns `x-oauth-scopes` (empty means no scopes) and `github-authentication-token-expiration` (absent means no expiry was set). Use a `chmod 600` header file rather than `-H "Bearer $TOKEN"`, which puts the secret in `argv` where `ps` can read it.

**The fix worth proposing is redaction with a fingerprint, not suppression.** A secret must stay out of persisted output while remaining diagnosable, and those are only in conflict if you assume debugging needs the value. It does not: what anyone actually checks is whether a token was found, whether the preference or the file supplied it, and whether it is the expected one — all answerable from `ghp_...a1b2 (40 chars, from com.github.autopkg)`. Applied at autopkg's `plist_serializer` and its two `pprint(self.env)` calls, one change covers stdout, the results plist and `--report-plist`; a `chmod` covers only the file. Our own `-vv` pin in decision *Reading an upstream version out of autopkg without hanging or leaking* is the same idea reached from the other direction — we cannot fix their serializer, so we decline the verbosity level that reaches it.

### A4 · `Installer` decides on download state, not installed state

**Status:** not started. Moved from the README's former *Upstream issues worth filing*. T38 (`docs/design-blockage-and-todos.md`) describes the same `new_package_request` and `download_changed` behavior.

**`Installer` skips by download state, not installed state.** AutoPkg's `Installer` processor skips when `download_changed` is false, conflating "nothing new was downloaded" with "already installed". Those differ: a pkg that is cached but *not installed* — a warmed cache, a previous failed install, or anyone who ran `--check` first — silently installs nothing while the run reports success. The fix is not to remove the skip, which exists so a scheduled `.install` does not reinstall hourly; it is to skip by **installed state** via `pkgutil --pkg-info` version comparison, the way munki's installcheck has worked for years, with a `force_install` input as the escape hatch. Downtimer's own `--check` is enough to trigger it: the check warms the cache, and `Go.install` then installs nothing.

There is an undocumented escape hatch in the meantime: `-k new_package_request=True`. `Installer` checks that key *before* `download_changed`, and nothing in a download-only chain sets it, so a `-k` value survives. It works, but it depends on branch order inside the processor and should not be relied on.

### A5 · `DmgMounter` and hdiutil's deprecation

**Status:** not started. `hdiutil` prints a macOS 27 deprecation warning, and `DmgMounter` puts it inside its error text, so a mount failure reads as a deprecation (`daemon/checks_autopkg.py` and `daemon/mounted_dmg.py` comments; decision *A disk image is mounted to read its version only when the operator turns it on*). The cause is `DmgMounter.dmg_has_sla()`, which treats any text on stderr as an error, so the warning is logged as `hdiutil imageinfo error` on runs that succeed. The fix is to test the exit status, as `mount()` and `unmount()` do, and it is a small PR of its own. A move to `diskutil image info` is not a replacement, because it stops at a prompt on an image with a license agreement. autopkg/autopkg#1063 (open) is a different failure, resolved for its reporter by AutoPkg 3.0.0, and #1069 (open PR) is *Unmount with diskutil eject*.

### A6 · Info providers give no publication date

**Status:** not started; found by T13. `GitHubReleasesInfoProvider` outputs `asset_created_at`, not the release's `published_at`, and `SparkleUpdateInfoProvider` outputs no date although the appcast has `pubDate`. A cooldown counted from the vendor's release date would need both; downtimer counts from its own first sighting instead (decision *A release's cooldown counts from when downtimer first saw it*), so this is a nice-to-have.

### A7 · `GitHubReleasesInfoProvider` prereleases and version-only use

**Status:** not started; found by T35. It skips releases with no assets and cannot answer version-only, and it filters prereleases on the API's `prerelease` field alone, so `isort 9.0.0b5` reads as the newest stable release. autopkg/autopkg#1076 (open) covers the no-asset fallback; the prerelease-by-version half is new.

## B. macadmins/osquery-extension

### B1 · Munki tables read the newest archived report during a run

**Status:** drafted 2026-12-18 on branch `munki_archive` in `~/Documents/GitHub/osquery-extension` (worktree `.claude/worktrees/munki_archive`): `tables/munki/munki.go`, `munki_test.go`, a new `tables/munki/README.md`, and the root README rows; `go test -race ./tables/munki/` passes, `bazel test` not run (it fetches the Go SDK list from go.dev). Found by T32. Their CONTRIBUTING.md asks for an issue before a behavior-change PR. Munki moves `ManagedInstallReport.plist` into `Archives/` at the start of every run and writes the replacement when the run ends (`archiveReport()` in munki's `reports.swift`), so `munki_info` and `munki_installs` return no rows for the length of every run. The patch reads the newest archive by modification time when the live report is absent, ignores an archive older than 7 days, keeps a broken live report an error, and adds a `report_path` column.

Draft PR title: `munki: read the newest archived report while a Munki run is in progress`

Draft PR body:

> Munki moves `/Library/Managed Installs/ManagedInstallReport.plist` into `/Library/Managed Installs/Archives/` at the start of every run and writes the replacement only when the run ends (`archiveReport()` in `code/cli/munki/shared/reports.swift`). For the length of every run, `munki_info` and `munki_installs` return no rows, so a scheduled query that lands during a run shows the Mac as having no Munki.
>
> This change reads the newest archived report when the live report is absent:
>
> - The live report is read when it exists. A live report that exists but cannot be opened or decoded is still an error, as before. An archive does not replace it.
> - When the live report is absent, or a run moves it between the existence check and the open, the archived `ManagedInstallReport-*.plist` with the most recent modification time is read. The modification time is used rather than the file name's timestamp because the move keeps the modification time of the run that wrote the report. Munki sorts its archive the same way when it prunes it to 100 files.
> - An archive modified more than 7 days ago is not used. The tables then return no rows, as they do today.
> - Both tables get a new `report_path` column with the path of the report that answered, so a query can tell a live read from an archived one. Existing queries that name their columns are unaffected. `SELECT *` gets one more column.
>
> `tables/munki/README.md` documents the order the report is chosen in, and the root README rows link to it.
>
> Testing:
> - `go test -race ./tables/munki/` on macOS (arm64). New tests cover: live report present (it wins over a newer archive), live report absent with several archives (newest by modification time wins, names that do not match Munki's naming are ignored), archive older than 7 days, neither live nor archive, an undecodable newest archive, and the live report moving during the read.
> - The test helper now also points the archive directory at a temporary directory, so the tests never read the real `/Library/Managed Installs` on the Mac that runs them.
> - I have not run `bazel test` for this change.
>
> Platforms: macOS only, as before. On Windows and Linux the paths do not exist, and the tables return no rows.

### B2 · The SOFA cache's file names are swapped

Moved from to-do T29, which now points here.

- **Status:** not started
- **Ships as:** Upstream: the SOFA cache's two files are named for what they actually contain.
- **Where:** `~/Documents/GitHub/osquery-extension/tables/sofa/client.go` — not ours

- **Trigger:** the SOFA cache on disk has its two files' contents transposed relative to their names.
- **How it was found:** reading `~/Documents/GitHub/osquery-extension/tables/sofa/client.go`.
- **The defect.** `setCachePaths()` assigns the names the wrong way round: `etagFile` is given `macos_data_feed.json.json` and `cacheFile` is given `macos_data_feed_etag.txt`. On disk that means a 34-byte `.json.json` containing an ETag and a 283KB `_etag.txt` containing the feed.
- **It is cosmetic, and that is not a reason to skip it.** `cachePath` and `etagPath` are byte-identical functions, so both files land in the same directory and the logic is entirely self-consistent — nothing is broken. What it costs is the next person's debugging time: the filenames actively mislead anyone inspecting the cache, which is exactly how I first read the mechanism wrong. The doubled `.json.json` is a second small blemish in the same two lines.
- **Suggested fix:** swap the two string literals and drop the duplicated extension. Two lines, no behavior change. Worth also asking whether `cachePath` and `etagPath` should remain separate functions at all, since they are currently identical.

Worth saying what the same file gets *right*, since it is the reference implementation our own fetch follows: the client fetches the remote ETag on every call and re-downloads the body only when it differs, which is exactly the caching SOFA asks its consumers to build. Ours does too — see decision *Conditional fetching: three tiers, and a cache that cannot lie by omission*.

### B3 · Read more tools' versions in the home-toolchain table

**Status:** not started. Moved from `docs/coverage-gaps.md`, which now points here.

`sec_home_toolchain_binaries` reads Go build info and nothing else, so it reports a version for the same 7. Three additions would take it to roughly 50 on this Mac, and none of them executes the binary:

1. **The pkg receipt — and osquery core already has it.** `package_receipts` ships in core with `package_id, version, location, install_time, installer_name, path`, alongside `package_bom` and `package_install_history`. Nothing needs writing: a join against `package_receipts` on the resolved path is the whole feature. The extension should reach for the core table rather than growing its own reader.
2. **The enclosing `.app`'s `Info.plist`**, outermost bundle wins. Pure file read, no spawn.
3. **A version token in the path or symlink target.** Pure string work, and the only thing that answers for hand-pinned and version-managed layouts.

Two notes for whoever ports it. The extension's Mach-O magic filter is why `aws`, `autopkg`, `gem` and `claude` are invisible — a receipt reader would answer for all four *and* does not need the file to be Mach-O at all, so the filter and the version reader want different checks. And the directory list is hardcoded to six paths; this Mac's path has eight more, including the 19 GPG binaries and 10 munki binaries.

Where Go cannot read a version, Swift or pyobjc can: `CFBundleCopyInfoDictionaryForURL` for a bundle version, and the `PackageKit` private framework for receipts, though reading the plists directly avoids that entirely.

### B4 · Go ports of the supply-chain tables

**Status:** in progress as worktrees in `~/Documents/GitHub/osquery-extension` (ruby, conda, python project, rust, js, java, nix packages, build wrappers, home toolchain binaries). `mcp_servers`, `go_modules` and `terraform_providers` are upstream; npm, pnpm, yarn, bun, PyPI and the runtime tables are not (`docs/roadmap.md`). Downtimer keeps its Python tables until an equivalent ships upstream (decision *The Python and Go extensions stay redundant, deliberately*). The macadmins extension has no Santa table (`osquery-extensions/README.md`); nothing is framed for it yet.

## C. arubdesu-recipes (the operator's own repo)

### C1 · The pin auditors' other defects

Moved from to-do T37, which now points here.

- **Status:** not started; found while making the reports atomic, and none is urgent
- **Ships as:** An auditor run by hand exits with its own code, and every processor there writes its report whole.
- **Where:** `SharedProcessors/` in `~/Documents/GitHub/arubdesu-recipes`

- **The auditors' own exit codes never fire when run directly** (reproduced offline). `autopkglib`'s `execute_shell` catches `ProcessorError` itself and exits 10, so the `__main__` block that maps messages to `EXIT_REPORT_UNWRITABLE` and the rest is unreachable. Both auditors are built the same way.
- **`SantaRuleGenerator.write_report` writes in place** with `open(expanded, "w")`, the defect the two auditors had, and the third processor where the copied `publish_report` belongs.
- **A writer killed between `open` and `os.replace` leaves `<report>.tmp.<pid>` behind.** No reader opens that name, so it is clutter rather than a wrong answer; downtimer's `artifacts.sweep_abandoned` is the model if it ever matters.

### C2 · A processor for hook tools' upstream releases

**Status:** not started; the half of T35 not built. A sibling of `PreCommitPinAuditor` that reports each `language: system` hook tool's upstream release with `published_at`, reusing `GitHubLatestStableProvider` (five `PreCommit/*.version.recipe` files already use it). The spec, `SharedProcessors/PROPOSAL.md`, is missing from the checkout and its worktrees, so it has to be written again. Until it exists the daemon compares hook tools only against the CLI upstream figures light 3 already remembers (decision *A hook tool is looked for where its commit would find it, and read without running it*).

### C3 · `PreCommitPinAuditor` keeps `published_at`

**Status:** not started; found by T13. 0 of 109 pre-commit pins have a date: the auditor fetches `/releases` and drops `published_at`. `TerraformLockAuditor` keeps no date either, and whether the Terraform registry gives one is unchecked.

### C4 · The scanner processor

**Status:** not started; part of T13 (`daemon/scanner_report.py` reads its report). The operator's to build; the target repo is not decided.

## D. Recipe maintainers

### D1 · A version provider before the download

**Status:** drafted, in `diagnostic/upstream-dmg-versions/`, which is not in version control. Each draft adds a version provider before `URLDownloader`, so `--check` states a version without mounting anything: Apparency and Suspicious Package read the version file each app's own update check uses, and ChatGPT reads its Sparkle appcast. The request is not a step that opens the image before `EndOfCheckPhase`. Of 370 local recipes that read the version from the file, 353 do it after that point, which keeps a check cheap. Today only a disk-image mount finds these versions: Apparency 3.5 (1105) against 3.3, ChatGPT 26.1201.41126 against 26.1123.92249 (rtrouton-recipes), Suspicious Package 4.8 (1457) against 4.7 (parents in rustymyers- and novaksam-recipes).

### D2 · `version_script` for GitHubCLI, glab and ripgrep

**Status:** not started, "a small PR each" (decision *CLI-tool versions: build info first, `version_script` second, never blind execution*, task *Notice a stale CLI tool on `$PATH`*). Homes: homebysix (GitHubCLI), jc0b (glab), jaharmi (ripgrep). `.install` recipes for jq and vault are not needed, and `glab.install` exists since jc0b-recipes#32 (decision *CLI tools go through `.download`, not `.install`*).

### D3 · GitHubCLI defaults `ARCH` to amd64

**Status:** not started. homebysix's GitHubCLI recipe downloads `gh_*_macOS_amd64.zip` unless an override sets `ARCH`, so an override used as created replaces a native binary with one that needs Rosetta. Downtimer works around it with a note on the finding (`daemon/resolutions.py`, the CLI-tools note); the upstream ask is choosing the architecture from the Mac.

### D4 · Kaleidoscope reads the old v3 Sparkle feed

**Status:** merged 2026-11-27, [hjuutilainen-recipes#350](https://github.com/autopkg/hjuutilainen-recipes/pull/350). Before it, Kaleidoscope 7.1 declares `https://updates.kaleidoscope.app/v7/prod/appcast`, which offers 7.1.1 (11287); the parent `io.github.hjuutilainen.download.Kaleidoscope` sets `SPARKLE_FEED_URL` to the v3 feed, whose newest is 7.1 (decision *A recipe-judged app is also asked its own update feed, and a newer release there blocks*; `daemon/recipe_feeds.py`).

### D5 · Secretive has only a deprecated `.install`

**Status:** not started. jaharmi's Secretive `.install` is deprecated and redirects to a repo that ships `download`, `munki` and `pkg` only, so the contribution is an `.install` child of the surviving download (decision *A deprecated recipe is not a reachable one*). The org index also lists `com.github.jaharmi.install.Secretive` without the `download.Secretive` it parents onto, an index gap rather than an issue.

### D7 · novaksam-recipes tracks `HandBrake/` beside `Handbrake/`

**Status:** not started. `Handbrake/` contains `HandBrake.png` and the deprecated `Handbrake.jss.recipe` (since 2015). `HandBrake/` contains only `Handbrake.jamf.recipe`, added in f2bd5bc on 2022-10-25. A case-insensitive APFS volume, the macOS default, stores both as one folder, so a clone there has files git can match only with `core.ignorecase=true`, and any tool that reads the checkout case-exactly sees them as untracked. Downtimer did until it learned to count such case twins apart (the 2026-12-28 amendment to [*Submodule history is removed only after every submodule was read and contains nothing, and what each contains is named*](decisions.md#175-submodule-history-is-removed-only-after-every-submodule-was-read-and-contains-nothing-and-what-each-contains-is-named)). On a case-sensitive checkout the Jamf recipe's `SELF_SERVICE_ICON` (`%NAME%.png`) has no icon beside it, which is probably a second effect, not checked. The PR is one `git mv HandBrake/Handbrake.jamf.recipe Handbrake/`.

### D8 · A `Mac_Admins_Python.install` recipe that works without Rosetta 2

**Status:** filed, [smithjw-recipes#99](https://github.com/autopkg/smithjw-recipes/pull/99). MacAdmins Python's pkg names no `hostArchitectures` ([macadmins/python#85](https://github.com/macadmins/python/issues/85), fix in [#98](https://github.com/macadmins/python/pull/98), open), so macOS 26 refuses it without Rosetta 2, and an `.install` recipe with only `Installer` installs nothing and exits 0. The recipe unpacks the pkg after its signature is verified and installs the one component inside ([record](vm-tests/2026-12-29-setup-without-rosetta.md)).

### D9 · `INCLUDE_PRERELEASES: "false"` turns prereleases on

**Status:** not started. `GitHubReleasesInfoProvider` includes prereleases for any value that is not empty, so the string `"false"` turns them on. VirtualBuddy, Tart and YubicoAuthenticator in wegotoeleven-recipes and Bruno in smithjw-recipes set it that way (read 2026-12-29). The PR sets an empty string in each. Downtimer's own checks already pass an empty value.

### D10 · Recipes for the `xcodes` command-line tool

**Status:** drafted. homebysix-recipes has a recipe for Xcodes.app and none for `xcodes`. The download, pkg and install recipes were tested with 2.2.1 on 2026-12-21, and the munki one was not. They are uncommitted in the maintainer's checkout. Once they land, the tool stops being *not compared*.

**Recurring, not an item:** an `.install` recipe made with Recipe Robot and sent as a PR is the workflow in task *Create missing `.install` overrides* and decision *The window audits; recipe authoring is handed to Recipe Robot*.

## E. Other projects

### E1 · `future`'s invalid escape sequences

**Status:** not started. `future` 1.0.0's backports contain invalid escape sequences that Python 3.14 warns about on every build (18 lines); `build.sh` suppresses `SyntaxWarning` for the vendor tree only. A PR upstream would let that suppression go, if the package is still maintained.
