# Layout

Where each source module and document lives, and what it contains. The [README](../README.md) indexes the documents by question.

```text
daemon/dtcommon.py        subprocess, concurrency, UTC, preferences, splay, retries
daemon/dtconfig.py        settings resolution, shared by daemon and tools
daemon/artifacts.py       atomic writes, schema checks, and enumerated-value accounting
daemon/categories.py      one row per finding category, shared by menu and windows
daemon/dependencies.py    manifest of non-macOS tools, with signing pins
daemon/osquery_client.py  spawns osqueryi with a private socket, speaks Thrift
daemon/recipe_index.py    the autopkg search index: what exists, and where
daemon/binary_version.py  a bare binary's version; byte scan before execution
daemon/app_usage.py       munki's usage db + Spotlight: what nobody opens
daemon/munki_managed.py   what munki enforces, and so is never ours to delete
daemon/team_managed.py    packages munki, carafe, Workbrew or a Brewfile puts back; newer versions, rows
daemon/app_provenance.py  who already patches an app, from its signing authority
app/…/DowntimerProvenance/    Swift helper: signatures via Security.framework
daemon/checks_apple.py    light 1: SOFA, XProtect, softwareupdate, MAS
daemon/checks_git.py      light 2: repo branch/HEAD/cleanliness, toolchain pins
daemon/github_forks.py    light 2: a GitHub fork's lag behind its parent, asked anonymously
daemon/ssh_multiplex.py   light 2: one SSH login per host per run, closed when the run ends
daemon/agent_sessions.py  light 2: when a coding agent session last ran in a repo
daemon/pin_reports.py     offline reads of the AutoPkg pin-currency reports
daemon/hook_tools.py      light 2: the tools pre-commit's system hooks run, found and read offline
daemon/hook_tool_rows.py  light 2: the pre-commit category's hook-tool rows, from a fresh survey
daemon/toolchain_scope.py light 2: which repos pre-commit and Terraform are checked for, and each record's topics
daemon/pin_audits.py      light 3: reruns the pin audits once a report is half the max age
daemon/checks_autopkg.py  light 3: recipe map, overrides, autopkg checks
daemon/recipe_approvals.py light 3: the operator's recipe approvals, read and never rewritten
daemon/github_budget.py   light 3: which asks reach GitHub, how often, and when none do
daemon/download_gate.py   light 3: which --check asks wait on a low data connection or Low Power Mode
daemon/footprint.py       what a light costs while it runs: stages, transfers, retries, children
daemon/footprint_store.py footprint.json: runs and daily totals, periods, the flaky notice
daemon/child_usage.py     a child's CPU, energy, disk and memory before it is reaped; the watchdog
daemon/transfer_bytes.py  bytes received, from curl's write-out and AutoPkg's reports
daemon/check_costs.py     light 3: each recipe check's download, bytes and mount-lock wait, logged
daemon/cli_tools.py       $PATH binaries: what is installed, and what is newer
daemon/cli_removal.py     the command that removes a $PATH binary the way it was installed
daemon/app_removal.py     an app's two removals: what runs, bundle, receipt; and the full one
daemon/app_leftovers.py   what a removed app left behind, with an exact owner; a job or helper still registered
daemon/system_extensions.py system extensions from db.plist, their app, and whether SIP lets one be uninstalled
daemon/cask_hints.py      Homebrew cask zap/uninstall paths by deltas, matched exactly
daemon/download_versions.py the version a --check download states, read without running it
daemon/mounted_dmg.py     opt-in: a cached disk image's version, read by attaching it read-only
daemon/version_memo.py    what a download's version was, remembered by its URL, strong ETag and length
daemon/nvm_mirror.py      nvm's download mirror: which one, its index's newest, redaction, keychain
daemon/jetbrains_toolbox.py what JetBrains Toolbox installed, and whether each IDE is current
daemon/pkg_receipts.py    package receipts: which an AutoPkg recipe patches, and whether behind
daemon/self_updaters.py   apps with no .install, compared against their own updater's feed
daemon/recipe_feeds.py    apps a recipe check judges, also compared against their own update feed
daemon/staged_updates.py  Squirrel updates staged to replace an app on quit, against the installed copy
daemon/suite_components.py an app installed as one part of a suite: its receipts and the suite's recipe
daemon/rosetta.py         what runs under Rosetta, what closes it, and arm64-only builds a universal one could be
daemon/cache_prune.py     light 3's private autopkg cache, pruned to what the next check reads
daemon/clones.py          clones of the operator's same downloads, and sizes that count what deleting frees
daemon/override_download.py the `.download` each override's own chain reaches, which the checks run
daemon/override_munki.py  which overrides are of a product munki manages here, skipped by the trust survey
daemon/override_trust.py  whether autopkg would run each override, by hashing what its trust info names
daemon/first_seen.py      when downtimer first saw each release, by recipe, version and sha256, and kept copies
daemon/cooldown.py        the wait, the gap, the 72-hour limit and the Tuesday/Thursday rule for a held update
daemon/release_holds.py   light 3's cooldown pass: record downloads, decide each update's hold, prune kept copies
daemon/hold_rows.py       the cooling rows, *install early*, and a blocking row pinned to its kept copy
daemon/scanner_report.py  reads the scanner verdicts the operator's own AutoPkg processor writes
daemon/operator_cache.py  autopkg's own cache over its threshold, and autopkg's clear-cache for it
daemon/build_caches.py    Bazel, Go, pip, npm and pre-commit caches against their own thresholds
daemon/cache_locations.py where each cache is: Go, pip and npm asked at most weekly, Bazel and pre-commit read
daemon/repo_caches.py     a checkout's Bazel output base and pre-commit config, chained into Remove from disk
daemon/downtimer.py       main(): settings, orchestration, status.json per light
daemon/resolutions.py     closable gaps, each with the command that closes it
daemon/resolution_model.py what a resolution row is, and how rows are ordered
daemon/text_keys.py       every finding title and failure reason by its fixed key, with its English
daemon/resolvers_git.py    every resolver the git light feeds
daemon/batch_handover.py   which item commands the batch tool may run, and the line handed over for them
sidecar/batch_pull.py      the batch tool: fast-forward pulls of selected items, the one program that changes the disk
daemon/snoozes.py         snoozed findings: recorded for the app, applied on every publish
daemon/progress.py        how far a running check has got; never evidence
daemon/churn.py           how often each light's answer changes, for cadence
daemon/coverage_report.py generates the measured blocks in coverage-gaps.md
daemon/not_compared.py    what light 3 could not compare, by reason, for the dimmed heading
app/Sources/Downtimer/    Swift menubar app (AppKit windows and menus, SwiftUI content, SwiftPM)
app/…/StatusIndicatorImage.swift  two or three squares, or a setup triangle; shape shows the verdict
app/…/ToolProbe.swift         the app's own probe of the tools; never runs a /usr/bin stub
app/…/SetupProgress.swift     the status menu's setup bar: five milestones, a Git notch
app/…/SetupSteps.swift        each setup step's action: a pkg's download or a command to copy
app/…/SetupRecheck.swift      a Setup step arriving re-runs the lights it feeds, coalesced
app/…/LightAnimator.swift     pure pulse math for the scanning flourish
app/…/AppDelegate.swift       status item, menus, launching the daemon
app/…/FootprintMenu.swift     the opt-in Footprint submenu: what each light cost, from footprint.json
app/…/AgentRegistration.swift the four bundled agents: registered when the build changes; hand-off
app/LaunchAgents/            the agents themselves, sealed into Contents/Library/LaunchAgents
app/Icon/Downtimer.icon/      the app icon, an Icon Composer document build.sh compiles with actool
app/…/MainMenu.swift          the menu bar an LSUIElement app otherwise lacks
app/…/Snooze.swift            the snooze control, its periods and wording, any pane can attach
app/…/Typography.swift        semantic text styles; no view hard-codes a size
app/…/WidthTrackingLabel.swift a wrapping label that tracks its own width, so text wraps
app/…/TextWell.swift          selectable read-only text, a few lines tall, scrolling past that
app/…/SettingsWindow.swift     the window and its five tabs, each hosted SwiftUI
app/…/SettingsCatalog.swift    every setting once: key, light, group, kind, check, default
app/…/AllSettingsModel.swift   the All Settings tab's state: layers, locks, checks, writes
app/…/AllSettingsModel+Search.swift  the tab's search: matches, count, Cmd-F and Esc
app/…/SettingsSearch.swift     fuzzy matching and ranking for the search, a pure type
app/…/AllSettingsView.swift    the All Settings tab, in SwiftUI: by light, then by group
app/…/TerminalChoice.swift     which terminal Open in Terminal hands a checkout to
app/…/SetupView.swift          the Setup tab, in SwiftUI: tools, Advanced, the Git locations
app/…/SetupModel.swift         the Setup tab's state: GitLightEnabled, GitRoots, GitSSHMultiplex, collapse
app/…/DependenciesView.swift   the Dependencies tab, in SwiftUI: how it reads
app/…/DependenciesModel.swift  the Dependencies tab's state: lock, path checks, writes, preflight
app/…/NodeMirrorModel.swift    the nvm mirror field: verified write, redacted display, layer
app/…/MirrorCredential.swift   the mirror credential: keychain item, masked display, filled copy
app/…/FileKeychainAccessList.swift  the item's access list: deprecated calls, warning-free
app/…/EssentialsModel.swift    Setup's essentials switch: on by default, counts the daemon's keys
app/…/RepositoriesView.swift   the Repositories tab, in SwiftUI: table, detail, commands
app/…/RepositoriesModel.swift  the Repositories tab's state: Check writes, park re-check, selection
app/…/RepositoryModel.swift    decodes git-repos.json; skip list, wording, sort, navigation
app/…/ManagedPackagesView.swift  the Managed Packages tab, in SwiftUI: Check, Mine, Snooze
app/…/ManagedPackagesModel.swift decodes team-managed.json; the three lists and their writes
app/…/ResolutionWindow.swift   table of gaps plus copyable commands
app/…/ResolutionSidebar.swift  the category column's state: verdict per area, click to jump
app/…/SidebarView.swift        the category column, in SwiftUI: categories, outlines, how it reads
app/…/ResolutionTitlebar.swift the window's title bar: Hide, Expert, the update slot, expert rules
app/…/FindingPane.swift       what the pane says about a row, for both windows: summary, More
app/…/DetailScrollView.swift  the Resolutions pane's detail: height follows its text, fade on overflow
app/…/Walkthrough.swift       a row's (i) walkthrough, from the bundled tasks document
app/…/HelpBook.swift          the (i) popover's Open in Help: a walkthrough key to its Help page
app/…/IssueReport.swift       Help > Report an Issue…: the bug report form's URL with version and macOS
app/…/SideQuests.swift       the side-quests wheel: what is on it, grouping by path, weights, sudo
app/…/SideQuestsModel.swift  the Side Quests window's state: spin, landing, the panel's actions
app/…/SideQuestsView.swift   the Side Quests window, in SwiftUI: its layout and the detail panel
app/…/SideQuestsWheel.swift  the wheel itself: pointer ticks, the click, entry colors, decor and contrast
app/…/SeenFindings.swift      which findings have been shown; a snapshot
app/…/DowntimerApp.swift      entry point; --run-checks without the menubar
app/…/StopForwarding.swift    the check helper passes SIGTERM, SIGINT and SIGHUP to the daemon
app/…/AppConfig.swift         the app's two knobs, resolved like the daemon's
app/…/Status.swift            decodes status.json; verdicts, never colors
app/…/CheckProgress.swift     decodes a running check's count and a light's run-lock holder
app/…/ResolutionModel.swift   decodes resolutions.json
app/…/ResolutionOutline.swift grouping and sort order for the window
app/…/OutlineFilter.swift     the search over the outline: what a query keeps, never a count
app/…/RecheckOutcome.swift    runs a re-check and reads its report; the exit code decides
app/…/RecheckPane.swift       the pane's line after a re-check, and where selection lands
app/…/DependencyManifest.swift decodes the dependency manifest for Preferences
app/…/BuildIdentity.swift     the bundle's build time and source fingerprint, for the menu and About
app/…/AboutWindow.swift       the About window, in SwiftUI: version, build time, fingerprint, the check command
app/…/Localization.swift      localized(): display text from the String Catalog; its non-crashing bundle lookup
app/…/Resources/Localizable.xcstrings  the String Catalog: every display key, English plurals
app/…/UpdateFeed.swift        experimental updater: the Sparkle-format feed, and which build is newer
app/…/UpdateVerification.swift Ed25519 via CryptoKit; team and notarization via SecStaticCode
app/…/UpdateStaging.swift     download and stage beside the app; swap under the run locks
app/…/UpdateHealth.swift      the health check after a restart, and the --rollback watcher
app/…/UpdateOffer.swift       the updater's preferences, its isStaged state and the restart
app/…/WindowUse.swift         whether an open window is in use, which an automatic restart waits for
app/…/UpdateHandover.swift    a root-owned copy: whether the Mac is managed, the one-time chown
app/…/UpdateCheckWindow.swift Check for Updates…: names a newer build and its notes, Install, the restart
app/Tests/DowntimerTests/ XCTest: model decoding, typography, icon geometry, layout
osquery-extensions/       Thrift extensions: toolchains, providers, bootstrap
docs/coverage-gaps.md     what the lights cover; generated locally, not committed
docs/decisions.md         simplified ADR, grouped by how much rests on them
docs/EFFICIENCY.md        what each dependency costs against what it uniquely buys
docs/control-flow.md      mermaid: main(), each light, the shared layer
docs/layout.md            this map
docs/daemon.md            the daemon's control flow, light by light, and what the lights share
docs/app.md               the app's control flow, and the privacy prompts
docs/configuration.md     every preference key, its default and what it changes
docs/support-files.md     the support directory's files, and the JSON contracts the app reads
docs/closing-gaps.md      how each gap is closed, and the command each row hands over
docs/exit-codes.md        the exit code map of the daemon and its other entry points
docs/build-and-delivery.md  building, signing, packaging, publishing an update, the test VMs
docs/development.md       each check alone, and the pre-commit chain
docs/ux-status.md         what the interface supports today, and its direction
docs/icon-design-brief.md the brief for whoever draws the app icon
docs/design-blockage-and-todos.md    what is left to build
docs/common-downtime-tasks.md  the repeatable work, starting with the pin audits
docs/glossary-tour.md     the names of the interface's parts: category, section label, heading
docs/work-mac.md          on a managed Mac: what is left alone, what to set
docs/getting-started.md   one person, one Mac: the five tools, the installer package, the first run
docs/landing.md           the splash page's copy, which tools/site_pages.py renders into site/index.html
docs/deployment.md        install, load the agents, silence the consent prompts
docs/auto-update.md       charts of the updater and the release, from the code
docs/releasing.md         the operator's steps for a release and for the splash page
docs/design-complexity.md settings and states counted against the purpose; an easier mode sketched
docs/ux-guided-flow.md    why the work exists, the categories by kind, and the side-quests plan
docs/resolution-ranking.md the operator's expert, effort and impact table the wheel and Expert switch read
docs/roadmap.md           what blocks a first release, and what waits until after
docs/native-code.md       Rust, Go and Swift measured against the daemon's Python, and the libraries for each
docs/own-python.md        a Python built only for downtimer: sizes, signing, CI and upkeep
docs/vm-tests/            one record per test run in a clean-Mac VM, named by date and topic
docs/open-sourcing.md     every outstanding upstream issue, patch and recipe change, with draft text
docs/help/front-page.md   the Help book's front page: what downtimer does and never does
docs/help/lights.md       the Help book's page on the three lights, failing and optional work
tools/docs_audit.py       fails the suite when the docs drift from the code
tools/docs_to_pdf.py      a doc as a PDF with a linked contents page and bookmarks
tools/help_book.py        the bundled Help book, one indexed page per walkthrough; build.sh runs it
tools/instrumentation_map.py  which modules report timings, and which are dark
tools/renumber_decisions.py   reorder decisions.md; rewrites every citation
tools/renumber_todos.py       renumber the todos into reading order; rewrites every T<n> citation
tools/memory_growth_check.py     samples the running app's memory and live view counts; judges growth
tools/source_fingerprint.py   a digest of the files a build is made from, without git; build.sh stamps it; --list names them for release.sh
tools/build_is_current.py     whether ~/Applications/Downtimer.app was built from this tree, and what changed
tools/resolution_ranking.py   docs/resolution-ranking.md as the JSON build.sh bundles for the wheel
tools/expert_rules.py         the code's expert rules, as a generated block in resolution-ranking.md
tools/text_catalog.py         the daemon's text keys and English, as entries in Localizable.xcstrings

tools/release_feed.py         signs a release archive into the update feed, from a key file
tools/release.sh              the operator's release: build, notarize, zip, dmg, pkg, index.xml, upload, tag, GitHub release
tools/clean_mac_vm.sh         the clean-Mac test VMs on Tart: base, new, install, timeline, ssh, shot
tools/vm_window.py            the window number of a Tart VM's window, for clean_mac_vm.sh shot
tools/site_pages.py           renders docs/landing.md and docs/getting-started.md into site/
tools/social_image.swift      flattens an Icon Composer render into site/social.png, the link preview
site/                     the splash page at downtimer.jp.net: index.html, style.css, icon.png, icon-dark.png,
                          the favicons, apple-touch-icon.png, social.png, _headers,
                          .well-known/security.txt
tools/footprint_run.py        the operator's measuring run: each light once against a support-folder copy
config/config.example.json  the lower-precedence JSON settings layer
packaging/build-info.plist  the .pkg project; `munkipkg packaging` or `swiftpkg packaging`
packaging/product-requirements.plist  swiftpkg's and the release's Installer requirements: home folder, arm64, macOS 13
packaging/payload/        the install layout verbatim: one staged app, nothing else
build.sh                  builds build/Downtimer.app
notarize.sh               submits and staples a signed package
run-tests.sh              every check at once: pinned tools, ruff, ty and mypy (tests
                          included), unittest on managed_python3, docs audit, swift test
                          with every warning an error
dev-requirements.txt      the pinned tools and imports run-tests.sh checks the venv against
.pre-commit-config.yaml   the commit-time chain: run-tests.sh's checkers on the files a commit touches
LICENSE                   MIT; build.sh copies it into the bundle
third-party/thrift/       Apache Thrift 0.24.0's LICENSE and NOTICE; build.sh copies both into the bundle
README.md                 what downtimer is, how to install it, and the index of every other document
AGENTS.md                 the rules for anyone changing or reviewing the code
CONTRIBUTING.md           orientation for a contributor: purpose, setup, run-tests.sh, a change
SECURITY.md               how to report a security problem privately, and what is supported
CHANGELOG.md              what changed in each release, updated by hand before each one
tests/                    stdlib unittest under host_guard; no test dependency at all
```
