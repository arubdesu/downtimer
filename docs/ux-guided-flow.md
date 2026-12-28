# Guided flow: where the work comes from, and how the window should lead through it

This is the proposal for reshaping the Resolutions window around the work, and the map it starts from. It owns three things: why each kind of work appears, the categories that work falls into, and the plan to separate what a light needs from what is extra credit. What the interface does today is in [ux-status.md](ux-status.md); the decisions this plan still needs are in [design-blockage-and-todos.md](design-blockage-and-todos.md) under *T3 · Side quests*; each task's command and walkthrough is in [common-downtime-tasks.md](common-downtime-tasks.md).

## Why the work exists

A Mac gets its software from several managers, and none of them knows about the others. Each one is right about its own corner and silent about the rest, so the gaps between them are where software goes stale without anyone being told. Downtimer checks each manager against its upstream, names the gap, and hands over the command that closes it. It never runs that command, because the person at the keyboard decides when their computer changes.

Each light watches its own managers and turns what it finds into a few kinds of work. One chart per light, read top to bottom:

```mermaid
flowchart TD
    su["Software Update"] --> apple["Apple light"]
    mas["App Store"] --> apple
    apple --> appleUpdate["Update"]
    apple --> appleSetup["Set up"]
    apple --> appleConfirmed["Confirmed"]
```

```mermaid
flowchart TD
    remotes["git remotes and forks"] --> git["Git light"]
    pins["pinned hooks and providers"] --> git
    git --> gitSync["Sync"]
    git --> gitRemove["Remove"]
```

```mermaid
flowchart TD
    autopkg["AutoPkg recipes"] --> third["Third-party light"]
    vendors["vendor feeds and self-updaters"] --> third
    loose["installers, copies and tools on PATH"] --> third
    third --> thirdUpdate["Update"]
    third --> thirdSetup["Set up"]
    third --> thirdRepair["Repair"]
    thirdUpdate ~~~ thirdRemove["Remove"]
    thirdSetup ~~~ thirdContribute["Contribute"]
    thirdRepair ~~~ thirdConfirmed["Confirmed"]
    third --> thirdRemove
    third --> thirdContribute
    third --> thirdConfirmed
```

The kinds of work:

- **Update:** a newer release is waiting.
- **Sync:** a checkout or pin is behind its upstream.
- **Set up:** the tooling cannot reach the update yet.
- **Repair:** a check could not reach a verdict.
- **Remove:** something stale or duplicated is on disk.
- **Contribute:** no recipe exists, so write one.
- **Confirmed:** checked, nothing to do.

## The categories, by light and by kind of work

Every finding belongs to one category. `daemon/categories.py` declares each one with its light and whether its findings block that light by default; a resolver can override that per finding, which is how `git-repos` has both kinds. *Blocks* means the light fails until the work is done. `test_the_guided_flow_map_names_every_category` fails if a category is added to `categories.py` and not to this table.

| Light | Category | Kind of work | Blocks by default | Walkthrough key |
| --- | --- | --- | --- | --- |
| Apple | `dependencies` | Set up: a tool a check needs is missing or refused | yes | `fix-dependency` |
| Apple | `apple-updates` | Update: Software Update offers it | yes | `install-apple-updates` |
| Apple | `mac-app-store` | Update: the App Store offers it | yes | `install-app-store-updates` |
| Apple | `apple-bundled` | Confirmed: Apple signs it as system software | no | none |
| Git | `git-repos` | Sync: off the default branch, behind, or with uncommitted work | yes | `git-default-branch` |
| Git | `duplicate-recipe-repos` | Remove: a recipe repo checked out twice | no | `duplicate-recipe-repo` |
| Git | `reference-clones` | Remove: someone else's project cloned with more history than it needs | no | `shallow-clone-swap` |
| Git | `terraform` | Sync: a provider pin behind the registry, for a repo ticked in the *Tools* column | no | `terraform-pins` |
| Git | `pre-commit` | Sync: a hook pin or hook tool behind upstream, for a repo ticked in the *Tools* column | no | `precommit-pins` |
| Third-party | `autopkg-repos` | Set up: the recipe repo is not added | yes | `create-install-overrides` |
| Third-party | `autopkg-overrides` | Set up: no `.install` override yet, or one autopkg refuses until it is trusted again | yes | `create-install-overrides` |
| Third-party | `autopkg-recipes` | Contribute: no recipe installs it | no | `author-install-recipe` |
| Third-party | `autopkg-updates` | Update: downloaded and waiting | yes | `install-downloaded-update` |
| Third-party | `recipe-feeds` | Update: the recipe reads an older feed than the app declares | yes | `stale-recipe-feed` |
| Third-party | `autopkg-checks` | Repair: a recipe check reached no verdict | yes | `fix-failed-recipe-check` |
| Third-party | `jetbrains-toolbox` | Update: through Toolbox | yes | `toolbox-update` |
| Third-party | `pkg-receipts` | Update: a package nothing else watches; Remove, not blocking: the receipt of a package whose software is gone | yes | `update-package` |
| Third-party | `self-updating` | Update: through the app's own updater | yes | `self-updater` |
| Third-party | `staged-updates` | Remove: a Squirrel update staged older than the installed copy | yes | `remove-staged-update` |
| Third-party | `rosetta` | Update: an install that runs under Rosetta and has an arm64 build; Side quest, not blocking: an arm64-only build a universal one could be | yes | `switch-to-arm64-build` |
| Third-party | `autopkg-cache` | Remove, not blocking: AutoPkg's own cache over its size threshold, cleared per recipe by `autopkg clear-cache <identifier>`, or whole | no | `clear-autopkg-cache` |
| Third-party | `bazel-cache` | Remove, not blocking: a Bazel output base whose checkout is gone, at any size, and live ones while Bazel's root is over its threshold | no | `clear-build-cache` |
| Third-party | `go-cache` | Remove, not blocking: Go's build cache over its threshold, `go clean -cache` | no | `clear-build-cache` |
| Third-party | `pip-cache` | Remove, not blocking: pip's cache over its threshold, `pip cache purge` | no | `clear-build-cache` |
| Third-party | `npm-cache` | Remove, not blocking: npm's cache over its threshold, `npm cache clean --force` | no | `clear-build-cache` |
| Third-party | `unused-apps` | Remove: unpatched code nobody opens | yes | `remove-unused-apps` |
| Third-party | `app-leftovers` | Remove, not blocking: a folder or preference file a removed app left, named for no installed bundle id and with an exact owner; Remove: a launchd job whose program is gone, or a privileged helper whose app is gone | no | `remove-app-leftovers` |
| Third-party | `cli-tools` | Update: a tool on PATH behind upstream; Set up, not blocking: one an `.install` override would keep current | yes | `stale-cli-on-path` |
| Third-party | `cli-tool-repos` | Contribute: a tool from a repo nobody added | no | `stale-cli-on-path` |
| Third-party | `munki-managed` | Apps munki enforces, confirmed; its items with a newer version waiting, run Managed Software Center | no | `managed-package` |
| Third-party | `carafe` | Formulae munki installs with carafe; Mine hands one to you | no | `managed-package` |
| Third-party | `workbrew` | Formulae and casks in a prefix Workbrew owns; Mine hands one to you | no | `managed-package` |
| Third-party | `brewfile` | Your Brewfile's formulae behind: `brew upgrade` | no | `managed-package` |
| Third-party | `in-house` | Confirmed: built here, no upstream to compare | no | none |

## What the window shows now, measured

The window draws every light, then each light's findings in cost order, then each finding's *About this check* line and its items. Every finding opens expanded, and *Confirmed fine* opens collapsed. Optional findings are dimmed and marked, so they read as grey text among the work.

**Since 2026-12-15 the *About this check* line is gone:** its prose is part of the finding heading's pane, where a category click and a status-menu entry both land, so the measurements below describe the outline before that change.

From the `resolutions.json` on the development Mac on 2026-11-24:

| Measure | Count |
| --- | --- |
| Findings | 23 |
| Findings that block a light | 5, with 13 items |
| Optional findings: actionable, not blocking | 16, with about 111 items |
| Informational findings: nothing to do yet (GitHub's rate limit, the App Store's 1-day grace) | 2 |
| *Confirmed fine* groups | 13 |
| Lines drawn on opening, with every finding expanded | about 174 |
| Of those, lines that are blocking work | 18 |

So the work a light is failing for is about one line in ten, and it sits between findings that are optional. `pre-commit` alone has five separate findings: pins behind, pins unreadable, pins frozen, a major line behind, and hook cache sprawl. Each brings its own *About this check* line. Since 2026-12-21 it has at most four, none blocking: pins behind, hook tools whose interpreter is gone, hook tools behind, and cache sprawl; the rest are counted, not shown (decision *A pre-commit or Terraform item is shown only when downtimer knows its fix*).

The nesting does not follow what a person is trying to do. Light, then finding, then item is the daemon's structure. A person's question is *what do I have to do, what can I do if I have time, and what did the checks do*. Each *About this check* line is a child of its finding, so the prose explaining a finding is one disclosure triangle deeper than the commands it explains. The four kinds of answer (blocking, optional, waiting and confirmed) are told apart by dimming and a qualifier rather than by where they are.

## The plan: main quests, side quests, and what was checked

Split the window into three views by what a finding asks of the person. The split is already in the data: every finding has `blocks_light` and `actionable`, so the first step changes the app only, not the daemon.

| View | What goes in it | Rule from the data |
| --- | --- | --- |
| **Main quests** | the work a light is failing for, and nothing else | `blocks_light` is true |
| **Side quests** | work worth doing that no light waits on: extra credit for anyone who wants a complete or perfect computer | `blocks_light` is false and `actionable` is true |
| **Checked** | what the checks looked at and found fine, and what is waiting on someone else | the `verifications`, plus findings with `actionable` false |

The name *side quests* is deliberate. It tells a person that these do not count toward the lights, that skipping them is fine, and that doing them is a choice rather than a duty. That is the honest framing of rule 1 in AGENTS.md: a light fails only for something with a known resolution, so everything else must look like it is optional.

```mermaid
flowchart TD
    open(["Open the window"]) --> main{"Main quests: anything a light is failing for?"}
    main -->|"yes"| quest["One finding at a time: what it is, the command, its walkthrough"]
    quest --> copy(["Copy the command and run it yourself"])
    copy --> recheck(["Re-check this"])
    recheck --> answer{{"Cleared, still open, or could not tell"}}
    answer -->|"cleared"| moved{{"The light's reason closes; the square changes when its last reason does"}}
    answer -->|"still open or could not tell"| quest
    moved --> main
    main -->|"no"| lights{"Does every light pass?"}
    lights -->|"yes"| done{{"Every light passes: nothing has to be done"}}
    lights -->|"no"| unlisted{{"A light fails for a reason no finding covers: the menu names it beside the light"}}
    done --> side(["Side quests, if you have the time"])
    done --> checked(["Checked: what the checks looked at and found fine"])
    side --> sideList["Grouped by kind of work, each with what doing it buys"]
    sideList --> copy
```

**Built 2026-12-17.** The three views are not three windows. *Checked* is the collapsed section at the bottom of the Resolutions window's outline, containing the waiting rows and what was found fine. Side quests are the Side Quests window, and the Resolutions window opens on the main quests alone, with *Show All* for the rest. Both windows draw the pane from one pane model, so the first sentence, *More*, the command and the walkthrough read the same in each. Rows are grouped by the repo or app they point at rather than by kind of work, and sorted blocking first, then by the operator's impact minus effort. How each is built is in [app.md](app.md#what-the-outline-contains-and-in-what-order), under *What the outline contains, and in what order*, and the decision is *Resolutions opens on what fails a light, and sorts the rest by easy wins* in [decisions.md](decisions.md).

### What moves where

| In the window now | Where it goes | Why |
| --- | --- | --- |
| Optional findings, dimmed among the blocking ones under each light | **Side quests**: the Side Quests window, grouped by the repo or app they point at (built 2026-12-17). The Resolutions window opens on the blocking rows and *Show All* lists the ▫ rows | grey text among the work asks to be read and then has to be ignored |
| Informational findings, such as the rate limit and the App Store grace window | **Checked**, beside what was found fine, each with its reason (built 2026-12-17) | there is nothing to do, so it is not a quest of either kind |
| *Confirmed fine*, collapsed at the bottom | **Checked**, as the evidence of what the automation did: a section at the bottom of the outline whose label counts everything tracked (built 2026-12-17) | this is the work the checks did for the person, and it is currently the least visible thing in the window |
| *About this check*, a child line under every finding | the finding heading's pane (done 2026-12-15), its first sentence with *More* for the rest (done 2026-12-17), and the walkthrough the ⓘ button opens | the explanation belongs beside the command, not one level below it |
| Several findings of one category, such as the five `pre-commit` findings | grouped by the repo or app they point at instead: one heading per repo or app with two or more findings, in both windows (built 2026-12-17) | one kind of work should be one entry |
| Struck-through findings resolved since the window opened | stays in **Main quests** for the session | it is the confirmation that the thing just fixed was a finding |

An empty Main quests view is not a pass. A light can fail for a reason that never becomes a finding, such as a check that could not run, so the view asks the lights before it says nothing has to be done, as the re-check rule in AGENTS.md requires.

The menubar and the menu change only in wording. The squares and their reasons are already driven by blocking findings alone, and the menu can say *N side quests* in secondary text without counting them as work.

### Showing what the automation does

A person who runs every command by hand still needs to see what the checks did for them. Otherwise they cannot see why the work is worth doing, or that it was finished. Three things make that visible:

- **Every re-check moves through named states:** open, then copied, then re-checked as cleared, still open, or could not tell. The state stays on the finding instead of only in a transient line.
- **Checked counts what was looked at:** for example "53 repos clean and level, 30 packages munki enforces, 8 apps current against upstream". That is the value of the run, stated as measurements.
- **Each side quest states what doing it buys,** in measured terms where the daemon has them: disk reclaimed, unknown versions made knowable, a recipe contributed so the next person's computer is covered.

## Research plan

1. **Baseline, from the current build:** the lines drawn on opening, the lines between opening and the first blocking command, and how many disclosure triangles must be clicked to reach each blocking item. Count from `resolutions.json` fixtures, the same way `LayoutTests` builds the window, so the numbers come from the code and not from screenshots.
2. **Prototype the three views** as a SwiftUI view beside the outline, using the sidebar's model and the same fixtures, behind a setting so the current window stays the default.
3. **Walk three sessions** on the prototype and the current window: a computer with one blocking update, one with no blocking work and many side quests, and one waiting on GitHub's rate limit. Record the time to the first copied command, and whether the person could say afterwards which squares would change and why.
4. **Decide** from those measurements which of the moves above ship, recorded in `docs/decisions.md`. Whatever stays open stays in T3.

**Prototype built:** the Side Quests window, a weighted wheel that lands on one thing and shows its findings in a panel that works as the Resolutions window's pane does. What it does is in [app.md](app.md#the-side-quests-window), under *The Side Quests window*, what it shows in [ux-status.md](ux-status.md), and what is left in T3.

What this plan does not change: the daemon's categories, the lights' rules, and the rule that the app hands over a command and never runs it.
