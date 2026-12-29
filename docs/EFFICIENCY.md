# Efficiency: what each dependency costs, and what it uniquely buys

Every dependency taken on is weight, and every capability *not* leveraged is weight too — the code written to work around an API we already have installed. This document weighs both, per capability, with measured numbers rather than architectural taste. It is a companion to `decisions.md`: the *How it is built* section there records what was chosen given the current dependencies, and this is where you check whether those dependencies still earn their place.

The test applied throughout is deliberately narrow: **is the alternative faster while being equivalently correct?** Faster but weaker is not a win, and neither is equivalent but slower. Where an alternative is faster *and* loses something real, that loss is named rather than discounted.

## What we depend on today

```mermaid
flowchart TB
  subgraph app["Menubar app · Swift · 2,416 lines"]
    UI["NSStatusItem, menus,<br/>resolution window"]
  end
  subgraph daemon["Daemon · Python · 9,965 lines"]
    L1["Light 1 · apple"]
    L2["Light 2 · git"]
    L3["Light 3 · thirdparty"]
  end
  subgraph deps["External dependencies"]
    PY["managed_python3<br/>pinned by signature · decision 66"]
    OSQ["osqueryi + macadmins extension<br/>~3.2s per session"]
    APK["autopkg 3.0.0<br/>~7.5s per --check, map-safe"]
    GIT["git<br/>~5 spawns per repo"]
    SU["softwareupdate<br/>~4.2s"]
    CURL["curl<br/>conditional GET; JetBrains release feed"]
    MUNKI["munki state on disk<br/>report, catalog, usage db"]
  end

  UI -->|"reads status.json"| daemon
  L1 --> OSQ
  L1 --> SU
  L1 --> CURL
  L2 --> GIT
  L3 --> OSQ
  L3 --> APK
  L3 --> MUNKI
  L3 --> CURL
  daemon --> PY

  classDef heavy stroke:#d03b3b,stroke-width:2px
  classDef light stroke:#1baf7a,stroke-width:2px
  class OSQ,APK heavy
  class CURL,MUNKI light
```

The two red nodes are where essentially all the wall-clock time lives. Everything else is either milliseconds or a single unavoidable network call.

## The alternatives, per capability

```mermaid
flowchart LR
  subgraph now["What we do now"]
    A1["osquery plist table<br/>→ ManagedInstallReport<br/>(extension's munki_installs<br/>gives no install paths)"]
    A2["osquery ATC table<br/>→ munki usage sqlite"]
    A3["osquery apps + file join<br/>→ /Applications inventory"]
    A4["osquery processes<br/>→ is this app running"]
    A5["osquery sofa_* tables<br/>via macadmins extension"]
    A6["mdls subprocess per app<br/>→ last-used, adam id"]
    A7["codesign subprocess<br/>→ signing authority"]
  end
  subgraph alt["Equivalent without osquery"]
    B1["plistlib · stdlib<br/>1.5ms measured"]
    B2["sqlite3 · stdlib<br/>2.8ms measured"]
    B3["os.walk + plistlib + os.stat<br/>st_flags gives BSD flags"]
    B4["NSWorkspace.runningApplications<br/>pyobjc · or one ps call"]
    B5["the SOFA feed we already<br/>download by curl · 280K on disk"]
    B6["NSMetadataQuery once<br/>pyobjc"]
    B7["SecStaticCode + SecCode<br/>CopySigningInformation · pyobjc"]
  end

  A1 --> B1
  A2 --> B2
  A3 --> B3
  A4 --> B4
  A5 --> B5
  A6 --> B6
  A7 --> B7

  classDef stdlib stroke:#1baf7a,stroke-width:2px
  classDef objc stroke:#2a78d6,stroke-width:2px
  class B1,B2,B3 stdlib
  class B4,B6,B7 objc
```

Green needs nothing but the standard library. Blue needs pyobjc, which is where the availability argument below bites.

## osquery: where it wins and where it does not

**The case for it is real and worth stating first.** It is C rather than an interpreter, it is already deployed on the fleet, it gives one uniform query interface over data that otherwise needs four different readers, and — the argument that actually decides several rows below — it does not need `managed_python3` or pyobjc to be present. A tool that must keep working when the managed interpreter is missing cannot lean on pyobjc for anything load-bearing.

That argument is strongest for anything needing an Objective-C API and weakest for anything the standard library already reads, because `plistlib`, `sqlite3`, `os.walk` and `os.stat` are present in **any** Python 3, including `/usr/bin/python3`. For those, "osquery works when pyobjc doesn't" is not a differentiator.

| Capability | Now | Alternative | Cost now | Cost then | Equivalently correct? |
| --- | --- | --- | --- | --- | --- |
| ManagedInstallReport | `plist` table | `plistlib`, **or** the extension's own `munki_installs` | session share of 3.2s | **1.5ms** measured | Partly — see below |
| munki usage db | ATC table | `sqlite3` | session share | **2.8ms** measured, 134 rows | Yes — ATC is a SQLite file read either way |
| Apps *outside* `app_dirs` | `apps` + `file` join | nothing comparable | 0.88s, 442 rows | — | Yes, and it is the right tool: the system-wide view is the whole point |
| Apps *inside* `app_dirs` | filesystem walk | `apps` table | **0.006s**, 47 bundles | 0.88s and misses two | **No** — see below |
| Is an app running | `processes` | `NSWorkspace` or one `ps` | session share | ~ms | Yes, but this is the one row where pyobjc-or-subprocess is the only path |
| SOFA release / CVE data | `sofa_*` extension tables | the feed already on disk | session + extension | feed is already downloaded | **Unverified.** Semantics need checking before anyone acts on it |
| Last-used date, adam id | `mdls` subprocess **per app** | one `NSMetadataQuery` | 47 spawns for 47 apps | one query | Yes, and it is the same Spotlight metadata |
| Signing authority | `codesign` subprocess | `SecStaticCode…` | one spawn per app | in-process | Yes; decision 39's semantics are unchanged |

**The `apps` table is the wrong tool for in-scope discovery, and the measurement is lopsided.** The intuition says a C table beats a Python walk. Measured here it loses on both axes: the walk finds 47 bundles in **0.006s** where `apps` takes **0.88s** to return 442 rows, because it enumerates the whole system and parses every `Info.plist` while the walk globs two directories — and that 0.88s includes the `osqueryi` spawn. Roughly 150 times slower for a superset nobody asked for.

Correctness decides it independently of speed. `apps` misses two of the 47:

- **Symlinked system apps.** It reports Feedback Assistant at `/System/Library/CoreServices/Applications/Feedback Assistant.app`, its real path, not at the `/Applications/Utilities` symlink somebody actually sees. It enumerates real paths and does not follow symlinks; the walk does.
- **iPad apps on Apple Silicon.** `Nihongo` yields no row at all.

It also cannot honor `AutopkgAppDirs` or `AutopkgAppScanMaxDepth`, since its search paths are compiled in.

So the split already in place is the right one, and now has a number behind it rather than an assumption: a glob for the set being audited, and the `apps` table for *what else is out there* — where the system-wide enumeration is exactly the point, and 0.88s once per pass is a fair price for a question nothing else can answer.

**The extension already ships purpose-built munki tables, and adopting them would be a regression.** `munki_info` and `munki_installs` come from the same macadmins extension the daemon already loads — not from osquery core, which has no munki tables at all. `munki_installs` returns exactly the 28 rows `munki_managed.py` finds, with `display_name`, `installed` and `installed_version` for free, and it includes a munki-7 fixture so it tracks the Swift rewrite's format. `munki_info` reports the client version and whether the last run succeeded, which nothing here currently knows.

Against that, two facts settle it. First, `MunkiInstallsGenerate` reads **only** `/Library/Managed Installs/ManagedInstallReport.plist` and never touches the catalog, so it cannot supply an install *path* — and the path is the load-bearing part, the only thing that ties the item `FalconSensor` to `/Applications/Falcon.app`. Second, reading only the live report is precisely the bug decision 9 documents: munki renames that file away on every run, and a pass landing in the window would report every IT-managed app as autopkg's problem. The archive fallback exists because of it.

So the honest position is that the table would replace the cheaper half of the work and quietly undo the correctness fix. The parts worth having were taken as data rather than as tables: both tables are generated from keys of the same report (`ManagedInstallVersion`, `StartTime`, `EndTime`, `Errors`, `ManagedInstalls[].display_name`, in the extension's `tables/munki/munki.go`), so `munki_managed.read_report_status` reads those keys with `plistlib` from whichever report the exemption chose, the archive included, for 1.6 ms. The display names change one exemption here, and only for a standard user, who cannot read the catalog: Managed Software Center. The archive fallback is also a candidate upstream contribution — the extension has the same race, and it is a small patch there.

**The uncomfortable one is the SOFA row.** Light 1 queries `sofa_security_release_info` and `sofa_unpatched_cves` through the macadmins extension *and* separately downloads the 280K SOFA feed by curl for the XProtect comparison. The extension's tables are derived from that same feed. We are paying for an extension to parse a document we already have on disk. This is a candidate, not a conclusion: the tables encode build-to-train mapping and CVE de-duplication that would have to be reproduced exactly, and reproducing it *approximately* would be worse than the current cost. It needs verification before it becomes work.

**What dropping osquery would actually save**, if every row above were resolved: the 3.2s session spawn per light that opens one, and a hard dependency on both `osqueryi` and the macadmins extension being installed and healthy — a dependency that can fail and take a light with it. What it would cost: the uniform interface, and a native-code reader on a Mac where the managed interpreter is absent.

**The honest verdict is per row, not per dependency.** Three of the seven need nothing but the standard library and are pure overhead as they stand. The rest are a real trade.

## autopkg: not inefficient, but easy to use inefficiently

Measured on this Mac:

| | Time |
| --- | --- |
| `autopkg version` (interpreter + startup) | 0.25s |
| One `--check`, map-safe | 7.5s |
| One `--check`, map **unsafe** | 19.9s |
| Six `--check` runs, concurrent, map-safe | 9.6s |
| Six recipes in **one** invocation | 19.3s |

Three things follow, and only the first was obvious.

**Startup is not the cost.** At 0.25s, amortizing it is pointless — which is why batching six recipes into one invocation measured *worse* than six concurrent invocations. autopkg runs them serially, so the per-recipe network wait dominates and batching serializes what concurrency overlaps. It also collapses per-recipe attribution in the report. Rejected on measurement.

**The recipe map is a cliff, not a slope.** `_dirs_equal_prefs` in the `autopkg` binary consults the O(1) recipe map only when the caller's override dirs match the preference baseline in normalized order. Miss it and every lookup — including each parent in the chain — becomes an on-disk scan of every override dir and every configured repo. Passing this Mac's two configured override dirs instead of the one that contained the targets cost **12.4s per invocation, six times per pass**. Fixed by naming only the directory that contains each target; see `override_dirs_for`.

**What is left is genuinely autopkg's, and it is network latency.** After the fix, light 3's recipe stage is 9.3s and one vendor's server accounts for most of it. There is nothing to optimize there that is not "ask fewer times", which is what the convergence windows in decision 36 are for.

**The structural question that remains.** We treat `autopkg run --check` as the only way to answer "is there a newer version", which drags in recipes, overrides, trust info and a 3.5MB recipe map to perform what is frequently an HTTP conditional GET. That is not pure waste — recipes encode URL-discovery logic we do not want to reimplement, and some genuinely need a processor to run to resolve a URL. But we have never separated those from the ones whose override hands us a static `pkg_url` string, where a conditional GET would answer the same question in milliseconds. Recorded as a threshold below rather than as work.

## Two implementations of the same tables, measured against each other

`osquery-extensions/` contains Python tables for Terraform provider pins and home toolchains, and a Go implementation of the same two tables, not yet upstream, covers the same ground. Decision *The Python and Go extensions stay redundant, deliberately* keeps both, and the reasoning there is about coupling rather than speed. This is the speed half.

Measured on this Mac, 13 lock files under a `~/Documents` that is 13,643 directories after pruning:

| | Rows | Cost |
| --- | --- | --- |
| `osqueryi` baseline — process start, extension load, `SELECT 1` | — | **0.65s** |
| Go Terraform provider table, unconstrained | 44 | 1.00s wall, so **~0.35s** for the table |
| Go Terraform provider table, `WHERE user =` | 44 | 0.81s wall, so **~0.16s** |
| Python `terraform_providers.generate()` | 44 | **~0.41s** (478 / 404 / 407ms) |
| Go pre-commit hook binary table | 20 | 0.83s wall, so **~0.18s** |

The Go figures subtract the baseline and the Python figure excludes Thrift, so both sides are walk-and-parse only.

**There is no performance case for retiring either one.** 0.35s against 0.41s is a wash, and two independently written parsers returning the same 44 rows is the more useful result — it is the strongest evidence available that the regex-over-HCL approach both of them take is not quietly dropping a provider block.

Three things the measurement corrected. The Go table prunes a *superset* of the Python one except for `.terraform`, which sounds material and is 5 directories and 41 children here. The absence of a result cache and a Spotlight fast path in the Go table reads as a hazard on a large `~/Documents`, and at 13,643 directories it costs 0.35s. And the constraint pushdown behaves as documented: `user` prunes the walk and halves the cost, while `source_path` and `project_path` filter afterwards and save only the parse.

**What decides it is capability, not cost.** Neither side can say a pin is *stale* — both are inventory, and the Go implementation has no HTTP client anywhere in it. Staleness comes only from the AutoPkg audit recipes in arubdesu-recipes, which read lock files and pre-commit configs directly, depend on no osquery table, and reach the registry and the GitHub API. Against that, the Go pre-commit hook binary table has `rule_type` and `rule_identifier` for staging Santa rules, which nothing on the Python side has, and that is a real capability difference rather than a faster way to do the same thing.

**The `osqueryi` baseline is the number worth keeping.** 0.65s for process start plus one small extension, against the 3.2s a session with the macadmins extension costs. The spawn dominates either way, which is the same conclusion the three stdlib rows above reach from the other direction: what to avoid is opening a session, not what to ask once one is open.

## The reflog patch comparison streams and is kept

**The Git light's daemon peaked at 2.2 GB, from one checkout's reflog patch comparison.** `checks_git.patches_a_remote_has` read two `git log -p` outputs into Python as `str`, joined them and encoded the result again as stdin for `git patch-id --stable`. On `osquery-extension`, 2,970 reflog-only commits are 188 MB of patch text and the newest 1,000 remote commits 17 MB more. One character above U+FFFF in the text makes CPython store the whole decoded string at 4 bytes a character, so 188 MB became 752 MB, and the join and the encoding copied it again. Every Git run from 2026-12-19 to 2026-12-26 peaked between 1.4 and 2.6 GB in `footprint.json`. The linked worktrees made it worse: each of the checkout's 22 asks the same `--reflog` question, and each ran the comparison again.

**Now each `log -p` is piped into its own `patch-id` (`dtcommon.run_piped`), and the answer is kept in `reflog-patch-matches.json`** under a SHA-256 of the commits, the remote-tracking tips and `PATCH_COMPARISON_LIMIT`. The control flow is in *`local_work` is what deleting the checkout would lose, worst first* in [app.md](app.md#granular-re-scan). Measured on 2026-12-26 under `/usr/bin/time -l` on this Mac, calling `reflog_only_commits` on `~/Documents/GitHub/osquery-extension` alone under `managed_python3` with `PYTHONPATH=daemon` and `/usr/bin/git`, the cache in a `mktemp` folder, three old runs and two of each new one:

| Code | Wall time | Max RSS (Python and its largest child) | Peak footprint (Python alone) | Answer |
| --- | --- | --- | --- | --- |
| Old, held as `str` | 3.79 to 4.00 s | 2,354,020,352 to 2,365,964,288 bytes | 2,178,353,552 to 2,188,577,192 bytes | 2,970 commits, 131 tips |
| New, cold (no kept answer) | 2.67 to 2.89 s | 208,191,488 to 243,679,232 bytes | 37,487,264 to 48,169,656 bytes | the same |
| New, warm (answer kept) | 0.34 to 0.36 s | 52,559,872 to 52,822,016 bytes | 34,636,472 to 34,898,616 bytes | the same |

The cold run's max RSS is now `git log -p`'s own, which `wait4` reports for the reaped child, and Python's footprint is 1 to 2% of what it was. The warm run runs 3 git calls in place of 8 processes. The kept answer for that checkout is 96 KB. **Not measured:** a whole Git light run with the change, so the walk's figure, 29.4 s for this checkout among 6 workers, and the light's peak are expected to fall and are not yet read from `footprint.json`. The fall of the other threads' stalls when no multi-hundred-megabyte decode holds the GIL is inferred.

## What is not measured

Duration is instrumented throughout — `log_stage` times every stage and `tools/instrumentation_map.py` inventories the coverage. **Memory is not.** Nothing records RSS, so every figure in this document is wall clock, and a change that halved a stage's time while tripling its footprint would look like an improvement here. That matters most for the osquery session and the vendored interpreter payload, which are the two largest resident things the daemon brings into being.

## Swift versus Python

2,416 lines of Swift against 9,965 of Python. The daemon runs `autopkg` as a program and imports none of its code, so AutoPkg does not decide its language, and T67 reopens the split. The osquery extensions are Python, and Rust, Go and Swift can serve tables too ([native-code.md](native-code.md#answers)). Moving daemon logic to Swift would produce a second implementation of the same rules that must still run under launchd without the app present.

Where Swift would genuinely win is code that reads **local macOS state** through a translator — the same rows the table above marks blue. That is a pyobjc-versus-Swift question, not a Python-versus-Swift one, and pyobjc wins it on cost: it is already imported for CFPreferences, it needs no second build product, and it keeps one implementation. The measured detail behind the earlier line-count analysis is in `decisions.md` under *Where the Swift/Python line should fall*.

## Test and iteration time

Measured 2026-10-22 on this Mac while two other changes were in progress beside it (load average 3 to 4), so the figures compare with each other, not with an idle Mac. Each module ran alone: `PYTHONPATH=daemon:tests /usr/local/bin/managed_python3 -m unittest <module>`.

| Module | Before | Real git | Plus templates |
| --- | --- | --- | --- |
| `test_recheck_guarantee` | 33.6s | 22.9s | 18.6s |
| `test_project_upstream` | 39.7s | 25.8s | 22.3s |
| `test_upstream_state` | 43.0s | 26.2s | 20.9s |
| `test_recheck_concurrency` | 5.8s | 4.1s | 3.3s |
| **Total** | **122.1s** | **79.0s** | **65.1s** |

`test_recheck_guarantee` gained five unused-apps tests between the second and third columns, so its last figure is for 27 tests, not 22.

The whole contract, `./run-tests.sh`, went from 153s to 92s. Each interpreter's suite, the two running side by side, went from about 144s to 80s: 80.4s under 3.9.6 and 80.3s under 3.14.5, for 1,203 tests against 1,152 before, the difference being other work that landed the same day.

**The suite is bound by starting git.** One full run with `subprocess.Popen` counted per module and program: 2,708 direct `git` spawns, 2,706 of them in those four modules, which took 134 of the suite's 141s. Every other module together started 40 processes. Both levers are in the fixtures, not in the daemon.

**The real binary, not the shim.** `/usr/bin/git` is the xcrun shim: it finds the active developer directory and then executes the git inside it, so each call costs about twice what the binary does (median 29.9ms against 14.9ms over 30 runs). `tests/git_binary.py` asks `xcrun -f git` once per test process and uses `/usr/bin/git` when xcrun is missing, fails, takes more than 10s, or names something that is not an executable file. Fixtures run it, and each daemon entry point a test drives gets it through `tool_paths`, so the scene's rule that only git may reach a subprocess still applies.

**Templates, copied per test.** With `tests/fixture_templates.py`, a class builds each kind of repository once, when a test first asks for it, and each test gets its own `shutil.copytree` of it. No test receives the template, and nothing writes to it after the build. The trap is the absolute paths git records during a build: a copied remote URL still names the template's remote. So each builder points every URL at the copy's own repository with `git remote set-url`. A URL left behind fails loudly instead of sharing a remote, because it names the `.partial` directory the build ran in, which no longer exists. Three checks, all run:

- A fresh build and a copy, compared on refs, symbolic refs, local config with the root masked, porcelain v2 status, log structure, object counts and the daemon's own `inspect_repo` record, are identical for all three builders. Only object ids differ, because commit timestamps differ.
- With every `remote set-url` skipped, 37 tests fail.
- Three runs with the test methods shuffled inside each class, and one with all tests shuffled across classes, each pass all 210 tests.

Left alone on purpose: `advance_remote` and `advance_project`, which change a remote for one test; the operator's half of a re-check, where `run_item_command` gives the item's command to `sh`, which finds `git` on `PATH` as the operator's shell would; and `test_git_and_pins`, which starts no git.

**The daemon's git: measured, not shipped.** If the light resolved the real binary once per run, every git call it makes would cost about half as much:

| Measurement | Shim | Real git |
| --- | --- | --- |
| Ten calls like the daemon's against one repo, median of 30 | 336ms | 167ms |
| `check_git` over 80 throwaway repos with no cached tips, median of 5 | 28.6s | 15.8s |
| `xcrun -f git`, the cost of asking, median of 30 | — | 17ms |

On the walk `control-flow.md` records, 79 repos in 1.1s of wall clock, that is about half a second per scheduled run and about 150ms for a one-repo re-check. Four conditions had to be true, and two are not cleanly true:

- **The signature pin covers the binary that runs: met, and better than today.** The preflight verifies `/usr/bin/git`, which is root-owned on the system volume and signed by `macOS Software Signing`. The binary that the shim executes is `/Applications/Xcode.app/Contents/Developer/usr/bin/git`, owned by the operator's account, signed by `Software Signing` with team `59GAB85EFG`, and no check reads it. Both satisfy `anchor apple`.
- **An operator's `tool_paths` override still wins: met**, if the lookup runs only when no override is set.
- **No developer tools, or a failing xcrun, behaves as today: not verified.** On a Mac without the tools, `/usr/bin/git --version` already raises the install dialog. Whether `xcrun -f git` raises a second one cannot be measured without removing the tools from this Mac.
- **Nothing keeps a path that can disappear: not met.** The Settings window shows `resolved_path` in a field whose action runs when editing ends, and `write(path:)` does not compare the value with the one shown. So unlocking the paths and leaving that field would store the Xcode path as `GitPath`, and that override would outrank every later lookup after Xcode moves. `path_overridden` is `resolved != default`, so it would also read as overridden on a Mac with no override. Both need a change to the manifest contract and to the app. This is read from the code; the window was not opened.

The shim also adds `SDKROOT`, `CPATH`, `LIBRARY_PATH` and `MANPATH` to git's environment, and so to its hooks, filters and `ssh`. Nothing here depends on them, but losing them is a change in behavior, not only in speed.

**Parallel checks and worker processes: shipped 2026-10-29.** The contract was 115s to 137s and became 26s to 29s; with the launches below removed it is 16s to 17s. Every check starts at once, and each interpreter's suite is spread over guarded workers by `host_guard --jobs`, one test class at a time, six by default. Measured on this Mac at load average 6 to 12, with the old and new scripts alternated so load fell on both alike:

| Run | Old `run-tests.sh` | New |
| --- | --- | --- |
| 1 | 137s (Swift built cold) | 28s |
| 2 | 115s | 29s |
| 3 to 5 | — | 26s, 26s, 27s |

All seven runs passed, 1,350 tests under each interpreter. Five green runs of the new script, with classes landing in a different order each time, are the check that no class depends on another having run first.

Where the time went before, from one serial run timed per test under `host_guard`: 103s in all, 94s of it in five modules — `test_project_upstream` 26.1s, `test_upstream_state` 23.6s, `test_recheck_guarantee` 20.0s, `test_github_forks` 16.3s, `test_git_light_rows` 7.4s. The slowest class took 7.8s, and that is the floor any split by class can reach. Counted per module, those five start about 3,300 processes, roughly a quarter of them the fixtures and three quarters the daemon's own git calls against the fixtures; one test of a fork's upstream starts about 76.

**Process launch is the floor, and more workers do not lower it.** Measured with a thread pool launching processes back to back: one at a time, `/usr/bin/true` takes 11 to 15ms and git about 15ms. With four or eight at once, both level off at about 120 a second, which is roughly 8ms each. The ceiling is the same for `/usr/bin/true` as for git, so it is not git's cost; launches on this Mac pass through endpoint-security clients, and that is the likeliest cause, though it is inferred, not measured. Run alone, one interpreter's suite took 101s with one worker, 58s with two, and 46s to 51s with three, six or twelve. Inside the contract, with every other check running beside it, each interpreter finished in 26s. **Why the suite is faster inside the contract than alone is unexplained.** It held across five contract runs and three standalone ones, and the likeliest explanation, the CPU clocking up under the heavier combined load, has not been checked. Three workers is the default because more measured no better, and `UNITTEST_JOBS` overrides it.

What lowers the floor is fewer launches. Three changes do it, measured with a census that wraps `subprocess.Popen` and records every launch with its test and the daemon function that asked (a throwaway script, run under plain `python -m unittest` so nothing is refused):

| | Launches, one interpreter | `run-tests.sh`, two runs |
| --- | --- | --- |
| Before | 4,299 (3,182 the daemon's, 1,117 fixtures') | 32.1s, 31.1s |
| One config read per inspection | 4,045 | — |
| Templated scenes in three more classes | 3,992 | — |
| The git-heavy modules under `managed_python3` alone | the 3.9 run starts about 170 | 22.5s, 22.4s |
| Six workers instead of three | — | see below |

**One config read per inspection.** `inspect_repo` asked `git config --get branch.<branch>.remote` for the remote URL and `git config --get user.email` for the identity, and a repo whose project question was never framed asked `git config -z --get-regexp` again for its remote names: two or three launches per repository, 447 in the suite. One `--get-regexp` over `user.email`, `remote.*.url` and `branch.*.remote` answers all three, so a real light run starts one or two fewer processes per repository too. The two reads git applies rewriting to, `git remote get-url` for the URL and the pre-flight's own `--show-scope` read, are unchanged.

**The git-heavy modules under one interpreter.** `test_upstream_state`, `test_project_upstream`, `test_github_forks`, `test_recheck_guarantee` and `test_git_light_rows` are 280 tests and about 3,800 of the 4,000 launches. Every daemon line they execute was traced under both interpreters with `sys.settrace`: 4,740 lines under 3.9.6 and 4,748 under 3.15.1, and each of the 17 and 25 lines only one of them recorded is the first or a continuation line of a multi-line expression, where the two bytecode versions attribute the same statement differently, or a `continue`. No branch is taken under one and not the other, and no `dtcommon` line differs, so the pyobjc-less fallback the 3.9 run exists for is not reached from these modules at all. Traced under 3.9 against the other 1,262 tests, 1,037 daemon lines are reached only by these five modules (437 in `checks_git.py`, 220 in `github_forks.py`, 185 in `resolvers_git.py`, 110 in `resolutions.py`), and that is what 3.9 stops checking: a library or behavior difference on those lines. A static stand-in was tried and does not exist: mypy 2.3 refuses `--python-version 3.9`, and ty 0.0.109 with `--python-version 3.9` passed a probe calling `itertools.pairwise`, `zip(strict=True)` and `int.bit_count`, all newer than 3.9.

**To repeat the trace**, run this from the repository root. It writes the daemon lines each interpreter executes, counting only lines inside functions, to `/tmp/trace-<version>.json`; it took 2m04s for both on this Mac. Module-level frames are left out because 3.12 and later run a module-level comprehension inside the module's frame, where 3.9 gives it a frame of its own, and that difference says nothing about which branches the tests take.

```sh
for interpreter in /usr/bin/python3 /usr/local/bin/managed_python3; do
PYTHONPATH=daemon:tests "$interpreter" -c '
import json, os, sys, threading
import host_guard
daemon = os.path.realpath("daemon") + os.sep
seen = set()
def tracer(frame, event, arg):
    if frame.f_code.co_name == "<module>" or not frame.f_code.co_filename.startswith(daemon):
        return None
    if event == "line":
        seen.add("{}:{}".format(os.path.basename(frame.f_code.co_filename), frame.f_lineno))
    return tracer
threading.settrace(tracer)
sys.settrace(tracer)
host_guard.main(["host_guard"] + sys.argv[1:])
sys.settrace(None)
json.dump(sorted(seen), open("/tmp/trace-{}.{}.json".format(*sys.version_info[:2]), "w"))
' test_upstream_state test_project_upstream test_github_forks test_recheck_guarantee test_git_light_rows
done
```

Then compare the two files, for example with `set(json.load(...))` on each and the two set differences. Run again on 2026-11-24 with 3.9.6 and 3.15.1, it recorded 4,779 lines under 3.9 and 4,783 under 3.15; the 20 and 24 recorded by one interpreter alone are again continuation lines of multi-line expressions, a `continue`, or a module-level comprehension, which 3.9 runs in a frame of its own, and none is in `dtcommon`.

**Templated scenes.** `test_git_light_rows`' `SceneCase` and `test_upstream_state`'s two re-check button classes built each scene repository from scratch per test; they now build it once per class through `fixture_templates`, as the re-check guarantee tests already did. 53 launches, about 0.5s of serial time, kept because it is the same mechanism the other scene classes use.

**Workers, measured again with half the launches gone.** With both interpreters running every module, more than three workers bought nothing. With the git-heavy modules under one interpreter, the contract took:

| `UNITTEST_JOBS` | Runs |
| --- | --- |
| 3 | 22.5s, 22.4s |
| 4 | 18.4s, 18.9s |
| 6 | 16.6s, 16.4s |
| 8 | 15.7s, 16.3s |
| 12 | 16.4s, 16.9s |

Six is the default: eight is within the noise of six, and twelve is no better. Serially, the five modules take 63s under `managed_python3` and the slowest class 4.4s (`ALiveTipDecidesBehind`), so the run at six workers is limited by the launch rate, not by one class.

**The 3.9 run is gone.** Since *The suite runs under managed_python3 alone*, `run-tests.sh` runs the suite once, under `managed_python3`, and the git-heavy split above no longer exists. Measured on 2026-12-14 with `/usr/bin/time -p ./run-tests.sh`, the contract with both runs took 25.4s wall, 41.6s user and 53.9s sys (1,900 tests under 3.9.6 in 10.1s beside 2,210 under 3.15.1 in 25.0s), and with one run 23.3s wall, 36.7s user and 48.3s sys (2,208 tests in 23.0s). The wall time barely moves because the managed run was already the slowest check; the saving is the CPU the second run spent. Six workers is unchanged and not re-measured alone.

**One status call per inspection: shipped 2026-12-15.** `tree_status` runs `git status --porcelain=v2 --branch -z` once and reads the branch, `branch.ab`'s behind and ahead, the dirty paths and, until 2026-12-25, the submodules with modified content from it (it now passes `--ignore-submodules=dirty`, which prints no submodule's content, and the submodule walk reads what a submodule contains: decision [175](decisions.md#175-submodule-history-is-removed-only-after-every-submodule-was-read-and-contains-nothing-and-what-each-contains-is-named)), where `current_branch`, `upstream_divergence` and a v1 status ran apart and a second, v2 status ran wherever `.gitmodules` exists. An inspection starts two fewer processes, nine of the eleven the lead counted, and three fewer where `.gitmodules` exists. `OneStatusReadsWhatThreeReadsDid` asks both ways against real git for a level branch, ahead and behind at once, `status.aheadBehind=false` (it hides counts only from non-porcelain formats), no upstream, a gone upstream ref, a local branch as upstream, an unborn branch and a detached HEAD, and each came out the same. The old reads stay as the fallback where status exits non-zero, a torn index, since HEAD and its upstream still read there. Counted with the census wrapper over plain `python -m unittest discover` (serial, unguarded, 36 of the same host-reading failures both times): 5,672 launches before and 5,249 after, with nine new tests included; v1 status 245 and `rev-parse --abbrev-ref HEAD` 246 became one v2 status 256 and 9 fallback or test reads, and `rev-list --left-right --count` fell from 367 to 130, the rest being `compare_with_tip` and the post-fetch re-count. Wall time was not compared: eleven other worktrees ran `run-tests.sh` at once (load average 13 to 17), and `/usr/bin/time -p ./run-tests.sh` took 51.2s and then 21.3s there, its suite 50.5s and 21.1s for 2,258 tests, against 23.3s for 2,208 tests measured alone on 2026-12-14 before the change. The remaining fixture launches, about 1,060, are mostly one `git remote set-url` per copied repository and the five launches `advance_remote` makes per test; templating across classes would share state between worker processes, which the suite forbids.

**Swift is not this lever.** The suite waits on git, and starting git is a subprocess from Swift just as from Python. No macOS framework answers a git question, and reading `.git` directly would be a second implementation of git, the opposite of the framework answer the provenance helper gives. The upstream tests run real git on purpose, because the transport hardening is git's to enforce. The Swift suite is 317 tests in 2.7s. Swift does change time where one framework call replaces a subprocess per item, as the provenance helper did with 86 processes to one, and three such places remain: `mdls` per app in `app_usage` (a threshold below), `du` per directory in the planned residue survey, and `codesign` per dependency in the preflight, 22 to 33ms each here. None is in the suite's hot path, because the tests stub them (10 `codesign` spawns in the whole suite), and none is a large stage of a light run beside `softwareupdate`, the SOFA feed and autopkg's network waits.

## Storage: JSON, SQLite, CoreData

The artifacts are ten-odd small documents written by a daemon and read by a menubar app in a different process.

**CoreData is the wrong fit twice.** It is poor at exactly the multi-process pattern in use — its concurrency model assumes one coordinator per store, and two processes sharing one needs file coordination bolted on top. And it would replace human-inspectable, atomically-written JSON with an object graph, a managed model and versioned schema migrations to write, to solve a problem nobody has: the current write-temp-then-rename plus a `DispatchSource` directory watcher is both simpler and harder to corrupt.

**SQLite is a real option for exactly one file.** `churn.jsonl` is append-only history that will grow without bound and that already needs a lock around read-modify-append (decision 88). If it ever needs querying rather than summarizing, SQLite is the answer — not CoreData, and not a bigger JSON document. Threshold below.

## Thresholds worth revisiting

These are conditions, not plans. Each is recorded in `design-blockage-and-todos.md` so somebody sees it when the condition is met rather than when somebody remembers.

- **Three osquery reads are pure overhead today.** If light 1 or light 3 ever needs to open a session it would not otherwise open, swap the `plist` and ATC reads for `plistlib` and `sqlite3` first — they are 1.5ms and 2.8ms of stdlib against a 3.2s spawn.
- **If the SOFA tables can be derived from the feed already on disk**, the macadmins extension stops being load-bearing for light 1. Verify the semantics before treating this as work.
- **If `mdls` is ever called for more than a handful of apps in one pass**, replace the per-app subprocess with one `NSMetadataQuery`. At 47 apps it is already 47 spawns.
- **If a second vendor's server joins the slow tail**, the static-`pkg_url` shortcut past autopkg becomes worth the complexity. One slow recipe does not justify it.
- **If `churn.jsonl` passes a few thousand lines**, or anything wants to query it rather than summarize it, move it to SQLite.
- **If either Python extension gains a consumer**, ship it in the bundle again and pay the shebang and executable-bit handling at that point. Today neither table is queried by any daemon module, so the copies stay in the repository and out of the signed payload.
- **If a stage's memory ever becomes the question**, add RSS to `log_stage` before optimizing anything on the strength of wall clock alone.
