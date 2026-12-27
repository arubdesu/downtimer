# Roadmap: release first, improve after

This is what stands between the current tree and a first release that someone outside this team can install, and what waits until after. It owns release readiness. The open design decisions it points to live in [design-blockage-and-todos.md](design-blockage-and-todos.md). What downtimer does on a Mac somebody else manages is in [work-mac.md](work-mac.md).

A release here means a signed, notarized package from a public repository, which a person who is not a Mac admin can install and understand by following one document.

## Where it stands

Status as of 2026-12-25:

| Area | State |
| --- | --- |
| The three lights, the Resolutions window, Settings, re-check | built. 2879 Python tests under managed_python3 and 858 Swift tests pass, with ruff, ty, `mypy --strict`, the docs audit and the latest redirect's `node --test` |
| Open items in `design-blockage-and-todos.md` | 62 numbered items. Each one's **Status** line says whether it is open, built with edges left, or waiting on a condition |
| Signing, notarizing and publishing | `tools/release.sh` has run for real. It published 0.1.0, build `20261224.0757`, on 2026-12-24: a notarized and stapled app, its zip and its disk image, with the nightly feed at `https://upd8s.downtimer.jp.net/index.xml` naming it, and `Downtimer.dmg` linked from the splash page. Gatekeeper and `stapler validate` accept the published disk image. Later releases go under `releases/<version>/<build>/` with the pointer `releases/latest.json`. On 2026-12-26 Gatekeeper accepted the notarized `20261224.0757` in a clean VM, and its update to `20261226.0149` staged, restarted and was rolled back, as blocker 1 records. The update from `20261226.0149` and a forced rollback have not run yet, which is blocker 1 |
| De-identification | done: the tree was scrubbed on 2026-12-24, and the repository was recreated with one commit and made public, so no earlier history exists on GitHub |
| License | MIT, in `LICENSE`, and copied into the bundle by `build.sh`, with Thrift's Apache-2.0 LICENSE and NOTICE from `third-party/thrift/` in `Contents/Resources/third-party/thrift/` |
| Security, privacy and changes | [SECURITY.md](../SECURITY.md) has private reporting through GitHub and the supported version (the newest nightly), and `site/.well-known/security.txt` names it, which the site serves only from its next deploy: today that URL answers with the home page. [getting-started.md](getting-started.md)'s *What Downtimer reads, stores and sends* names the hosts it asks and what stays on the Mac, and the splash page summarizes it. [CHANGELOG.md](../CHANGELOG.md) lists each release. Private vulnerability reporting is on in the repository's settings (`{"enabled":true}` on 2026-12-26) |
| Setup for someone new | [getting-started.md](getting-started.md) covers one person on one personal Mac: the five tools, the disk image, the prompts, the first run, updates and privacy. `docs/deployment.md` covers a managed deployment |

## Before release

One blocker is left. Left undone, it leaves a new user with an install path, an update and a rollback that nobody has watched work on a Mac like theirs.

### 1. Install a signed release on a clean Mac, and force a rollback against a test feed

Install the published `Downtimer.dmg` on clean macOS VMs that never had a development build, one on macOS 13 and one on the newest macOS, following [getting-started.md](getting-started.md) from the start. Every computer that has run a development build has stale Login Items and TCC records that hide first-install failures, so this is the only test of:

- Gatekeeper's answer to the disk image and the app
- the consent prompts, and whether `/usr/bin/git --version` from the Apple agent raises the Command Line Tools dialog. Watch for that before the guide's step 1 installs the Command Line Tools, because once they are installed the dialog cannot appear: on that VM, install AutoPkg, MacAdmins Python and Downtimer first, let an Apple check run (*Run all checks*), and only then run `xcode-select --install`
- agent registration on a first install
- an update and *Restart to Update*
- a forced rollback

**The clean-Mac VMs.** [`tools/clean_mac_vm.sh`](../tools/clean_mac_vm.sh) sets them up with Tart, as *Clean-Mac test VMs* in [build-and-delivery.md](build-and-delivery.md#clean-mac-test-vms) describes: `base` makes a base once per macOS release from Apple's IPSW, which AutoPkg fetches (macOS 27.3.1 now), with the account, automatic login and Remote Login provisioned and no click in the VM's window, `new <name>` clones the newest base for each test, `install <name> [zip URL]` installs a build, and `timeline <name>` prints the updater's log lines, its files and the restart time. A macOS 13 VM is not set up yet, and its base would need Setup Assistant by hand.

**What the first clean-Mac run found, 2026-12-26.** In a VM made from the vanilla image, which has no MacAdmins Python and no developer tools:

- Gatekeeper rejected the notarized `0.1.0 (20261224.0757)` until *Allow applications from: App Store & Known Developers* was chosen, and then accepted it as `source=Notarized Developer ID`. The image ships with assessments off, and from macOS 15 that choice cannot be made from the command line. The app was downloaded with `curl`, which sets no quarantine attribute, so a Safari download is still the first-download test.
- The update to `20261226.0149` staged in `/Applications/.Downtimer-update.noindex/` and *Restart to Update* appeared in the Resolutions window's title bar. After the click, the old copy logged `installed; restarting` and the new copy's first line came 0.87 seconds later.
- About 71 seconds after the restart, the watcher rolled the update back (`rolledBack("build 20261226.0149's probes did not finish within 60s")`), `refused.json` listed `20261226.0149`, and the installed build was `20261224.0757` again. The previous build judges an update with its own watcher, by decision *A failed update is rolled back by the previous version's own executable*, and `20261224.0757` predates the no-interpreter handling: on a Mac without MacAdmins Python its probes never answer within its 60-second deadline, and its watcher counts that as a failed health check. From `20261226.0149` on, a copy with no interpreter reports itself unprobed, and the watcher judges that healthy.
- So a `20261224.0757` install on a Mac without MacAdmins Python rolls back every update and refuses it, and the fix is to install a newer build by hand. Rollback itself worked, but against the wrong verdict.

**What the second clean-Mac run found, 2026-12-26.** In a VM made from Apple's macOS 27.3.1 IPSW, with every Setup tool installed, `20261226.0149` found `20261226.1050` through its automatic look, since it has no manual check, and installed it, and the fixed watcher kept it. `20261226.0149` was then pulled from the feed, R2 and GitHub.

The tests that still count are an install of `20261226.1050` on a Mac without MacAdmins Python and its update to the next build, which shows the watcher judging an unprobed copy healthy, then the forced rollback below.

**The update and the rollback use a test feed, never the public one.** A broken build in `https://upd8s.downtimer.jp.net/index.xml` would be staged by every installed copy, and a copy with `UpdateAutoRestart` on would take the rollback path nobody has proven. So the public feed, the `releases/` archives and `Downtimer.dmg` stay untouched, and on each VM only:

Everything that needs the release key or the checkout is done on the signing Mac. The key never leaves it, and the VM gets only zips and feed files.

1. On the signing Mac, make two signed, notarized builds newer than the installed one, each with its own build number, the broken one's higher, so it is the newer item. Make sure no `BUILD_VERSION` is exported in that shell, because one exported value would give both the same number and the broken item would replace the healthy one in the feed. Each run needs the same signing settings as a release in [docs/releasing.md](releasing.md), with the same release key, or it stops before building with exit 4; `--local` needs no `WRANGLER`. Each is a `--local` run, which builds, signs, notarizes and staples, makes the zip and the disk image in `build/release`, and stops before any feed, upload, tag or GitHub release, with no `CHANGELOG.md` section, `gh`, GitHub or update-host check needed and a dirty tree allowed (the build is marked `-mod`). Give each run its own stamp, taken when it starts. For the healthy build: `BUILD_VERSION="$(date -u +%Y%m%d.%H%M)" SIGNING_IDENTITY="Developer ID Application: Allister Banks (4H5SXJ6NRT)" NOTARY_PROFILE=downtimer UPDATE_KEY_FILE=~/Documents/downtimer-release/ed25519-seed tools/release.sh --local`. Then make a build that fails its health check, for example with a daemon module that raises on import, so the interpreter probe fails, and run the same command at least a minute after the first started, so its stamp is higher. Each ends with exit 0 and prints the zip's path. Copy each zip out before the next run, which empties that folder, and undo the daemon edit as soon as the broken build is made.
2. Still on the signing Mac, make two feeds with the loopback URL the VM will serve them from, each in its own folder, in a new folder outside the checkout. `release_feed.py` writes into the folder `--feed` names and does not create it. `healthy/index.xml` names the healthy zip only. `broken/index.xml` names both, so it is made from a copy of the first:

```
WORK="$(mktemp -d)"
```

```
mkdir -p "$WORK/healthy" "$WORK/broken"
```

```
/usr/local/bin/managed_python3 tools/release_feed.py --key <release key> --archive <healthy zip> --url http://127.0.0.1:8765/<healthy zip name> --feed "$WORK/healthy/index.xml"
```

```
cp "$WORK/healthy/index.xml" "$WORK/broken/index.xml"
```

```
/usr/local/bin/managed_python3 tools/release_feed.py --key <release key> --archive <broken zip> --url http://127.0.0.1:8765/<broken zip name> --feed "$WORK/broken/index.xml"
```

3. Copy both zips and the two feed folders to the VM, and nothing else. On the VM, put both zips and `healthy/index.xml` in one folder and serve it with `/usr/local/bin/managed_python3 -m http.server 8765 --bind 127.0.0.1 --directory <folder>`. Not `/usr/bin/python3`: on a Mac without the Command Line Tools it is a stub that raises their install dialog, which is one of the things this test watches for. The updater accepts plain `http` only from the loopback addresses, so nothing outside the VM can serve it.
4. Point that copy at it with `defaults write com.github.arubdesu.downtimer UpdateFeedURL http://127.0.0.1:8765/index.xml`. The updater reads the feed a minute after launch and then every 24 hours, so restart the menu bar app after every change to the setting or the feed: `launchctl kickstart -k "gui/$UID/com.github.arubdesu.downtimer.app"`. Watch the healthy build stage, choose *Restart to Update*, and check that it runs.
5. Replace the served `index.xml` with `broken/index.xml`, restart the menu bar app again, and choose *Restart to Update*. Watch the previous build come back, and the broken build land in `refused.json` in `.Downtimer-update.noindex`.
6. `defaults delete com.github.arubdesu.downtimer UpdateFeedURL` returns the copy to the feed it sealed.

Record the results in decisions *An update swaps beside the app under all three run locks, and keeps one previous version* and *A failed update is rolled back by the previous version's own executable*, which list what is not yet measured, App Management's answer to the rename among them. Until the rollback passes, the site and the guide say the rollback is designed but not yet tested on a clean Mac.

### What is no longer a blocker

**Private vulnerability reporting.** `SECURITY.md` and `site/.well-known/security.txt` name GitHub's private vulnerability reporting form as the contact. The repository had it off on 2026-12-25, and on 2026-12-26 `gh api repos/arubdesu/downtimer/private-vulnerability-reporting` answered `{"enabled":true}`, so *Security > Report a vulnerability* exists. An email `Contact` line beside the form is the operator's choice, and none is given yet.

**A setup path for someone who is not a Mac admin.** The lights need five tools, and a personal Mac usually has one of them. A missing tool no longer fails its light on a fresh install: by decision *A missing tool degrades a light on a fresh install and fails it on an existing one*, the Apple light and the third-party light run everything that does not need the missing tool, pass *as far as checked*, and name what they did not check. A Mac that already ran Downtimer fails the light under `dependencies` instead, because there the missing tool is a regression.

| Tool | Needed by | Without it, on a fresh install |
| --- | --- | --- |
| MacAdmins Python (`managed_python3`) | every light: it runs the daemon | nothing runs, and the menu bar shows the setup triangle |
| osquery (`osqueryi`) | Apple light; the disuse check of light 3 | the Apple light skips SOFA and says so, and light 3 reports without disuse |
| the macadmins osquery extension | Apple light | the Apple light skips SOFA and says so |
| AutoPkg | third-party light | light 3 runs no recipe, asks each app's own feed, and says what it did not check |
| git from the Command Line Tools | git light, which is off until turned on | the git light fails under `dependencies` |

The rest of the setup path is built: [getting-started.md](getting-started.md) for one person on one Apple silicon Mac, the setup triangle and the Setup tab with each missing tool and what it unlocks, the setup bar, and the Git light off by default (`GitLightEnabled`). Left: following the guide on a Mac with none of the tools, which is blocker 1's clean install, and whether light 3 can be turned off for a person who does not use AutoPkg (T2).

## Near-term, before or beside release

- **T8 · Downtimer's own footprint, recorded and graph-ready.** Network, energy, CPU and memory per light and stage, kept as history in `footprint.json`, so what downtimer costs is observable and transparent. Set as a near-term priority on 2026-12-15; its Low Power Mode and flaky-source halves can follow.

## After release

Ordered by what a user would notice first. Each item is already in `design-blockage-and-todos.md` with its decisions.

1. **T3 · Side quests:** main quests, side quests and *Checked* in the Resolutions window, from the plan and baseline in [ux-guided-flow.md](ux-guided-flow.md). This is the largest improvement to how the app reads.
2. **T2 · Essentials settings:** one preference that fixes most settings, for people who do not want to tune 77 of them.
3. **T4 · Show what cannot be measured,** as a state beside findings and *Checked*.
4. **T14 · The accessibility pass beyond the icon,** including the SwiftUI sidebar's focus ring and VoiceOver reading, which the tests cannot see.
5. **T42 · The on-screen checks the SwiftUI ports could not measure,** now that every candidate is ported: a table scrolling to a linked repo, columns scrolling sideways, the pressed and focused look of the sidebar's categories, and text selection in the About window.
6. **Node runtimes and project dependencies, through the supply-chain tables.**
   - **What exists:** light 3's `cli-tools` inventory sees only the `node` first on `$PATH`. `~/bin/node` links into `~/.nvm/versions/node/v26.13.1`, so it is nvm's, and it is compared against nodejs.org's newest release (26.14.0, measured 2026-12-04) and blocks the light with nvm's own `nvm install` and the re-pointed `~/bin` links as its command, never a recipe. It does not see other Node versions nvm keeps, `npm`'s global packages, or project `node_modules`. It cannot tell whether a Node came from the approved source: nvm records no mirror on disk, so the row says the download uses nodejs.org unless `NVM_NODEJS_ORG_MIRROR` names the approved one.
   - **What to build:** read supply-chain tables through the shared osquery session as the macadmins extension ships them. `mcp_servers`, `go_modules` and `terraform_providers` are upstream; tables for npm, pnpm, yarn and bun lockfiles, PyPI environments, and runtimes in home and `PATH` directories are not yet upstream. Terraform provider and pre-commit pin currency does not wait on any of this: it runs as AutoPkg audit recipes in arubdesu-recipes, which read lock files and configs directly, so it depends on no osquery table. Project-scoped findings are grouped by pin, not by computer. The first such pin is this repository's own wrangler in `workers/latest-redirect`, which `tools/release.sh` and Dependabot watch until then.
7. **The rest,** in the order `design-blockage-and-todos.md` gives them: the measured efficiency work (T31, T26, T40), the upstream contributions (every one is in `docs/open-sourcing.md`, which T29, T30 and T37 now point to), and the edges of built features (T22, T19, T38, T39, T44; T23 and T24 closed 2026-12-18, T55 built 2026-12-20), listed one by one because a range stops meaning anything once the queue is reordered.

## How to use this document

Work through *Before release* in order. Remove an item from this document when it is done, and move anything that turns into a design decision into `design-blockage-and-todos.md`.
