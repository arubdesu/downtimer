# Roadmap: release first, improve after

This page starts with every decision and review that waits on the maintainer, most urgent first, then what is decided and not built, then what stands between the current tree and a release that someone outside this team can install. It owns release readiness. The design to-dos it points to live in [design-blockage-and-todos.md](design-blockage-and-todos.md). What Downtimer does on a Mac somebody else manages is in [work-mac.md](work-mac.md).

## How to use this document

Answer the questions under [Decisions needed from you](#decisions-needed-from-you) from the top: tick one box per question, or write in the `Notes:` line under it. They are in three groups. Priority 1 is what a new tester meets first: the install, the first-run prompts, Setup, the first squares, the splash page and the guide. Priority 2 is what blocks the most other work, or keeps a test from running without a person. Priority 3 is everything else, in shorter entries. A note beside a tick changes what gets built.

When a question is answered, its answer goes into [decisions.md](decisions.md) or the to-do it belongs to, and the question leaves this page. Work through [Before release](#before-release) in order. Remove an item from this document when it is done, and move anything that turns into a design decision into [design-blockage-and-todos.md](design-blockage-and-todos.md).

## Decisions needed from you

### Priority 1: what a new tester meets first

#### A light whose tool is missing draws a passing square

**Where you see this:** the menu bar on a new Mac without AutoPkg, osquery or the macadmins osquery extension. The third-party square passes with *Third-party apps current as far as checked; not checked: …* in its menu row, and the Apple square passes with *Apple software current as far as checked; not checked: …* while osquery or the extension is missing.

**The problem:** on a Mac where half the checks never ran, a passing square reads as "all current". Only the menu row's text says what was not checked. A reviewer rated this High.

**Background:** [decision 59, a missing tool degrades a light on a fresh install](decisions.md#59-a-missing-tool-degrades-a-light-on-a-fresh-install-and-fails-it-on-an-existing-one), [decision 61, a degraded light states what it did not check](decisions.md#61-a-degraded-light-states-what-it-did-not-check-in-keys-and-in-its-summary), [decision 13, the setup triangle](decisions.md#13-a-setup-state-may-take-a-shape-other-than-a-square), whose amendment keeps the triangle for MacAdmins Python and AutoPkg only, because osquery and the extension only refine a light. [When a tool is missing: degraded checks](daemon.md#when-a-tool-is-missing-degraded-checks) has the control flow.

**Why this rank:** the first squares a tester sees are the first impression, and a pass nobody measured is as misleading as a wrong failure.

- [ ] (recommended) While AutoPkg is missing, the third-party position draws the setup triangle in place of a passing square, and the middle position goes back to the Git square, or nothing while the Git light is off. The Apple square keeps passing without osquery, because osquery adds only the SOFA comparison. Decision 13 changes to say the triangle moves to the light it holds back.
- [ ] Every degraded light draws the triangle in its own position: the Apple position too, while osquery or the extension is missing. A new Mac with no tools shows two triangles until both are installed.
- [ ] Keep the passing squares, and start each degraded light's menu row with *Partly checked:* and the missing tool's name.
- [ ] Keep it as it is.

Notes:

#### The disk image's Applications shortcut points where the guide says not to drag

**Where you see this:** opening `Downtimer.dmg`. Its window shows `Downtimer.app` and a shortcut named *Applications*, and [Install Downtimer into your own Applications folder](getting-started.md#install-downtimer-into-your-own-applications-folder) says in bold not to drag onto that shortcut.

**The problem:** people drag onto the shortcut out of habit. The warning exists because a copy owned by root needs a one-time administrator password before it can update. Nobody has measured who owns a copy Finder drags into `/Applications`: if it is the user, the warning is wrong and can go.

**Background:** [decision 167, a first install is the notarized disk image](decisions.md#167-a-first-install-is-the-notarized-disk-image-dragged-into-the-users-own-applications-folder), whose *Cost* paragraph records the gap.

**Why this rank:** it is the first thing a tester does, and the guide's first instruction contradicts the window in front of them.

- [ ] (recommended) Measure it once in a clean-Mac VM: drag the app onto the shortcut in Finder, then run `stat -f '%Su' /Applications/Downtimer.app`. If it prints the user, remove the warning from the guide. If it prints `root`, remove the shortcut from the disk image and put a line in its window: "Drag Downtimer into the Applications folder in your home folder".
- [ ] Remove the shortcut now, without measuring. The disk image's window shows only `Downtimer.app`, and the guide's step 3 says where to drag it.
- [ ] Keep it as it is.

Notes:

#### Screenshots of the app for the splash page and the guide

**Where you see this:** the splash page at `https://downtimer.jp.net` has no picture of the app, and the guide shows only the seven macOS prompts in [The prompts you will see](getting-started.md#the-prompts-you-will-see). The renderer, `tools/help_book.py`, now draws images, and files go in `site/screenshots/`.

**The problem:** a tester deciding whether to install sees no menu bar, menu or window. Each capture needs a person at the screen: take them in a test account or a clean-Mac VM, so no real repository, app or host name appears. Capture one window with Shift-Command-4, then Space, then a click, and hold Option while clicking to leave out the shadow.

**Background:** [What the first run shows](getting-started.md#what-the-first-run-shows), [decision 168, the splash page lives in `site/`](decisions.md#168-the-splash-page-lives-in-site-is-deployed-by-hand-and-links-a-stable-downtimerdmg).

**Why this rank:** the splash page is the first thing a tester reads, and the guide's first-run section describes screens it never shows.

- [ ] (recommended) The six a tester meets in the first hour: the menu bar with every square passing, the menu bar with a failing square, the open menu (*Checked … · build …*, the squares, *Resolutions… (n)*, *Side Quests…*, *Run all checks*, *Settings*, *About*, *Help*), *Setup — N tools to add* with its steps (a clean-Mac VM with only Downtimer installed), the Resolutions window with a row selected and its command, *Copy* and *Re-check This*, and Settings → Setup. The others wait.
- [ ] All 19 not yet taken: the six above, plus a light's submenu with its reason and *Re-scan … only*, the *Snooze* sheet, *Check for Updates* while Option is held, *Restart to Update* (needs a staged update), the Side Quests window, Settings → Dependencies, → Repositories, → Managed Packages and → All Settings, *About Downtimer*, a Help page opened from a row's ⓘ, and *No status yet — the first check is running*.
- [ ] None for now. The page and the guide stay text and prompts only.

Notes:

#### Wording fixes left on the splash page

**Where you see this:** the splash page, which `tools/site_pages.py` renders from [docs/landing.md](landing.md). Its copy is in your own voice since 2026-12-27, so each fix below is yours to accept or leave.

**The problem:** a 2026-12-26 review of the page listed eight fixes. Two are moot: the privacy paragraph is already split into four, and "clankers" and "meat proxies" are your own words. These six are still in the text.

**Background:** [releasing.md: Change the splash page](releasing.md#change-the-splash-page).

**Why this rank:** the page is a tester's first impression of the project.

Tick each fix to make. None ticked leaves the page as it is.

- [ ] Grammar: "which basic and advanced checks needs" becomes "which basic and advanced checks need".
- [ ] *Before you install*, item 1: "the installation of which is best installed a particular documented way" becomes "installed with `xcode-select --install`", linked to [the guide's Command Line Tools step](getting-started.md#1-git-from-the-command-line-tools), as its own sentence.
- [ ] *Updates*: "After launch" becomes "A minute after launch", and "carries the release signature" becomes "is signed with the release key sealed into this copy", as the guide says.
- [ ] "Square" in place of "light" wherever the page means the menu bar's shapes, as the menu and the guide say.
- [ ] "99% of what can be manipulated can get edited in Settings" becomes "almost every setting can be changed in Settings".
- [ ] The icon's alt text "The Downtimer app icon" becomes empty (`alt=""`), so a screen reader does not say "Downtimer" twice beside the heading.

Notes:

#### The guide's *What Downtimer reads, stores and sends* is hard to scan

**Where you see this:** [What Downtimer reads, stores and sends](getting-started.md#what-downtimer-reads-stores-and-sends) in the guide, and the same section of `getting-started.html` on the site.

**The problem:** the section opens with a 523-word paragraph, its *What it sends, and where* and *What it stores* tables have cells over 1,000 characters, *What it reads on this Mac* is 20 bullets with no grouping, and the removal steps have no heading to link.

**Background:** the section itself, and the splash page's *What it reads, stores and sends*, which links to it.

**Why this rank:** a tester who cares about privacy reads this before installing.

Tick each change to make. None ticked leaves the section as it is.

- [ ] An outline at the top: No telemetry · AutoPkg recipes it runs · Command-line tools it runs · What each request names · The update check · What it sends, and where · What it reads on this Mac · What it stores · Remove what Downtimer stored · The private AutoPkg cache.
- [ ] Split the opening paragraph at those topics, with the five things a request can name as a bulleted list.
- [ ] Shorten each cell of *What it sends, and where* and *What it stores* to one line, and move each host's or file's detail to a paragraph under its table.
- [ ] Group the 20 bullets of *What it reads on this Mac* under short subheadings: apps and receipts, Apple square, Git square, disk use and caches, what removed apps left, shell environment.
- [ ] Give *Remove what Downtimer stored* its own heading, so it can be linked.
- [ ] Move *Reporting a security problem* up a level, out of this section.

Notes:

#### Smaller fixes to the guide and the site

**Where you see this:** the guide page `getting-started.html` and the site as a whole.

**The problem:** a 2026-12-26 review listed these. Three of its guide fixes are already done: the to-do numbers are gone from the guide, the 0.1.0 note is gone from the prompts, and the favicon and dark icon shipped.

**Background:** [releasing.md: Change the splash page](releasing.md#change-the-splash-page), [docs/build-and-delivery.md](build-and-delivery.md) for how the pages are rendered.

**Why this rank:** each is small, and a tester meets every one on the first visit.

Tick each fix to make. None ticked leaves them as they are.

- [ ] Link the mentions of `deployment.md`, `work-mac.md`, `auto-update.md` and named decisions to their pages on GitHub. On the site they are plain text a visitor cannot follow.
- [ ] Explain on first use: reflog, remote-tracking branch, Darwin version, CFNetwork, ETag, APFS clone, launchd and askpass.
- [ ] Say who acts in [How updates arrive](getting-started.md#how-updates-arrive): "The updater downloads a newer build…", "Downtimer keeps…", "The updater deletes…".
- [ ] A `<meta name="description">` for the guide page.
- [ ] Table header rows as `<thead>` with `scope="col"` and a header background.
- [ ] A `#` link beside each heading of the guide, to copy a link to that section.
- [ ] Link `/` and `/getting-started` directly, in place of `index.html` and `getting-started.html`, which answer with a 308 redirect.
- [ ] A `404.html`, so a mistyped or old URL says "not found" with status 404, in place of the home page with status 200.

Notes:

#### Nightly or stable for testers

**Where you see this:** the splash page's *Download* button and the feed sealed into every published build, `https://upd8s.downtimer.jp.net/index.xml`. The page says "For now/until we hit 1.0, updates come from the nightly, or unstable, channel."

**The problem:** every tester gets every nightly within 24 hours. The stable bucket, `updates.downtimer.jp.net`, is planned and not made. Two reviewers said a public release should default to a stable channel. The rollback that would undo a bad nightly is not yet proven on a clean Mac.

**Background:** [decision 164, the nightly and stable feeds](decisions.md#164-the-nightly-feed-is-upd8sdowntimerjpnet-and-stable-will-be-updatesdowntimerjpnet-each-its-own-bucket-and-the-feed-file-is-indexxml), [releasing.md: Pull a build from the feed and R2](releasing.md#pull-a-build-from-the-feed-and-r2), [blocker 1 below](#1-install-a-signed-release-on-a-clean-mac-and-force-a-rollback-against-a-test-feed).

**Why this rank:** a bad nightly reaches every tester's Mac, and a broken update is a worse first impression than a broken first install.

- [ ] (recommended) Stay nightly-only until 1.0, as the page already says. Testers get each nightly within 24 hours, and a bad one is taken out with `tools/release_feed.py --remove <build>`. The stable bucket is made at 1.0.
- [ ] Make the stable bucket now. The splash page's download and new builds seal `https://updates.downtimer.jp.net/index.xml`, and a build reaches that feed only when you promote it. Nightlies stay on `upd8s` for you and anyone who sets `UpdateFeedURL`.

Notes:

#### How a tester learns what an update brings

**Where you see this:** the only manual check is *Check for Updates* in the Resolutions window's title bar while Option is held, and the only sign of an update is *Restart to Update* in that same title bar. A look a minute after launch and every 24 hours downloads a newer build at once and says nothing anywhere else.

**The problem:** you asked for *Check for Updates…* in the application menu, and a window that names the build, its date and its changelog notes before anything installs. Still open: whether the automatic looks keep staging a build without asking.

**Background:** [the to-do for *Check for Updates* in the application menu](design-blockage-and-todos.md#t63--put-check-for-updates-in-the-application-menu-and-name-the-build-before-installing-it), [How updates arrive](getting-started.md#how-updates-arrive), [The experimental self-updater](app.md#the-experimental-self-updater).

**Why this rank:** testers on the nightly channel meet an update within a day, and they can only report what a build changed when they can see which build it is.

- [ ] (recommended) Automatic looks keep downloading and checking a newer build as today. *Restart to Update* opens the new window first, naming the build, its date and its notes, with *Restart Now* and *Not Now*. The menu item's look opens the same window.
- [ ] Automatic looks download nothing: they put *Update available* with the build's version at the top of the status menu, which opens the window, and the build downloads only on *Install*.
- [ ] Automatic looks stay as today, and only the menu item's look asks first.

Notes:

#### How many recipe checks run at once on a small Mac

**Where you see this:** the third-party square's run, every 3 hours and right after AutoPkg arrives. Up to 6 `autopkg run --check` processes run at once (`AutopkgMaxParallelChecks`, default 6).

**The problem:** a reviewer warned that an 8 GB Mac running six AutoPkg processes, with their `curl` and `hdiutil` children, may swap. Measured on this Mac on 2026-12-18 with no downloads, the stage took 108.3 s with 2 workers, 38.1 s with 4, 53.5 s with 6 and 39.7 s with 10. The cost is AutoPkg's own trust check, which is CPU work, not bandwidth. One run per count, so 4, 6 and 10 cannot be told apart.

**Background:** [the recipe-check pool to-do and its measurement](design-blockage-and-todos.md#t25--size-the-recipe-check-pool-by-measured-bandwidth-not-a-fixed-six), [decision 89, parallelism is bounded](decisions.md#89-parallelism-is-bounded-ordered-and-measured-per-item).

**Why this rank:** a tester's first third-party run comes right after Setup, and a laptop that stalls then is a poor first impression.

- [ ] (recommended) Default to 4. On this Mac the stage measured as fast at 4 as at 6, with a third fewer AutoPkg processes at once. `AutopkgMaxParallelChecks` still overrides it.
- [ ] Default to the number of performance cores minus 2, at least 2 and at most 6, so this Mac keeps 6 and a small Mac gets 2 to 4.
- [ ] Measure first in an 8 GB clean-Mac VM with `tools/footprint_run.py --lights thirdparty --max-parallel-checks N` at 2, 4 and 6, then decide.
- [ ] Keep 6.

Notes:

#### How much Settings → All Settings says under each field

**Where you see this:** Settings → All Settings. Each field has a line with its preference key and a line that says what it checked before it saved.

**The problem:** you chose the most verbose layout, "to be dialed back if it's crazy". Nobody has looked at it in the built app since.

**Background:** [the Settings to-do](design-blockage-and-todos.md#t10--every-setting-a-person-is-expected-to-change-is-discoverable-in-the-settings-window), [configuration.md](configuration.md).

**Why this rank:** testers open Settings in their first session.

- [ ] (recommended) Keep both lines. A tester who reports a problem can name the key they changed.
- [ ] Show the key line only while the pointer is over the field, and keep the check line.
- [ ] Show the check line only when a check refused a value, and keep the key line.

Notes:

### Priority 2: what blocks other work or automated tests

#### May an agent run the clean-Mac VM tests?

**Where you see this:** `tools/clean_mac_vm.sh`, which [Clean-Mac test VMs](build-and-delivery.md#clean-mac-test-vms) says "runs by hand on the maintainer's Mac, never from a check, an agent or the suite".

**The problem:** every clean-Mac run, including the rollback test below, waits for you to type the commands. An agent can do everything over SSH, but not click in the VM's window: the VM has no Tart guest agent, so Gatekeeper's *Open*, the privacy prompts and a Safari download need a person. The terminal app the agent runs in also needs *Local Network* permission in System Settings to reach the VM.

**Background:** [decision 190, clean-Mac tests run in Tart VMs](decisions.md#190-clean-mac-tests-run-in-tart-vms-cloned-from-a-base-made-from-apples-ipsw-reached-over-ssh), [the throwaway-VM to-do](design-blockage-and-todos.md#t54--test-in-throwaway-macos-vms-instead-of-waiting-on-the-operator).

**Why this rank:** it decides whether the install, update and rollback tests run without you, and the release waits on them.

- [ ] (recommended) Agents may run `new`, `install` and `timeline`, serve a test feed inside the VM, and read its logs over SSH. They stop and ask you only for a click in the VM's window. `base`, which installs macOS onto a 50 GB disk, stays yours. Decision 190 and the build page change to say so.
- [ ] Agents may run every subcommand, `base` included.
- [ ] Keep it by hand only.

Notes:

#### Who makes the two signed test builds for the forced rollback

**Where you see this:** step 1 of [blocker 1 below](#1-install-a-signed-release-on-a-clean-mac-and-force-a-rollback-against-a-test-feed): two `tools/release.sh --local` runs, one healthy build and one whose health check fails.

**The problem:** the updater installs only a build signed with your Developer ID, notarized, and sealed with the release key at `~/Documents/downtimer-release/ed25519-seed`. So the test builds need your keychain's signing identity, the `downtimer` notary profile and that key file. A keychain prompt on your screen stops an unattended run.

**Background:** [releasing.md: Publish a nightly build](releasing.md#publish-a-nightly-build), [Clean-Mac test VMs](build-and-delivery.md#clean-mac-test-vms).

**Why this rank:** the rollback is the one release blocker left, and it cannot start without these two builds.

- [ ] (recommended) You run the two `--local` commands from blocker 1, step 1, and copy out the two zips. An agent does steps 2 to 6: the feeds, the VM and the record.
- [ ] An agent runs the `--local` commands too, and you answer any keychain prompt that appears.

Notes:

#### A macOS 13 test VM

**Where you see this:** the splash page says Downtimer needs macOS 13 or later, and every clean-Mac run so far was on macOS 27.3.1.

**The problem:** Tart's guest provisioning, which skips Setup Assistant, works only for a macOS 27 guest. A macOS 13 base needs you to click through an 8-step Setup Assistant checklist, which `tools/clean_mac_vm.sh base` prints, once in the VM's window. After that, `new` clones it unattended like any other base.

**Background:** [Clean-Mac test VMs](build-and-delivery.md#clean-mac-test-vms), step 3.4.

**Why this rank:** the oldest supported macOS is where a first-install failure is most likely and where no test has run.

- [ ] (recommended) Make one macOS 13 base: pass a macOS 13 IPSW to `tools/clean_mac_vm.sh base <path>`, and click through the checklist once. Blocker 1's install test then runs on 13 and on the newest macOS.
- [ ] Test only the newest macOS before inviting testers, and the splash page says macOS 13 to 26 are untested.

Notes:

#### Tests on pull requests (GitHub Actions)

**Where you see this:** a pull request to the public repository runs no tests. `.github/` has only `dependabot.yml`.

**The problem:** a contributor's change is tested only when you run `./run-tests.sh`. A macOS runner has no MacAdmins Python, so a workflow must first install it from its signed package.

**Background:** [development.md](development.md), `run-tests.sh`.

**Why this rank:** testers who become contributors send changes, and nothing checks them without you.

- [ ] (recommended) One `macos-latest` workflow on pull requests and pushes to `main`: install MacAdmins Python 3.15 from its release package, check the package's signature, run `./run-tests.sh`. Actions pinned by commit SHA, with `permissions: contents: read`.
- [ ] No CI for now. CONTRIBUTING says the maintainer runs the tests.

Notes:

### Priority 3: everything else

#### The Apple light's full `softwareupdate --list` scan every 30 minutes

The Apple light runs every 30 minutes, 48 times a day, and each run asks Apple's servers through `softwareupdate --list`, which reviewers called the largest resource cost on a laptop. Background: [decision 36, light cadences](decisions.md#36-cache-windows-follow-churn-light-cadences-follow-awareness), [Light 1: Apple](daemon.md#light-1-apple). Why this rank: a cost on battery, not a wrong verdict.

- [ ] (recommended) A full scan only when the last one is over 6 hours old, and `softwareupdate --list --no-scan`, which reads the last scan with no network, in between. The light still runs every 30 minutes, and XProtect and SOFA keep their cadence.
- [ ] Move the whole Apple light to every 6 hours.
- [ ] Keep every 30 minutes.

Notes:

#### A total download budget on a low data connection

On a low data connection, the third-party light skips a recipe whose last download was over 200 MiB (`LowDataSkipThresholdMB`). Six recipes of 150 MiB each all pass, so one run can move 900 MiB. Background: [decision 57, low data connections](decisions.md#57-on-a-low-data-connection-the-checks-that-download-skip-a-recipe-whose-last-download-was-large). Why this rank: only a Mac on a metered connection meets it.

- [ ] (recommended) A budget for the whole run: no new recipe check starts once the run's expected downloads reach 200 MiB, and the rest are listed as skipped.
- [ ] Keep the per-recipe limit only.

Notes:

#### A recipe match you rejected is still checked

`~/Library/Application Support/Downtimer/autopkg-recipe-approvals.json`, beside the recipe map `autopkg-recipe-map.json`, holds your answer for each fuzzy recipe match. A rejection stops `--bootstrap` from making an override, and nothing else: an override already in AutoPkg's overrides folders is checked whatever the file says, so the third-party square judges an app against a recipe you rejected. There is no workflow in the app, only editing that file by hand. Your earlier note: this could be the Mac of an IT person who keeps overrides for their management tooling, not for this Mac's own apps, and the whole AutoPkg onramp needs work. Background: [the approvals to-do](design-blockage-and-todos.md#t64--review-autopkg-recipe-matches-in-the-app-and-let-a-rejection-skip-the-check). Why this rank: it misleads only a Mac with an override someone rejected, and you rated the to-do low urgency.

- [ ] (recommended) Build the to-do: each match in the *AutoPkg overrides* row gets *Approve*, *Reject* and another recipe to choose, written to the approvals file, and a rejected match's override is skipped by the checks and listed as not compared, "recipe rejected".
- [ ] Leave the checks as they are, and the guide says a rejection only stops Downtimer from making an override.
- [ ] First detect management tooling (Munki, Jamf) and treat its overrides as not this Mac's, then decide.

Notes:

#### Download counts, and an opt-in profile

Downtimer counts nothing today. MunkiAdmin 1.3.0 asked once at launch to send a system profile (app and OS version, locale, CPU, GPU, model, RAM and free disk) on every launch, and 1.6.0 removed it, saying users' privacy mattered more than the statistics. Background: [What Downtimer reads, stores and sends](getting-started.md#what-downtimer-reads-stores-and-sends). Why this rank: useful to know how many testers there are, and nothing is broken without it.

- [ ] (recommended) Raw counts only: read Cloudflare's request counts for the versioned disk image paths. Nothing in the app changes.
- [ ] Also an opt-in profile on the feed request: one prompt, the fields listed, off by default, with the privacy section and `SECURITY.md` updated.
- [ ] Neither.

Notes:

#### Six removal-safety trade-offs in the Git light

Each is built and makes the Git light withhold a removal or clone command rather than risk local work. Background: [decision 175, submodule history](decisions.md#175-submodule-history-is-removed-only-after-every-submodule-was-read-and-holds-nothing-and-what-each-holds-is-named), [decision 176, a remote URL's credential](decisions.md#176-a-remote-urls-credential-is-removed-before-it-is-stored-logged-or-handed-over), [decision 177, a receipt that also installed another bundle](decisions.md#177-a-receipt-that-also-installed-another-bundle-is-kept-when-an-app-is-removed), [Light 2: Git](daemon.md#light-2-git). Why this rank: each costs a missing command, never a wrong verdict.

1. A checkout with any linked worktree reads `unknown`, with no *Remove from disk* command and no Trash command for a duplicate. The alternative reads each worktree's own state and withholds only when one holds work, about 2 more git launches per worktree per run.
2. A sparse checkout reads `unknown`, because every path outside its cone is marked skip-worktree. The alternative ignores skip-worktree while `core.sparseCheckout` is on and looks only for assume-unchanged.
3. Removing a command-line tool whose package also installed an app hands over no command. The alternative hands over `rm` of the tool's own files, without `pkgutil --forget`.
4. With *Fetch first* on, the fetch is `git fetch --no-recurse-submodules -- <the branch's remote>`, never plain `git fetch`, so a stored error can be scrubbed against that one remote's URL.
5. A remote whose URL holds a credential gets a clone command only when the credential-free URL reaches the same path. A global `url."git@github.com:".insteadOf https://github.com/` gives a login-relative path, so the clone command is withheld. The alternative treats `owner/repo.git` and `/owner/repo.git` as one on github.com, gitlab.com and bitbucket.org only.
6. A permission-only change at the top level of a checkout with `core.fileMode=false` reads clean, so `rm -rf` loses only that permission bit. The alternative reads file modes there too, and fails the Git light over a change `git status --short` does not show.

- [ ] (recommended) Keep all six as built.
- [ ] Change the ones named in Notes to their alternative.

Notes:

#### Dead scripts: what command the row hands over

A script on the search path whose `#!` interpreter is gone, such as the 11 of 12 shims in `~/Library/Python/3.10/bin` that a Munki Python upgrade left naming a 3.10 that no longer exists, is to be listed and never fail a light (your answer). Background: [the dead-scripts to-do](design-blockage-and-todos.md#t57--remove-executable-code-whose-interpreter-is-gone). Why this rank: cleanup, not a verdict.

- [ ] (recommended) The owner's own uninstall when one is known, else a move to the Trash: `<live python> -m pip uninstall <dist>` when a pip `RECORD` names the file, `mv <file> ~/.Trash/` when nothing does, plus `pkgutil --forget <id>` once every file a receipt lists is gone.
- [ ] Always a move to the Trash.
- [ ] Always `rm`.

Notes:

#### Dead scripts: where the scan looks

Background as in the question above. Why this rank: cleanup, not a verdict.

- [ ] (recommended) The search path the third-party light already records, plus `~/Library/Python/*/bin`. Both are read today without walking the disk.
- [ ] That, plus the virtualenvs `GitHookToolVirtualenvs` lists, which also finds a venv whose base Python was removed.
- [ ] That, plus every `bin` folder under the Git light's folders, a walk of each one every run.

Notes:

#### Xcode outside the App Store: where the newest version comes from

`/Applications/Xcode.app` installed from a download, not the App Store, is compared with nothing. On 2026-12-21 this Mac had 27.0 while 27.3 had shipped on 2026-12-14, and no light said so. Background: [the Xcode to-do](design-blockage-and-todos.md#t56--xcode-installed-outside-the-app-store-is-never-checked-for-updates). Why this rank: one app, for developers only.

- [ ] (recommended) The Xcode Releases list, `https://xcodereleases.com/data.json`: no Apple ID, one conditional fetch per Apple run, and the row names it as a third-party source.
- [ ] Apple's developer download listing, which needs a signed-in Apple ID session and so cannot run unattended.
- [ ] Don't check Xcode, and close the to-do.

Notes:

#### Xcode outside the App Store: what a behind Xcode does

Background as in the question above. Why this rank: one app, for developers only.

- [ ] (recommended) Fails the Apple light after the usual cooldown, with `xcodes install <version>`, and says the download needs your Apple ID in a browser.
- [ ] Listed only, failing nothing, since Xcode updates are large and a version may be held on purpose.

Notes:

#### The Terraform row for one provider at differing versions

The row that listed one provider locked at different versions across your lock files (for example `aws` 6.70 in one folder and 6.75 in another) was removed when pre-commit and Terraform became opt-in per repository. You did not ask for that removal. Background: [the hidden pre-commit and Terraform items](design-blockage-and-todos.md#t58--handle-the-pre-commit-and-terraform-items-downtimer-does-not-show-yet). Why this rank: only repos ticked in the *Tools* column.

- [ ] (recommended) Bring it back for repos ticked in the *Tools* column, failing nothing, with `terraform init -upgrade` in the older folder.
- [ ] Leave it removed, since differing versions across folders are often on purpose.

Notes:

#### Xcode's simulators, device support, previews and build products: which become rows

Measured on this Mac on 2026-12-24: `~/Library/Developer/CoreSimulator/Devices` 30 GB, an iOS 27.3 simulator runtime 8.3 GB, `~/Library/Developer/Xcode/iOS DeviceSupport` 7 GB, `~/Library/Developer/Xcode/UserData/Previews` 2.8 GB and `~/Library/Developer/Xcode/DerivedData` 2.2 GB. None is a row. Background: [decision 136, each build and tool cache is its own optional category](decisions.md#136-each-build-and-tool-cache-is-its-own-optional-category-with-its-own-threshold-and-orphans-at-any-size). Why this rank: disk space, for developers only.

- [ ] (recommended) All five, each an optional row over its own size threshold.
- [ ] Only DerivedData and iOS DeviceSupport, the two that are pure caches.
- [ ] None.

Notes:

#### Xcode's simulators and caches: what command each row hands over

Background as in the question above. Why this rank: disk space, for developers only.

- [ ] (recommended) Xcode's own tool where there is one, the Trash otherwise: `xcrun simctl delete unavailable`, `xcrun simctl delete <id>` per simulator, `xcrun simctl --set previews delete all`, `xcrun simctl runtime delete <id>`, and `mv` to `~/.Trash` for DerivedData and iOS DeviceSupport. `simctl` also updates its device list, which `rm` leaves stale.
- [ ] `rm -rf` for all of them.

Notes:

#### Xcode's simulators: how they are listed

Neither a simulator's `device.plist` nor `xcrun simctl list devices -j` records when it last booted, so "unused for 90 days" cannot be read. Why this rank: disk space, for developers only.

- [ ] (recommended) Every simulator by size, largest first, each with its own `xcrun simctl delete <id>`.
- [ ] By the newest file date in each simulator's data folder, labeled "last changed", never "last used".

Notes:

#### An app with an AutoPkg recipe that also updates itself

ChatGPT, behind on this Mac, is offered only `autopkg run local.install.ChatGPT`, though it has Sparkle built in. 8 of the 13 apps with a recipe here have their own updater. Background: [decision 111, a self-updating app's channel is its own updater](decisions.md#111-a-self-updating-apps-channel-is-its-own-updater-and-an-install-for-it-is-the-deepest-side-quest). Why this rank: the recipe command works, so this is a choice of path.

- [ ] (recommended) Both: *Open App* first (`open -a ChatGPT`), so the vendor's updater runs, then the `autopkg run` line as the second step.
- [ ] The recipe only, one path for every recipe app.

Notes:

#### A Munki-managed app that is behind

Zentral Munki Enrollment and the other Munki rows explain in prose and offer no command. Background: [Light 3: Third-party](daemon.md#light-3-third-party). Why this rank: only Macs that Munki manages.

- [ ] (recommended) Offer `open munki://updates`, which Managed Software Center registers, so one click opens its pending updates.
- [ ] Keep prose only, since Munki's updates are IT's to schedule.

Notes:

#### A command-line tool whose name matches a Munki item for another product

The `claude` command-line tool is filed as Munki-managed because Munki manages the *Claude* desktop app, so it is never compared and `claude update` is never offered. Munki items still match by name as well as by path. Background: [Light 3: Third-party](daemon.md#light-3-third-party). Why this rank: one tool on Macs that Munki manages.

- [ ] (recommended) Match Munki items by the files their receipts install, never by name alone. `claude` becomes a tool Downtimer compares, offered `claude update`.
- [ ] Keep name matching, with a hand-kept exception list that starts with `claude`.

Notes:

#### Data folders named for the product, not the bundle ID

An app's removal finds `Application Support/com.example.App`, not `Application Support/VirtualBuddy`, `…/Zed`, `…/JetBrains` or `…/GitHub Desktop`, and the row's *Kept:* note reads as complete. Background: [decision 133, an app's removal lists what it keeps](decisions.md#133-an-apps-removal-takes-what-runs-the-bundle-and-its-receipt-and-lists-what-it-keeps). Why this rank: a note's wording, and nothing is deleted wrongly.

- [ ] (recommended) The *Kept:* note ends "folders named for the product, not its ID, not checked". Nothing new is deleted.
- [ ] Match the app's display name exactly, listed separately as "likely".

Notes:

#### A `SofaFeedURL` other than the default

The macadmins osquery extension downloads the SOFA feed itself, from its own default URL. Downtimer passes `SofaFeedURL` only as a filter on the rows' URL, so any other value gives no rows and the Apple square reports no SOFA answer. Background: [the SOFA feed to-do](design-blockage-and-todos.md#t59--make-a-non-default-sofafeedurl-reach-the-sofa-extension). Why this rank: only a Mac that sets a SOFA mirror.

- [ ] (recommended) Pass the setting to the extension through its `MACADMINS_SOFA_FEED_URL` environment variable, measured with a loopback feed.
- [ ] Remove `SofaFeedURL` from the release query, and the documentation says the extension's own setting decides.

Notes:

#### Which AutoPkg settings get fields next

31 AutoPkg keys are listed by key under *Advanced* in Settings → All Settings, with no field. Each is a one-line change once chosen. Background: [the Settings to-do](design-blockage-and-todos.md#t10--every-setting-a-person-is-expected-to-change-is-discoverable-in-the-settings-window). Why this rank: the keys are reachable with `defaults write` today.

- [ ] (recommended) None until a tester asks for one.
- [ ] The ones named in Notes.

Notes:

#### The Low Power Mode reading on your Mac

A footprint run records whether Low Power Mode was on, and the third-party light postpones its heavy checks while it is. The reading has never been taken on battery and on the adapter after `./build.sh`, so `conditions.low_power` is unproven. A VM has no battery. Background: [the footprint to-do](design-blockage-and-todos.md#t8--downtimers-own-footprint-per-light-and-stage-a-notice-for-a-flaky-source-and-low-power-mode). Why this rank: one reading, and nothing else waits on it.

- [ ] (recommended) Take it when convenient: after `./build.sh`, run a third-party check once on battery with Low Power Mode on and once on the adapter, and say so in Notes.
- [ ] Skip it until a tester reports a problem.

Notes:

#### An email contact in `security.txt`

`SECURITY.md` and `site/.well-known/security.txt` name GitHub's private vulnerability reporting form as the only contact. Background: [decision 187, security reports](decisions.md#187-security-reports-go-to-githubs-private-reporting-and-only-the-newest-nightly-is-supported). Why this rank: the form already works.

- [ ] (recommended) The form only.
- [ ] Add a `Contact: mailto:<address>` line, with the address in Notes.

Notes:

## Decided, not built yet

Each was answered and has no build yet. None needs a decision.

- **[*Run … light* on a heading whose re-check can only answer unknown](design-blockage-and-todos.md#t49--every-finding-heading-can-be-re-checked-and-its-outcome-line-says-what-changed)**, such as *Apple updates* or *Munki-managed*.
- **[Dimmed *not checked* headings](design-blockage-and-todos.md#t4--make-what-cannot-be-measured-visible-in-the-window)** for scope-check folders not scanned, apps whose signing could not be read, and categories not checked. The *CLI tools* one is built.
- **[Side quests' leftovers](design-blockage-and-todos.md#t3--side-quests-split-the-window-into-main-quests-side-quests-and-checked):** *Re-check This* in the Side Quests panel, the menu's wording for side quests, and the wheel's brief.
- **[The Help pages' look](design-blockage-and-todos.md#t5--replace-helps-coming-soon-with-a-help-book-that-works-offline):** headings set apart from the text, images and a background.
- **[Translatable descriptions](design-blockage-and-todos.md#t18--the-daemons-text-is-english-prose-the-app-cannot-translate):** keys for descriptions, command notes, light summaries and verification rows, as titles and failure reasons have.
- **[Dead scripts listed, failing nothing](design-blockage-and-todos.md#t57--remove-executable-code-whose-interpreter-is-gone):** the list itself, once its command and scope above are answered.
- **[The hook-tool processor in arubdesu-recipes](design-blockage-and-todos.md#t35--absorb-an-external-pre-commit-tool-check-and-fan-version-discovery-into-processors)** that reports each pre-commit hook tool's upstream release.
- **[*Check for Updates…* in the application menu](design-blockage-and-todos.md#t63--put-check-for-updates-in-the-application-menu-and-name-the-build-before-installing-it)**, with the window that names a build before it installs. The open part is the question above.
- **[No cookie from the updater](design-blockage-and-todos.md#t60--send-no-cookie-from-the-updater)** and **[a copied command with a credential marked concealed](design-blockage-and-todos.md#t62--copy-a-command-with-a-credential-as-concealed-and-for-this-mac-only)**, review findings with one fix each.

## Where it stands

Status as of 2026-12-28:

| Area | State |
| --- | --- |
| The three lights, the Resolutions window, Settings, re-check | built. Every Python and Swift test passes under managed_python3, with ruff, ty, `mypy --strict`, the docs audit and the latest redirect's `node --test` |
| Open items in `design-blockage-and-todos.md` | 64 numbered items. Each one's **Status** line says whether it is open, built with edges left, or waiting on a condition |
| Signing, notarizing and publishing | `tools/release.sh` publishes each nightly: a notarized and stapled app, its zip and its disk image under `releases/<version>/<build>/`, the pointer `releases/latest.json`, a git tag and a GitHub release, with the nightly feed at `https://upd8s.downtimer.jp.net/index.xml` naming it and `Downtimer.dmg` linked from the splash page. The newest is `0.1.0 (20261227.1320)`. `tools/release_feed.py --remove <build>` takes a bad nightly out of the feed. Gatekeeper accepted the notarized builds in a clean VM, and an update staged, restarted and was kept there. A forced rollback has not run yet, which is blocker 1 |
| De-identification | done: the tree was scrubbed on 2026-12-24, and the repository was recreated with one commit and made public, so no earlier history exists on GitHub |
| License | MIT, in `LICENSE`, and copied into the bundle by `build.sh`, with Thrift's Apache-2.0 LICENSE and NOTICE from `third-party/thrift/` in `Contents/Resources/third-party/thrift/` |
| Security, privacy and changes | [SECURITY.md](../SECURITY.md) has private reporting through GitHub and the supported version (the newest nightly), and `site/.well-known/security.txt` names it. [getting-started.md](getting-started.md)'s *What Downtimer reads, stores and sends* names the hosts it asks and what stays on the Mac, and the splash page summarizes it. [CHANGELOG.md](../CHANGELOG.md) lists each release. Private vulnerability reporting is on in the repository's settings |
| Setup for someone new | [getting-started.md](getting-started.md) covers one person on one personal Mac: the five tools, the disk image, the prompts with a screenshot of each, the first run, updates and privacy. Setup's tools rerun the squares they feed within seconds of arriving. `docs/deployment.md` covers a managed deployment |

## Before release

One blocker is left. Left undone, it leaves a new user with an update and a rollback that nobody has watched work on a Mac like theirs.

### 1. Install a signed release on a clean Mac, and force a rollback against a test feed

Install the published `Downtimer.dmg` on clean macOS VMs that never had a development build, following [getting-started.md](getting-started.md) from the start. Every computer that has run a development build has stale Login Items and TCC records that hide first-install failures, so this is the only test of:

- Gatekeeper's answer to the disk image and the app, from a Safari download, because `curl` sets no quarantine attribute
- the consent prompts, and whether `/usr/bin/git --version` from the Apple agent raises the Command Line Tools dialog. Watch for that before the guide's step 1 installs the Command Line Tools, because once they are installed the dialog cannot appear: on that VM, install AutoPkg, MacAdmins Python and Downtimer first, let an Apple check run (*Run all checks*), and only then run `xcode-select --install`
- agent registration on a first install
- an update and *Restart to Update*
- a forced rollback

Which macOS versions, who runs the VM and who makes the test builds are the [priority 2 questions](#priority-2-what-blocks-other-work-or-automated-tests) above.

**The clean-Mac VMs.** [`tools/clean_mac_vm.sh`](../tools/clean_mac_vm.sh) sets them up with Tart, as [Clean-Mac test VMs](build-and-delivery.md#clean-mac-test-vms) describes: `base` makes a base once per macOS release from Apple's IPSW, which AutoPkg fetches (macOS 27.3.1 now), with the account, automatic login and Remote Login provisioned and no click in the VM's window, `new <name>` clones the newest base for each test, `install <name> [zip URL]` installs a build, and `timeline <name>` prints the updater's log lines, its files and the restart time.

**What the clean-Mac runs found, 2026-12-26.** In a VM made from an image with no MacAdmins Python and no developer tools, `0.1.0 (20261224.0757)` rolled back every update, because its own watcher counted probes that cannot run without an interpreter as a failed health check. From `20261226.0149` on, a copy with no interpreter reports itself unprobed, and the watcher judges that healthy. In a VM made from Apple's macOS 27.3.1 IPSW, with every Setup tool installed, `20261226.0149` found `20261226.1050` through its automatic look, installed it, and the watcher kept it. The CHANGELOG's known issue tells a `20261224.0757` user to install a newer build by hand.

The tests that still count are an install of the newest nightly on a Mac without MacAdmins Python and its update to the next build, which shows the watcher judging an unprobed copy healthy, then the forced rollback below.

**The update and the rollback use a test feed, never the public one.** A broken build in `https://upd8s.downtimer.jp.net/index.xml` would be staged by every installed copy, and a copy with `UpdateAutoRestart` on would take the rollback path nobody has proven. So the public feed, the `releases/` archives and `Downtimer.dmg` stay untouched, and the test happens on each VM only.

Everything that needs the release key or the checkout is done on the signing Mac. The key never leaves it, and the VM gets only zips and feed files.

1. On the signing Mac, make two signed, notarized builds newer than the installed one, each with its own build number, the broken one's higher, so it is the newer item. Make sure no `BUILD_VERSION` is exported in that shell, because one exported value would give both the same number and the broken item would replace the healthy one in the feed. Each run needs the same signing settings as a release in [docs/releasing.md](releasing.md), with the same release key, or it stops before building with exit 4. `--local` needs no `WRANGLER`. Each is a `--local` run, which builds, signs, notarizes and staples, makes the zip and the disk image in `build/release`, and stops before any feed, upload, tag or GitHub release, with no `CHANGELOG.md` section, `gh`, GitHub or update-host check needed and a dirty tree allowed (the build is marked `-mod`). Give each run its own stamp, taken when it starts. For the healthy build: `BUILD_VERSION="$(date -u +%Y%m%d.%H%M)" SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/Documents/downtimer-release/ed25519-seed tools/release.sh --local`. Then make a build that fails its health check, for example with a daemon module that raises on import, so the interpreter probe fails, and run the same command at least a minute after the first started, so its stamp is higher. Each ends with exit 0 and prints the zip's path. Copy each zip out before the next run, which empties that folder, and undo the daemon edit as soon as the broken build is made.
2. Still on the signing Mac, make two feeds with the loopback URL the VM will serve them from, each in its own folder, in a new folder outside the checkout. `release_feed.py` writes into the folder `--feed` names and does not create it. `healthy/index.xml` names the healthy zip only. `broken/index.xml` names both, so it is made from a copy of the first:

   ```bash
   WORK="$(mktemp -d)"
   ```

   ```bash
   mkdir -p "$WORK/healthy" "$WORK/broken"
   ```

   ```bash
   /usr/local/bin/managed_python3 tools/release_feed.py --key <release key> --archive <healthy zip> --url http://127.0.0.1:8765/<healthy zip name> --feed "$WORK/healthy/index.xml"
   ```

   ```bash
   cp "$WORK/healthy/index.xml" "$WORK/broken/index.xml"
   ```

   ```bash
   /usr/local/bin/managed_python3 tools/release_feed.py --key <release key> --archive <broken zip> --url http://127.0.0.1:8765/<broken zip name> --feed "$WORK/broken/index.xml"
   ```

3. Copy both zips and the two feed folders to the VM, and nothing else. On the VM, put both zips and `healthy/index.xml` in one folder and serve it with `/usr/local/bin/managed_python3 -m http.server 8765 --bind 127.0.0.1 --directory <folder>`. Not `/usr/bin/python3`: on a Mac without the Command Line Tools it is a stub that raises their install dialog, which is one of the things this test watches for. The updater accepts plain `http` only from the loopback addresses, so nothing outside the VM can serve it.
4. Point that copy at it with `defaults write com.github.arubdesu.downtimer UpdateFeedURL http://127.0.0.1:8765/index.xml`. The updater reads the feed a minute after launch and then every 24 hours, so restart the menu bar app after every change to the setting or the feed: `launchctl kickstart -k "gui/$UID/com.github.arubdesu.downtimer.app"`. Watch the healthy build stage, choose *Restart to Update*, and check that it runs.
5. Replace the served `index.xml` with `broken/index.xml`, restart the menu bar app again, and choose *Restart to Update*. Watch the previous build come back, and the broken build land in `refused.json` in `.Downtimer-update.noindex`.
6. `defaults delete com.github.arubdesu.downtimer UpdateFeedURL` returns the copy to the feed it sealed.

Record the results in decisions *An update swaps beside the app under all three run locks, and keeps one previous version* and *A failed update is rolled back by the previous version's own executable*, which list what is not yet measured, App Management's answer to the rename among them. Until the rollback passes, the site and the guide say the rollback is designed but not yet tested on a clean Mac.

### What is no longer a blocker

**Private vulnerability reporting.** `SECURITY.md` and `site/.well-known/security.txt` name GitHub's private vulnerability reporting form as the contact, and `gh api repos/arubdesu/downtimer/private-vulnerability-reporting` answers `{"enabled":true}`, so *Security > Report a vulnerability* exists.

**A setup path for someone who is not a Mac admin.** The lights need five tools, and a personal Mac usually has one of them. A missing tool does not fail its light on a fresh install: by [decision 59](decisions.md#59-a-missing-tool-degrades-a-light-on-a-fresh-install-and-fails-it-on-an-existing-one), the Apple light and the third-party light run everything that does not need the missing tool, pass *as far as checked*, and name what they did not check. A Mac that already ran Downtimer fails the light under `dependencies` instead, because there the missing tool is a regression. How a degraded light is drawn is the first question above.

| Tool | Needed by | Without it, on a fresh install |
| --- | --- | --- |
| MacAdmins Python (`managed_python3`) | every light: it runs the daemon | nothing runs, and the menu bar shows the setup triangle |
| osquery (`osqueryi`) | Apple light; the disuse check of light 3 | the Apple light skips SOFA and says so, and light 3 reports without disuse |
| the macadmins osquery extension | Apple light | the Apple light skips SOFA and says so |
| AutoPkg | third-party light | light 3 runs no recipe, asks each app's own feed, says what it did not check, and the menu bar shows the setup triangle |
| git from the Command Line Tools | git light, which is off until turned on | the git light fails under `dependencies` |

The rest of the setup path is built: [getting-started.md](getting-started.md) for one person on one Apple silicon Mac, the setup triangle and the Setup tab with each missing tool and what it unlocks, the setup bar, the Git light off by default (`GitLightEnabled`) with `~/Library/AutoPkg/RecipeRepos` as its one default folder, and the squares a tool feeds checked again within seconds of the tool arriving. AutoPkg is the minimum for the third-party light, which is why there is no switch to turn that light off. Left: following the guide on a Mac with none of the tools, which is blocker 1's clean install.

## Near-term, before or beside release

- **[Downtimer's own footprint](design-blockage-and-todos.md#t8--downtimers-own-footprint-per-light-and-stage-a-notice-for-a-flaky-source-and-low-power-mode), recorded and graph-ready.** Network, energy, CPU and memory per light and stage, kept as history in `footprint.json`, so what Downtimer costs is observable. Version 1 is built. Left: the Low Power Mode reading above and the flaky-source notice.

## After release

Ordered by what a user would notice first. Each item is already in `design-blockage-and-todos.md` with its decisions.

1. **T3 · Side quests:** the leftovers listed under [Decided, not built yet](#decided-not-built-yet), from the plan and baseline in [ux-guided-flow.md](ux-guided-flow.md).
2. **T4 · Show what cannot be measured,** as a state beside findings and *Checked*.
3. **T14 · The accessibility pass beyond the icon,** including the SwiftUI sidebar's focus ring and VoiceOver reading, which the tests cannot see.
4. **T42 · The on-screen checks the SwiftUI ports could not measure:** a table scrolling to a linked repo, columns scrolling sideways, the pressed and focused look of the sidebar's categories, and text selection in the About window.
5. **Node runtimes and project dependencies, through the supply-chain tables.**
   - **What exists:** light 3's `cli-tools` inventory sees only the `node` first on `$PATH`. `~/bin/node` links into `~/.nvm/versions/node/v26.13.1`, so it is nvm's, and it is compared against nodejs.org's newest release (26.14.0, measured 2026-12-04) and blocks the light with nvm's own `nvm install` and the re-pointed `~/bin` links as its command, never a recipe. It does not see other Node versions nvm keeps, `npm`'s global packages, or project `node_modules`. It cannot tell whether a Node came from the approved source: nvm records no mirror on disk, so the row says the download uses nodejs.org unless `NVM_NODEJS_ORG_MIRROR` names the approved one.
   - **What to build:** read supply-chain tables through the shared osquery session as the macadmins extension ships them. `mcp_servers`, `go_modules` and `terraform_providers` are upstream. Tables for npm, pnpm, yarn and bun lockfiles, PyPI environments, and runtimes in home and `PATH` directories are not yet upstream. Terraform provider and pre-commit pin currency does not wait on any of this: it runs as AutoPkg audit recipes in arubdesu-recipes, which read lock files and configs directly, so it depends on no osquery table. Project-scoped findings are grouped by pin, not by computer. The first such pin is this repository's own wrangler in `workers/latest-redirect`, which `tools/release.sh` and Dependabot watch until then.
6. **The rest,** in the order `design-blockage-and-todos.md` gives them: the measured efficiency work (T31, T26, T40), the upstream contributions (every one is in `docs/open-sourcing.md`, which T29, T30 and T37 point to), and the edges of built features (T22, T19, T38, T39, T44), listed one by one because a range stops meaning anything once the queue is reordered.
