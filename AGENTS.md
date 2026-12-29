# Working on downtimer

For anyone, human or model, changing this code or reviewing it. It is not a style guide — the linters and their settings (`ruff.toml`, `.flake8`, `.pylintrc`, `ty.toml`, `.markdownlint-cli2.yaml`) cover that. It is the set of rules that are specific to *this* program, most of which exist because breaking them produced a bug that shipped. For orientation first — what the app is for, how to set up, run `run-tests.sh` and send a change — read [CONTRIBUTING.md](CONTRIBUTING.md).

## The two rules

Downtimer says whether a Mac is current and hands over the command that closes each gap. It never runs that command. Everything else follows from two rules, and most defects here are a violation of one of them:

1. **A light may only fail for something with a known resolution.** Not "something is imperfect": something a person can act on. A square that means *wait* teaches its reader to ignore it. XProtect config data is the worked example — Apple pushes it in the background, `softwareupdate --list` offers nothing, and no command pulls one, so being a revision behind is reported and does **not** fail the light. Only a lag too old to be ordinary delivery fails, because only then is there a setting to check.
2. **A row may only claim what was measured.** If the check could not establish something, the honest output is *unknown*, and unknown is not zero. `upstream_divergence` returning `(0, 0, "no upstream")` is the counterexample that cost a real bug: the zero was a fallback, classification read it as "nothing unpushed", and a branch whose commits existed on one disk was filed as the safest row in the report.

   **The re-check corollary, which cost three bugs in one day: a check that could not look must not report *cleared*.** Empty is how cleared is spelled, so every way of not looking arrives at the same answer as success. A recipe repo re-inspected without its remote's tip classified clean and its blocking row was deleted; a category whose backing artifact was missing produced no rows and read as fixed; a re-check that could not take the lock published anyway. Each needed the same thing said out loud — *nothing was verified* — and each is now a separate state rather than an empty list.

## Verify before you assert

This is the rule most often broken by reviewers, including capable ones.

- **Reproduce on this machine before you report.** Do not write "reproduced" for something you inferred. A recent external review reported *"current macOS Safari is classified as in-house"* as a reproduced finding; Safari's authority here is `macOS Software Signing`, it classifies as `apple_bundled`, and the claim was false. The *underlying* defect it guessed at — an empty authority classifying as in-house, so an unreadable bundle is attributed to your own org — is real, and would have been found honestly by reading `classify` rather than by assuming what Safari reports.
- **State what you measured, with the command.** "3 of 34 answered, 3.5s" beats "this would help".
- **Check which tree you are looking at.** The test count in the suite output dates a review: a report citing 646 Python tests is describing a tree two changes old, and some of its findings may already be fixed or already contradicted by an updated decision.
- **After changing a class of sites, enumerate what is left rather than trusting your edits.** A scripted batch of replacements aborted on a failed assertion partway through, twice in one session, and both times sites reported as fixed were untouched — including one described as fixed in a reply to a review. The recovery was an AST walk that listed every remaining unquoted command; it found four. Grep for the pattern you removed, or walk the tree for the pattern you require, and paste the count.
- **`strings` not finding something is not proof it does not exist.** `macappstore://showUpdatesPage` appears in no on-disk binary because `AppStoreKit` lives in the dyld shared cache. It works. It is pinned by a test and a comment for exactly this reason.

## Measure the lever before you build it

Effort follows yield, and the obvious lever is often the weak one. Both of these were measured first and the measurement changed the plan:

- A receipt sweep to resolve unknown CLI versions answers **3 of 34** tools for 3.5s per run; running the version flag on signed binaries answers **23**. The sweep still shipped, cached, because it executes nothing — but it was not sold as the fix.
- Findings are capped at **27** by how many tools have a `.download` recipe this Mac can run, not by anything the daemon does. Reading a local version perfectly changes no verdict when the upstream half is missing. `falconctl` is the proof: 8.12 is read from its bundle, and its recipe needs credentials before it resolves anything. `aws` was the proof until its download was read: `AWSCLI.download` prints no version, the package it leaves states 2.43.2 against an installed 2.33.20, and the lever was the artifact, not the local reader.

**Profile before you move code between languages, and use the tool that can see the cost.** Instruments' Time Profiler sees a Python process as interpreter frames, so it cannot say which daemon function is slow; `python -m cProfile` can, and `/usr/bin/time -l` gives CPU, peak memory and instructions for a run including its children. An Instruments *Activity Monitor* recording (`xctrace record --template 'Activity Monitor' --all-processes`) adds per-process memory and disk I/O, but samples too coarsely to catch short-lived children like `pkgutil`. Run against a copy of the support directory (`--status /tmp/…/status.json`), never the live one. The 2026-11-04 profile of light 3 found the two biggest local costs were neither Swift-shaped: `version_from_buildinfo` read every discovered binary whole to find a few bytes (735 MB read, 336 MB peak, for a 312 MB `claude` among others), and `version_from_receipt` spawned `pkgutil` 86 times on every run, for answers that can be cached. The receipt sweep is not a substitute: of 92 tools the per-file question answers 30 and the sweep 19, and 18 are answered only per file. Both are Python fixes.

When you propose work, say what it would close and what it would cost. When the measurement contradicts the plan, say so and re-plan.

## Evidence has a source, and every source has limits

- **An artifact records the past.** A pkg receipt says what was *installed*, not what is on disk now: `coderabbit`'s receipt says 0.6.5 while the binary self-updated to 0.7.8, and trusting the receipt invented a finding about a current tool. Compare the file's mtime against the receipt's `InstallDate` before believing it.
- **Human-facing and machine-facing output of the same command disagree.** `git status --short` prints `m` for a submodule with modified content; `--porcelain` renders the same thing as `" M"`, indistinguishable from a modified file, because the lowercase codes are a `--short` nicety. A parser written against the format a human pasted into a bug report matched nothing and shipped. Use the format that is promised to machines — porcelain v2, `-plist`, `--json`, or a framework — and say in a comment why.
- **Prefer the framework answer to parsing a tool's prose.** Signing is read through `SecStaticCode` in the bundled Swift helper, not by grepping `codesign -dv`. That removed a text parser and took 86 processes to one.
- **Every enumerated value must be accounted for.** A consumer that reads one verdict out of four and says nothing about the rest is how a light failed with `2 update(s) available` while the window had no row. Declare what you report and what you drop (`artifacts.unhandled`), and log the rest.

- **In a script or an agent's shell, run `/usr/bin/log`.** zsh has a builtin named `log`, and macOS turns it off only for interactive shells. The builtin prints nothing useful, which reads as an empty log.
- **One macOS version is one macOS version.** `installer` takes MacAdmins Python's pkg without Rosetta 2 on macOS 27 and refuses it on 26, and the docs said it was fine for two days because only 27 was tested. Name the version a measurement was made on, and test the oldest one you can before writing it as general.

## Where Swift belongs, and where it does not

Swift earns its place where **macOS answers through a framework** and the alternative is parsing a human-readable command: signing (`SecStaticCode`), running applications (`NSWorkspace`), Spotlight metadata (`NSMetadataQuery`). Those are reliability wins first and performance wins second.

**osquery is not a Swift candidate, because one session per light is already the cheap path.** Each light that needs it opens one `osqueryi` with the macadmins extension and sends every query over that socket: light 3's usage, munki, Spotlight, scope and receipt reads share one session that was ready in 0.1–0.9s, and light 1's SOFA session took 3.2s to register its tables but runs beside `softwareupdate`'s 3.9s, so it costs no wall time. Replacing it with framework calls would save little and lose the tables the extension keeps adding.

**A second identity is the price of being a registered app.** Check mode registers with Launch Services so Secretive can name it; registered under the main bundle id, a scheduled check *was* the running Downtimer, and opening the app sent its open event to a process asleep in splay (`-600`). Checks run from `Downtimer Checks.app`, a background-only helper with its own bundle id, for that reason. Anything else that needs to be an `NSRunningApplication` gets its own identity too.

**The dependency checks and the osquery client are to move to native code** (T67 and T68, measured in [docs/native-code.md](docs/native-code.md)), because a Mac with no Python cannot run them.

Everything else stays Python for now: orchestrating `git` and `autopkg` is shelling out in either language, configuration layering through pyobjc CFPreferences is already correct, and JSON plumbing is a wash. Swift's exhaustive `switch` would catch a missing case at compile time, but the same guarantee costs a registry and one test in Python against a rewrite in Swift.

## The contracts between the two halves

- **The daemon owns the structure of the data; the app owns how it reads.** `categories.py` declares every category once; `test_classification` compares its keys to the Swift `SidebarCategory` enum in both directions, so a category added on one side and forgotten on the other fails the suite.
- **A light says why it is failing in keys, not prose.** Each reason has `reason`, `text`, `category` and `count`. An empty category means nothing in the window closes it — that is the case a person most needs to see, and the menu says so beside the reason.
- **A re-check clears named reasons; it never guesses.** A reason whose category has no blocking rows left is closed, and a light whose every reason is closed passes. Inferring a pass from "no rows left" is refused, because a light can fail for causes that never become rows.
- **Anything handed to a shell is quoted per argument.** Nothing here runs a remediation — which is exactly why it matters, because the shell that receives it is the operator's and the value in it is a path or an app name off the disk. `open -t "/tmp/$(touch x)"` keeps command substitution live inside those quotes, and `Some App.app` breaks the line with no hostility at all. `shell_argument` quotes a value, `shell_command` joins them, and a template placeholder like `<repo>` is an instruction rather than a value: quoting one turns it into a literal argument. An AST test fails on any command that interpolates without the helper.
- **A name composed from a lookup key stops being true when the key stops being the name.** `<recipe>.install` was correct while matching was exact and became `autopkg run autopkg.install` — a recipe that does not exist — the moment a family could be reached by product name or parent chain. Widening what a lookup matches means finding every consumer that *composed* a string from the key it matched on.
- **Artifacts are written through `artifacts.py`.** Atomic replace, schema stamped on write, schema checked on read. Three writers wrote in place before that existed and the app reads on every change, so a torn read rendered as an empty window — silent, and indistinguishable from good news.

## Tests

- **A test that reads the developer's machine is not a test.** Two shipped: one asserted against the real `~/Library/AutoPkg/RecipeOverrides`, another against whatever Safari reports on the host. Both passed or failed depending on who ran them. Use fixtures.
- **A mock must distinguish the question being asked.** Six tests passed against a submodule parser that matched nothing, because the mock answered every `git status` with the same string regardless of which format was requested.
- **Prove the test fails when the thing breaks.** After adding the cross-language category test, a fake category was injected to confirm the failure message named it, then reverted. Do that for anything asserting an invariant.
- **Do not touch `NSApp` from a test.** It hangs the run. Build the structure with injected targets instead — `MainMenu.applicationMenuItem(settingsTarget:quitTarget:)` exists for that reason, and remember `NSMenuItem.target` is weak, so a locally created target is gone before the assertion.
- **A window's layout is checked once, generically, not per bug.** `LayoutTests` builds every window and tab the app ships from fixtures, through the builder the app uses, holds it at its window's minimum content size at `windowSizeStayPut`, and fails on a `fittingSize` past that, an ambiguous view, a label outside its superview, a wrapping label stuck on one line, one narrower than its longest word, or a selected row whose title is out of view or draws no ink against the selection. A new window or tab gets a case there; a builder that reads the support directory or the preference domain gets an injection point, as `ResolutionWindow.contentView(showing:)` and `RepositoriesModel.Environment` did. A tab is held at the size its tab view gives it, `SettingsWindow.tabContentSize(for:)`, not at the window's whole content size, which overstates its height by 66pt. It is technology-agnostic except where SwiftUI hides its text: a hosting view's wrapping is asserted through `NSHostingController.sizeThatFits`, because SwiftUI draws no `NSTextField` for the label checks to find.
- **The suite runs under `host_guard`.** `run-tests.sh` runs `python -m host_guard --jobs 6 discover`, which spreads the test classes over guarded worker processes and refuses any child process whose program `tests/host_guard.py`'s `SPAWNABLE` does not name, and fails the run if a refusal happened anywhere, including inside a daemon `except Exception`. A test that needs another program answers it with a runner scripted per argv; it does not add the program to the list. Because classes run in separate processes and in no fixed order, a test may depend on nothing another class left behind — a module global, a file, an environment variable — and must build its fixtures under its own temp directory.
- **No test writes the operator's log.** `downtimer.main` opens `~/Library/Logs/Downtimer/all.log` before anything else, into a handle every later `log()` in that process writes through, so one test running `main` unpatched filled the operator's log with fixture lines from every test after it in its worker. Importing `host_guard` installs an audit hook that refuses any write, mkdir or rename under that directory, in plain `unittest` as well as under `run-tests.sh`. A test that runs `main` patches `dtcommon.open_log_file`; it does not point the guard elsewhere. The same hook refuses writes under `~/Library/Application Support/Downtimer`: a refactor that let partial fixture configs fall back to the real default paths published fixture artifacts over the live ones, and the next scheduled light merged them into the window.
- **`{}` is not an empty machine.** A config without `tool_paths`, `override_dirs` and a fixture preference domain asks the host. A test calling `build_report` or a resolver runs inside `recheck_scenes.Scene.isolated()`.
- **A fake must be able to fail.** A no-execute test whose target prints no version passed whether or not the target ran; a runner that raises on the target is what turns *never executed* into an assertion.
- **Run `./run-tests.sh`.** It is the contract, not a convenience wrapper around one: the pinned tool versions, ruff (lint, the 100-column limit, pycodestyle and the formatter's check), ty over the daemon, tests and tools, `mypy --strict` on the daemon and tools and the pre-commit hook's mypy settings on the tests, the Python suite under managed_python3, the only interpreter the daemon runs under (not `/usr/bin/python3`: see *The suite runs under managed_python3 alone* in `docs/decisions.md`), the documentation audit, `swift test`, and `node --test` over the latest redirect's Worker in `workers/latest-redirect`. Listing the commands separately here is how the list and the script came to disagree — the script said "every check" while running three of the six the docs asked for. **A missing tool is a failed gate, not a skipped one**: every absence printed "skipped" and still reported success, so a machine without flake8, or Swift, or managed_python3, passed a contract it had not run. There is no exception, ty included.

## What not to do without being asked

- **No git commands.** Not `git mv`, not `git stash list`, not read-only ones. Use `mv`; ask before anything else.
- **Nothing destructive, and nothing outward-facing.** No `rm` outside a temp directory, no writes outside the repo, no pushes, no merges, no issue-opening.
- **Do not launch the GUI**, run the daemon against the real support directory, or start a light run. Those touch the operator's machine and their timing; offer, and wait.
- **Do not install anything.** A venv is fine; new tooling is not.

## Vocabulary, because the daemon and the app have to agree

- A finding **blocks** a light; a blocking row is **■**; a light owning one is **failing**. Never name the state by color — the default palette is orange, `traffic` is red, and the state is neither.
- **"Claim"** means an assertion that can be true or false. A classifier *decides* a class; a path *takes precedence*; a finding *blocks* a light. Nothing "claims" a row.
- **"Dirty"** is an adjective: a dirty tree, dirty files, uncommitted changes. Never "dirt".
- The parts of the interface have names too, in [docs/glossary-tour.md](docs/glossary-tour.md). A button in the sidebar is a **category** and the gray word over a group of them is a **section label**. **Heading** means only a row in the outline with rows under it.
- Names are the contract: `reason` keys, category keys and artifact schemas are matched by machines. Prose beside them is free to be reworded and should be.

## Comments and documentation

Comments explain the **current invariant and the trap that makes it non-obvious**. Naming a past failure is right when it is *why the code is written this way* — "porcelain v1 renders this as `" M"`, which is why the lowercase codes are not read here" — and wrong as a changelog. If the only content is what changed, it belongs in `docs/decisions.md` or nowhere.

Each document owns one thing and duplicates nothing:

| File | Owns |
| --- | --- |
| `README.md` | what downtimer is, how to install it, and the index of every other document |
| `docs/daemon.md`, `docs/app.md`, `docs/closing-gaps.md`, `docs/configuration.md`, `docs/support-files.md`, `docs/exit-codes.md`, `docs/build-and-delivery.md`, `docs/development.md`, `docs/layout.md` | control flow and the reasoning behind what the code does now, one page per part, each listed in the README's *Documentation* table. A change updates the page that covers it |
| `SECURITY.md` | how to report a security problem privately, what is in scope, what happens next, the supported versions, and what a compromised release key means |
| `CHANGELOG.md` | what changed in each release, in Keep a Changelog's form. Each release moves *Unreleased* to its version before `tools/release.sh` runs |
| `CONTRIBUTING.md` | orientation for a human contributor: what the app is for, how the two halves fit, setting up, running the checks, and sending a change. The rules stay here |
| `docs/help/*.md` | the Help book's own pages, written for a person using the app who may never have heard of autopkg or git: the front page and *The three lights*. `tools/help_book.py` renders them with the walkthroughs and `work-mac.md`, so a fact about the code belongs in the `docs/` page that covers it and the Help page says only what a user sees. An image a page shows goes in `docs/help/images/`, the only folder the generator copies images from |
| `docs/decisions.md` | durable judgment calls and their obstacles. Numbered by position — reorder with `tools/renumber_decisions.py`, never by hand |
| `docs/design-blockage-and-todos.md` | what is left to build. Every open decision lives here |
| `docs/common-downtime-tasks.md` | the repeatable work: each task's trigger, command, automation verdict and step-by-step walkthrough. Bundled into the app: every Resolutions row opens its task's walkthrough by `**Walkthrough key:**`, so a key is a contract, matched by machines |
| `docs/ux-status.md` | what the interface supports and where it is going. No tasks |
| `docs/icon-design-brief.md` | the brief for the app icon: what it must say, its constraints, and starting directions. The menubar squares' meaning is decided in `decisions.md`, not here |
| `docs/coverage-gaps.md` | measured, machine-specific, not in version control |
| `docs/roadmap.md` | release readiness: what blocks a first public release, and what waits until after it. Design decisions it points to live in `design-blockage-and-todos.md` |
| `docs/ux-guided-flow.md` | where each kind of work comes from, the categories drawn by light and kind (checked against `categories.py` by a test), what the window shows measured, and the plan for main quests, side quests and *Checked*. Its open decisions live in `design-blockage-and-todos.md` |
| `docs/resolution-ranking.md` | the operator's Expert, Effort and Impact per category, the command words that make any row expert, and how the Side Quests wheel sorts. The operator's to edit: `build.sh` parses it into the bundle, and no code restates one of its values. Its one generated block lists the code's own expert rules, written by `tools/expert_rules.py --write` and checked by the docs audit |
| `docs/design-complexity.md` | how many settings, states, failure reasons and row variants the app has, counted against what it is for, and the sketch of the essentials settings. The decisions it needs live in `design-blockage-and-todos.md` |
| `docs/glossary-tour.md` | the names of the interface's parts: the menubar, the Resolutions window's sidebar (section labels and categories, never headings), outline (headings, item rows) and pane, and the other windows. The words for states stay in *Vocabulary* below |
| `docs/work-mac.md` | what downtimer does on a Mac an employer or school manages, stated generically: what it leaves alone, what an operator there sets, and what it will not suggest. The reasoning stays in `decisions.md`, cited by title |

After changing daemon code, run `python3 tools/instrumentation_map.py --write` — it rewrites both the diagram and the table in `docs/control-flow.md`, which are the same inventory drawn twice and drifted apart when only one was regenerated by hand. A generator that edits a document in place must bound itself by the block it owns: the first version of `--write` replaced everything from its table to the last table-looking line in the file and deleted 170 lines of measurements in between. The generated blocks in `coverage-gaps.md` go stale on their own - the machine's repos move and the upstream AutoPkg index grows between runs - so the audit reports them as **advisory** and they cannot fail the suite. Diff one before assuming your change caused it, and regenerate with the command the block includes.

## Reviewing this code

If you are reviewing rather than writing:

- Rank by what would mislead the operator, not by what is unusual. A silent green light is worse than an ugly function.
- Separate *this is wrong* from *this is a deliberate trade recorded in decisions.md*. If a decision covers it, argue with the decision and cite it. A trade recorded only in a comment or a control-flow note is **not** a recorded decision — say that, because saying it is how the trade gets promoted to one or abandoned. The advisory re-check lock was exactly that: documented, deliberate, wrong, and nowhere anybody would argue with it.
- Say which findings you reproduced and which you inferred. Both are useful; conflating them is not.
- Check the counts and dates in the tree you have before describing the suite as red.

Six more that come from reviews that were otherwise good:

- **Cite a decision by its title, not its number.** Numbers are positions in `docs/decisions.md` and `tools/renumber_decisions.py` moves them; a number read on Monday points somewhere else on Tuesday. "Decision #50" arrived in a review meaning *A run publishes as it goes*, which by then was 49 — and this sentence's own number was rewritten by the renumbering tool on every run until the `#` stopped it matching.
- **Anchor a finding to the line the defect is on**, and quote it. A finding about stale wording in an alert that points at the menu item four hundred lines away costs the reader the search, and makes a correct finding look like a guess.
- **Say whether a contract defect is visible to anyone.** `all_pass` contradicting the lights beside it was real and worth fixing, and nothing on screen read it — a review that says both is trusted on the next one that says only the first.
- **Name the host and its state when a test fails for you and not for us.** "The suite is red" is a claim about a tree; "this test evaluates the trust chain of `/usr/bin/git` on the running Mac, and returned `CSSMERR_TP_NOT_TRUSTED` here" is a claim about a test, and the second one is the finding.
- **Run the command before reporting that it fails.** A finding said the new flake8 gate was broken — that a `per-file-ignores` pattern could not match and "every long fixture line breaks the script". One invocation of the exact command it cited exits 0, and deleting the exemption produces exactly ten violations, so the pattern was doing work. The reasoning was good and the missing step was cheap: a claim about what a command does is worth the second it takes to run it. Report what you ran and what it printed.
- **Test the remedy too, or offer it as a guess.** The same finding recommended a leading wildcard *or* a bare filename. The wildcard is worse than what it replaced: flake8 expands any pattern containing a separator against the working directory, so `*/tests/…` becomes `<cwd>/*/tests/…` and matches from nowhere at all. A remedy stated with the same confidence as the defect gets applied with it.

Both of those came from a finding that was **right underneath and wrong on top**: the pattern really was cwd-dependent and really would have broken the day somebody ran the script from another directory, which is worth knowing and is now fixed. That is the finding — "this holds only from the repository root, here is the run that shows it" — rather than "the gate is broken".

When a person hands a change to another reviewer, send the change and the tracked files, not a working copy: the untracked directories beside them hold one computer's local state, such as agent sessions, build output and diagnostics, which nobody published. A reviewer reads the change and the working tree's tracked files only, and does not read, copy or upload `.git`, `.amp/`, `.claude/`, `build/`, `app/.build/`, `packaging/build/` or `diagnostic/`. The commands for that, in [CONTRIBUTING.md](CONTRIBUTING.md)'s *Sending a change for review*, are for the person, who runs git. They are not an exception to *No git commands* for an agent working in the tree.

And on ordering: a review that opens with a roadmap for three other repositories buries its own P1s. Findings first, ordered by what they cost the operator; everything else after, marked as opinion.
