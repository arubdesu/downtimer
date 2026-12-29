# Control flow

One diagram per light, plus the orchestrator that runs them and the shared layer they all sit on. The point of the split is that the three checks have almost nothing in common *except* that shared layer — so it is drawn once here and referred to by short name everywhere else, rather than restated inside every box.

Read [coverage-gaps.md](coverage-gaps.md) for what the lights measure and [design-blockage-and-todos.md](design-blockage-and-todos.md) for what is still to build and what closing each gap costs. This document is only how the code is arranged.

## How to read these

**Shape shows the meaning; color only reinforces it.** Every node type is a distinct shape, so the diagrams survive being printed, rendered in a theme that ignores `classDef`, or read by someone who cannot separate red from green.

| Shape            | Means                                            |
| ---------------- | ------------------------------------------------ |
| stadium          | entry or return                                  |
| rectangle        | ordinary step in this file                       |
| hexagon          | call into the shared layer below                 |
| rhombus          | branch                                           |
| cylinder         | file read or written                             |
| parallelogram    | bundled helper binary, not Python                |
| rectangle, red   | non-zero exit — the run stops here               |
| dashed green     | **T** — this stage logs its own duration         |

```mermaid
flowchart LR
  A(["entry"]) --> B["step"] --> C{{"shared call"}} --> D{"branch"}
  D -->|"yes"| E[("file")]
  D -->|"no"| F["exit 1"]
  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  classDef fatal stroke:#d03b3b,stroke-width:2px
  G["step<br/>T label · 1.2s"]
  B --> G
  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2
  class C lib
  class E io
  class F fatal
  class G timed
```

**T** is a `dtcommon.log_stage` call, and the number beside it is what that stage cost when last measured. A step without a **T** is not untimed work — it is work counted inside its parent stage. Durations are from 2026-09-09, after the concurrency work; where a stage now overlaps its work the **T** is a wall-clock span for the group rather than a sequential total, and the per-item costs sit in the log line's detail. The commands that reproduce them are in *Addendum: where the time goes*, and *Instrumentation coverage* lists which modules report anything at all.

Dashed green rather than a fourth color on purpose. The palette below is validated to a CVD ΔE of 7.2 at its tightest pair, which is inside the band that is only legal because shape shows the meaning — so instrumentation reuses the file color and distinguishes itself by dash, spending no margin.

## The shared layer

Everything below is called from more than one light, which is why it is its own module rather than a helper inside one. The short names on the left are what the later diagrams use.

```mermaid
flowchart TD
  subgraph settings["dtconfig — settings"]
    CFG{{"CFG · load_config<br/>defaults, then config.json,<br/>then the preference domain"}}
  end

  subgraph common["dtcommon — process and time"]
    RUN{{"RUN · run<br/>never raises; rc 124 on timeout"}}
    RETRY{{"RETRY · retry_with_backoff<br/>attempts per set, then sets"}}
    LIGHT{{"LIGHT · make_light<br/>the only way a verdict is built"}}
    SPLAY{{"SPLAY · splay_and_wait"}}
    MARK{{"T · stage_mark + log_stage<br/>perf_counter; returns a fresh mark<br/>so stages chain"}}
  end

  subgraph deps["dependencies — the tool manifest"]
    DEP{{"DEP · verify_for_light<br/>path, codesign pin, version floor"}}
    ONE{{"DEP1 · verify_dependency<br/>one tool, for an optional user"}}
    PATH{{"PATH · resolve_path<br/>preference, else secure default"}}
  end

  subgraph osq["osquery_client — one osqueryi, many queries"]
    OPEN{{"OPEN · open_session<br/>needs an extension to exist at all"}}
    Q{{"Q · query_or_spawn<br/>session if there is one, else spawn"}}
  end

  DEP --> ONE --> PATH
  OPEN --> Q
  RETRY --> RUN
  Q --> RUN

  classDef lib stroke:#2a78d6,stroke-width:2px
  class CFG,RUN,RETRY,LIGHT,SPLAY,MARK,DEP,ONE,PATH,OPEN,Q lib
```

`DEP` fails the light that needs the tool. `DEP1` is for a tool a light would *like* — light 3 borrowing `osqueryi` — where absence must degrade rather than fail; see *The disuse check* in [daemon.md](daemon.md#light-3-third-party).

## Orchestrator

`daemon/downtimer.py`. Exit codes ascend in the order they can first be reached, which is why they are numbered along this path.

```mermaid
flowchart TD
  START(["main"]) --> ARGS["parse_arguments<br/>--config --status --only<br/>--interval --splay --bootstrap"]
  ARGS --> LOG[("open_log_file<br/>named for --only")]
  LOG --> LOADCFG{{"CFG"}}
  LOADCFG --> CFGOK{"config.json parsed?"}
  CFGOK -->|"no"| E1["exit 1<br/>EXIT_BAD_CONFIG"]
  CFGOK -->|"yes"| INTERP{{"DEP1 · interpreter approved?"}}
  INTERP --> IOK{"approved one usable?"}
  IOK -->|"no"| E2["exit 2<br/>EXIT_UNSUPPORTED_INTERPRETER"]
  IOK -->|"yes"| DIR{"status parent writable?"}
  DIR -->|"no"| E3["exit 3<br/>EXIT_STATUS_DIR_UNWRITABLE"]
  DIR -->|"yes"| CLOCK{"artifacts.checks_lock<br/>shared non-blocking flock on checks.lock,<br/>after the start delay, held until the pass ends"}
  CLOCK -->|"an update's swap holds it"| E75["exit 75<br/>EXIT_ALREADY_RUNNING<br/>next run starts from the new build"]
  CLOCK -->|"taken"| REPL{"replaced_since_start?<br/>downtimer.py no longer the<br/>file this process started from"}
  REPL -->|"yes"| E75
  REPL -->|"no"| WAIT{{"SPLAY"}}
  WAIT --> CHECKS["iter_checks<br/>walks LIGHT_ORDER and *yields*<br/>each light as it finishes;<br/>times it and stamps duration_seconds"]

  CHECKS --> RUNLOCK{"artifacts.run_lock<br/>non-blocking flock on the light's<br/>own run lock, held until published"}
  RUNLOCK -->|"another process holds it"| BUSY["log: already running (pid, since);<br/>this run did nothing - no check,<br/>no progress cleared, no publish"]
  BUSY --> MORE
  RUNLOCK -->|"taken"| REPL2{"replaced_since_start?<br/>a rollback swapped the bundle<br/>during the start delay"}
  REPL2 -->|"yes: BundleReplaced,<br/>run lock released"| E75
  REPL2 -->|"no"| L1["check_apple"]
  REPL2 -->|"no"| L2["check_git"]
  REPL2 -->|"no"| L3["check_autopkg"]
  L1 --> WRAP["run_one_check wrapper<br/>an exception becomes that<br/>light's red, not a dead run"]
  L2 --> WRAP
  L3 --> WRAP

  WRAP --> PASS["publish_pass<br/>runs after *every* light, handed<br/>every light finished so far"]
  PASS --> LOCK{"artifacts.state_lock<br/>blocking flock on status.json.lock,<br/>the same lock a re-check takes"}
  LOCK -->|"failed"| E4["exit 4<br/>EXIT_STATUS_LOCK_FAILED"]
  LOCK -->|"held"| MERGE["merge_with_previous<br/>keeps any light<br/>not run this pass, with its<br/>checked_utc, adding the<br/>kept-verdict note at most once"]
  MERGE --> BUILD["build_status<br/>run-level generated_utc<br/>and duration_seconds"]
  BUILD --> WRITE{"write_status_atomically<br/>temp file then os.replace"}
  WRITE -->|"failed"| E5["exit 5<br/>EXIT_STATUS_WRITE_FAILED"]
  WRITE -->|"written"| STATUS[("status.json")]
  STATUS --> BEST["best effort, still inside the lock:<br/>the report has to agree with<br/>the status just written"]
  BEST --> MAN[("dependencies.json")]
  BEST --> RES["resolutions.publish"]
  RES --> REL["release"]
  REL --> MORE{"another light to run?"}
  MORE -->|"yes"| CHECKS
  MORE -->|"no"| RAN{"did any light run?"}
  RAN -->|"no, every one was busy"| E75["exit 75<br/>EXIT_ALREADY_RUNNING<br/>not a failure; nothing published"]
  RAN -->|"yes"| CHURN["churn.record<br/>once per run, locked,<br/>only the lights this pass ran"]
  CHURN --> LOOP{"--interval > 0?"}
  LOOP -->|"yes"| WAIT
  LOOP -->|"no"| DONE(["return 0"])

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  classDef fatal stroke:#d03b3b,stroke-width:2px
  class LOADCFG,INTERP,WAIT lib
  class LOG,STATUS,MAN io
  class E1,E2,E3,E4,E5 fatal
```

Checks run **outside** the lock; only the read-merge-write is serialized. Three LaunchAgents on 30, 90 and 180 minute intervals do coincide, and each keeps the other two lights from disk, so the lock is what stops one agent's write dropping another's light.

## Light 1 — Apple

`daemon/checks_apple.py`. Four independent signals, each contributing to `details` whether or not it fails, then one verdict.

```mermaid
flowchart TD
  A(["check_apple"]) --> D{{"DEP · osqueryi + macadmins ext<br/>T apple: dependencies · 0.2s"}}
  D --> DOK{"satisfied?"}
  DOK -->|"no"| SKIP["SOFA skipped;<br/>other signals still run"]
  DOK -->|"yes"| SOFA["evaluate_sofa_light"]

  subgraph s1["1 · SOFA, via the macadmins extension"]
    SOFA --> SESS{{"OPEN · sofa tables must register"}}
    SESS --> QS{{"Q · sofa queries"}}
    QS --> PARSE["parse_sections"]
    PARSE --> EVAL["evaluate_sofa<br/>running build vs newest"]
    EVAL --> BETA{"pre-release build?"}
    BETA -->|"yes"| BFEED["same cached loader, own cache path<br/>release feed omits betas"]
    BETA -->|"no"| S1DONE["verdict<br/>sofa 3.4s, inside T apple: signals"]
    BFEED --> S1DONE
  end

  subgraph s2["2 · XProtect"]
    XP["check_xprotect"] --> XFEED{{"RETRY · fetch_sofa_feed<br/>inside TTL: no request at all<br/>past it: If-None-Match, 304 is a hit<br/>hard failure: serve the expired body"}}
    XFEED --> XLOCAL["read_bundle_version<br/>config and payload plists<br/>xprotect 0.0s, inside T apple: signals"]
  end

  subgraph s3["3 · softwareupdate"]
    SU{"ScanSoftwareUpdate on?"} -->|"yes"| SUR{{"RETRY · softwareupdate --list<br/>softwareupdate 4.2s, inside T apple: signals<br/>the signal that sets light 1's floor"}}
    SU -->|"no"| SUOFF["disabled by preference<br/>named in T apple: signals as skipped"]
    SUR --> CLT{"mark_installing_command_line_tools<br/>a Command Line Tools offer, and the install marker,<br/>no receipt, or the offered version installed?"}
    CLT -->|"yes: installing, not counted"| SUCOUNT["apple_updates_offered<br/>counts the rest; none left, no failure"]
    CLT -->|"no"| SUCOUNT
  end

  subgraph s4["4 · Mac App Store"]
    MAS["discover_mas_apps<br/>_MASReceipt bundles + Wrapper/iTunesMetadata.plist<br/>wrapped: itemId, version from wrapped Info.plist"] --> ADAM["read_adam_id<br/>receipted only"]
    ADAM --> ITUNES{{"RETRY · lookup_store_versions<br/>cached per adam_id, successes only;<br/>iTunes asked for the remainder,<br/>20 a batch"}}
    ITUNES --> BYBUNDLE{{"RETRY · lookup_by_bundle_id<br/>only what adam could not resolve,<br/>never a wrapped app;<br/>entity=macSoftware, alias applied"}}
    BYBUNDLE --> OFFER{"read_store_offers · once, if any app is behind<br/>pending row for the installed bundle id?"}
    OFFER -->|"yes: OUTDATED, store_apps_outdated"| UNRES
    OFFER -->|"no row, installed row, or unreadable"| HOLD
    HOLD{"store_hold · behind, and not offered here?<br/>Mac-only listing needing a newer macOS,<br/>or released inside MacAppStoreGraceDays"}
    HOLD -->|"yes: HELD, blocks nothing"| UNRES
    HOLD -->|"no: OUTDATED, store_apps_outdated"| UNRES
    UNRES{"unresolved title?"}
    UNRES -->|"fails only if opted in"| MASOUT["verdict<br/>mac app store 0.7s, inside T apple: signals"]
    UNRES -->|"otherwise reported"| MASOUT
  end

  SKIP --> XP
  S1DONE --> XP
  XLOCAL --> SU
  SUR --> MAS
  SUOFF --> MAS
  MASOUT --> V{{"LIGHT · any failure? red"}}
  V --> OUT(["Light"])

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2
  class D,SESS,QS,XFEED,SUR,ITUNES,BYBUNDLE,V lib
  class S1DONE,XLOCAL,SUOFF,MASOUT timed
```

**T** marks a stage that emits a `dtcommon.log_stage` line, with the duration measured 2026-09-03 — before the caches landed, so `xprotect` and `mac app store` are now cheaper than shown: a cache hit costs 1.4ms and 0.04ms respectively, against a 283KB download and an iTunes round trip. Dashed green, not a fourth color: the palette below deliberately encodes meaning in shape and reinforces it with color, and adding a hue to a set already sitting at CVD ΔE 7.2 would spend the margin that policy exists to protect. A node with no **T** is a step whose cost is only visible inside its parent stage.

The store lists some apps under a different bundle identifier than the one installed, so an app the adam ID cannot resolve gets a second lookup by bundle ID through an observed alias map — that is what closed iWork. Anything neither route resolves is reported but only fails when `MacAppStoreUnresolvedFails` is set, otherwise the light could never go green and no action would close it. See decision 33.

An app behind the store blocks only when the App Store would offer the update. An app the App Store's update table lists as pending, by its installed bundle id, blocks at once. For the rest, `store_hold` holds a Mac-only listing whose minimum is newer than the running macOS, and a release dated inside `MacAppStoreGraceDays` (1), and records the hold on the app's record in `mac-app-store.json`, which the window and the re-check read rather than deciding again. See *A store update the App Store does not offer yet does not fail the light*.

## Light 2 — Git

`daemon/checks_git.py`. Deliberately offline: the pin questions need the network, and for pre-commit a token, so autopkg answers them on its own schedule and this light only reads the reports.

```mermaid
flowchart TD
  A(["check_git"]) --> D{{"DEP · git<br/>T git: dependencies · 0.0s"}}
  D --> ROOTS["walk each configured root,<br/>one directory deep<br/>a missing root: a details note, never a failure"]
  ROOTS --> POL{"upstream_answers<br/>no .git · GitUpstreamSkipRepos · TTL 0 · GitAskUpstream off<br/>the skip list outranks recipe repos and a --path re-check;<br/>recipe repos and a --path re-check exempt from the preference"}
  POL -->|"askable"| UQ{{"RUN · config --get-regexp · symbolic-ref · remote get-url<br/>question = the branch's upstream; recipe repos origin HEAD<br/>helper or transport refused · sshCommand, uploadpack, credential helper warned<br/>project = first GitProjectRemotes remote, not the branch's own; same pre-flight"}}
  UQ --> TIPS{{"RUN · git ls-remote --upload-pack=git-upload-pack -- remote ref · and -- project HEAD<br/>refs only, no objects; cached per entry and question (project:&lt;path&gt;)<br/>T git: upstream · repos and project remotes"}}
  TIPS --> TIPC[("remote-tips.json<br/>sha + checked_epoch + question per repo")]
  POL -->|"not askable, with the reason"| TIPC
  TIPC --> ENT{"entry is a repo?"}
  ENT -->|"no .git"| SKIP["skipped, counted"]
  ENT -->|"in GitIgnoreRepos, by path or name"| IGN["parked: not inspected, never fails<br/>git-repos.json parked key, name and path only"]
  ENT -->|"yes"| FETCH{"GitFetchFirst on,<br/>repo not in GitUpstreamSkipRepos?"}
  FETCH -->|"yes"| FF{{"RUN · git fetch --prune<br/>uses your credentials"}}
  FETCH -->|"no"| INSPECT
  FF --> INSPECT["inspect_repo"]

  subgraph per["per repo, all local"]
    INSPECT --> B{{"RUN · tree_status<br/>one status --porcelain=v2 --branch: the branch, behind/ahead,<br/>the dirty paths, each stat'd: newest inside the grace window is<br/>work in progress, not a problem<br/>status failed: current_branch, and upstream_divergence below"}}
    B --> DB{{"RUN · default_branch_name"}}
    DB --> SET{"settle_upstream"}
    SET --> PRJ{{"RUN · project_fields<br/>show-ref refs/heads/default · cat-file -e tip · rev-list tip...refs/heads/default<br/>unframed: config --get-regexp remote.*.url, asks nothing"}}
    PRJ --> LW
    SET -->|"tip answered"| CMPT{{"RUN · cat-file -e tip · rev-list --left-right tip...HEAD<br/>tip absent = behind ≥ 1, a floor"}}
    SET -->|"a setting declined"| STALE["stale · tracking ref only, with its age"]
    SET -->|"failed, refused, nothing to ask"| UNK["not_asked · with the reason"]
    SET -->|"in GitUpstreamSkipRepos"| DECL["declined · no age, no fetch-age fallback"]
    CMPT --> RTIP{"recipe repo?"}
    RTIP -->|"yes, HEAD differs"| CMP["behind its remote"]
    RTIP -->|"no"| LW
    STALE --> AGE["recipe repo: fetch_age_days fallback<br/>a fact about a clock"]
    UNK --> AGE
    CMP --> LW
    AGE --> LW
    DECL --> LW
    LW{{"RUN · rev-list --count --branches --not --remotes · rev-parse --verify --quiet refs/stash<br/>local_work, status_label, status_command by local_work, removal_command"}}
    LW --> PM{{"RUN · reflog-only commits: for-each-ref refs/remotes → patch_match_key<br/>kept answer: no log -p · else merge-base, then log -p | patch-id --stable, twice, piped"}}
    PM <--> PMC[("reflog-patch-matches.json<br/>SHA-256 of commits + remote tips → commits a remote has")]
    LW --> CLASSIFY["classify_repo<br/>behind believed only beside asked;<br/>clean but unasked = upstream_unknown;<br/>nothing local and unchecked = upstream_declined, no row;<br/>behind the project after local classes and behind_upstream = fork_behind_project;<br/>level but project unasked = upstream_unknown;<br/>forgiven changes do not decide the class"]
  end

  CLASSIFY --> WALKED["T git: repo walk · 1.1s wall<br/>79 repos concurrently, 6.5s of git work;<br/>slowest single repo 0.2s, so the cost<br/>was the loop, and the loop now overlaps"]
  WALKED --> FPOL{"annotate_forks<br/>remote_url names a GitHub repo?<br/>recipe repo · GitUpstreamSkipRepos · GitAskForkParent off · TTL 0 = not asked"}
  FPOL -->|"askable"| GH{{"RUN · curl -q, anonymous, no Authorization<br/>GET /repos/fork (parent, both defaults; 7 days)<br/>GET /repos/fork/compare/default...parent:default (TTL)<br/>a rate limit stops every further ask this run"}}
  GH --> GHC[("github-forks.json<br/>repos + compares, epoch per entry")]
  GHC --> FAPPLY["apply_fork_answer<br/>RUN · rev-parse refs/heads/fork-default = fork tip?<br/>yes: behind the parent by GitHub's count, replaces a project floor<br/>no: the fork's own lag, said as the fork's<br/>reclassified only on an asked answer<br/>T git: GitHub forks"]
  FPOL -->|"not asked, with the reason"| FAPPLY
  FAPPLY --> PINS["inspect_toolchain_pins"]
  PINS --> PR{{"pin_reports.summarize_configured"}}
  PR --> RPT[("terraform-lock-report.json<br/>pre-commit-pin-report.json<br/>in each audit recipe's AutoPkg cache dir")]
  RPT --> MISSING{"report present?"}
  MISSING -->|"no"| NOEV["absence reported as absence,<br/>never as 'pins are stale'"]
  MISSING -->|"yes"| AGED["age is a first-class field;<br/>past GitMaxReportAgeHours (168h)<br/>reported, never failing"]
  NOEV --> RECS
  AGED --> RECS[("git repo records<br/>T git: publish records · 0.0s")]
  RECS --> V{{"LIGHT"}}
  V --> OUT(["Light"])

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2
  class D,FF,B,DB,DIRTY,DIV,PR,V,LW,GH lib
  class RPT,RECS,GHC io
  class WALKED timed
```

The loop reports its slowest member beside the total on purpose. An average would have said 104ms and left the useful question open; knowing the slowest repo is only 0.2s is what says there is no single repo to fix and the loop itself is the thing to parallelize if it ever matters.

A missing pin report means nobody has run the audit, which is a different statement from "your pins are stale". Conflating the two is how a check starts lying, so age is reported alongside every verdict.

## Light 3 — Third-party

`daemon/checks_autopkg.py`, with six satellite modules: `recipe_index`, `app_provenance`, `munki_managed`, `app_usage`, `cli_tools` and `jetbrains_toolbox`. Every installed app lands in exactly one state, and a separate usage verdict cuts across all of them.

```mermaid
flowchart TD
  A(["check_autopkg"]) --> D{{"DEP · autopkg<br/>T autopkg: dependencies · 0.2s"}}
  D --> IDX["recipe_index.load_index<br/>the autopkg search index,<br/>all repos, no token"]
  IDX --> LOOK["build_lookup<br/>keyed by normalized shortname<br/>T autopkg: recipe index · 0.1s"]
  LOOK --> SCAN["scan_installed_apps<br/>bounded walk of app_dirs;<br/>stops at every .app, enters none<br/>T autopkg: app scan · 0.0s · 47 bundles"]

  subgraph shared["one osqueryi for both osquery-backed reads"]
    SCAN --> OS{{"OPEN · borrows the macadmins ext<br/>purely to make a manager socket"}}
    OS --> U["app_usage.load_usage<br/>munki db via ATC + mdls dates,<br/>later of the two wins;<br/>processes for liveness"]
    OS --> M["munki_managed.load_managed<br/>resolved manifest via plist,<br/>catalog via plistlib"]
    OS --> X["unscanned_locations<br/>apps joined to file:<br/>outside app_dirs, minus<br/>anything SIP-protected"]
    U --> CLOSE["close_session<br/>T autopkg: osquery session · 0.9s<br/>one line for all three: they share<br/>an osqueryi, so costs are not separable"]
    M --> CLOSE
    X --> CLOSE
  end

  R1 --> RUN["run_checks · autopkg run -q --check<br/>only the ready set reaches here;<br/>charted in full below"]

  SCAN --> P[/"downtimer-provenance<br/>Swift, Security framework:<br/>authority + team + SIP + receipt<br/>T autopkg: provenance · 0.1s"/]
  REFRESH --> CLI["cli_tools.inventory, after the map is classified<br/>bare binaries on the configured PATH, orphaned launchers skipped;<br/>a tool in an app with another owner takes it, no recipe;<br/>a recipe naming its receipt's package beats its name;<br/>Go build info read, never executed, else a version flag<br/>T autopkg: cli inventory · N found"]
  CLI --> CLIU["check_upstream<br/>T autopkg: cli upstream · asked / unresolved / from cache / nothing to ask"]
  CLOSE --> REFRESH
  APPR[("recipe_approvals.read<br/>autopkg-recipe-approvals.json beside the map:<br/>read; created once from the map's own answers<br/>when absent; unparsable approves nothing")] --> REFRESH
  P --> REFRESH["refresh_map_entries<br/>one entry per app<br/>T autopkg: classify · 0.0s"]
  CLIU --> DETAILS["behind, with an .install recipe that changes what the shell finds: blocks;<br/>any other gap is reported, since calling one *old*<br/>needs the newest upstream figure, decision 35's other half"]
  REFRESH --> Q0{"executable_absence<br/>CFBundleExecutable or the bundle's own name,<br/>present in MacOS and inside the bundle?"}
  Q0 -->|"no"| C0["no_executable<br/>out of scope, confirmed"]
  Q0 -->|"yes"| QW{"covering_state · 0<br/>Info.plist: app_mode_loader and<br/>a Chromium CrBundleIdentifier?"}
  QW -->|"yes · the browser keeps it"| CW["browser_web_app<br/>a count on the details line, no row"]
  QW -->|"no"| Q1{"covering_state · 1<br/>authority is<br/>macOS Software Signing?"}
  Q1 -->|"yes · the OS ships it"| C1["apple_bundled"]
  Q1 -->|"no"| Q2{"2 · authority is Software Signing<br/>*and* SF_RESTRICTED?"}
  Q2 -->|"yes"| C1
  Q2 -->|"no · Apple-signed but<br/>hand-downloaded, e.g. Xcode"| Q3{"3 · _MASReceipt, store authority,<br/>or a Spotlight adam id?"}
  Q3 -->|"yes"| C2["mac_app_store"]
  Q3 -->|"no"| QT{"3b · installLocation in Toolbox's state.json,<br/>compared as real paths?"}
  QT -->|"yes"| CT["toolbox_managed"]
  CT --> USAGE
  QT -->|"no"| Q4{"4 · in the munki manifest,<br/>by catalog-declared path<br/>or by item name?"}
  Q4 -->|"yes"| C3["munki_managed"]
  Q4 -->|"no"| Q5{"5 · in-house team,<br/>adhoc, or unsigned?"}
  Q5 -->|"yes"| C4["in_house"]
  Q5 -->|"no · nobody else patches it"| PIPE{"recipe reachable?<br/>install_target read per option:<br/>mismatch dropped · unverified kept, flagged"}

  PIPE -->|"deprecated .install only"| R4
  PIPE -->|"every .install copies another bundle<br/>or to another place"| R4
  PIPE -->|"override on disk"| R1["ready"]
  PIPE -->|"recipe in a configured repo"| R2["needs_override"]
  PIPE -->|"recipe elsewhere"| R3["needs_repo"]
  PIPE -->|"recipes but no .install"| R4["no_install_recipe<br/>a deprecated .install lands here too:<br/>make-override refuses it, so it is not<br/>one command away; so does one whose install<br/>step targets another bundle or directory"]
  PIPE -->|"no match"| QS{"suites_by_bundle<br/>own receipt one of 3+ from its vendor<br/>in one second, and the vendor's index<br/>directory names one product?"}
  QS -->|"yes"| R6["suite_component<br/>confirmed, names the suite<br/>and what its .install needs"]
  QS -->|"no"| R5["no_recipe"]

  R1 --> USAGE{"app_usage.classify"}
  R2 --> USAGE
  R3 --> USAGE
  R4 --> USAGE
  R5 --> USAGE
  R6 --> USAGE
  C1 --> USAGE
  C2 --> USAGE
  C3 --> USAGE
  C4 --> USAGE

  USAGE -->|"newer record inside window"| V1["in-use"]
  USAGE -->|"live main exec or login item"| V2["running"]
  USAGE -->|"xcode-select, or sibling atime"| V3["depended-on"]
  USAGE -->|"older record, nothing running"| V4["unused"]
  USAGE -->|"no record"| V5["unknown"]

  V1 --> BOOT
  V2 --> BOOT
  V3 --> BOOT
  V4 --> BOOT
  V5 --> BOOT
  BOOT{"--bootstrap?"} -->|"yes"| MO["make-override for approved, still-used<br/>needs_override / needs_repo entries, then reclassify"]
  BOOT -->|"no"| MAP
  MO --> MAP[("recipe map<br/>only what light 3 measured, never approved;<br/>left as it was when the move failed")]

  MAP --> PART["partition"]
  PART --> REM["unused · fails as code to remove"]
  PART --> ACT["needs_override + needs_repo,<br/>still used · fails as work to do"]
  PART --> READY["ready + still used"]
  READY -.-> TB["jetbrains_toolbox.check<br/>Info.plist vs release feed, one request per quality,<br/>cached in jetbrains-releases.json<br/>T autopkg: toolbox · behind / current / unknown"]
  READY --> ANY{"any ready?"}
  ANY -->|"no · the state on this machine"| NONE["T autopkg: triage · 0 ready<br/>returns before autopkg is ever invoked,<br/>so the one stage that can take<br/>minutes is currently unreachable"]
  ANY -->|"yes"| CHECK{{"RETRY · autopkg run --check<br/>parallel; --check is hard-coded<br/>T autopkg: recipe checks"}}
  CHECK --> WARM{"cache_is_warm before the run?"}
  WARM -->|"yes, downloaded"| W1["update-available"]
  WARM -->|"no, downloaded"| W2["seeded · no baseline yet"]
  WARM -->|"nothing downloaded"| W3["current"]
  CHECK -->|"GitHub refused: 403, 429 or rate limit<br/>one attempt, no retry"| RL["settle_recipe_checks<br/>keeps the last current or update-available<br/>for the installed version, dated;<br/>else unknown · the refusal fails nothing"]
  CHECK -->|"failed every retry"| ERR["error · check_errors<br/>blocking autopkg-checks row<br/>with the run that reproduces it"]
  REM --> V{{"LIGHT"}}
  NONE --> V
  DETAILS --> V
  ACT --> V
  W1 --> V
  W2 --> V
  W3 --> V
  RL --> V
  ERR --> V
  V --> OUT(["Light"])

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2
  class D,OS,CHECK,V lib
  class MAP,APPR io
  class P helper
  class LOOK,SCAN,CLOSE,REFRESH,CLI,NONE,RUN timed
  classDef helper stroke:#2a78d6,stroke-width:2px,stroke-dasharray:4 3
```

Who writes what in the recipe map's directory. The approvals file is the operator's: downtimer creates it once, by a link that refuses an existing name, and never writes it again.

```mermaid
flowchart LR
  OP(["operator"]) -->|"edits"| APF[("autopkg-recipe-approvals.json")]
  L3["light 3"] -->|"creates once, from the map's answers,<br/>only while the file is absent"| APF
  APF -->|"read"| L3
  APF -->|"read"| RES["resolutions · autopkg-overrides"]
  L3 -->|"rewrites every run"| MAPF[("autopkg-recipe-map.json")]
  MAPF -->|"read"| RES
```

Where the time goes, measured 2026-09-03 with CLI currency off and before the Toolbox stage existed, is the opposite of what the 269.9s outlier in the addendum suggests: nothing here exceeded 0.9s and the whole light finished in 1.5s. That is because `ANY` short-circuits. CLI currency and the Toolbox feed request reach the network whatever `ANY` decides, and both cache per entry. Both of its exits are timed, so "nothing to run" reads differently in the log from a truncated run.

An `.install` recipe installs software, so `--check` is hard-coded on every autopkg invocation and stops after the download phase. `--check` alone reports "something changed since last time", which makes a first run indistinguishable from a real update — hence `cache_is_warm` before the run, and the `seeded` verdict for a cold cache.

## Publishing the closable gaps

`daemon/resolutions.py`, after the status write and still inside the same lock, so the report a reader opens agrees with the status beside it. Every resolver reads **local state only** — no network, nothing that uses a credential.

```mermaid
flowchart TD
  A(["build_report"]) --> R1["resolve_dependencies"]
  A --> R2["resolve_autopkg_repo_drift"]
  A --> R3["resolve_autopkg_overrides"]
  A --> R4["resolve_mac_app_store"]
  A --> R5["resolve_git_repos"]
  A --> R6["resolve_duplicate_recipe_repos"]
  A --> R9["resolve_cli_tools"]
  A --> R10["resolve_reference_clones"]
  A --> R11["resolve_autopkg_updates"]
  A --> R12["jetbrains_toolbox.resolve<br/>reads jetbrains-toolbox.json only"]
  A -->|"GitReportPinCurrency"| R7["resolve_terraform"]
  A -->|"GitReportPinCurrency"| R8["resolve_precommit"]
  R3 --> R3A["resolve_unused_apps<br/>pulled out first;<br/>the remedy is an uninstall"]

  R5 --> DISK{"still_on_disk<br/>isdir per repo"}
  R6 --> DISK
  DISK -->|"gone since the light ran"| DROP["dropped, not reported"]
  DISK -->|"present"| SORT
  R1 --> SORT{{"cheapest_first<br/>tier, then descending count"}}
  R2 --> SORT
  R3 --> SORT
  R3A --> SORT
  R4 --> SORT
  R7 --> SORT
  R8 --> SORT
  R9 --> SORT
  R10 --> SORT
  R11 --> SORT
  R12 --> SORT
  SORT --> OUT[("resolutions.json")]
  OUT --> WIN["Resolution window<br/>sorts again, then renders<br/>rows with the command attached"]
  WIN -->|"Re-check This"| RC{{"resolutions.py --recheck category"}}
  RC --> KIND{"how far can it be<br/>verified offline?"}
  KIND -->|"live"| RD["re-derive from disk and prefs"]
  KIND -->|"narrowed"| RN["re-inspect only the<br/>repos this row names"]
  KIND -->|"artifact"| RA["re-read the audit report"]
  KIND -->|"artifact + disk"| RDD["re-read the binary or the bundle;<br/>keep the upstream figure the light measured"]
  KIND -->|"needs a light"| RU["exit 2 · could not tell"]
  KIND -->|"backing artifact missing"| RU
  RDD --> MERGE
  RD --> MERGE["merge: rewrite only<br/>this category's rows,<br/>then reconcile the light<br/>against the *blocking* rows left"]
  RN --> MERGE
  RA --> MERGE
  MERGE --> OUT

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  class SORT,RC lib
  class OUT io
```

Exit codes are **0 cleared, 1 still open, 2 could not tell**, and the third is the one that matters. Collapsing "I could not check" into "cleared" would report a gap closed on the strength of not having looked.

**The sort is the menubar's ordering.** The window renders the array as given, so `cheapest_first` decides what a spare twenty minutes lands on rather than the order the resolvers happen to be defined in. Each finding has a `tier` — 1 one command, 2 one command then read it, 3 a decision per item, 4 needs a decision nobody has made or new code — and the window sorts again on load, because trusting the file's order for the one thing that is entirely about order would be careless.

Anything derived from `git-repos.json` is checked against disk first. That record describes the light's **last run**, and its most load-bearing claim — that a repo exists — stops being true as soon as somebody acts on the report. An age threshold does not catch it: six checkouts were removed twenty minutes after a run and a freshness window still called the record current.

**A re-check and a scheduled light write the same two documents.** The lights run from LaunchAgents and the re-check runs from a button, in a different process, so the two can overlap — and both are read-modify-write cycles over `status.json` and `resolutions.json`. Atomic rename makes each write indivisible; it does nothing about two writers that each read the document, change their own part and write it back, where the second rename discards the first writer's work. Both paths take `status.json.lock` around the whole cycle, read included.

**The lock cannot cover the re-check's measurement, and that is the part that goes stale.** Re-deriving a category walks the disk and, for git, re-inspects repositories; holding the shared lock across that would block every scheduled light for as long as it takes. So the documents are fingerprinted by inode, mtime and size either side of the measurement. If anything rewrote either document in between, the measurement describes a disk that no longer exists — writing it would delete a finding the scan had just written and then promote the light for having deleted it — so the measurement is taken again against what landed. Twice, and then the re-check reports *could not verify* rather than merging into something that will not hold still.

```mermaid
sequenceDiagram
    participant Scan as Scheduled light
    participant Recheck as Category re-check
    participant Disk as disk and preferences
    participant Lock as status.json.lock
    participant Status as status.json
    participant Rows as resolutions.json

    Scan->>Lock: acquire
    Scan->>Status: read, merge by checked_utc, publish
    Scan->>Rows: rebuild the whole report
    Scan->>Lock: release

    Recheck->>Rows: fingerprint both documents
    Recheck->>Disk: measure one category · no lock held
    Scan->>Lock: acquire, publish newer state, release
    Recheck->>Lock: acquire · refused? report could not verify
    Recheck->>Rows: fingerprint again · changed?
    Recheck->>Disk: changed, so measure again
    Recheck->>Rows: unchanged: replace one category, publish
    Recheck->>Status: close the named reasons, recompute all_pass, publish
    Recheck->>Lock: release
```

**A re-check that cannot take the lock writes nothing.** It reports *could not verify* instead, which is a state the button already has a word for. The fingerprint narrows the window; only the lock closes it, because without mutual exclusion a scheduled light can write its result in the instant between the comparison and the write — and the re-check would then merge over it, delete a blocking row and promote the light for having deleted it. The scheduled daemon treats the same failure as fatal, and the earlier reasoning here, that refusing would cost a verdict, had it backwards: refusing costs a message, proceeding risks a false green.

Where a fix needs a credential or sudo, the finding says so and includes the command for a human to run deliberately. Destructive fixes — switching a branch, deleting an app — have **no** command at all; see the automation verdicts in [common-downtime-tasks.md](common-downtime-tasks.md), which grade *safety* where `tier` grades *effort*.

## The menubar app

`app/Sources/Downtimer`. Two loops: one that reacts to the daemon's output, one that runs while a check the app itself started is still going.

```mermaid
flowchart TD
  LAUNCH(["applicationDidFinishLaunching"]) --> CFG{{"AppConfig.load<br/>orientation + source"}}
  CFG --> ITEM["NSStatusItem<br/>autoenablesItems = false"]
  ITEM --> WATCH["startWatchingSupportDirectory<br/>DispatchSource on the parent dir,<br/>not the file: rename swaps the inode"]
  WATCH --> POLL["60s fallback Timer"]

  WATCH --> REFRESH["refresh"]
  POLL --> REFRESH
  REFRESH --> PROBE["applyProbe<br/>ToolProbe.probe, also on every menu open"]
  PROBE --> ARRIVE{"SetupRecheck.arrivals<br/>a Setup step present that<br/>the last probe found missing?"}
  ARRIVE -->|"yes"| QUEUE["SetupRecheck.Queue.add<br/>one 5s timer for all arrivals"]
  QUEUE --> TAKE["Queue.take<br/>not running, none here in 120s"]
  ARRIVE -->|"no"| LOAD
  REFRESH --> LOAD[("status.json")]
  LOAD --> STATES["currentStates<br/>ordered by key, never by index<br/>stale > 6h grays all three"]
  STATES --> RENDER["renderIcon<br/>the only assignment to<br/>statusItem.button.image"]

  ANIM["animationTimer<br/>15fps while a check runs"] --> FRAME["animationFrame += 1"]
  FRAME --> RENDER
  RENDER --> HL{"animator set?"}
  HL -->|"no"| PLAIN["three flat squares"]
  HL -->|"reduce motion"| STATIC["static ring, only if<br/>exactly one light is scanning"]
  HL -->|"yes"| PULSE["LightAnimator.highlight(frame)<br/>index sweeps, phase triangles 0..1..0"]
  PULSE --> DRAW["StatusIndicatorImage.make<br/>square shrinks 5pt to 3pt,<br/>ring strokes inside the footprint"]
  STATIC --> DRAW

  MENU(["menuNeedsUpdate"]) --> GUARD{"root menu?"}
  GUARD -->|"no · a findings submenu"| SKIP2["return; rebuilding here would<br/>replace its rows with the root's"]
  GUARD -->|"yes"| ROWS["one row per light<br/>+ summary, per-light checked_utc,<br/>findings from resolutions.json,<br/>and how many are new"]
  ROWS --> RESCAN["Re-scan Apple only<br/>one row per light"]
  OPENSUB(["menuWillOpen · a submenu"]) --> REC["recordSeen for that light only"]
  REC --> SEEN[("seen-findings.json<br/>app-written; fingerprints are<br/>per item, not per finding")]
  RESCAN --> RUN["runCheck(only: key)"]
  MENU --> ALL["Run all checks"]
  ALL --> RUN
  TAKE --> RUN
  RUN --> LOCATE{{"DaemonLocator<br/>bundle Resources first"}}
  LOCATE -->|"missing python or daemon"| ALERT["NSAlert, no silent fallback<br/>to a different interpreter"]
  LOCATE -->|"resolved"| GATE["keysToLaunch<br/>drops lights already running"]
  GATE --> SPAWN["one downtimer.py --no-splay --only key<br/>per light, launched together"]
  SPAWN --> START{"process started?"}
  START -->|"no"| SYNC
  START -->|"yes"| SYNC["syncScanAnimation<br/>scanIndices(forKeys:) over<br/>the in-flight key set"]
  SYNC --> ANIM
  SPAWN --> TERM["terminationHandler<br/>one per light, as each exits"]
  TERM --> SYNC
  TERM --> REFRESH

  classDef lib stroke:#2a78d6,stroke-width:2px
  classDef io stroke:#1baf7a,stroke-width:2px
  classDef fatal stroke:#d03b3b,stroke-width:2px
  class CFG,LOCATE lib
  class LOAD,SEEN io
  class ALERT fatal
```

The seen-store is the app's own file, never the daemon's. Identity is `light + category + item name + path` rather than the finding's title, because titles interpolate their own counts — closing one of three unused apps would rename the finding and make the two survivors read as new. It is a snapshot, not a ledger: fingerprints absent from the current report are dropped, so a finding that vanishes and returns counts as new. Being told twice about a flicker is the right direction to be wrong in, and it bounds the file by what is wrong now rather than by history.

Recording happens on submenu open and on opening the Resolutions window, never on `refresh` — that fires on the 60-second poll and on every support-directory write, so recording there would mean nothing was ever new. The store write does land in the watched directory, costing one extra repaint per record; `refresh` performs no writes, so it terminates.

The two loops meet at `renderIcon`, which is why it is the only place the image is assigned. Before that, `refresh` painted directly — so the 60-second poll firing mid-animation would have replaced a mid-pulse icon with a flat one and the flourish would have stuttered once a minute.

`LightAnimator` is off this diagram's critical path on purpose: it takes a frame number and returns an index and a phase, with no timer and no image, so everything worth asserting about the sweep is arithmetic.

## Instrumentation coverage

Which modules say anything about themselves at runtime. **T** in the diagrams above marks a stage timer; this is the same information as inventory rather than as flow, so a module that reports nothing is visible as absence.

Generated, not transcribed — the counts move whenever a module grows, and the coverage notes in this repo have gone stale that way before:

```bash
python3 tools/instrumentation_map.py            # the tables below
python3 tools/instrumentation_map.py --mermaid   # the same grouped as a flowchart
```

```mermaid
flowchart LR
  subgraph timed["stage-timed · durations in the log"]
    timed0["checks_git.py"]
    timed1["checks_autopkg.py"]
    timed2["checks_apple.py"]
  end
  subgraph logged["logs only · no durations"]
    logged0["resolutions.py"]
    logged1["cli_tools.py"]
    logged2["resolvers_git.py"]
    logged3["pkg_receipts.py"]
    logged4["cli_removal.py"]
    logged5["dtcommon.py"]
    logged6["recipe_index.py"]
    logged7["self_updaters.py"]
    logged8["munki_managed.py"]
    logged9["dependencies.py"]
    logged10["cache_prune.py"]
    logged11["operator_cache.py"]
    logged12["dtconfig.py"]
    logged13["jetbrains_toolbox.py"]
    logged14["downtimer.py"]
    logged15["pin_reports.py"]
    logged16["build_caches.py"]
    logged17["app_usage.py"]
    logged18["github_forks.py"]
    logged19["download_versions.py"]
    logged20["osquery_client.py"]
    logged21["cask_hints.py"]
    logged22["artifacts.py"]
    logged23["download_gate.py"]
    logged24["nvm_mirror.py"]
    logged25["snoozes.py"]
    logged26["footprint_store.py"]
    logged27["ssh_multiplex.py"]
    logged28["version_memo.py"]
    logged29["pin_audits.py"]
    logged30["cache_locations.py"]
    logged31["mounted_dmg.py"]
    logged32["github_budget.py"]
    logged33["toolchain_scope.py"]
  end
  subgraph dark["dark · neither"]
    dark0["app_removal.py"]
    dark1["rosetta.py"]
    dark2["app_leftovers.py"]
    dark3["team_managed.py"]
    dark4["child_usage.py"]
    dark5["recipe_feeds.py"]
    dark6["binary_version.py"]
    dark7["footprint.py"]
    dark8["hook_tools.py"]
    dark9["coverage_report.py"]
    dark10["staged_updates.py"]
    dark11["categories.py"]
    dark12["text_keys.py"]
    dark13["release_holds.py"]
    dark14["resolution_model.py"]
    dark15["override_trust.py"]
    dark16["not_compared.py"]
    dark17["first_seen.py"]
    dark18["clones.py"]
    dark19["app_provenance.py"]
    dark20["override_download.py"]
    dark21["churn.py"]
    dark22["cooldown.py"]
    dark23["recipe_approvals.py"]
    dark24["hold_rows.py"]
    dark25["override_munki.py"]
    dark26["system_extensions.py"]
    dark27["transfer_bytes.py"]
    dark28["check_costs.py"]
    dark29["suite_components.py"]
    dark30["repo_caches.py"]
    dark31["agent_sessions.py"]
    dark32["batch_handover.py"]
    dark33["progress.py"]
    dark34["hook_tool_rows.py"]
    dark35["scanner_report.py"]
  end
  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2
  classDef dark stroke:#d03b3b,stroke-width:2px
  class timed0,timed1,timed2 timed
  class dark0,dark1,dark2,dark3,dark4,dark5,dark6,dark7,dark8,dark9,dark10,dark11,dark12,dark13,dark14,dark15,dark16,dark17,dark18,dark19,dark20,dark21,dark22,dark23,dark24,dark25,dark26,dark27,dark28,dark29,dark30,dark31,dark32,dark33,dark34,dark35 dark
```

| Module | Lines | Log calls | Stage timers |
| --- | --- | --- | --- |
| `resolutions.py` | 6896 | 11 | **0** |
| `checks_git.py` | 5791 | 9 | 6 |
| `checks_autopkg.py` | 3900 | 11 | 27 |
| `cli_tools.py` | 3175 | 18 | **0** |
| `checks_apple.py` | 2372 | 10 | 2 |
| `resolvers_git.py` | 2163 | 2 | **0** |
| `pkg_receipts.py` | 1679 | 2 | **0** |
| `cli_removal.py` | 1393 | 2 | **0** |
| `app_removal.py` | 1252 | 0 | **0** |
| `dtcommon.py` | 1159 | 16 | **0** |
| `recipe_index.py` | 1010 | 4 | **0** |
| `self_updaters.py` | 1003 | 1 | **0** |
| `rosetta.py` | 972 | 0 | **0** |
| `munki_managed.py` | 948 | 12 | **0** |
| `dependencies.py` | 913 | 7 | **0** |
| `app_leftovers.py` | 907 | 0 | **0** |
| `team_managed.py` | 890 | 0 | **0** |
| `cache_prune.py` | 884 | 1 | **0** |
| `operator_cache.py` | 876 | 1 | **0** |
| `child_usage.py` | 850 | 0 | **0** |
| `dtconfig.py` | 835 | 5 | **0** |
| `jetbrains_toolbox.py` | 835 | 6 | **0** |
| `downtimer.py` | 808 | 29 | **0** |
| `pin_reports.py` | 805 | 3 | **0** |
| `build_caches.py` | 732 | 1 | **0** |
| `recipe_feeds.py` | 708 | 0 | **0** |
| `app_usage.py` | 699 | 2 | **0** |
| `binary_version.py` | 673 | 0 | **0** |
| `github_forks.py` | 634 | 1 | **0** |
| `download_versions.py` | 585 | 1 | **0** |
| `footprint.py` | 573 | 0 | **0** |
| `osquery_client.py` | 568 | 4 | **0** |
| `hook_tools.py` | 555 | 0 | **0** |
| `coverage_report.py` | 517 | 0 | **0** |
| `cask_hints.py` | 506 | 4 | **0** |
| `staged_updates.py` | 502 | 0 | **0** |
| `artifacts.py` | 497 | 8 | **0** |
| `categories.py` | 480 | 0 | **0** |
| `download_gate.py` | 477 | 2 | **0** |
| `nvm_mirror.py` | 464 | 1 | **0** |
| `snoozes.py` | 448 | 9 | **0** |
| `footprint_store.py` | 447 | 4 | **0** |
| `text_keys.py` | 447 | 0 | **0** |
| `release_holds.py` | 445 | 0 | **0** |
| `resolution_model.py` | 432 | 0 | **0** |
| `ssh_multiplex.py` | 424 | 2 | **0** |
| `override_trust.py` | 405 | 0 | **0** |
| `not_compared.py` | 380 | 0 | **0** |
| `first_seen.py` | 359 | 0 | **0** |
| `version_memo.py` | 357 | 6 | **0** |
| `clones.py` | 347 | 0 | **0** |
| `app_provenance.py` | 336 | 0 | **0** |
| `override_download.py` | 316 | 0 | **0** |
| `pin_audits.py` | 305 | 2 | **0** |
| `cache_locations.py` | 293 | 1 | **0** |
| `churn.py` | 277 | 0 | **0** |
| `mounted_dmg.py` | 249 | 3 | **0** |
| `cooldown.py` | 242 | 0 | **0** |
| `recipe_approvals.py` | 233 | 0 | **0** |
| `hold_rows.py` | 201 | 0 | **0** |
| `override_munki.py` | 193 | 0 | **0** |
| `system_extensions.py` | 180 | 0 | **0** |
| `github_budget.py` | 177 | 1 | **0** |
| `transfer_bytes.py` | 177 | 0 | **0** |
| `toolchain_scope.py` | 174 | 1 | **0** |
| `check_costs.py` | 166 | 0 | **0** |
| `suite_components.py` | 134 | 0 | **0** |
| `repo_caches.py` | 106 | 0 | **0** |
| `agent_sessions.py` | 102 | 0 | **0** |
| `batch_handover.py` | 97 | 0 | **0** |
| `progress.py` | 90 | 0 | **0** |
| `hook_tool_rows.py` | 84 | 0 | **0** |
| `scanner_report.py` | 59 | 0 | **0** |
| `home_toolchains.py` | 405 | 0 | **0** |
| `terraform_providers.py` | 178 | 0 | **0** |
| `vendor_bootstrap.py` | 53 | 0 | **0** |

Extensions are separate processes that `osqueryi` launches over Thrift. They have no access to the daemon's log file, so counting `dtcommon.log` calls against them would mark them dark for behaving correctly. Their cost shows up in the caller's stage timer — `autopkg: osquery session`, `apple: signals` — which is the only place it can be attributed anyway.

## Palette

Three stroke colors, no fills, default text ink — so the diagrams inherit whatever background the renderer uses:

| Role          | Hex       | Shape reinforcing it |
| ------------- | --------- | -------------------- |
| shared call   | `#2a78d6` | hexagon              |
| file          | `#1baf7a` | cylinder             |
| non-zero exit | `#d03b3b` | rectangle, in flow   |

Validated with the palette checker against **both** the light (`#fcfcfb`) and dark (`#1a1a19`) backgrounds at `--pairs all`, since a flowchart shows every class at once rather than in adjacent pairs. All six checks pass on both. The dark background leaves red against aqua at CVD ΔE 7.2, inside the 6–8 band that is legal only with secondary encoding — which is why shape shows the meaning and color only reinforces it.

## Addendum: where the time goes

Measured on this Mac, **2026-09-02**. Every figure below includes the command that produced it, because a performance number nobody can re-derive stops being evidence and becomes folklore.

### The three checks, across every run on disk

48 runs logged between 2026-08-27 and 2026-09-02, parsed out of `~/Library/Logs/Downtimer/*.log`:

| Check | Runs | Min | Median | Max |
| --- | --- | --- | --- | --- |
| apple | 21 | 7.9s | 9.9s | 158.9s |
| git | 30 | 4.6s | 8.6s | 12.3s |
| thirdparty | 25 | 0.4s | 4.3s | 269.9s |
| whole run | 48 | 0.7s | 9.0s | 289.9s |

```bash
grep -ho "check ./3 \w*: \(pass\|FAIL\) in [0-9.]*s" ~/Library/Logs/Downtimer/*.log
```

The medians are the number to plan around; the maxima are two specific incidents, and they are worth separating because only one of them is understood.

**apple 158.9s is fully explained.** `sofa-osquery` failed, was retried six times across two candidate sets over 153 seconds, and the check then resigned to stale data — so 153 of those 158.9 seconds were the retry ladder documented under *Retries and resignation* in [daemon.md](daemon.md#retries-and-resignation), working as designed. The check still returned a verdict.

**thirdparty 269.9s is not explained, and cannot be.** The log for that run contains exactly three lines: the check starting, the search index loading from cache, and the verdict 4.5 minutes later. The index was already warm, so that is not it. Nothing else was recorded.

It recurred on **2026-09-21** with enough around it to name a suspect: 112.4s total, of which `autopkg: cli tools` was 96.6s and printed nothing for the whole of it — the same silence, one stage further in. That stage contains the inventory and one `autopkg run --check` per uncached tool, and every upstream figure in the cache had the same fetch minute, so the whole cohort had expired at once. The lever taken was not to make it faster: the per-tool windows are now splayed so a cohort cannot form, and both `--check` loops report a count per completed item, so a run like it says *7 of 18* instead of nothing. The stage is now two, `autopkg: cli inventory` and `autopkg: cli upstream`, and the second names how many tools it asked over the network, how many of those came back empty, and how many the cache answered.

### After the concurrency work, 2026-09-09

A full pass was measured at **65.6s** with nothing visible in the menubar until the end. Each light is now written as it finishes, a menu full scan launches one process per light, and three stages fan out over `dtcommon.in_parallel`.

| Light | Before | After | What changed |
| --- | --- | --- | --- |
| apple | 10.8s | 4.4s | four independent signals overlapped; `softwareupdate` at 4.2s is the floor |
| git | 7.9s | 1.2s | 79 repos walked concurrently — 6.5s of git work in 1.1s of wall clock |
| thirdparty | 46.9s | 14.2s | CLI currency checks overlapped, recipe workers raised from 4 to 6, and `--override-dir` narrowed to the directory containing each target |
| whole run, serial | 65.6s | 23.9s | the sum of the above |

The total is not the number that matters, because the menu runs the three concurrently:

```text
+ 1.5s  git appears in the menubar
+ 4.1s  apple appears in the menubar
+11.4s  thirdparty appears in the menubar
        all three complete: 12.6s
```

Reproduced by launching `downtimer.py --only <key> --no-splay` for all three at once and polling `status.json` for a `checked_utc` that differs from the one recorded before the run — which is exactly what the app's `DispatchSource` directory watcher does.

**Light 3's floor is one vendor's server.** `local.install.SuspiciousPackage` finishes last in every run on disk, and its own cost is what the recipe stage's ~9s span rounds to. That is network latency rather than anything the daemon controls, so the lever is asking less often — the convergence windows — rather than more parallelism. The per-recipe duration is logged beside the span because the span alone cannot separate one long pole from six evenly slow recipes.

An earlier reading of the same measurement put the floor at 23s. It was 23s only because every `autopkg` invocation was passing an override directory that contained none of the targets, which drops autopkg off its O(1) recipe map onto a full on-disk scan — 12.4s per invocation, six times a pass. `EFFICIENCY.md` has the measurement.

**CLI currency is 0.4s warm and 11.5s cold**, against a one-hour convergence window. The cold figure is what a first run of the day pays.

### Stage timing

Closed 2026-09-03. Before that, exactly **one** stage timer existed in the whole daemon — `osquery_client.py`'s "session ready in 3.3s" — so the slowest run ever recorded could not be attributed to anything. Every other `time.time()` in the tree was doing age arithmetic, not measuring duration.

`dtcommon.stage_mark()` and `dtcommon.log_stage(label, mark, detail)` are the whole mechanism. `log_stage` returns a fresh mark rather than the elapsed time, so stages chain without a second variable, and it uses `perf_counter` rather than `time()` because a clock adjustment mid-check would otherwise produce a negative duration.

A full run, measured 2026-09-03:

| Light | Stage | Time | Detail |
| --- | --- | --- | --- |
| apple | dependencies | 0.2s | |
| apple | **softwareupdate** | **4.9s** | the single most expensive stage anywhere |
| apple | **sofa** | **3.9s** | |
| apple | mac app store | 0.8s | 11 details |
| apple | xprotect | 0.1s | |
| git | **repo walk** | **7.9s** | 76 repos, slowest one only 0.2s |
| git | dependencies, publish | 0.0s | 76 records |
| thirdparty | osquery session | 0.9s | usage + manifest + unscanned, one osqueryi |
| thirdparty | cli tools | 0.2s | 6 found |
| thirdparty | dependencies | 0.2s | |
| thirdparty | recipe index | 0.1s | from cache |
| thirdparty | provenance, app scan, classify, triage | 0.0s | 46 bundles |

Three things fall out of it that the per-check totals could not show:

**Light 1 is two subprocesses.** `softwareupdate` and the SOFA queries are 8.8 of its 9.8 seconds; everything else is noise.

**Light 3 is the check whose cost is a range rather than a figure.** It measured 1.5s on the day of this table, when the early return before `autopkg: recipe checks` was firing — it guards on an `.install` override being on a still-used app, which nothing satisfied then. With seven overrides qualifying it measured 112.4s. Both exit paths log, because a missing line is otherwise indistinguishable from a stage never reached, and that is what makes the two runs comparable at all. Neither number is *the* cost of light 3: what to plan around is a cheap default with two `autopkg run --check` loops behind it, each priced by whichever vendor's server answers slowest.

**Light 2's cost is aggregate, not a straggler.** 7.9s over 76 repos is 104ms each, and the slowest single repo is 0.2s — so there is no one slow repo to fix, which makes the loop the thing to parallelize if it ever matters. That is why the loop reports its slowest member alongside the total: an average would have hidden the distinction, and it is the distinction that decides what to do.

### What the granular re-scan actually buys

| Re-scan | Wall clock | Reads `~/Documents` |
| --- | --- | --- |
| all three | 26.3s | yes, via light 2 |
| apple only | 9.7s | no |
| git only | 9.3s | yes |
| thirdparty only | 1.9s | no |

```bash
downtimer.py --only thirdparty --no-splay --status "$(mktemp -d)/status.json"
```

The git figure is from a run the menu started rather than a scripted run — `2026-09-02T09:12:35Z check 2/3 git: 9.3s`. Seeding a scratch status path is what keeps a measurement from disturbing the live menubar state, and running `--only apple` or `--only thirdparty` is what keeps it from touching `~/Documents`.

### Component costs

| Operation | Cost | Per unit | How |
| --- | --- | --- | --- |
| `downtimer-provenance`, 41 bundles | 90ms | 2.2ms | pipe paths to the helper on stdin, best of 3 |
| `santactl fileinfo --json`, same job | 9.6s / 47 apps | ~204ms | measured once, in *Why not `santactl`* in `decisions.md` |
| parse `autopkg-search-index.json` | 13ms | — | 4.6MB, `json.load` |
| `cli_tools.inventory` | 186ms | 31ms | 6 tools: 2 read as Go build info, 4 executed with a version flag |

The provenance comparison is stated per bundle rather than per run because the app inventory shrank from 47 to 41 in between. **93× per bundle** is the real figure, and it is inherent: Santa hashes every binary to reach a rule decision, which is a different question from who keeps the app current.

`cli_tools` is the one component whose cost is mostly *execution* — four of six tools have no Go build info, so the only way to their version is running them. That is the argument for build-info-first, not merely a preference.

### Caching and currency

Measured 2026-09-03. Measurements live here rather than in `decisions.md`, which contains the judgment rather than the numbers behind it.

| Operation | Cost | Note |
| --- | --- | --- |
| SOFA feed, cache hit | 1.4ms | 1.2ms of it `json.loads` on the 283,530-byte body |
| store versions, cache hit | 0.04ms | 11 adam_ids |
| home toolchain table, Go implementation (not yet upstream) | 1.89s wall, 0.86s CPU | 31 rows, 9 directories; 0.40s of the CPU is sys, i.e. `codesign` forks |
| CLI currency, 7 tools, naive | 34.6s | one `autopkg run --check` per tool, including tools whose repo is not added |
| CLI currency, 7 tools, skipping unadded repos | 7.6s | the index already knows which repos are configured |
| light 3 total, currency off | 1.5s | |

Two things worth keeping from these. The trivial-query floor in the Go extension's own harness is about 0.72s wall and 0.08s CPU, nearly all osqueryi startup and extension registration — so a table's own cost is what exceeds that, not its wall time. And the `codesign` fork is per binary, which is why the walk's scope matters more than any downstream filtering.

### Suites

**No test counts are recorded here, deliberately.** They were, twice, and both times they were stale within a day — 145 in early September, 706 that morning, 725 by the afternoon — while the documentation audit reported the file as current, because nothing generates that table and nothing checks it. A number nobody regenerates is not evidence; it is a claim that decays. `./run-tests.sh` prints the counts for the tree in front of you, which is the only place they are true.

What is worth recording is *where* the cost falls, measured **2026-09-21**, because that is what changes slowly:

| Pass | Cost | Note |
| --- | --- | --- |
| unittest, python 3.9.6 | ~4.7s execution, ~4.8s wall | no longer run: the suite runs under managed_python3 alone |
| unittest, python 3.14.5 | ~4.3s execution, ~4.5s wall | the 0.4s difference is 3.9's slower startup and imports, not the tests |
| XCTest | ~0.2s execution | see below for why there is no wall-clock figure |
| whole `run-tests.sh` | **~16s** | the suites are under ten seconds of it; the rest is ruff, ty, mypy and the documentation audit |

`run-tests.sh` is the figure to quote, because it is the one a developer experiences and the only one that covers the lint, type and documentation passes as well. It was 2.7s when it ran three checks instead of eight.

The suite runs under managed_python3 alone, the only interpreter the daemon runs under; *The suite runs under managed_python3 alone* in `docs/decisions.md` records why `/usr/bin/python3` stopped being an interpreter the suite runs under and what that costs.

`swift test` is given no standalone wall-clock figure, and the reason is an open question rather than a decision. Run inside `run-tests.sh` — which invokes exactly `swift test --package-path app -Xswiftc -warnings-as-errors` and nothing else — the whole script finishes in about sixteen seconds. Run as the same command from a measurement harness, it took 378s and then 380s twice more. A full debug build of this package is about 2s, so the gap is neither compilation nor the tests, and lock contention does not explain the sequential repeats either. **Unexplained.** Until it is understood, the trustworthy figures are `run-tests.sh`'s wall clock and XCTest's own execution time.

### On-disk artifacts

| File | Size |
| --- | --- |
| `autopkg-search-index.json` | 4.6M |
| `git-repos.json` | 41K |
| `autopkg-recipe-map.json` | 28K |
| `resolutions.json` | 13K |
| `status.json` | 12K |
| `dependencies.json` | 4.9K |

The index is 350× the next largest file and is the reason `recipe_index` was left in Python: 13ms to parse is cheap, and moving it to Swift would buy nothing while costing the one thing Python is good at here.

### Code split

**2,219 lines of Swift against 7,206 of Python — Swift 24%.**

```bash
find app/Sources -name "*.swift" -exec cat {} + | wc -l
find daemon osquery-extensions -name "*.py" -exec cat {} + | wc -l
```

*Where the Swift/Python line should fall* in `decisions.md` records 1,511 / 18% as of 2026-08-28; that figure is a dated snapshot and is left alone. The 708 Swift lines since are the resolution outline, typography, main menu and the scan animator.
