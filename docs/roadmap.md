# Roadmap: release first, improve after

This is what stands between the current tree and a first release that someone outside this team can install, and what waits until after. It owns release readiness. The open design decisions it points to live in [design-blockage-and-todos.md](design-blockage-and-todos.md). What downtimer does on a Mac somebody else manages is in [work-mac.md](work-mac.md).

A release here means a signed, notarized package from a public repository, which a person who is not a Mac admin can install and understand by following one document.

## Where it stands

Status as of 2026-11-24:

| Area | State |
| --- | --- |
| The three lights, the Resolutions window, Settings, re-check | built; 2208 Python tests under managed_python3 and 616 Swift tests pass, with ruff, ty, `mypy --strict` and the docs audit |
| Open items in `design-blockage-and-todos.md` | 34 numbered items; each one's **Status** line says whether it is open, built with edges left, or waiting on a condition |
| Signing and notarizing | `build.sh` signs with `SIGNING_IDENTITY`, `notarize.sh` submits and staples a package, and `tools/release.sh` notarizes and staples the app, its zip and its disk image and publishes them to the nightly feed. It has run only as `--dry-run`. No notarized build has been verified on a computer that never had a development build |
| De-identification | the tracked tree is scrubbed (2026-12-24); the existing history is not, so this repository is squashed to one commit in place before it is made public (item 1) |
| License | MIT, in `LICENSE`, and copied into the bundle by `build.sh`, with Thrift's Apache-2.0 LICENSE and NOTICE from `third-party/thrift/` in `Contents/Resources/third-party/thrift/` (done 2026-12-24) |
| Setup for someone new | [getting-started.md](getting-started.md) covers one person on one personal Mac: the five tools, the disk image, the prompts and the first run. `docs/deployment.md` covers a managed deployment |

## Before release

These are blockers. Each one, left undone, either exposes something that should not be public or leaves a new user with a failing light and no way to make sense of it.

### 1. De-identify the source and the history

**The tree is scrubbed (2026-12-24).** The tracked tree names nothing internal: `in_house_team_ids` defaults to empty, the pre-commit tool checker is the `GitPreCommitCheckerPath` preference with no default, and the fixtures and documents use generic placeholders. `rg -i` over the tracked files for the employer's name, its Team ID, its host names, the operator's account name and home paths, and the Cloudflare account and zone IDs returns nothing; the untracked `docs/coverage-gaps.md` and `notes/` are not published. Anecdotes measured on one managed Mac name the software generically, such as `<vendor>_turbo` for a management agent's munki item. Kept on purpose: the operator's public developer identity (`arubdesu` and Team ID `4H5SXJ6NRT`), the operator's public forks on GitHub, and the public R2 bucket `downtimer-uwotm8s`. The version is 0.1.0 in `build.sh` and `packaging/build-info.plist`. What downtimer does on a managed Mac is described generically in [work-mac.md](work-mac.md).

**The step left is the repository's history,** which names the employer. Decided 2026-12-24 (operator): there is no fresh repository. This repository, `arubdesu/downtimer`, is squashed in place, in this order:

1. The scrubbed tree becomes one commit on `main`.
2. Force-push it.
3. Ask GitHub Support to purge the cached old commits, which stay reachable by hash until then.
4. Make the repository public.

Every local branch or worktree based on the old history must be rebased onto the new commit or recreated, because it shares no history with it. GitHub's state, read on 2026-12-24: only `main`, no pull requests, issues, tags, releases or Actions runs, the wiki off and no forks, so nothing else on GitHub keeps an old commit. The operator runs these steps by hand; nothing in this repository runs them.

### 2. Produce and verify one notarized release

Run `tools/release.sh` signed, which notarizes and staples the app and its disk image, or build with `SIGNING_IDENTITY`, run `munkipkg packaging` and notarize the package with `notarize.sh`; then install on a clean macOS VM that never had a development build. Verify with `docs/deployment.md` step 4. This is the only test of Gatekeeper's answer, the PPPC requirements and agent registration on a first install, because every computer that has run a development build has stale Login Items and TCC records that hide first-install failures.

### 3. A setup path for someone who is not a Mac admin

The lights need five tools, and a personal Mac usually has one of them. A missing tool fails its light closed, as rule 1 requires. The app side of a first run is built: a fresh install draws two squares and a setup triangle rather than three failing squares, the Git light is opt-in, and Settings opens on a Setup tab that says what each missing tool would unlock (decision *A setup state may take a shape other than a square*). The daemon's half, each light answering with less when a tool is missing rather than failing outright, is T1's degraded checks.

| Tool | Needed by | Without it |
| --- | --- | --- |
| git from the Command Line Tools | git light | the git light fails under `dependencies` |
| MacAdmins Python (`managed_python3`) | every light: it runs the daemon | nothing runs |
| osquery (`osqueryi`) | Apple light; the disuse check of light 3 | the Apple light fails; light 3 reports without disuse |
| the macadmins osquery extension | Apple light | the Apple light fails |
| AutoPkg | third-party light | the third-party light fails under `dependencies` |

Three things make that manageable without changing the rules:

- **A getting-started document. Written 2026-12-24:** [getting-started.md](getting-started.md), for one person on one Apple silicon Mac on macOS 13 or later. It covers what the app does, the five tools in order with their official links and the command that confirms each, installing the disk image into `~/Applications`, the consent prompts, what the first run shows and how updates arrive. Left: follow it on a Mac that has none of the tools, which is item 2's clean install. `deployment.md` stays the document for managed fleets.
- **A first-run state for a missing tool. Built on the app side.** The app probes the tools itself at launch and on every refresh, at the paths `dependencies.DEPENDENCIES` names, because with `managed_python3` missing no daemon runs. While one is missing the middle position is a triangle, a △ menu row names each missing tool and what adding it unlocks and opens Settings → Setup, and each light's submenu has a dimmed hint for its own. Left: the daemon's degraded checks (T1), and a measured count in each hint once those checks can state one.
- **A way to turn a light off. Built for the Git light.** `GitLightEnabled` is off by default; off, the Git light draws no square and runs no check, so it makes no claim, which keeps rule 2. Turning it on is under Settings → Setup → *Advanced*, with the list of folders it walks. Left: whether light 3 can be turned off the same way for a person who does not use AutoPkg, which the degraded checks may make unnecessary, and how both relate to the essentials settings (T2).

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
   - **What to build:** read supply-chain tables through the shared osquery session as the macadmins extension ships them. `mcp_servers`, `go_modules` and `terraform_providers` are upstream; tables for npm, pnpm, yarn and bun lockfiles, PyPI environments, and runtimes in home and `PATH` directories are not yet upstream. Terraform provider and pre-commit pin currency does not wait on any of this: it runs as AutoPkg audit recipes in arubdesu-recipes, which read lock files and configs directly, so it depends on no osquery table. Project-scoped findings are grouped by pin, not by computer.
7. **The rest,** in the order `design-blockage-and-todos.md` gives them: the measured efficiency work (T31, T26, T40), the upstream contributions (every one is in `docs/open-sourcing.md`, which T29, T30 and T37 now point to), and the edges of built features (T22, T19, T38, T39, T44; T23 and T24 closed 2026-12-18, T55 built 2026-12-20), listed one by one because a range stops meaning anything once the queue is reordered.

## How to use this document

Work through *Before release* in order: de-identification comes first because everything after it is published. Remove an item from this document when it is done, and move anything that turns into a design decision into `design-blockage-and-todos.md`.
