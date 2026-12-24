# Resolution ranking: expert, effort and impact

This file is the operator's to edit. It decides three things about every category of work: whether doing it takes expert knowledge, how much effort it takes, and how much it buys. The side quests wheel weights its picks from it. The Expert switch in the Resolutions title bar reads this file too: with Expert off it hides every row that does not block a light when this table's **Expert** column or one of the code's own rules marks it expert. Those rules are `ExpertKnowledge` in `ResolutionTitlebar.swift`, listed in the generated block below with what they mark beyond this table. The wheel uses the same rule: a blocking row is on the wheel when either marks it expert, and the *Never land on an expert row while Expert is off* rule below drops what they mark. The categories are the ones `daemon/categories.py` declares; *Confirmed* categories (`apple-bundled`, `in-house`) have no work and are not listed.

The values below are a first proposal. Change any cell. **Expert** is `[x]` or `[ ]`. **Effort** is 1 (one command or click), 2 (a few steps, or something to read first) or 3 (research, authoring, or a conversation upstream). **Impact** is 3 (clears or keeps clear a failing light), 2 (closes a real gap that no light fails for) or 1 (tidiness: disk, duplicates, history).

| Category | Kind of work | Expert | Effort | Impact | Why |
| --- | --- | --- | --- | --- | --- |
| `dependencies` | Set up a tool a check needs | [ ] | 2 | 3 | the first thing a new user does; never hidden behind Expert |
| `apple-updates` | Install what Software Update offers | [ ] | 2 | 3 | a restart, nothing to learn |
| `mac-app-store` | Update in the App Store | [ ] | 1 | 3 | one click |
| `git-repos` | Pull, switch back to the default branch, or commit | [x] | 1 | 2 | git is the expert half of downtimer |
| `duplicate-recipe-repos` | Remove a recipe repo checked out twice | [x] | 1 | 1 | disk |
| `reference-clones` | Swap a fat clone for a shallow one | [x] | 2 | 1 | disk, and the clone is someone else's project |
| `terraform` | Move a provider pin to the newer release | [x] | 2 | 2 | a code change in a repo |
| `pre-commit` | Move a hook pin to the newer release | [x] | 1 | 2 | `pre-commit autoupdate` |
| `autopkg-repos` | Add the recipe repo | [x] | 1 | 3 | autopkg is the hardest tool to configure |
| `autopkg-overrides` | Make the `.install` override | [x] | 2 | 3 | trust review comes with it |
| `autopkg-recipes` | Contribute a recipe | [x] | 3 | 1 | authoring and an upstream PR |
| `autopkg-updates` | Run the override that installs the update | [x] | 1 | 3 | the download is already cached |
| `recipe-feeds` | Point the override at the app's own feed | [x] | 2 | 2 | edits an override |
| `autopkg-checks` | Repair a recipe check that reached no verdict | [x] | 3 | 2 | usually a recipe or credential problem |
| `jetbrains-toolbox` | Update through Toolbox | [ ] | 1 | 3 | one click |
| `pkg-receipts` | Update a package nothing else watches | [x] | 2 | 2 | an autopkg run per package |
| `self-updating` | Open the app; its updater installs | [ ] | 1 | 3 | the app does the work |
| `staged-updates` | Remove a staged update older than the app | [ ] | 1 | 2 | one removal |
| `rosetta` | Switch to the arm64 build | [x] | 2 | 2 | edits an override |
| `autopkg-cache` | Clear AutoPkg's cache | [x] | 1 | 1 | disk |
| `bazel-cache` | Clear a Bazel output base | [x] | 1 | 1 | disk |
| `go-cache` | Clear Go's build cache | [x] | 1 | 1 | disk |
| `pip-cache` | Clear pip's cache | [x] | 1 | 1 | disk |
| `npm-cache` | Clear npm's cache | [x] | 1 | 1 | disk |
| `unused-apps` | Remove an app nobody opens | [ ] | 1 | 2 | unpatched code gone |
| `app-leftovers` | Remove what a removed app left behind | [x] | 1 | 1 | disk, and the data is gone if you reinstall |
| `cli-tools` | Update a tool on PATH | [x] | 2 | 2 | depends on who installed it |
| `cli-tool-repos` | Add the repo a tool's recipe is in | [x] | 1 | 1 | makes a version checkable |
| `munki-managed` | Run Managed Software Center for the newer version munki has waiting | [ ] | 1 | 2 | the team's updater does the work |
| `carafe` | Run Managed Software Center, or `brew upgrade` a formula marked Mine | [ ] | 1 | 2 | carafe installs through munki |
| `workbrew` | Let Workbrew update it, or `brew upgrade` a package marked Mine | [ ] | 1 | 2 | the team's updater does the work |
| `brewfile` | `brew upgrade` a formula your Brewfile declares | [x] | 1 | 2 | Homebrew, and the Brewfile puts it back |

## Any row is expert when its command contains

In this table, a category's box decides most rows, and these command words make any row expert, whatever its category's box says (for the wheel; the title bar's switch has its own criteria, above), because they change the Mac in ways a beginner should choose deliberately:

- `sudo`
- `rm -rf`

## How the wheel sorts

Tick the rules you want; the wheel applies them top to bottom.

- [x] A row that clears a failing light outranks every row that does not.
- [x] Then lower effort before higher effort.
- [x] Then higher impact before lower impact.
- [ ] Then the row that closes the most findings in one visit.
- [ ] Never land on an expert row while Expert is off.

<!-- generated by tools/expert_rules.py --write: edits between these markers are lost -->

## The code's expert rules, beside this table

Generated from `ExpertKnowledge.rules` in `app/Sources/Downtimer/ResolutionTitlebar.swift` and the table above by `python3 tools/expert_rules.py --write`; the docs audit fails when it is out of date. A row is expert when the table above marks it **or** one of these rules matches its command, in the Resolutions window, its title bar and the Side Quests window alike. The Expert switch's help lists the same rules and, for the report on screen, the rows they mark that the table does not.

| Rule | Pattern | Beyond this table |
| --- | --- | --- |
| runs as root | `(^\s*\|[;&\|(]\s*)sudo\s` | nothing: the table's command word `sudo` marks the same commands |
| writes an AutoPkg override | `\bautopkg\s+make-override\b` | a row in a category whose Expert box is empty, when its command matches: `dependencies`, `apple-updates`, `mac-app-store`, `jetbrains-toolbox`, `self-updating`, `staged-updates`, `unused-apps`, `munki-managed`, `carafe`, `workbrew` |
| edits an AutoPkg override | `PlistBuddy\s+-c\s+['"]?(Set\|Add)\s` | a row in a category whose Expert box is empty, when its command matches: `dependencies`, `apple-updates`, `mac-app-store`, `jetbrains-toolbox`, `self-updating`, `staged-updates`, `unused-apps`, `munki-managed`, `carafe`, `workbrew` |
| rewrites a remote | `\bgh\s+repo\s+sync\b` | a row in a category whose Expert box is empty, when its command matches: `dependencies`, `apple-updates`, `mac-app-store`, `jetbrains-toolbox`, `self-updating`, `staged-updates`, `unused-apps`, `munki-managed`, `carafe`, `workbrew` |
| removes a directory tree | `\brm\s+-rf\s` | nothing: the table's command word `rm -rf` marks the same commands |
| removes a checkout | `\bworktree\s+remove\b` | a row in a category whose Expert box is empty, when its command matches: `dependencies`, `apple-updates`, `mac-app-store`, `jetbrains-toolbox`, `self-updating`, `staged-updates`, `unused-apps`, `munki-managed`, `carafe`, `workbrew` |

<!-- /generated by tools/expert_rules.py -->
