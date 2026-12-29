# Common downtime tasks

The repeatable work that keeps this Mac's software current. Each task records its trigger, the code that finds it, the command that closes it, and whether it could ever be run for you rather than handed to you. That last field is the point: `resolutions.py` already includes commands, deliberately without running them, and this is the spec for the step after that. Each entry maps onto the fields a future `Remediation` type would need, mirroring the existing `Resolution` TypedDict in `daemon/resolutions.py`.

Code still to write lives in [design-blockage-and-todos.md](design-blockage-and-todos.md). Todos there are `T`-prefixed and tasks here are numbered bare, so a cross-reference can never confuse the two.

## Put the pin audits into service

Tasks 7 and 8 close stale pre-commit and Terraform pins, and both depend on a JSON report written by one of two AutoPkg `.audit` recipes in arubdesu-recipes. Both are published: `autopkg/arubdesu-recipes` contains them from 2026-10-19 (*Add audits for stale Terraform provider and pre-commit hook pins*), autopkg's own checkout was updated the same minute, and `~/Library/AutoPkg/recipe_map.json` resolves both shortnames to `RecipeRepos/com.github.autopkg.arubdesu-recipes/`.

| | State |
| --- | --- |
| Atomic `publish_report` in both auditors | published |
| Published to `autopkg/arubdesu-recipes`, and in autopkg's checkout | yes, 2026-10-19 |
| Terraform report | written 2026-10-14T14:41:08Z: 7 locks, 20 pins, 11 providers; 14 stale, 5 a major line behind. Stale since 2026-10-21T14:41:08Z |
| Pre-commit report | written 2026-09-11T02:21:43Z, past the one-week bound |
| Scheduled | by light 3 since 2026-12-17, once a report is half of `GitMaxReportAgeHours` old; not yet seen in a real run |

### Run the audits

- **Walkthrough key:** `run-pin-audits`

1. If the finding's command is `autopkg make-override …`, run it, then open the new override in `~/Library/AutoPkg/RecipeOverrides` and set its roots input to the folders containing your repos.
2. Run the audit through the override:

   ```bash
   <command>
   ```

3. Press **Re-check This**. It reads the new report. The pins it found appear as their own findings.

#### Why this was flagged

Light 2 reads a JSON report that an AutoPkg audit recipe writes. It does not read the pins itself. The finding appears when that report is missing, older than `GitMaxReportAgeHours` (one week by default), or covers fewer folders than the Git light walks. Light 3 reruns the override at half that age, so the finding usually means light 3 has not been able to: the Mac was asleep, Low Power Mode was on, GitHub refused the pre-commit audit, or no override exists. The suggestion is wrong if the override's roots input does not list the folders that contain your repositories. A report from the published recipe without an override covers only `~/Documents/GitHub`, and the finding stays.

#### Setting up the audits

**Make an override of each audit recipe first, and set the folders containing your repositories in it.** Both recipes default to `~/Documents/GitHub` alone, so run as published they audit that folder and nothing else, and a report from it does not cover any other root light 2 walks. An override stores the roots once, runs on any schedule, and is the same instruction for every operator; it is what light 2's *pin currency has not been measured recently* finding hands over first.

```bash
autopkg make-override TerraformLockAudit.audit
autopkg make-override PreCommitPinAudit.audit
```

Then edit each new override in `~/Library/AutoPkg/RecipeOverrides` (or wherever `RECIPE_OVERRIDE_DIRS` points) and set its roots input to the folders light 2 walks, comma-separated, `~` allowed: `LOCK_SEARCH_ROOTS` in the Terraform one, `CONFIG_SEARCH_ROOTS` in the pre-commit one. Its other inputs:

| Input | Recipe default | Set it to |
| --- | --- | --- |
| `LOCK_SEARCH_ROOTS`, `CONFIG_SEARCH_ROOTS` | `~/Documents/GitHub` | the folders containing your repositories, the same ones as `GitRoots` minus `~/Library/AutoPkg/RecipeRepos` |
| `MAX_DEPTH` | `3` | more, if a config sits deeper than three levels under a root |
| `IGNORE_PROVIDERS`, `IGNORE_REPOS` | empty | anything held back on purpose; it then reports as `ignored` |
| `REPORT_PATH` | empty, meaning the cache directory of whatever runs | leave empty; light 2 finds the override's report on its own |
| `FAIL_ON_STALE` | `false` | `true` only if a stale pin should fail the recipe run itself |

Then run each override by its identifier, which is `local.audit.<Name>` as `make-override` writes it:

```bash
autopkg run local.audit.TerraformLockAudit
autopkg run local.audit.PreCommitPinAudit
```

**The alternative, for a one-off run without an override,** is the published recipe with the roots on the command line, `-k` with one comma-separated list. The finding's note includes this line with the light's own roots filled in:

```bash
autopkg run TerraformLockAudit.audit -k 'LOCK_SEARCH_ROOTS=~/Documents/GitHub, ~/Documents/work'
autopkg run PreCommitPinAudit.audit -k 'CONFIG_SEARCH_ROOTS=~/Documents/GitHub, ~/Documents/work'
```

Neither downloads or installs anything. The Terraform audit needs no credential; the pre-commit audit reads AutoPkg's `GITHUB_TOKEN` preference or `~/.autopkg_gh_token`. AutoPkg names the cache directory after the identifier of what ran, so an override and the published recipe write to different places, and light 2 reads the newest of:

- the override's `REPORT_PATH`, if set
- `~/Library/AutoPkg/Cache/local.audit.TerraformLockAudit/terraform-lock-report.json` (`local.audit.PreCommitPinAudit/pre-commit-pin-report.json`), named after the override's own identifier
- `<AutopkgCacheDir>/local.audit.TerraformLockAudit/terraform-lock-report.json` (and the pre-commit one), downtimer's private cache, where light 3's own run of the override keeps its report
- `~/Library/AutoPkg/Cache/com.github.autopkg.arubdesu-recipes.terraformprovider.audit/terraform-lock-report.json` (`…precommit.audit/pre-commit-pin-report.json`), the published recipe's

`GitTerraformReportPath` and `GitPreCommitReportPath` override all four when set to anything but the published recipe's path, and light 3 then runs no audit of that kind.

**Light 3 runs them once an override exists.** When a report is older than half of `GitMaxReportAgeHours` (3.5 days by default), light 3 runs the override by its identifier after its recipe checks. The pre-commit audit is not run while GitHub's rate limit stands or within six hours of its last attempt, Low Power Mode postpones both, and a run GitHub refused any lookup in never replaces the kept report. Nothing in it fails a light. *Toolchain pins, from the AutoPkg auditors* in [daemon.md](daemon.md#toolchain-pins-from-the-autopkg-auditors) has the steps.

### How a report reaches light 2

0. **Tick the repo first.** Only repos ticked in the *Tools* column of Settings → Repositories (`GitToolchainRepos`, empty by default) are read, and with none ticked light 3 runs no audit. Nothing below ever fails a light or counts as *new* in the menu.
1. **Light 2 reads it on its next run.** `GitPinReportsEnabled` is on by default, and the report is found as described above. The details include each report's headline over the ticked repos and up to twelve stale-pin lines, and the summary gains `N terraform pins behind`.
2. **Every light run rebuilds `resolutions.json`.** The Terraform category has *N provider pins behind the registry*, and pre-commit *N hook pins behind upstream*, each with one item per config or lock and that item's own command (tasks 7 and 8). A pin no known command moves (a major line behind, ahead, frozen, on a private host, or with no upstream answer) is not shown: each finding ends with how many items were left out.
3. **A report is fresh for `GitMaxReportAgeHours`, 168 by default:** one week from its `generated_utc`. An older one stays in light 2's details marked `REPORT IS OLD`, and the category gains `<kind> pin currency has not been measured recently`, with the refresh command.

**What clears *not measured recently*.** A report that is fresh and covers every root the git light walks, read by a report build: the next run of any light, or *Re-check This* on the finding, which re-reads the report. A report written by the bare command covers only `~/Documents/GitHub` and does not clear it, and a missing or unreadable one answers *could not tell*. Only light 2's own run updates its details. The finding never blocks.

### What is left

1. **The items not shown.** Pins and hook tools whose fix downtimer does not know are counted and not shown until a later to-do decides their fix.

### How the two recipes are written

For changing either one, or for writing a third — todo T35's tool-currency auditor is the next one planned. Each rule exists because the alternative fails quietly.

- **Plist XML**, like every recipe in arubdesu-recipes.
- **The identifier decides where the report lands.** AutoPkg derives the cache directory from the identifier of whatever runs, and `pin_reports.py` defaults to the two paths the recipes' identifiers produce. `com.github.autopkg.arubdesu-recipes.precommit.audit` and `com.github.autopkg.arubdesu-recipes.terraformprovider.audit` are therefore part of the contract with downtimer, as is `ParentRecipe` pointing at them: `pin_reports.find_audit_override` finds an override by that field and reads the report from the override's own identifier's directory, so renaming a public identifier moves its report and orphans every override of it.
- **The processor is reached through the shared stub,** as `com.github.arubdesu.shared/<Name>`, which resolves through `SharedProcessors/SharedRecipeStub.recipe`. The stub is already published, so a recipe whose processor file is missing beside it passes `autopkg info` and fails at run time.
- **Every `Input` value is a string, lists included.** AutoPkg substitutes `%VARIABLES%` only inside strings, so an array in `Input` could not be overridden and `autopkg run -k` could not set it. Lists are comma-separated strings the processor splits.
- **Never name the cache-directory variable in `Input`.** Input values are substituted before that key exists, so it resolves to a literal directory with that name. An empty `REPORT_PATH`, defaulted inside the processor, is how the report reaches the cache directory.
- **Download nothing and install nothing.** The report is the artifact, and `FAIL_ON_STALE` defaults to `false` so a stale pin is reported rather than failing the run.
- **The report's vocabulary is shared with downtimer.** Schema 1, and every `pins[].status` value has to appear in one of the `REPORTED` or `QUIET` tuples in `pin_reports.py`. A status in neither is logged as unhandled rather than shown, so adding one means changing both repositories in step.
- **Credentials differ by auditor.** The pre-commit auditor uses AutoPkg's `GITHUB_TOKEN` preference, then `~/.autopkg_gh_token` through `GITHUB_TOKEN_PATH`; unauthenticated, it shares the anonymous 60-request hourly limit, which the last audit fit under with 22 distinct upstream repositories — a margin, not a guarantee. The Terraform auditor needs no credential, and a provider on a private registry host reports as `unchecked_host` rather than as a failure.
- **Write the report atomically**, which both auditors now do.

## Automation verdicts

| Verdict | Meaning |
| --- | --- |
| `auto` | idempotent, reversible, no judgment. Safe unattended. |
| `auto-report` | safe to run, but the output needs reading afterward. |
| `confirm` | needs a human decision per item before running. |
| `never` | destructive or irreversible; only ever a suggestion. |

Confirming a task is *done* is a separate step from doing it, and cheaper than it looks: `resolutions.py --recheck <category>` re-derives one finding from live state rather than re-running the light that produced it. Most categories answer from disk in well under a second. It exits 0 cleared, 1 still open, 2 could not tell — the third covering categories like `autopkg-updates` that genuinely need their light's network round trip.

## Tasks

Every finding in the Resolutions window names one of these by its **Walkthrough key**, and the **ⓘ** button beside the finding's description opens that task's section from the copy of this file inside the app. Each walkthrough has the same layout, which `test_walkthroughs.py` checks: the heading, the key line, numbered steps, a *Why this was flagged* heading that says what the check measured and how to spot a wrong suggestion, then the task's trigger, command and automation verdict. In a walkthrough, `<path>` is the selected item's path, `<name>` its last path component and `<command>` the selected item's command, or the finding's when the item has none; the window fills those in, quoted for the shell. Any other `<placeholder>` is yours to fill.

### 1. Refresh autopkg recipe repos

- **Walkthrough key:** `refresh-recipe-repos`

1. Copy the finding's command and run it: it names only the repos that drifted.

   ```bash
   <command>
   ```

2. Read the output for each repo. A line ending in an error is a repo whose remote moved or rejected the pull; the others updated.
3. A repo the finding lists as *edited in place* is not fixed by `repo-update`. See what was changed before discarding it:

   ```bash
   git -C <path> status
   git -C <path> diff
   ```

4. Press **Re-check This**. Undo is not needed: `repo-update` only fast-forwards the checkout autopkg owns.

#### Why this was flagged

The Git light asks each recipe repo's remote for its newest commit with `git ls-remote`, and compares it with the checkout. A difference means autopkg's copy is behind. When the remote cannot be asked, the light uses the time since the last fetch instead, which says nothing about whether the remote changed. The suggestion is wrong for a repo somebody edited in place: `repo-update` does not discard local edits, so the finding stays until you look at them.

#### Trigger, command and verdict

- **Trigger:** a recipe repo whose local `HEAD` differs from the tip `git ls-remote origin HEAD` reports; only when the remote could not be asked, one not fetched in more than `GitRecipeRepoMaxAgeDays` (default 2).
- **Found by:** the git light, as the `autopkg_recipe_repo` remediation class. It reports two different things under one command: repos behind their remote, and repos edited in place. Only the first is cleared by `repo-update`, so the resolution names which is which.
- **Command:** `autopkg repo-update <org>/<repo>`, naming only what drifted. `all` is a `git pull` per installed repo — 32 of them here — to fix the one that is behind, so the resolution derives the argument from each checkout's `com.github.<org>.<name>` directory rather than offering the bulk form.
- **Verdict:** `auto`. Idempotent, network-only, touches no installed software. The best first candidate for unattended remediation.
- **Failure mode:** a repo whose remote moved fails individually; the others still update. Exit status alone does not tell you which, so parse the output rather than trusting the code.
- **Why the remote's tip and not `behind`:** `behind` compares against remote-tracking refs, which only move when something fetches, and the git light does not fetch, so an untouched repo would report `behind: 0` indefinitely. `ls-remote` asks the remote for its tip and transfers no objects, and a recipe repo is read and never written, so a local `HEAD` that differs means exactly one thing: it is behind. The fetch age — `FETCH_HEAD` mtime, falling back to the reflog for a fresh clone — is kept only for when the remote cannot be asked, because it is a fact about a clock: it fires on every recipe repo at once, since `repo-update` moves them together.
- **What the fallback cannot tell you:** whether upstream actually moved. A repo fetched an hour ago is "fresh" even if a commit landed since, and one untouched for a week may have nothing waiting, which is why the age prompts `repo-update` rather than standing in for the comparison.

### 2. Prune search-path entries whose directory is gone

- **Walkthrough key:** `prune-search-path`

1. List what autopkg searches, one path per line:

   ```bash
   defaults read com.github.autopkg RECIPE_SEARCH_DIRS
   ```

2. Confirm each path the finding names really is gone with `ls -d <path>`.
3. Rewrite the preference with only the paths that exist, keeping their order, then make the preferences daemon drop its cached copy:

   ```bash
   defaults write com.github.autopkg RECIPE_SEARCH_DIRS -array '/first/path' '/second/path'
   killall cfprefsd
   ```

4. Press **Re-check This**. To undo, write the old list back the same way; to restore a repo you wanted, `autopkg repo-add` it.

#### Why this was flagged

Light 3 reads autopkg's `RECIPE_SEARCH_DIRS` preference and looks for each path on disk. A path that is not there finds nothing and makes every recipe lookup slower. The obvious fix, `autopkg repo-add`, is usually wrong: these entries are left over from a move, and cloning them again adds repos nobody asked for. `autopkg repo-delete` cannot remove them either, because it reads a different list. Do not prune a path on a disk that is not connected now.

#### Trigger, command and verdict

- **Trigger:** `RECIPE_SEARCH_DIRS` names a directory that is not on disk.
- **Found by:** `resolutions.resolve_autopkg_repo_drift()`.
- **Command:** rewrite the preference keeping only paths that exist, then `killall cfprefsd`.
- **Verdict:** `auto-report`. The edit is mechanical, but it is a write to a live preference domain that other tooling reads, so propose it.
- **The natural reading of this is wrong, so it is worth naming.** "Repos searched but untracked" suggests `autopkg repo-add`, on the theory that `repo-update` skips them and their recipes rot. Checked against disk, all such entries are *absent* — migration leftovers whose checkouts were never restored. Nothing rots because nothing is there; the cost is that every recipe lookup walks paths that cannot match. Cloning repos nobody asked for is the opposite of the fix.
- **`autopkg repo-delete` cannot do this.** It resolves paths through `get_repo_info`, which only consults `RECIPE_REPOS`, so a search-path-only entry errors with "Can't find an installed repo".
- **`killall cfprefsd` is the load-bearing step.** The daemon serves the domain from memory and will write its cached copy back over a hand edit, silently.
- **Note:** if a pruned repo is one you actually want, `autopkg repo-add` it afterwards. The prune and the re-add are complementary, not alternatives — actively maintained repos are the likeliest to be worth re-cloning.

### 3. Delete orphaned launchers on the search path

- **Walkthrough key:** `remove-orphaned-launchers`

1. Confirm what the launcher names is really gone. For a symlink, `ls -l <path>` shows the target; for a wrapper, `cat <path>` shows the one line it runs:

   ```bash
   ls -l <path>
   cat <path>
   ```

2. If you still want the software, reinstall it rather than removing the launcher: the launcher starts working again on its own.
3. Otherwise run the item's command. It removes the link or script, nothing it names:

   ```bash
   <command>
   ```

4. Press **Re-check This**. A launcher that is gone, or whose target came back, clears.

#### Why this was flagged

Light 3 found a symlink whose target is missing, or a short wrapper script whose one command runs a file that is missing. Usually an app was deleted and its launcher stayed. The check follows a chain of links to its end, so a link to a link to a missing app counts. The suggestion is wrong if the target is on a disk that is not connected now, or if you plan to reinstall the app. In both cases the launcher works again with no change.

#### Trigger, command and verdict

- **Trigger:** on a search-path directory light 3 inventories, a symlink whose chain does not resolve, or a wrapper script whose one command runs an absolute path that is not there. Both usually mean the app a launcher pointed into was deleted and the launcher was not. One here on 2026-12-03: `/usr/local/bin/tailscale`, a two-line `/bin/sh` wrapper running `/Applications/Tailscale.app/Contents/MacOS/tailscale "$@"` with Tailscale.app gone. No dangling symlink on any inventoried directory, and `find ~/bin ~/.local/bin /usr/local/bin -maxdepth 1 -type l ! -exec test -e {} \; -print` agrees.
- **Found by:** `cli_tools.orphans_on`, before discovery, so an orphan is never inventoried as a tool, matched to a recipe or asked about upstream. `resolutions.resolve_orphans` turns the `orphans` list in `cli-tools.json` into a non-blocking `cli-tools` finding, one item per launcher.
- **Command:** `rm <path>` per launcher, or `sudo rm <path>` where the directory is not yours to write — `/usr/local/bin` is `root:wheel 755` here, so the tailscale finding reads `sudo rm /usr/local/bin/tailscale`. No bulk form.
- **Verdict:** `auto-report`. A launcher whose target is absent has no content to lose, and removing it cannot break a working command. Report what was removed: an orphan is evidence of an uninstall, which is worth knowing.
- **What counts as a wrapper:** at most 4 KB, a `sh`, `bash`, `zsh`, `dash` or `ksh` shebang (through `env` too), and exactly one line that is neither blank nor a comment, invoking an absolute path with `exec` optional. A body with `;`, `&`, `|`, a redirect, a substitution or a variable in the program is not one invocation, and is not called an orphan. `/usr/local/bin/git`, `exec /opt/apple-git/bin/git "$@"`, is a wrapper whose target exists, and is a tool.
- **Careful:** test with `[ ! -e ]`, which follows the chain. A link pointing at a link pointing at a missing app is dangling and a naive one-level check calls it fine. A path that could not be looked at is not absent either: a script only root may read — munki's `preflight` and `postflight` are `711` — is logged as unread and never reported, and a re-check that cannot read a launcher leaves its item standing rather than cleared.

### 4. Return git repos to default branch @ HEAD

- **Walkthrough key:** `git-default-branch`

1. See what the checkout contains before anything moves:

   ```bash
   git -C <path> status
   git -C <path> log --oneline -5
   ```

2. Do the step the finding's class asks for, which is the item's command:

   ```bash
   <command>
   ```

   - **Has commits that exist nowhere else:** push first, `git -C <path> push -u origin HEAD`, so the work has a second copy.
   - **On a topic branch:** `git -C <path> switch <default>`; `switch` refuses rather than overwriting if your changes would conflict.
   - **Behind upstream:** the item names why the checkout exists, and that decides its one command. For a repo you only read, or one you commit to, it is `git -C <path> pull --ff-only`, which refuses rather than inventing a merge. For your fork, when GitHub measured the fork behind its project and would accept a sync, it is `gh repo sync <fork> && git -C <path> pull --ff-only`. When nothing says why the checkout exists, the item has no command. Its name says what is missing, such as a commit email in git's settings.
   - **Dirty tree:** nothing to run. Commit, stash or discard the changes yourself; they are somebody's work.
   - **Upstream not asked:** `git -C <path> ls-remote origin` answers whether the remote is reachable at all; the finding says which setting or failure stopped the ask. To keep inspecting the repo but never ask its remote, name it in `GitUpstreamSkipRepos`, which is set from the command line only. The first command replaces the list with the paths given; the second removes it, so every repo is asked again:

     ```bash
     defaults write com.github.arubdesu.downtimer GitUpstreamSkipRepos -array <path>
     defaults delete com.github.arubdesu.downtimer GitUpstreamSkipRepos
     ```

3. Check the result with `git -C <path> status`: it should read *up to date* on the default branch.
4. Press **Re-check This**. To park a repo you are deliberately leaving on its branch, untick **Check** for it in Settings → Repositories rather than switching it. Unticking re-checks that repo at once and clears its findings without inspecting it; the tab's notice line says what the re-check found.

#### Why this was flagged

The Git light reads each repo's branch, its working tree, and how it compares with its remote, then files the repo in one class. Each class has one command, and the classes are ordered by what doing nothing could lose. Unpushed commits come first, because they exist only on this disk. A repo behind its remote gets its command from why the checkout exists, which the item names. When nothing says why it exists, the item has no command. The suggestion is wrong if the item says `uncommitted`: read those changes before you switch or pull. It is also wrong for a branch you keep on purpose. Untick that repo in Settings → Repositories instead.

#### Trigger, command and verdict

- **Trigger:** light 2. Five distinct conditions, and they are not equally mechanical:

  | Condition | Mechanical? |
  | --- | --- |
  | on a non-default branch, nothing unpushed | mostly — `git switch <default>` then fast-forward |
  | behind upstream, clean | yes — `git pull --ff-only` |
  | dirty working tree | no — the changes are someone's work |
  | has commits the remote has never seen | no — `git push -u origin HEAD` first, then it becomes the first row |
  | off default, and unpushed work unmeasurable | no — establish the remote side before anything else |

- **Found by:** `resolutions.resolve_git_repos()`.
- **Command:** one per class, per repo, on the item rows — `git switch <default>`, `git pull --ff-only`, `git push -u origin HEAD`. A repo behind upstream gets its command from why the checkout exists (`resolvers_git.checkout_purpose`): `git pull --ff-only` for a repo you only read or commit to, `gh repo sync <fork> && git -C <repo> pull --ff-only` for your fork when GitHub measured it behind its parent and would accept the sync, and none when nothing measured says why the checkout exists. Parking deliberate work is offered in the notes rather than as the command, since it is a preference edit rather than a fix. Untick **Check** for the repo in Settings → Repositories, which writes its path into `GitIgnoreRepos`; or set the whole list from the command line, by full path or by folder name (a name parks every repo of that name in every root, and the command replaces the list):

  ```bash
  defaults write com.github.arubdesu.downtimer GitIgnoreRepos \
      -array ~/Documents/GitHub/repo-one repo-two
  ```

  A parked repo is not inspected, never fails the light and is not counted in the menu or the window; it stays listed in the Repositories tab so it can be ticked again.

- **Verdict:** `never` for dirty. **Nothing at all while the repo is live** — a commit or an edit inside `GitDirtyGraceDays` makes every finding here advisory, so the finding is `▫` and the light stays green (decision *Recent uncommitted work is not rot*). `confirm` for the clean cases — a fast-forward is safe, but "clean" per `git status` still misses stashes, so the human confirms once per repo. `confirm` for the push, which reaches the network with whatever credentials git has.
- **The fifth condition is the one that had to be invented.** A branch with no upstream reports `ahead: 0` because the comparison could not run, not because nothing is unpushed; `origin/<default>..HEAD` answers it offline, and where even that is unavailable the repo lands in a class that says *unknown* rather than promising a safe switch. Decision 91. The finding says what its class does not, so a repo with uncommitted changes reads `name — 12 uncommitted` before anybody copies a `switch`.
- **If this is ever automated,** the safe subset is: clean tree, upstream exists, behind only, and `git pull --ff-only` so a diverged history fails rather than merging.

### 5. Remove apps nobody opens

- **Walkthrough key:** `remove-unused-apps`

1. Decide per app whether it is still wanted. The finding's dates are the evidence; seasonal tools look abandoned too.
2. **To keep it:** press **Copy Command** and run the `open -a <path>` it copies. Opening it is what the check measures, so **Re-check This** clears the finding straight after.
3. **To remove it:** first check nothing irreplaceable depends on it, such as virtual machines, a library or a database it alone opens. Quit it. Then press **Copy Remove Command** and run it in Terminal: it stops the app's background jobs and removes them, moves the app to the Trash, and removes the files its installer package put elsewhere. The line under the command lists what it keeps, such as preferences and data folders, with their sizes. If munki's catalog or report could not be read, the command leaves the files its installer package put elsewhere and its receipt alone, and the line under it says why, because the app may be one munki installs under another name; and no app is reported as unused until they read. If munki manages the app, the command is munki's own removal, and the line says whether munki puts it back. If one of its background jobs runs a program inside it and also names another app, there is no command, and the line names the job and the app: removing it would stop that app's job too.
4. **To remove everything it left too:** press **Copy Full Removal** instead. It also deletes its preferences and moves its caches and data folders to the Trash. Privacy permissions and keychain items are not removed: check them in System Settings and Keychain Access.
5. Press **Re-check This**. To undo, drag it back out of the Trash, or reinstall it.

#### Why this was flagged

Light 3 dates each app's last use from munki's usage records and Spotlight's last-used date, and takes the later one. It also checks whether the app runs now, and whether it is the selected developer toolchain. An app must look unused to all four before it is named. Dates cannot tell a seasonal tool, or an app used only from a shell, from an abandoned one. Before you remove an app, check whether it is the only app that opens data you keep, such as virtual machines or a database.

#### Trigger, command and verdict

- **Trigger, early:** an app within `AutopkgApproachingDays` of the threshold is reported before it crosses, so this task can be done deliberately rather than in response to a light that has already turned. That warning is the only part of this entry that is time-sensitive.
- **Trigger:** light 3's disuse check. Four signals, not one database: munki's usage records and Spotlight's `kMDItemLastUsedDate` for the two dates, then a live-process check and `xcode-select` for the cases neither date can see. An app has to clear all four to be named.
- **Found by:** `resolutions.resolve_unused_apps()`.
- **Command:** `open -a <app path>` per app to keep it, which is what the check measures, with *Open App* in the window doing the same; none to remove one, by design.
- **Verdict:** `never` for removal. Deleting an app is destructive, per-app, and sometimes wrong even when the dates agree — an app used once a year at audit time reads identically to an abandoned one. The entry has the evidence, and stops there.

**Keeping one is a click.** Opening an app records it as used — munki logs the launch, Spotlight dates it, and a running app is `running` meanwhile — so *Re-check This* clears the finding straight after. That is the remedy for the seasonal tool or the reader of last resort below: the dates cannot tell them from an abandoned app, and opening one says which it is.

**"Remove the app" is not one action.** What an unused app leaves on disk falls into four classes, and they do not share a verdict:

| Class | Recoverable? | Verdict |
| --- | --- | --- |
| the app bundle | yes — reinstall it | `never` |
| regenerable caches it wrote | yes — it rebuilds | `auto-report` |
| support files an uninstall misses | yes — reinstall | `confirm` |
| user data and documents | **no** | `never` |

Dragging a bundle to the trash removes only the first. The rest is task 12, which exists because the residue can be a large multiple of the app and nothing currently reports it.

**An app can be idle and load-bearing at once.** The usage database records window-server activation, so a bundle driven entirely from a shell reads as abandoned no matter how hard it is working. This is not a corner case: the selected developer toolchain on this Mac had gone 174 days without being opened and was in use the same hour, and deleting it would have broken every build on it. `app_usage.py` now checks `xcode-select` and the access times of non-primary executables inside a bundle before returning `unused`, but the general problem — a CLI-driven tool looking dead — will recur for tools those two signals do not reach.

**User data can invert the recommendation, and this is the part the disuse check cannot see.** It knows when an app was last opened; it has no idea whether that app is the only thing that can read a directory elsewhere on disk. A VM host, a video editor, a database client and a password manager all look identical to it. If the data is large and irreplaceable, the right move may be to keep the app precisely *because* nobody opens it — it is the reader of last resort — or to export first and delete second. Neither is a conclusion a usage date can support.

- **Careful:** look before assuming either way. The worked example here was UTM, idle long enough to qualify and a plausible holder of tens of gigabytes of VMs. It turned out to contain none: its container had a single metadata plist and no `.utm` bundle existed anywhere on the volume, so it really was a clean delete. Had the guess been right, the correct advice would have been close to the opposite. A residue survey is cheap; guessing from the app's genre is not a substitute for it.
- **Which is why this stays `never`.** Not because deleting an app is hard to script, but because the one input that would make it safe — is anything irreplaceable behind it — is not a fact any light collects.

### 6. Create missing `.install` overrides

- **Walkthrough key:** `create-install-overrides`

1. Check that nothing else installs the app. Your organization's management tools, a package manager or the app's own updater may already keep it current, and an override would install a second copy over theirs. A receipt names the package that installed it:

   ```bash
   pkgutil --file-info <path>
   ```

2. If the finding says a recipe repo must be added first, add it:

   ```bash
   <command>
   ```

3. Make the override for each app the finding lists. Bootstrap makes them all, for the apps already approved:

   ```bash
   managed_python3 daemon/downtimer.py --only thirdparty --bootstrap --no-splay
   ```

   Or one at a time: `autopkg make-override <Name>.install`.
4. Open each new override in `~/Library/AutoPkg/RecipeOverrides` and read its `ParentRecipe` and inputs before its first run. A fuzzy match can name the wrong recipe.
5. Run it once, by the identifier the override file names: `autopkg run local.install.<Name>`.
6. Press **Re-check This**. To undo, delete the override file; nothing was installed until the run.

#### Why this was flagged

Light 3 matched an installed app to an `.install` recipe in a repo autopkg knows, and found no override for it. Without an override, autopkg does not keep that app current. The match is by name, and a fuzzy match can name the wrong recipe. The suggestion is also wrong when something else already installs the app, such as your organization's management tools or the app's own updater: an override would install a second copy over theirs. Step 1 shows where the installed copy came from.

#### Trigger, command and verdict

- **Trigger:** an app whose `.install` recipe sits in a configured repo with no override made.
- **Found by:** `resolutions.resolve_autopkg_overrides()`.
- **Command:**

  ```bash
  managed_python3 daemon/downtimer.py --only thirdparty --bootstrap --no-splay
  ```

- **Verdict:** `auto-report`, which is already what `--bootstrap` is. Making an override writes a file and installs nothing.
- **Careful:** a fuzzy name match can produce an override for the wrong recipe. The map records whether a match was fuzzy; those want eyes before the first run, which is why bootstrap is a flag and not default.
- **Careful:** a name match is not a product match either. Bootstrap acts only on `needs_override` and `needs_repo`, so an `.install` found to copy another bundle or into another directory is never made an override. One whose install step could not be read — a pkg, a YAML recipe, an unset variable — still is, and its finding says the target was not checked; read the recipe before its first run.

### 7. Update stale pre-commit hook pins

- **Walkthrough key:** `precommit-pins`

1. Pick an item: each is one `.pre-commit-config.yaml` and the hooks in it that are behind.
2. Run the item's command in that repo. It bumps only those hooks and proves their environments build:

   ```bash
   <command>
   ```

3. Read the change before committing it; hook code runs on your next commit:

   ```bash
   git -C <path> diff .pre-commit-config.yaml
   ```

4. Run the hooks once against everything, then commit:

   ```bash
   cd <path> && pre-commit run --all-files
   ```

5. Rerun the audit so the report reflects the bumps (`autopkg run local.audit.PreCommitPinAudit`), then press **Re-check This**.
6. **Pins not shown** (unread, frozen, ahead, or on another host) are counted at the end of the finding's explanation and have no item yet: downtimer does not know a fix it can stand behind for them.
7. To undo before committing: `git -C <path> checkout -- .pre-commit-config.yaml`.

#### Why this was flagged

The pre-commit audit recipe compared each `rev:` in your `.pre-commit-config.yaml` files with the hook repository's newest tag on GitHub, and wrote a report. Light 2 reads that report and does not ask GitHub itself. The command bumps only the hooks the report names. Read every bump before you commit it, because hook code runs on your next commit. If a repo keeps an older hook on purpose, list it in the audit's `IGNORE_REPOS` input.

#### Trigger, command and verdict

- **Trigger:** the pin audit report says a `rev:` is behind upstream.
- **Found by:** `resolutions.resolve_precommit()`, from the JSON `PreCommitPinAudit.audit` writes.
- **Command:** each config's own line, on its item in the *N hook pins behind upstream* finding: `cd <repo> && pre-commit autoupdate --repo <url> [--repo <url> ...] && pre-commit install-hooks`, naming every stale hook repo of that config and nothing else, with `-c <file>` when the config has another name. The item's path button opens the repo.
- **Not shown:** a pin whose upstream the audit could not read, one frozen to a SHA, one ahead of upstream and one on another host are counted in the finding's last sentence and in no other count, never as current.
- **Verdict:** `confirm`. Hook code executes on the next commit — this is arbitrary third-party code changing version, so the diff gets read. Scoped to one repo because the report knows which pin is behind; a bare `autoupdate` rewrites every `rev:` at once and turns a one-line diff into an unreviewable one. `install-hooks` proves the new environment builds before the bump is committed.
- **Refresh the evidence with:** the command on the *pre-commit pin currency has not been measured recently* finding: `autopkg run <your override's identifier>`, or `autopkg make-override PreCommitPinAudit.audit` when there is none yet, with `autopkg run PreCommitPinAudit.audit -k 'CONFIG_SEARCH_ROOTS=<the light's roots>'` as the one-off alternative (`auto`: network only, writes one JSON report, reads `GITHUB_TOKEN` if set). Until it runs, the finding blocks light 2 while the recipe resolves.

### 8. Update stale Terraform provider pins

- **Walkthrough key:** `terraform-pins`

1. Pick an item: each is one directory containing a `.terraform.lock.hcl`.
2. Run the item's command. `init -upgrade` moves each provider to the newest version its constraint allows, and the `providers lock` after it adds the other platform's checksums:

   ```bash
   <command>
   ```

3. Read the lock diff, and run a plan if the module has one you can run safely:

   ```bash
   git -C <path> diff .terraform.lock.hcl
   ```

4. **A major line behind** is not shown, only counted at the end of the finding: nothing moves it until you raise the version constraint in the module's `required_providers`, which is a migration. Neither is a pin on a private registry, which publishes no public latest.
5. Commit the lock, rerun the audit (`autopkg run local.audit.TerraformLockAudit`), then press **Re-check This**.
6. To undo before committing: `git -C <path> checkout -- .terraform.lock.hcl`.

#### Why this was flagged

The Terraform audit recipe compared each provider in your `.terraform.lock.hcl` files with the newest release on the registry, and wrote a report. Light 2 reads that report. A provider a major version behind is a migration, not an update, so it gets no command. Below version 1.0 a minor version can also break things. Read the provider's changelog before you commit a lock that moves a `0.x` provider.

#### Trigger, command and verdict

- **Trigger:** the lock audit report says a provider is behind.
- **Found by:** `resolutions.resolve_terraform()`.
- **Command:** each lock's own line, on its item in the *N provider pins behind the registry* finding: `terraform -chdir=<dir> init -upgrade -backend=false && terraform -chdir=<dir> providers lock -platform=darwin_arm64 -platform=linux_amd64`. `init -upgrade` moves every provider (and module) in that directory to the newest version its constraint allows; `providers lock` on its own cannot, because it keeps every selection already in the lock and only adds checksums, which is what it is here for: init records the platform it ran on, and the second command adds linux_amd64's. Pins a major line behind are a separate finding, *N provider pins a major line behind*, one item per lock naming the constraint that keeps each one back, with no command: raise the constraint in the module's `required_providers` first, then the item's line applies.
- **Verdict:** `confirm` for a move inside the line the constraint already permits. `major_behind` is counted and not shown — a major line change is a migration with no command downtimer can stand behind. `-backend=false` keeps init away from state and the backend's credentials; it still fills `.terraform/`, which is ignored by convention, and can reach a private module or provider registry. This replaced a `providers lock`-only line that could not move a pin at all — Terraform's `providers_lock.go` honors existing selections — so a finding closed by it would have stayed open. Note that below 1.0 semver puts breaking changes in the minor, so a `0.x` move is a line change however it looks.
- **Refresh the evidence with:** the command on the *terraform pin currency has not been measured recently* finding: `autopkg run <your override's identifier>`, or `autopkg make-override TerraformLockAudit.audit` when there is none yet, with `autopkg run TerraformLockAudit.audit -k 'LOCK_SEARCH_ROOTS=<the light's roots>'` as the one-off alternative (`auto`; needs no credential, the registry takes no token). Until it runs, the finding blocks light 2 while the recipe resolves.

### 9. Bring loose CLI binaries under autopkg

- **Trigger:** a binary in `~/bin` or `~/.local/bin` with no update path.
- **Found by:** `resolutions.resolve_unmanaged_cli_tools`, as *N command-line tools AutoPkg could keep current*, for a tool with an `.install` recipe in an added repo and no override.
- **Commands:** `autopkg make-override <Recipe>.install` then `autopkg run <Recipe>.install`, once per tool.
- **Verdict:** `confirm`. Installing to `/usr/local/bin` needs privilege and changes which binary a shell resolves. `/usr/local/bin` precedes `~/bin` in PATH, so the new copy wins immediately — which is convenient and also means a mistake takes effect immediately.
- **Do not** apply this to self-updating tools, vendored binaries, or version managers; see the taxonomy under [loose binaries and self-updating toolchains][loose-binaries].

[loose-binaries]: coverage-gaps.md#loose-binaries-and-self-updating-toolchains

### 10. Resolve cask-versus-autopkg conflicts

- **Trigger:** a Homebrew cask installs into `/Applications`, where light 3 matches it to an autopkg recipe. Two managers then claim one app, and the first symptom is a bundle changing underneath a recipe that thought it owned the update.
- **Found by:** nothing yet. `homebrew_packages` in core osquery answers it directly — `WHERE type = 'cask'`, joined against the app inventory light 3 already builds.
- **Command:** none. The fix is a decision about which manager owns the app, then removing it from the other.
- **Verdict:** `never`. Uninstalling from either side is destructive, and which one should win is a judgment about how that app is deployed.
- **Note:** zero rows from `homebrew_packages` does not mean no Homebrew. `prefix` is a hidden query-time constraint and the table scans default prefixes only, so absence must be asserted with a path probe rather than inferred from an empty result.

### 11. Prune retained versions of self-updating tools

- **Trigger:** a tool that installs to `versions/<v>/` and re-points a symlink, keeping every prior version.
- **Found by:** nothing yet.
- **Command:** none general. The current symlink target is the only version known to work, and the tool may roll back to a prior one.
- **Verdict:** `confirm` at best. Worth reporting as disk rather than as currency: these tools are current by construction, they just never clean up.

### 12. Reclaim residue an uninstall leaves behind

- **Trigger:** an app removed, or on the disuse list, whose support directories are still present. Also standalone: build caches grow whether or not the app is going anywhere.
- **Found by:** nothing yet. Needs a residue survey — bundle identifier and app name matched against the support trees (`/Library/Application Support`, `~/Library/Application Support`, `~/Library/Containers`, `~/Library/Group Containers`, the two `Developer` trees, `~/Library/Caches`).
- **Command:** none general; the path differs per app.
- **Verdict:** splits, and the split is the whole reason this is its own task rather than a footnote to task 5:
  - **regenerable caches** — build output, derived data, thumbnail caches. `auto-report`, **but only when the cache itself is old, not when the app is idle.** Nothing is lost that the tool cannot rebuild, which is what makes these safe; that they rebuild cheaply is a separate claim and often false. A build cache belonging to an app idle for months can still have been written this morning by a command-line build, and deleting it then costs a full rebuild rather than nothing. Compare the cache's own mtime, never the bundle's.
  - **first-run payloads outside the bundle** — frameworks and device support a first launch installs into `/Library`, which no uninstall removes and which linger indefinitely after the app is gone. `confirm`, because a sibling tool may share them.
  - **anything containing user state** — `never`, per task 5.
- **Careful:** the naming is not reliable, in both directions. A support directory named for the vendor rather than the app will be missed, and a substring match on a short bundle-identifier component produces nonsense — matching on the trailing `ui` of one identifier hit a Go build cache during this survey. Match on the full identifier and the full app name, never on a fragment.
- **Do not** treat a shared toolchain as residue. Command line tools install separately from the IDE that prompts for them, are depended on by unrelated things — `dependencies.py` pins `git` to them — and survive the IDE deliberately.

### 13. Discard installer artifacts

- **Trigger:** a disk image, package or archive in `~/Downloads` whose payload is already installed, or whose installer target is on the disuse list.
- **Found by:** nothing yet. Cheap to add: match `~/Downloads` against the installed-app inventory light 3 already builds.
- **Command:** none offered yet; per-file removal.
- **Verdict:** `auto-report` at most, and `confirm` in practice. The files are re-downloadable by definition, which is what makes this the lowest-risk reclaim available — but "re-downloadable" quietly assumes the vendor still publishes that version, and for anything behind a login or version-pinned it does not.
- **Careful:** an installer whose app was never used is evidence of an abandoned intention, not just a stale download. This survey found an OS image far larger than the VM host it was fetched for, where the host itself had never built a VM. Deleting the image is right; the reason it is there is the more interesting finding, and belongs in the report rather than being silently cleaned up.

### 14. Widen `app_dirs` when the scope check names a location

- **Trigger:** `unscanned_locations()` reports directories containing apps outside the configured roots — on this Mac an updater under `/Library/Application Support`, an agent under `/opt`, and a dozen bundles sitting in `~/Downloads`.
- **Found by:** light 3's details. Deliberately *not* a resolution: it proposes a config change, not a fix, and the light is not failing.
- **Command:** none. `AutopkgAppDirs` is a judgment about what this Mac considers installed software.
- **Verdict:** `confirm`, and it is the one task here where the *reporting* is the whole product. A coverage check that is silently pointed at the wrong places is worse than one that admits it cannot see everything.
- **Careful:** most of what it names should stay out. An app in `~/Downloads` is not installed, and a helper under `/Library/Application Support` is usually a component of something already managed. The signal to act on is a *user-facing app* somewhere unexpected — read the list, do not adopt it.
- **Why not just widen it permanently:** every added root is scanned every run, and everything found gets classified, reported and kept in the recipe map forever. The test that settles most cases is whether the location is *writable*: software nobody can install or remove is not coverage, and the system volume has been sealed and read-only since Big Sur, so nothing on it qualifies.

### 15. Author a missing `.install` variant with Recipe Robot, and contribute it

- **Walkthrough key:** `author-install-recipe`

1. If the app has its own updater, the item says so: update it from inside the app and stop here.
2. Install Recipe Robot if the item opens its releases page instead of naming the command.
3. Run the item's command. It generates recipes for the app without installing anything:

   ```bash
   <command>
   ```

4. Read what it wrote under `~/Library/AutoPkg/Recipe Robot Output`, especially the `.install` and the code signature it verifies.
5. Keep the `.install` variant. Offer it upstream to the repo that owns the app's `.download` (named beside the app in its item), or add it to your own recipe repo.
6. Once it is in a repo autopkg searches, make an override to pin its trust, then run it: `autopkg make-override <Name>.install`, then `autopkg run local.install.<Name>`.
7. Press **Re-check This** after the next light 3 run. To undo, delete the generated folder; nothing was installed until step 6.

#### Why this was flagged

Light 3 found recipes for the app upstream, but none that installs it: no `.install` at all, a deprecated one, or one that installs a different bundle or into a different folder. The item names who maintains the app's `.download` recipe, because a new `.install` builds on it. The suggestion is wrong if the app has its own updater, or if something else installs it, such as your organization's management tools. A recipe then only competes with them.

#### Trigger, command and verdict

- **Trigger:** an app in `no_install_recipe` — recipes exist upstream, but no usable `.install`: none at all, only a deprecated one, or one whose install step copies a different bundle or into a different directory. The finding's note says which.
- **Found by:** `resolutions.resolve_autopkg_overrides()`, in the `autopkg-recipes` category, with the `.download` owner named per app.
- **Command:** the item's own, per app: `recipe-robot --ignore-existing <app path>` (the CLI on `PATH` or `/usr/local/bin`, else the one `Recipe Robot.app` bundles under `Contents/Resources/scripts`). Without Recipe Robot installed the item opens <https://github.com/homebysix/recipe-robot/releases/latest> instead, and the finding says so. `--ignore-existing`, because without it Recipe Robot stops at the `autopkg search` hit, which here is every time. It writes to its own output folder, `~/Library/AutoPkg/Recipe Robot Output` by default; keep the `.install` it generates, check its parent is the `.download`/`.pkg` the owner already maintains, and open a pull request adding it to that repo — or put it in your own recipe repo. A run without an override warns "missing trust info"; `autopkg make-override` on the new recipe pins it. An app with a Self-updating finding points there instead, since its own updater already closes the gap. downtimer writes no recipe itself (decision *The window audits; recipe authoring is handed to Recipe Robot*). Note the recipe *type* matters: a `.munki` recipe is not a substitute for a missing `.install` one, and asking for the wrong type wastes the maintainer's time as well as yours — see decision 9. Secretive is the worked example, where the deprecated `.install` redirects to a repo that ships `download`, `munki` and `pkg` and no `install` at all.
- **Verdict:** `confirm`: generating is mechanical, and reviewing what was generated is the step that stays human. The ask is mechanical too, and that is the point of surfacing the owner. An app with recipes but no `.install` almost always has a `.download` and a `.pkg` in one repo, so the missing piece is a thin recipe on top of a pair somebody already maintains — and that somebody is who to ask.
- **Careful:** an em dash in the owner column is a different problem, not a smaller one. It means nothing upstream fetches the software at all, so there is no pair to build on and the recipe has to be authored from scratch. Those two cases read identically in a count and diverge completely in effort.
- **There is no setting that clears these.** Only `.install` recipes are matched, so an app whose recipes are `.pkg`, `.munki` or anything else stays here until an `.install` is authored.
- **Careful:** a mismatch can mean the bundle belongs to another manager. `~/Applications/PyCharm.app` reached `PyCharm.install`, which installs `PyCharm CE.app` into `/Applications`; the bundle was Toolbox's, which is now decided before any recipe is matched (task 22).

### 16. Purge a recipe repo checked out twice

- **Walkthrough key:** `duplicate-recipe-repo`

1. Check the copy in your git folder has nothing autopkg's copy lacks:

   ```bash
   git -C <path> status
   git -C <path> log --branches --not --remotes --oneline
   ```

2. Anything listed is work on this disk only. Push it, or open a pull request with it, before going further. The finding then moves it to *safely reproducible* on its next re-check.
3. When both commands print nothing to keep, run the item's command. It moves the duplicate to the Trash rather than deleting it:

   ```bash
   <command>
   ```

4. Press **Re-check This**. To undo, drag the folder back out of the Trash.
5. To work on the repo again for a fix, clone it to a temporary folder for the length of the fix rather than keeping a second copy: `git -C /tmp clone git@github.com:autopkg/<repo>.git`.

#### Why this was flagged

The Git light found a repo in one of your git folders with the same name as a recipe repo autopkg has its own copy of. Autopkg reads only its own copy. The *safely reproducible* finding lists copies that are clean and fully pushed, so their remote can give them back, and only those get a removal command. The command moves the copy to the Trash, so you can still restore it. The suggestion is wrong if you still develop recipes in that copy. Step 1 shows any work that is on this disk only.

#### Trigger, command and verdict

- **Trigger:** a repo in a `git.roots` directory whose name autopkg also knows, so two copies exist and only one is the copy autopkg reads.
- **Found by:** `resolutions.resolve_duplicate_recipe_repos()`, in two findings split on whether the remote can reproduce the checkout. The unpushed-work finding blocks light 2 when a repo in it has a problem — a dirty tree past the grace window, unpushed commits — and *Re-check This* inspects those repos again, so committing and pushing, or discarding, clears it. The *safely reproducible* finding never blocks, and light 2 does not count its repos' problems, such as a pushed topic branch.
- **Command:** on the *safely reproducible* finding, `mv <path> ~/.Trash/` per repo, chosen because the copy exists only as a duplicate and its remote can give it back (T3's *behind upstream needs a resolution that fits why the checkout exists*). The Trash rather than `<path>.removed` beside it, because a renamed checkout in a git root is a new repo to light 2, with its own findings. The unpushed-work finding has no command. For getting one back when a fix is needed, the walkthrough's last step:

  ```bash
  git -C /tmp clone git@github.com:autopkg/<repo>.git
  ```

- **Verdict:** `confirm` for the move to the Trash, which is reversible until the Trash is emptied and is offered only for a checkout with nothing its remote cannot give back. `never` for a deletion. `auto-report` for the detection. The detection is the valuable half — a duplicate is invisible until something compares two lists that nobody thinks of as related.
- **The split is the whole task.** A clean, fully pushed checkout is reproducible from its remote, so removing it costs a clone. One with uncommitted changes, a stash, or commits on any local branch no remote has is not — the record's `local_work`, also shown in Settings → Repositories, and a record that could not measure it counts with these — and being a duplicate does not make that diff recoverable — which is the mistake this entry exists to prevent. Report them separately and never describe the second group as removable. A checkout with submodule history, including an embedded repository with no `.gitmodules` and a removed submodule whose history is still under `.git/modules`, counts as clean only when each submodule is too: Settings → Repositories offers *Remove from disk* for one only after the Git light read every submodule on its own and found nothing, and says why otherwise, and its *Local work* reads *work in submodules* or *unknown* rather than *none*, so it is never filed as safely reproducible, since `rm -rf` deletes ignored files, hidden edits and unpushed commits inside submodules that the checkout's own status never shows. A checkout with a linked worktree registered (`git worktree list` names more than one), a path marked skip-worktree or assume-unchanged in its own index (a sparse checkout marks every path it leaves out), or a merge, rebase, cherry-pick, revert or bisect paused in it reads *unknown* and gets no *Remove from disk* for the same reason: `rm -rf` deletes the worktree's index and any paused autostash, and an edit no status shows. A linked worktree whose branch lists a submodule gets no `git worktree remove` either, since it empties a submodule folder that was never initialized, and so does a checkout holding a retired submodule's folder that still has files in it. A checkout whose branch or reflog files this account cannot open, or that contains a named pipe or other non-file among them, reads *unknown* too, since git skips such a file without a word. A checkout whose own `core.worktree` names another folder is read as itself, so it shows every tracked file as deleted. On a case-sensitive volume, a file whose name differs from what git tracks only in case reads as uncommitted, whatever `core.ignorecase` says: rename it back or commit the rename. On a volume that ignores case it is the tracked file, which `git status` reads clean, so it is not counted as uncommitted, but the checkout reads *unknown* and gets no *Remove from disk* until it is renamed back or the rename is committed. A recipe repo whose upstream tracks two folders differing only in case, such as novaksam-recipes' `HandBrake/` and `Handbrake/`, stays that way until upstream merges them. When `git status` itself fails, the finding says what git said, such as a missing `git-lfs` or an unreadable `~/.config/git/ignore`: fix that and the next Git light reads it. A checkout whose submodule walk ran out of time says the walk did not finish; the next Git light walks it again. When a reference-clones *Re-check This* finds work in a submodule after the Git light's walk, *Remove from disk* disappears from the checkout in Settings → Repositories at once, the checkout leaves this *safely reproducible* finding, and the detail names what was found; the veto stays until a newer walk of that checkout reads it clean, whichever checkout a later Re-check reads. A linked worktree whose own history contains a commit HEAD has left, or one only a `refs/worktree/*` reflog names, reads *unpushed commits*: `git worktree remove` deletes that history. When `git status` does not finish because a checkout was restored or copied, run `git status` in it once.
- **Why it is worth doing at all**, given the disk is trivial: the duplicate's topic branch is reported in light 2's details every run and never resolves, because a branch left behind by a finished contribution is not something anyone is going to merge. It fails nothing while the copy is reproducible, and it is still noise in a light whose job is spotting drift.
- **Read it as a signal too.** Somebody cared enough about that repo to fork it, so its recipes are almost certainly in use. That argues for keeping the autopkg copy *tracked*, not for keeping two copies.

### 17. Notice a stale CLI tool on `$PATH`

- **Walkthrough key:** `stale-cli-on-path`

1. Check which copy your shell runs, its version, and who put it there. `ls -l` shows a link into a version manager, such as `~/.nvm`. `pkgutil --file-info` names the package that installed the file, if one did:

   ```bash
   whence -a <name>
   <path> --version
   ls -l <path>
   pkgutil --file-info <path>
   ```

   If a version manager or your organization's setup package owns the copy, do not run a recipe's command for it. Update it through its owner, or snooze the finding.
2. **The finding offers a recipe that installs:** run the item's command, which installs where the shell will pick it up:

   ```bash
   <command>
   ```

3. **A version manager keeps it:** the item's command is the manager's own update, for nvm `. ~/.nvm/nvm.sh && nvm install <version> --reinstall-packages-from=<installed>` followed by an `ln -sfn` for each link on your search path into the old version's directory. No recipe is offered for these. Where nvm downloads from decides what the finding compares against:
   - **A mirror is named**, by the *nvm download mirror* field in Settings → Dependencies (`NvmNodejsOrgMirror`) or by `NVM_NODEJS_ORG_MIRROR` in your login shell: the figure is the newest release on your installed line that the mirror's index lists for this Mac, and, for the Settings field's mirror, the install line starts `NVM_NODEJS_ORG_MIRROR=<mirror>`, so the download comes from the mirror. Its token is in your login keychain: the window shows it as `•••`, and **Copy Command** fills it in as it copies, or copies nothing and says why when the keychain has no token. Paste it, do not save it in notes. A mirror from your login shell is not named in the command, because the shell you paste into sets it already. nodejs.org's figure is on the item beside the mirror's, and installed newer than the mirror's newest is reported, not failed: the mirror may be caching or holding a release back.
   - **No mirror is named:** the finding says so, and `nvm install` downloads from nodejs.org. If your organization requires an approved mirror, set it in the Settings field first; it is saved only after the daemon fetches its index, and the next light 3 run compares against it.
   - **The mirror could not be compared:** the item says why (an HTTP error, a token refused, no release for your line). Fix the URL or the token in the field (paste the URL with its token: the token goes to your login keychain), or in your login shell, and press **Re-check This** after the next light 3 run. A field still holding its token in plain text from an older build is refused until you save it again.
4. **An install would not change what runs:** the recipe installs somewhere your shell resolves past. Update the copy that runs through whatever installed it, or remove the shadowing copy (task 18).
5. **A recipe repo is not added:** add it so the tool can be compared at all; the finding's command is the `autopkg repo-add`.
6. **AutoPkg could keep it current:** the item's command makes the override and installs nothing. Skip it if step 1 found another owner, because the first run would replace that owner's copy. Read the override's `ParentRecipe` and set `ARCH`, then check the signing column before the first `autopkg run local.install.<Name>`: that run replaces your copy with the recipe's build. Press **Re-check This** after making the override; the item clears once the override is on disk.
7. Open a new shell and confirm `<path> --version` reports the new version, then press **Re-check This**.
8. **You no longer use the tool:** remove it instead of updating it. **Copy Remove Command(s)** copies the command for how it was installed: the files its package receipt lists and then `pkgutil --forget`, its package manager's uninstall, or `rm` of the file or link. Hover the button to read what the command removes; with no command the item keeps **Reveal in Finder** and the reason is in the report. Read the command before you paste it, because a package can contain other tools, and the note starts by naming every tool it removes. When the package has a folder of its own, the command deletes that folder whole and is marked ⚠️ *Not verified*: anything added to the folder later is deleted too. Press **Verify Folder** to check once that only the package's files are in it; a pass is marked ✅ with the date, and a failure lists the other files and switches to removing the package's files one by one. Then press **Re-check This**: the item clears once its path is gone.

#### Why this was flagged

Light 3 read the version of the command-line tool your shell runs, and compared it with what the tool's AutoPkg `.download` recipe or its version manager's download index offers. It also checks whether an install would change what your shell runs. The suggestion is wrong when another tool already owns the copy. On 2026-12-01 the finding for `node` offered `autopkg make-override node.install`, which would have installed a second Node over the copy nvm manages, and skipped the organization's download mirror. On 2026-12-08 an override for `desktoppr` would have overwritten the copy an internal setup package installs. Step 1 shows who put the copy there. If a version manager or your organization installed it, update it through them, or snooze the finding.

#### Trigger, command and verdict

- **Trigger:** a binary on `$PATH` whose installed version is behind upstream. Nothing reports this today: light 3 walks `app_dirs` for `.app` bundles, and `glab` at `/usr/local/bin/glab` is not one, so it has never been considered.
- **Found by:** `cli_tools.py`. Light 3 reports the inventory **and** staleness: `check_upstream` resolves the upstream-newest figure through each tool's `.download` recipe, and the findings split on whether an install would change what runs — a recipe that writes where your copy already sits is closable work, one that writes later in the search order is not. What remains open from this entry is the upstream contribution below, not the comparison.
- **Command:** whatever the recipe provides once matched — `glab` already has `download`, `munki` and `pkg` recipes upstream.
- **Not behind, but nothing keeps it current:** a tool with an `.install` recipe in an added repo and no override gets a finding of its own, *N command-line tools AutoPkg could keep current*, one item per install recipe with `autopkg make-override <Install>.install`. It blocks no light, because nothing is measured wrong. `session-manager-plugin` is the case: its download recipe resolves no version, so it is unknown and no other finding names it. Tools one override covers are one item (`aws` and `aws_completer` under `AWSCLI.install`).
- **Verdict:** `confirm`. Replacing a binary a shell resolves changes what every future command runs, which is the same caution as task 9.
- **Three separate problems, and only the first is ours.** Worth keeping distinct because they have different owners and only one is hard:
  1. **Discovery.** `glab` is invisible because the scan looks for bundles. Ours to fix, and the only thing that blocks it.
  2. **Installed version.** Free for an `.app` — `CFBundleShortVersionString`, same key every time. A bare binary has no equivalent. This turned out easier than feared: one regex, `(\d+(?:\.\d+)+)` over the first line, covers `glab 1.92.1 (fcecef55)`, `gh version 2.93.0`, `ripgrep 15.1.0 (rev …)`, `jq-1.7.1` and `ffmpeg version 9.0.1` alike. The real trap was elsewhere — `ffmpeg` writes its banner to **stderr**, so a stdout-only read finds nothing.
  3. **Upstream newest.** Needs the network. osquery has no HTTP and light 2 is deliberately offline, so this follows the pin-report split: something else writes what is newest, downtimer compares.
- **Problem 2 is solved.** Go binaries embed their module version in Mach-O build info, readable **without executing anything** — `glab` reports `mod gitlab.com/gitlab-org/cli v1.92.1` and `gh` reports `v2.93.0` that way. That covers **two** of the tracked tools, not three: `rg` is Rust, not Go, and neither are `jq`, `ffmpeg` or `munkipkg`, so four of six are executed with a version flag.
- **And munki's `version_script` can crowdsource the rest.** A pkginfo with `version_script` already encodes how to read that tool's version, maintained by the recipe author rather than here — `yq`'s is one `grep -oE` line. Caveats: only 18 of the cloned repos use it, none of them for our five; the scripts hardcode a managed path such as `/usr/local/bin/yq`, so they answer for the *managed* copy, not the one in `~/bin`; and consuming it for an unmanaged tool means executing shell from a third-party recipe repo, which downtimer has never done. See decision 34.
- **The chain is closed.** `glab` is the worked example: discovery needs the `$PATH` inventory (decision 7); the installed `v1.92.1` is readable from Go build info with no execution; and `glab.download` already resolves `%version%` from GitLab releases *before* `EndOfCheckPhase`, so `autopkg run glab.download --check` reports the newest upstream without installing anything. The inventory is built and so is the comparison. See decision 35 — a CLI tool does **not** need an `.install` override, and treating it as though it does would file `glab` under "ask the owner to author one" for something nobody needs.
- **The contribution angle is probably the better play.** Adding `version_script` to the `GitHubCLI`, `glab` and `ripgrep` recipes is a small PR each and makes the ecosystem answer this for everyone — and sending fixes upstream is already the established habit here.

### 18. Remove a duplicate copy the shell resolves past

- **Walkthrough key:** `remove-shadowed-copy`

1. Confirm the copy is shadowed: the first line of `whence -a <name>` should be the other copy, not `<path>`.
2. Move the shadowed copy aside rather than deleting it:

   ```bash
   mv <path> <path>.removed
   ```

3. Open a new shell; `<name> --version` should be unchanged, because the shell never ran this copy.
4. Press **Re-check This**. Delete `<path>.removed` when you are satisfied; to undo, move it back.

#### Why this was flagged

Light 3 found two copies of one tool on your search path. Your shell runs the first one, so the other never runs, and it is no newer than the one that does. Removing it cannot change what a command in your shell does. The suggestion is wrong if a script calls that copy by its full path, or if you keep an old version on purpose. Nothing in the inventory can tell a pinned version from clutter.

#### Trigger, command and verdict

- **Trigger:** a tracked tool with an `other_copies` entry no newer than the copy that runs, in a writable directory off the sealed system volume. `gh` 2.93.0 and `rg` 15.1.0 in `~/bin`, shadowed by 2.100.0 and 15.2.0 in `/usr/local/bin`; `jq` 1.7.1 in `~/bin`, shadowed by the identical build Apple ships.
- **Found by:** `resolutions.resolve_cli_tools()`, in two findings split on what won — an install of ours, or macOS itself.
- **Command:** `rm <copy>`, plus any man page or shell completions under the same prefix that actually exist on disk. Per finding, never in bulk.
- **Verdict:** `auto-report`, and it is the only removal in this document that is not `never`. The shell already resolves past the file, so deleting it cannot change what any command does — the same property that makes these findings non-blocking. Report what went: a copy somebody installed deliberately and then stopped needing is worth knowing about. Decision 92.
- **Three cases get no command**, each wrong for its own reason: the sealed system volume (impossible, and nothing here put it there), a directory needing root (a different decision from tidying a home folder), and a path that has stopped existing since the inventory was taken.
- **Careful:** the symmetric-looking case is not symmetric. A *newer* copy that loses the search order suggests removing the older winner, and that finding deliberately has nothing — it is also where a tool whose version could not be read at all lands, since an unknown version sorts below every known one. `/usr/local/bin/gpg` is the example: a root-owned symlink into MacGPG2 with an unreadable version, where `rm` would take a working command off the path.
- **Careful:** a pinned old version looks identical to clutter from here. The finding says so, because nothing in the inventory can distinguish the two.
- **The window also offers a removal by how it was installed.** The copy's item has **Copy Remove Command(s)**, which may remove a package's other files and forget its receipt, or hand over a package manager's uninstall, where this finding's own command removes only the copy and what sits beside it. Either clears the item once the path is gone.

### 19. Migrate a reference checkout to a shallow clone

- **Walkthrough key:** `shallow-clone-swap`

1. **Check nothing here would be lost.** All three should print nothing beyond the branch line:

   ```bash
   git -C <path> status --short --branch
   git -C <path> stash list
   git -C <path> log --branches --not --remotes --oneline
   ```

   Anything listed is work that exists only on this disk. Push it, or copy it somewhere, before going on. Settings → Repositories shows the same, as *Local work*. If the checkout has submodules, run the same three inside each, nested ones included, since step 8 deletes them with the old copy:

   ```bash
   git -C <path> submodule foreach --recursive 'git status --short --branch --ignored; git stash list; git log --branches --not --remotes --oneline'
   ```

2. **Note what the checkout is,** so the new one can match it:

   ```bash
   git -C <path> remote -v
   git -C <path> branch --show-current
   ```

3. **Clone shallow beside it.** This is the finding's command; it touches nothing that exists:

   ```bash
   <command>
   ```

4. **Compare the two.** The shallow clone should be on the same branch and remote, and far smaller:

   ```bash
   git -C <path>.shallow remote -v
   git -C <path>.shallow branch --show-current
   du -sh <path> <path>.shallow
   ```

   If you were on a branch other than the default, add `--branch <branch>` to the clone and repeat step 3.
5. **Swap them.** Move the original aside, then put the shallow clone in its place:

   ```bash
   mv <path> <path>.full
   mv <path>.shallow <path>
   ```

6. **Re-point anything that used the old checkout.** Open editors, terminals in that folder and tools configured with its path still work, because the path is the same; restart anything that had files open. If the project uses submodules you need, fetch them now: `git -C <path> submodule update --init --depth 1`.
7. **Verify the swap:**

   ```bash
   git -C <path> status
   git -C <path> log --oneline -1
   ```

   Then press **Re-check This**. The finding clears once the checkout is small.
8. **Remove the old copy only when satisfied,** after you have used the new one for a while:

   ```bash
   rm -rf <path>.full
   ```

   **To undo** before then: `mv <path> <path>.shallow` and `mv <path>.full <path>`.

To get full history back later without re-cloning: `git -C <path> fetch --unshallow`.

#### Why this was flagged

The Git light found a large checkout of somebody else's project: you have not committed to it for `GitOwnCommitStaleDays`, its remote is not in `GitOwnRemotes`, and its history is over `GitReferenceCloneFloorMB` or contains submodule history. A checkout that is already shallow is reported only when it has submodule history: depth 1 is as small as a clone gets, so a shallow checkout with no submodules is never reported. A shallow clone keeps only the newest commit and can be hundreds of times smaller. The steps move the original aside rather than delete it, until the new copy proves itself. The suggestion is wrong for a project you build: its submodules are its dependencies, and a shallow clone without them cannot build.

#### Trigger, command and verdict

- **Trigger:** a repo where your identity has not committed for `GitOwnCommitStaleDays` and whose remote is not in `GitOwnRemotes`, with *either* pack files over `GitReferenceCloneFloorMB` *or* initialized submodule history at any size, and never a shallow checkout without submodule history.
- **Found by:** `resolutions.resolve_reference_clones()`, in the `reference-clones` category, non-blocking.
- **Command:** `git clone --depth 1 --single-branch --no-recurse-submodules -- <url> <path>.shallow`, beside the original rather than over it. A path already ending in `.shallow` uses the name without it, and an occupied name moves on to `.shallow-2`, `.shallow-3` and so on; the steps above write `<path>.shallow` for whichever name the command printed.
- **Command for a checkout that is already shallow:** `git -C <path> --work-tree=<path> submodule deinit --all --force && rm -rf <path>/.git/modules`, in place, because re-cloning would drop nothing. Steps 3 to 5 do not apply: this command replaces them. It is offered only when every submodule, initialized or not and nested ones included, was read on its own and none has modified content, untracked or ignored files, files marked skip-worktree or assume-unchanged, a checked-out commit other than the recorded one, a staged or unmerged change to its commit, or a commit, from any branch, tag, stash or reflog, out of reach of every remote-tracking ref; when the folder of none that is not initialized has files in it; and when every git dir is under `.git/modules`. The Git light reads the submodules once per run and the finding uses that reading; press **Re-check This** to read them again after you change anything in them, and the finding keeps that reading. A reading more than three hours old, or one a later Git light run did not repeat because it failed, gives no command and says why, until the next light run or Re-check; so does a finding from before the light read them (*submodules not read since the Git light ran*). A merge, rebase, cherry-pick, revert or bisect paused in a submodule (whose autostash may contain the only copy of an edit), changes staged in a submodule you deinitialized, a linked worktree made from a submodule (`git worktree add` inside it, whose index lives under `.git/modules`), and a submodule whose own entry in the index is marked skip-worktree or assume-unchanged also withhold it. A commit only `FETCH_HEAD` or `ORIG_HEAD` names in a submodule's git dir withholds it too, and so do files left in the folder of a submodule you removed, unless the repository itself now tracks each of them there (an ignored file beside tracked ones still withholds), and so does a folder git cannot open, in the checkout, a submodule or a git dir's `refs`. A Re-check that has to read several checkouts reads them within 40 seconds together, a second try after another light wrote meanwhile included, and one it could not finish in that time says the walk stopped at its budget and has no command; if it found work before it stopped, the finding keeps that reading until a later complete one. When two Re-checks overlap, the reading of the one that started later is kept, and one that found work is kept over a clean one started the same second. Otherwise the item says *submodules have local work* and names each submodule with what it contains, or says *could not be read*, and has no command; step 1, run inside each submodule, finds what is only on this disk.
- **A remote URL with a credential in it:** the command's URL leaves out the user name, token and, for http(s), any query, and the item says so. The URL is the first one in your repository's config for that remote, before any `url.<base>.insteadOf` rewrite, so a token a rewrite adds never appears; the clone you paste applies the same rewrite. When the rewrite rule is kept in the checkout's own config, or in a global `includeIf "gitdir:..."` file that applies only to this checkout, a clone made elsewhere would not apply it, so the item has no command and asks you to make your own git config expand the URL alike. The same happens when a rule in your own git config matches the URL only once its credential is removed, which would send the clone to another host. A port in the URL, an IPv6 address and a switch from https to plain http count as part of where it goes. Supply them when git asks, through your credential helper rather than the URL. A finding from a record an older build wrote has no command and says so until the next Git light run.
- **Verdict:** `never`. Two destructive routes exist and neither is ours to take: replacing a checkout, or `submodule deinit --all -f` plus removing `.git/modules`, which discards whatever is inside those submodules.
- **Why it is worth saying at all.** osquery here is 7836MB of pack files against about 13MB of source anybody reads, because GitHub Desktop cloned all 49 submodules recursively. The saving is three orders of magnitude and the loss is history depth and the ability to build.
- **Careful:** never for a repo you compile. The submodules are its dependencies, and a shallow clone cannot build osquery.
- **Careful:** `--filter=blob:none` is the option people reach for with large repos and it is wrong for reading — blobs are fetched lazily, so an LLM or a grep sweep pulls every file over the network and the checkout behaves badly offline. Decision 96 rejected partial clone for reference checkouts on the same grounds.
- **The open question it leaves.** A reference checkout is judged by the git light exactly like a repo you commit to: branch, upstream and dirty findings all apply, and none of them mean anything for code you only read. `GitIgnoreRepos` parks one by hand; a first-class notion of a read-only checkout would answer it properly, and this check now has the evidence such a notion would need.

### 20. Fix a recipe that resolves no upstream version

- **Trigger:** a tool with a `.download` recipe this Mac can run whose `--check` resolves no `%version%` and whose download states none either. One here on 2026-12-03: `npm`. The AWS CLI, Go and Session Manager plugin recipes print no version too, and are answered from the package they download.
- **Found by:** `cli_tools.check_upstream` leaves `upstream_version` empty and says why in `upstream_unread`; the inventory records it and nothing else says so.
- **Command:** none general. `autopkg run <Recipe>.download --check -vv` shows what the recipe resolved, which is where each case starts.
- **Verdict:** `never` automate. Each is recipe archaeology and some are correct as they stand.
- **Why it matters more than the local half.** A version with nothing to compare against is not a finding: `npm`'s version reads, and with no upstream figure beside it that changes no verdict. Each tool closed here raises the ceiling on how many tools can be found behind at all.
- **Careful:** three tools that look like this case are not recipe defects, and none of them reaches this list. `falconctl` is a symlink into Falcon.app, which munki manages, so it takes the app's owner and is asked nothing upstream. `git` is `/usr/local/bin/git`, a wrapper into `/opt/apple-git`, installed by the `com.github.arubdesu.apple-git` package; the recipe naming that package, `AppleGit.pkg`, reaches `AppleCLTools.download`, whose check states the Command Line Tools version `AppleGit` builds from, so git is compared against that rather than against git-osx-installer's disk image. `tailscale` is an orphaned wrapper (task 3) and is not a tool. `npm` and `node` are nvm's: `~/bin/npm` and `~/bin/node` link into `~/.nvm/versions/node/v26.13.1`, so they take nvm as their owner and match no recipe; `node` is compared against nodejs.org's newest release and closed with nvm's own install, and `npm` is asked nothing, since its version is whatever nvm's node reports.

### 21. Refresh a vendored dependency pin

- **Trigger:** `build.sh` exits 13 with a hash mismatch, or exits 14 naming a version that is pinned and not vendored. A new `managed_python3` is the usual cause: `thrift` ships a wheel per interpreter and per architecture, and `vendor-requirements.txt` lists only the artifacts a macOS build can currently select.
- **Found by:** the build itself, and nothing else. Nothing in the daemon reports on the bundle it is running from.
- **Command:** `curl -s https://pypi.org/pypi/thrift/<version>/json` includes a sha256 per artifact; add the matching `--hash=sha256:` line to `vendor-requirements.txt` and rebuild.
- **Verdict:** `confirm`. Adding a hash is accepting a specific artifact into a signed bundle, which is the one decision the pins exist to make deliberate.
- **Careful:** take the digest from the index's own metadata, not from a file somebody downloaded, and change the version pin in the same edit if the version moved. A hash added to make a build pass is the failure mode this guards against, so the reason to raise a version belongs in the commit rather than in the file.

### 22. Update a JetBrains IDE through Toolbox

- **Walkthrough key:** `toolbox-update`

1. Open Toolbox:

   ```bash
   open -a 'JetBrains Toolbox'
   ```

2. Find the IDE in its list and choose **Update**. Toolbox downloads and replaces it; quit the IDE first if it asks.
3. If a tool reads *could not be compared*, check its channel in Toolbox's settings for that tool; the finding names the channel it read.
4. Press **Re-check This**. It reads the installed version offline. To roll back, use the tool's menu in Toolbox to install a previous version.

#### Why this was flagged

Light 3 read the IDE versions JetBrains Toolbox records in its `state.json`, and compared them with the newest release JetBrains publishes on the channel Toolbox follows for each tool. Toolbox is the only supported way to update these IDEs. The suggestion is wrong if Toolbox follows a channel you did not choose. The finding names the channel it read.

#### Trigger, command and verdict

- **Trigger:** light 3's `toolbox_tools_behind`: an IDE at a path Toolbox's `state.json` records is older than the newest release JetBrains' feed lists for the channel Toolbox follows.
- **Found by:** `jetbrains_toolbox.resolve()`, in the `jetbrains-toolbox` category, read from `jetbrains-toolbox.json`.
- **Command:** `open -a 'JetBrains Toolbox'`, then update from its list. *Re-check This* reads the bundles again offline, so the finding clears without a light run.
- **Verdict:** `auto-report`. Toolbox's own automatic tool updates are the vendor's unattended path, and downtimer's part is verifying what they did. There is no supported command-line update on macOS to hand over instead: `tb-cli` is a work-in-progress JAR that documents only `install`.
- **Careful:** a tool that *could not be compared* is not current. An unmapped toolId or a channel quality with no feed type needs code; PyCharm and IntelliJ IDEA Community are unmapped on purpose, because Toolbox's feed names the unified products as their successors. A feed outage passes on its own.
- **Careful:** an IDE on the removal list is reported under task 5 instead, since updating code nobody opens only keeps a liability current.

### 23. Sync a fork with its upstream project

- **Walkthrough key:** `fork-sync`

1. Check your checkout is clean and level with your fork: `git -C <path> status`.
2. Run the item's command. When it reads `gh repo sync …`, GitHub brings your fork level with its parent, then the pull brings your checkout level with the fork:

   ```bash
   <command>
   ```

3. When the finding says the fork has commits of its own or a different default branch, there is no one-step sync. Merge or rebase the project's default branch yourself, then push to your fork.
4. Verify: `git -C <path> log --oneline -3` shows the project's latest commit.
5. Press **Re-check This**. `gh repo sync` writes to your fork on GitHub and uses your GitHub sign-in.

#### Why this was flagged

The Git light found a repo level with your fork's remote and behind the project the fork came from. It knows this from the project remote (`upstream` by default), or from GitHub's comparison of the fork with its parent. The command is the one GitHub would accept: `gh repo sync` when GitHub can bring the fork level, and a pull from the project remote otherwise. The suggestion is wrong if the fork has changes of its own on its default branch. The finding then says that no one-step sync exists, and how to combine the two is your decision.

#### Trigger, command and verdict

- **Trigger:** light 2's `fork_behind_project`: a repo level with the remote its branch tracks, whose project has commits its local default branch lacks. Either the project remote (`GitProjectRemotes`, default `upstream`) answered with a tip the local default branch lacks, or GitHub compared the fork with its parent while the local default branch sits at the fork's tip (`GitAskForkParent`). A fork's lag also rides on whichever finding the repo lands in — a topic branch pushed to a stale fork, a duplicate recipe checkout — as `fork <owner/name> on GitHub N behind <parent>`.
- **Found by:** `resolvers_git.resolve_git_repos()`, as *N forks behind their upstream project*, from `git-repos.json`; the GitHub answers are cached in `github-forks.json`. It blocks only for a repo in `GitExecutedRepos`.
- **Command:** where GitHub measured it and would accept the sync, `gh repo sync <fork> && git -C <repo> pull --ff-only`: GitHub brings the fork level with its parent, then the pull brings the checkout level with the fork, and no project remote is needed. Otherwise `git -C <repo> pull --ff-only <project_remote> HEAD`, which pulls the project's default branch whatever it is named, then `git -C <repo> push origin <default>` so the fork itself is level. *Re-check This* asks the project, and GitHub, again.
- **Verdict:** `confirm`. `gh repo sync` signs in with your GitHub credentials and writes to your fork, and the finding is marked as using them; the pull route reaches the network with your git credentials and the push writes to your fork.
- **Careful:** no sync is offered when the fork's default branch and its parent's have different names (`munki`: `master` against `main`) or the fork has commits of its own on its default branch, because GitHub refuses both; the finding says which. `--ff-only` refuses rather than inventing a merge, so a fork with commits of its own stops there, and folding those in is a rebase or merge somebody chooses. If the project renamed its default branch, `<default>` — the fork's — no longer names it and the pull fails loudly.
- **Careful:** GitHub is asked anonymously, 60 requests an hour per address, and the fork check stops at 15 left so light 3's recipe checks keep theirs. A fork whose count could not be renewed shows its last one with `GitHub's count as of <UTC>, not renewed`; until GitHub's reset time nothing is asked again, and the next run after it resumes. A private or renamed fork reads *GitHub fork check unknown* on its finding: not level, and not a failure, and is asked again once a day.

### 24. GitHub's rate limit: add a token, or wait

- **Walkthrough key:** `github-rate-limit`

1. Nothing to run. GitHub's anonymous limit resets within the hour, and the next third-party run asks again; the findings keep their last answer meanwhile.
2. If this happens often, a GitHub token raises the limit. Whether to keep one is your decision: AutoPkg reads it from its `GITHUB_TOKEN` preference or `~/.autopkg_gh_token`.
3. Do not run `autopkg run -vvv` to investigate; that level prints the token. `-vv` is enough.
4. After the reset, press **Re-check This**, or wait for the next scheduled run.

#### Why this was flagged

GitHub refused a request from a recipe check or a command-line tool check with a 403 or 429 status. Without a token GitHub allows 60 requests an hour from one network address, and everybody behind the same address shares them. The findings keep the last answer they measured, with its date. A refused check is not a current one. Waiting is always enough, and a token is a credential, so keeping one is your decision.

#### Trigger, command and verdict

- **Trigger:** the `autopkg-checks` finding *N recipe checks refused by GitHub's rate limit, keeping the last answer*, or a CLI tool whose upstream reads `GitHub rate limit; upstream as fetched <date>`. Both mean a processor's GitHub API request was refused with a 403 or 429. Without a token GitHub allows 60 API requests an hour from one address, and one light 3 run makes one per GitHub-backed recipe and per GitHub-backed `.download` tool, so two runs close together can spend it.
- **Found by:** `resolutions.resolve_recipe_checks()`, non-blocking, from `recipe-checks.json` records marked `rate_limited`; and the CLI details line and findings, from `upstream_refused` in `cli-tools.json`.
- **Command:** none is handed over. Waiting closes it: the window resets within the hour, and the next third-party run asks again. A token raises the limit: AutoPkg sends one from its `GITHUB_TOKEN` preference, or from `~/.autopkg_gh_token` when the preference is unset. To check whether either is there without printing it: `defaults read com.github.autopkg GITHUB_TOKEN >/dev/null 2>&1 && echo set`, and `test -e ~/.autopkg_gh_token && echo present`.
- **Verdict:** `never` automate the token. It is a credential, and whether to keep one is the operator's decision; this Mac's were deleted on purpose. Waiting needs no action at all.
- **Careful:** a refused check is not a current one. It shows the verdict its last check measured, with that date, or `unknown`; a kept update still fails the light until it is installed.
- **Careful:** do not run `autopkg run -vvv` to see what happened. `-vvv` prints the whole recipe environment, `GITHUB_TOKEN` included; `-vv` shows each processor's output and is what the failed-check finding uses.

### 25. Update a package nothing else here sees

- **Walkthrough key:** `update-package`

1. Read the item: the package id, the version installed, the version the recipe resolves. Then check when and from where the package was installed:

   ```bash
   pkgutil --pkg-info <package id>
   ```

   An install time that matches when this Mac was set up, or a package your organization's tools delivered, means IT owns it. Ask IT before you replace it, or snooze the finding.
2. Run the item's command. `autopkg make-override` comes first when there is no override yet; read the new override, then run it:

   ```bash
   <command>
   ```

3. The install asks for an administrator password; it runs a package installer.
4. Press **Re-check This**. It re-reads the package receipt, which the install rewrites. To undo, there is no uninstall for most packages; reinstall the older version if you kept it.

#### Why this was flagged

Light 3 found a package receipt that no app, command-line tool or IT delivery accounts for, with a version older than what its recipe's `.download` offers. The match from receipt to recipe is by package id, or by name alone on a separate finding. The suggestion is wrong if your organization's setup package or your device management installed the package, because the recipe run replaces their copy. Step 1 shows when and how it was installed. A name match also needs a check that the recipe is the same product.

#### Trigger, command and verdict

- **Trigger:** light 3's `packages_behind`: a package the receipt database records, that no scanned app or CLI tool covers and IT does not deliver — munki enforcing it, munki's catalog listing it, or MDM installing it or the bootstrap pkg laying down its files — is older than what its recipe's `.download` resolves. Outset was the first candidate, at 4.3.0.22014 against 4.3.0.22031, until the bootstrap exemption filed it as IT's.
- **Found by:** `pkg_receipts.resolve()`, in the `pkg-receipts` category (*Packages* in the sidebar), read from `pkg-receipts.json`.
- **Command:** the finding's own, per package: `autopkg run <override identifier>` where an override for the `.install` exists, else `autopkg make-override <Install>.install` and then the run. *Re-check This* re-reads the receipt, which the install rewrites, so the finding clears without a light run.
- **Verdict:** `confirm`. The `.install` runs a package installer with administrator rights, and nothing yet verifies that the install recipe's package has the receipt's id (todo T22).
- **Careful:** a package matched by name alone is on its own finding and was never compared; confirm the recipe is that product before acting on it, and add the id to `KNOWN_RECIPES` if it is.
- **Careful:** a receipt whose payload is gone is never compared or offered an update. It is on its own optional finding, *receipts for software no longer on disk*, with `pkgutil --forget` as its command (task 40).
- **Careful:** a package munki enforces is never on this list, and with munki's catalog unreadable nothing here blocks at all — the finding says so on each package rather than guessing whose it is. Nor is a leftover component of a munki item: a package whose id family (everything before the last dot) one enforced item lists three or more of, as munkitools does `com.googlecode.munki.*`.

### 26. Git on a Mac with only Xcode

- **Walkthrough key:** `git-without-shim`

1. Run `xcode-select --install` and accept Apple's dialog. It installs the tools to `/Library/Developer/CommandLineTools`, beside Xcode, and leaves Xcode selected.
2. Check the tools' git passes the dependency check:

   ```bash
   managed_python3 daemon/dependencies.py --verify git /Library/Developer/CommandLineTools/usr/bin/git
   ```

3. Leave `GitPath` unset. The git row's advice goes away once git no longer resolves to the shim, and light 2 runs this git from its next run.

#### Why this was flagged

Settings → Dependencies found that git resolves to `/usr/bin/git`, the shim Xcode answers through, because the Command Line Tools are not installed. The shim works, and nothing fails because of it. Each git call takes about twice as long: 40.5ms against 21.2ms, measured on one Mac. Skip this if you do not use the Git light.

#### Trigger, command and verdict

- **Trigger:** none on most Macs. Downtimer runs the Command Line Tools' git, `/Library/Developer/CommandLineTools/usr/bin/git`, whenever that file exists and `GitPath` is not set. A Mac with Xcode and without the Command Line Tools has no such file, so git resolves to the `/usr/bin/git` shim, and every git call pays the shim's lookup as well: 40.5ms against 21.2ms measured here.
- **Found by:** nothing on a light. Settings → Dependencies shows advice under the git row while git resolves to the shim, and its (i) opens this note. The cost shows as `git work` in light 2's `repo walk` log line.
- **Command:** install the Command Line Tools beside Xcode. Apple's dialog asks first, and nothing else changes:

  ```bash
  xcode-select --install
  ```

- **Verdict:** `once`. `softwareupdate` updates the tools' git in place afterwards, through light 1's own findings, so there is no second thing to keep current.
- **Careful:** this is an advanced setting. The shim works, so a Mac that keeps it fails nothing. `GitPath` still names any other copy of Apple's git, checked with `managed_python3 daemon/dependencies.py --verify git <path>` first, and never a wrapper script, which the dependency check refuses. Clear it with `defaults delete com.github.arubdesu.downtimer GitPath` to go back to the default.

### 27. Update an app through its own updater

- **Walkthrough key:** `self-updater`

1. Press **Open App**, or run `open <path>`.
2. Use the app's own **Check for Updates**, usually in its app menu, and install the update it offers. Some apps update on their next launch instead.
3. Quit and reopen the app so the new version is the one installed.
4. Press **Re-check This**. It reads the bundle on disk offline.

#### Why this was flagged

Light 3 read the update feed the app declares for its own updater, and found a release newer than the installed one. The app has no autopkg `.install`, so its own updater is the route. A release that needs a newer macOS is held, not offered. An app whose feed could not be read is shown but never compared, so nothing says it is behind.

#### Trigger, command and verdict

- **Trigger:** light 3's `apps_behind_own_updater`: an app with no autopkg `.install` whose own updater's feed lists a newer release than the one installed. Cursor was the first, 3.25.9 against 3.28.7.
- **Found by:** `self_updaters.resolve()`, in the `self-updating` category (*Self-updating* in the sidebar), read from `self-updaters.json`.
- **Command:** none; the finding's button is **Open App**. The app's updater offers the update on launch or under its own *Check for Updates*. *Re-check This* re-reads the bundle once it has relaunched.
- **Verdict:** `confirm`. The vendor's updater has no autopkg trust info, the same reasoning as decision 38's self-updating CLI tools.
- **Careful:** an app shown as having no readable feed was never compared. Opening it is still the remedy, and nothing measured says it is behind.
- **Careful:** a release needing a newer macOS is held, not offered, and fails nothing.

### 28. Fix a dependency the checks refuse

- **Walkthrough key:** `fix-dependency`

1. Read the finding: it says whether the tool is missing, signed by someone unexpected, or too old.
2. Run the finding's command:

   ```bash
   <command>
   ```

3. If it was the signature check, the command shows who signed the copy at `<path>`. Reinstall from the provider the finding names, or point the tool's path preference (Settings → Dependencies) at a copy that passes.
4. Settings → Dependencies checks a new path before saving it. Press **Re-check This** afterwards.

#### Why this was flagged

Before a light runs a tool, downtimer checks that the tool exists, that its signature names the expected publisher, and that its version meets a floor. A tool that fails is not run, and the checks that need it do not run either. If you installed a build from another publisher on purpose, the signature check refuses it by design. Set the tool's path in Settings → Dependencies to a copy that passes.

#### Trigger, command and verdict

- **Trigger:** a tool a light depends on is missing, fails its signature pin or is below its version floor; the finding is *N is not usable*.
- **Found by:** `resolutions.resolve_dependencies()`, from `dependencies.json`.
- **Command:** `autopkg run <Recipe>.install` when the org publishes an install recipe for it, else `codesign -dv --verbose=2 <path>`, which shows why the signature check failed.
- **Verdict:** `confirm`. Replacing a tool a light runs changes what every check runs.

### 29. Install the macOS update Software Update offers

- **Walkthrough key:** `install-apple-updates`

1. Save your work; most macOS updates restart the Mac.
2. Press **Open Software Update**, which opens System Settings → General → Software Update.
3. Install what it lists. The finding names the same update, with its version.
4. After the restart, open the menubar and press **Re-check This**, or wait for the next light 1 run.

#### Why this was flagged

Light 1 ran `softwareupdate --list`, and Apple offered an update for this Mac. An offered update has a known fix, so it fails the light even before any other feed lists the release. The suggestion is wrong only if your organization asked you to wait for this release. Snooze the finding until then.

#### Trigger, command and verdict

- **Trigger:** light 1's `macos_updates_offered`: `softwareupdate --list` offers an update for this Mac.
- **Found by:** `resolutions.resolve_apple_updates()`, from `apple-updates.json`.
- **Command:** none; the finding's button is **Open Software Update**.
- **Verdict:** `confirm`. A macOS update restarts the Mac.

### 30. Install App Store updates

- **Walkthrough key:** `install-app-store-updates`

1. Run the finding's command, or press **Open in App Store**:

   ```bash
   <command>
   ```

2. Update each app the finding lists. An app in an App Store bundle may not show on the Updates page; its item opens its own store page instead.
3. **Held apps need nothing yet.** A release only days old may not be offered yet; one needing a newer macOS waits on a macOS upgrade; a Creator Studio app the App Store's own table has not offered is not offered to this account.
4. Press **Re-check This**. It re-reads the installed versions from disk.

#### Why this was flagged

Light 1 compared each App Store app's installed version with its store listing. A release only days old, or one that needs a newer macOS, is held and fails nothing. An app from an Apple bundle may not show on the Updates page, so its item opens the app's own store page.

#### Trigger, command and verdict

- **Trigger:** light 1's `store_apps_outdated`: an App Store app is older than its store listing, and nothing says the App Store is not offering the update.
- **Found by:** `resolutions.resolve_mac_app_store()`, from `mac-app-store.json`.
- **Command:** `open macappstore://showUpdatesPage`, or each item's store page.
- **Verdict:** `auto-report`. The App Store installs signed updates from Apple.

### 31. Remove an Apple app the App Store no longer lists

- **Walkthrough key:** `remove-superseded-apple-app`

1. Open the replacement the item names and check it opens your documents.
2. Quit the old app, then move it to the Trash rather than deleting it:

   ```bash
   mv <path> ~/.Trash/
   ```

3. Press **Re-check This**. To undo, drag it back from the Trash.

#### Why this was flagged

Light 1 found an Apple app that Apple shipped again under a new name, with the old copy still installed: Keynote beside Keynote Creator Studio. The App Store no longer updates the old one. Removing it is optional. Keep it if a document opens only in the old app.

#### Trigger, command and verdict

- **Trigger:** an Apple app shipped again under a new name and bundle id, with the old copy still installed: Keynote beside Keynote Creator Studio.
- **Found by:** `resolutions.resolve_mac_app_store()`, as *N Apple apps no longer on the App Store, replaced by editions you have installed*, optional cleanup that fails nothing. It blocks nothing.
- **Command:** none, by design.
- **Verdict:** `never` automated. Removing an app is a decision, and the old one still opens documents.

### 32. Install an app update autopkg already downloaded

- **Walkthrough key:** `install-downloaded-update`

1. Quit the app the item names.
2. Run the item's command. On the first finding it installs the package your own run built; on the others it runs the override by its own identifier:

   ```bash
   <command>
   ```

3. Open the app and check its version under its About window.
4. Press **Re-check This**. It re-reads the installed version from the bundle and compares it with the version the light recorded. An item whose version was not read cannot be cleared that way; the next light 3 run decides it.

#### Why this was flagged

Light 3 ran the app's autopkg recipe in check mode and compared what it offers with the installed bundle. When your own autopkg cache already has a package for that release, the finding hands over the package install, because `autopkg run` skips an install whose download did not change. The suggestion is wrong while a staged update from the app's own updater is older than this release: quitting the app puts the older copy back. Remove the staged update first (task 35).

#### Trigger, command and verdict

- **Trigger:** light 3's recipe check found the installed app older than the version its `.install` override's recipe offers, or downloaded a new release whose version it could not read; or, optionally, found nothing new upstream in a download whose version it could not read.
- **Found by:** `resolutions.resolve_autopkg_updates()`, as *N apps behind a package your own autopkg run already built*, *N apps behind the version their recipe offers* or *N apps have a new download whose version was not read*, and the optional *N apps whose recipe download's version was not read*, from `recipe-checks.json` and the receipts in your own AutoPkg cache.
- **Command:** per app, `sudo /usr/sbin/installer -pkg <package> -target /` when the newest receipt in your own AutoPkg cache for that override read the offered version and handed that package to its Installer step; otherwise `autopkg run <override identifier>`. On the optional finding, `autopkg run -v <override identifier>` where your own cache has no run of the same file, the package that run built where it does, or nothing.
- **Verdict:** `confirm`. The install replaces the app and asks for an administrator password.
- **Careful:** `autopkg run` installs only when its download is new to your cache. Once your own run has fetched the offered release, its Installer step skips and the run reports success with the app unchanged, which is why the first finding hands over the package instead. An item on the second finding says what your cache did not establish.
- **Careful:** if the app also has a staged Squirrel update older than this release, remove it first (task 35). Otherwise quitting the app puts the older copy back.

- **If the install step fails:** AutoPkg's root daemon does the install, so Terminal does not show all of it. `/var/log/autopkginstalld` records each copy and package install and needs no `sudo` to read. `/var/log/install.log` has macOS's own detail for a package.

### 33. Fix a recipe check that failed

- **Walkthrough key:** `fix-failed-recipe-check`

1. Run the item's command and read the last processor's error:

   ```bash
   <command>
   ```

2. A changed download page or URL is the recipe's to fix: check the recipe repo for a newer version with `autopkg repo-update`, then report it to the repo's owner.
3. A GitHub rate limit is task 24; nothing to fix.
4. A note reading *the certificate chain is not trusted by curl (TLS inspection on this network?)* means something between this Mac and the vendor re-signs TLS with a root curl does not trust, and nothing in the recipe is wrong. See who issued the chain, then have that root trusted for curl or the vendor's host exempted from inspection:

   ```bash
   openssl s_client -connect <host>:443 -servername <host> </dev/null 2>/dev/null | grep -E '^(issuer|subject)='
   ```

5. Press **Re-check This** after the next light 3 run.

#### Why this was flagged

Light 3 ran the app's recipe with `autopkg run --check`, and it exited with an error, so nothing is known about whether the app is current. The command runs the same check again with more output and installs nothing. The cause is often outside the recipe: a rate limit, a network that inspects encrypted traffic, or a vendor's site that is down. Read the last processor's error before you change the recipe.

#### Trigger, command and verdict

- **Trigger:** an app's `autopkg run --check` exited with an error, so its currency is unknown.
- **Found by:** `resolutions.resolve_recipe_checks()`, as *N recipe checks failed*, from `recipe-checks.json`.
- **Command:** per check, the same check again at `-vv`, with `--check` kept so nothing is installed.
- **Verdict:** `never` automated. Each failure is its own diagnosis.

### 34. Point a recipe at the feed its app declares

- **Walkthrough key:** `stale-recipe-feed`

1. Quit the app the item names.
2. Read the item: it names the app's own feed and the one the recipe reads. Run the item's command, which edits the override and then runs it:

   ```bash
   <command>
   ```

3. Open the app and check its version under its About window.
4. Press **Re-check This**. It re-reads the bundle on disk against the feed figure the light measured.
5. The recipe's parent still names the old feed. Open an issue or a pull request on the recipe's repo, so other overrides get the fix.

#### Why this was flagged

Light 3's recipe check said the app is current, but the app's own update feed offers a newer release, so the recipe reads an older feed. The command points your override at the feed the app declares. The suggestion is wrong if the recipe reads the older feed on purpose, for example to stay on a major version your organization approved. Read the recipe's description, and ask its maintainer if you are not sure.

#### Trigger, command and verdict

- **Trigger:** light 3's `recipe_feed_stale`: an app's recipe check said `current`, and the app's own update feed offers a newer release: the Sparkle feed its bundle declares, or, for an app that declares none, the update service `self_updaters.CURATED_FEEDS` records for its bundle id, as GitHub Desktop's Squirrel service is. Kaleidoscope was the first: 7.1 installed, its `v7` feed offering 7.1.1, its recipe reading the `v3` feed, whose newest is 7.1.
- **Found by:** `recipe_feeds.resolve()`, in the `recipe-feeds` category (*Recipe feeds* in the sidebar), read from `recipe-feeds.json`.
- **Command:** per app, where the recipe chain reads `%SPARKLE_FEED_URL%`, `/usr/libexec/PlistBuddy -c "Set :Input:SPARKLE_FEED_URL <app feed>" <override> && autopkg run -v <override identifier>`, with `Add :Input:SPARKLE_FEED_URL string <app feed>` when the override does not set the key itself. Only the run where the recipe already reads the app's feed. None where the chain reads no such input, could not be read, or the app's feed is an update service rather than an appcast.
- **Verdict:** `confirm`. The run installs the app and asks for an administrator password, and the override edit changes what every later run downloads.
- **Careful:** the override's trust information covers its parent recipes, not its Input, so changing the feed needs no `update-trust-info`. The parent still reads the old feed: tell the recipe's repo, or the change lives only in your override.
- **Careful:** an app whose recipe takes no feed input, or whose own feed is an update service such as Squirrel's, has no command. Its own updater is the remedy: open it and use its **Check for Updates**.

### 35. Remove a staged update older than the installed app

- **Walkthrough key:** `remove-staged-update`

1. Run the item's command. It is safe with the app running:

   ```bash
   <command>
   ```

2. Press **Re-check This**. It reads the ShipIt folder and both bundles again.
3. If the installed copy is already the older one, the app was quit since: install the release again from the *Updates ready* finding (task 32).

#### Why this was flagged

Light 3 found that an app's Squirrel updater staged a release older than the installed one. When the app quits, Squirrel moves the staged copy over the installed one, whatever the versions are. The command removes only the staged download. Do not remove `ShipItState.plist` instead: without it the updater fails and restarts again and again.

#### Trigger, command and verdict

- **Trigger:** light 3's `staged_update_older`: an app's Squirrel updater staged a release in `~/Library/Caches/<bundle id>.ShipIt/` that is older than the installed copy, so quitting the app moves the older release over the newer one. GitHub Desktop was the first: its updater staged 3.7.0, its `.install` override then installed 3.7.1, and quitting the app put 3.7.0 back.
- **Found by:** `staged_updates.resolve()`, in the `staged-updates` category (*Staged updates* in the sidebar), from `staged-updates.json`, each request read again from disk.
- **Command:** per app, `rm -rf <the staged update's directory>`, the `update.<random>` folder inside the app's ShipIt folder that contains the staged bundle. `ShipItState.plist` stays.
- **Verdict:** `confirm`. It deletes a download the app's updater made, and nothing else.
- **Careful:** do not remove `ShipItState.plist` instead. ShipIt reads it again after the app quits; without it the read fails, ShipIt exits with an error, and launchd restarts it after every unsuccessful exit. With the staged bundle gone, ShipIt finds nothing to install and gives up without touching the app.
- **Careful:** an item with no command names a staged bundle outside its ShipIt folder. Nothing is removed for you there; look at what the request names before deleting anything.
- **Careful:** a staged update newer than the installed copy, or the same, applies when the app quits and fails nothing. One whose version did not read is shown and fails nothing either.

### 36. Switch an install that runs under Rosetta to its arm64 build

- **Walkthrough key:** `switch-to-arm64-build`

1. Run the item's command:

   ```bash
   <command>
   ```

2. Check the new build: `lipo -archs <path>` prints `arm64`.
3. Press **Re-check This**. It reads the executable's header again.

#### Why this was flagged

Light 3 found an app or tool with no arm64 code, so it runs under Rosetta, and its recipe can fetch an arm64 build. The finding says where the arm64 value came from. A value from the naming convention is a guess, not a value the recipe lists. If the run finds no download, the guess was wrong: set the input back to its old value.

#### Trigger, command and verdict

- **Trigger:** light 3's `rosetta_fixable`: an app or command-line tool has no arm64 slice, and its recipe can fetch an arm64 build. On this Mac, `git-lfs`: its override sets `BITS` to `amd64`.
- **Found by:** `rosetta.resolve()`, in the `rosetta` category (*Rosetta* in the sidebar), from `rosetta.json`.
- **Command:** per item, the PlistBuddy edit of the override's architecture input, then `autopkg run -v` of the override; or, for an arm64 recipe in the same family, `autopkg make-override` of it, then `autopkg run -v`.
- **Verdict:** `confirm`. It changes which build the override installs.
- **Careful:** a value the finding says comes from the naming convention is the arm64 spelling of the Intel one (`amd64`, `x86_64` or `x64` to `arm64`), not a value the recipe names. If the run finds no download, set the input back.

### 37. Turn off Open using Rosetta for a universal app

- **Walkthrough key:** `clear-open-using-rosetta`

1. Reveal the app in Finder and press Command-I.
2. Untick **Open using Rosetta**.
3. Quit the app and open it again.
4. Press **Re-check This**. It reads the preference again.

#### Why this was flagged

Light 3 read the Launch Services preferences and found a universal app set to *Open using Rosetta*, so it runs its Intel code translated. Keep the setting if the app loads a plugin that has only an Intel build. That plugin is often why somebody set it.

#### Trigger, command and verdict

- **Trigger:** light 3's `rosetta_forced`: a universal app is set to *Open using Rosetta*, so it runs its Intel slice translated.
- **Found by:** `rosetta.resolve()`, in the `rosetta` category, from `Architectures for arm64` in `~/Library/Preferences/com.apple.LaunchServices/com.apple.LaunchServices.plist`.
- **Command:** none. Launch Services changes this setting only through Get Info.
- **Verdict:** `confirm`. A plugin that has only an Intel build can be the reason it was set.

### 38. Replace a universal install with its arm64-only build

- **Walkthrough key:** `arm64-only-build`

1. Run the item's command:

   ```bash
   <command>
   ```

2. Check the new build: `lipo -archs <path to the app's executable>` prints `arm64`.

#### Why this was flagged

Light 3 found a universal install whose recipe also offers an arm64-only build. The finding states how much space the Intel code takes. Nothing is broken, so this is optional. Keep the universal build if you copy the app to an Intel Mac.

#### Trigger, command and verdict

- **Trigger:** a non-blocking `rosetta` finding: a universal install whose recipe names an arm64-only build. The finding states the bytes its x86_64 slices take.
- **Found by:** `rosetta.resolve()`, in the `rosetta` category.
- **Command:** per item, the PlistBuddy edit of the override's architecture input to the arm64-only value, then `autopkg run -v`.
- **Verdict:** `confirm`. Optional: the universal build works.

### 39. Clear AutoPkg's cache

- **Walkthrough key:** `clear-autopkg-cache`

1. Pick a line, the largest first, and run it:

   ```bash
   <command>
   ```

2. Press **Re-check This**. It measures the whole cache again: the line you cleared goes, and the finding clears once the total is under the threshold.
3. Stop whenever the finding clears. To clear everything at once instead, run the dry run line, read it, then the clear-all line.

#### Why this was flagged

Light 3 measured the total size of autopkg's cache folder against `AutopkgOperatorCacheThresholdGB`, 2 GB by default. Each line clears one recipe's cache, largest first, and that recipe downloads in full on its next run. A recipe whose cache has a package another finding still hands over gets no line. If you keep a large package on purpose, raise the threshold instead.

#### Trigger, command and verdict

- **Trigger:** AutoPkg's own cache, its `CACHE_DIR` (`~/Library/AutoPkg/Cache` unless set), totals more than `AutopkgOperatorCacheThresholdGB`, 2 GB by default. On the development Mac on 2026-12-12 it was 23.2 GB, mostly built packages named by version (ChatGPT's folder alone 6.9 GB, GitHub Desktop's 4.1 GB) and unpacked payloads (AppleGit's, cached under three identifiers).
- **Found by:** `operator_cache.resolve()`, in the `autopkg-cache` category (*AutoPkg cache* in the sidebar), measured from disk on every report build. Optional: it fails no light.
- **Command:** per recipe, largest first, `autopkg clear-cache <identifier>`; then `autopkg clear-cache --dry-run all` and `autopkg clear-cache all` to clear everything.
- **Verdict:** `confirm`. Each line deletes one recipe's downloads, packages, receipts and work folders, never the app, and the next run of that recipe makes them again.
- **Careful:** a recipe whose cache contains something another finding still reads, such as the package an *Updates ready* finding hands over, has no line, and clearing everything is not offered until it is used. Install from that finding first.
- **Careful:** a cleared recipe downloads in full on its next run, because AutoPkg asks the server whether a file changed only when it has the file.
- **Careful:** if a line answers *No valid recipe found*, no recipe AutoPkg can reach uses that folder any more. Move it to the Trash in Finder.
- **Careful:** a Mac that keeps one large app's package on purpose can sit over the threshold. Raise it with `defaults write com.github.arubdesu.downtimer AutopkgOperatorCacheThresholdGB -float <gigabytes>`, or set 0 to turn the finding off.

### 40. Forget a receipt whose software is gone

- **Walkthrough key:** `forget-orphaned-receipt`

1. Read the item: the package id, its version and what is gone.
2. Run the item's command. It asks for an administrator password:

   ```bash
   <command>
   ```

3. Press **Re-check This**. The receipt is gone, so the finding closes.

#### Why this was flagged

Light 3 found a package receipt that no app, tool or IT delivery accounts for, and whose files are gone: the app it installed is missing, or more than half the files it lists are. When nothing it lists is left, forgetting the receipt deletes the record only, never a file. If the software moved rather than went away, forgetting is still safe: the next install writes a new receipt. When files it lists are still installed, such as a LaunchDaemon and its privileged helper, the command first stops each listed background job, removes those files, and forgets the receipt last, because the receipt is the only record that ties them to the software.

#### Trigger, command and verdict

- **Trigger:** a non-blocking `pkg-receipts` finding: a package receipt no munki item, MDM package, scanned app or CLI tool claims, whose payload is gone from disk. The payload's app decides when it has one; with none, more than half of the files its bill of materials lists must be missing. `com.twocanoes.pkg.DFU-Blaster` was the first: its `/Applications/DFU Blaster Pro.app` is gone, and the receipt read as a name match a recipe might update.
- **Found by:** `pkg_receipts.resolve()`, in the `pkg-receipts` category (*Packages* in the sidebar), read from `pkg-receipts.json`.
- **Command:** per receipt, `sudo pkgutil --forget <package id>`; when files it lists outside the app are still on disk, `{ sudo launchctl bootout system <plist> || true; } && sudo rm <plist> <helper> && sudo rm <other files> && sudo rmdir <emptied folders> && sudo pkgutil --forget <package id>` (decision *An orphaned receipt's installed files are removed before it is forgotten*).
- **Verdict:** `confirm`. Optional tidying: the receipt fails nothing. The forget alone deletes the receipt database's record and no file; the longer form deletes the listed files no other receipt lists.
- **Careful:** a receipt with no measurable payload is never on this list: a scripts-only package, or one whose files a staging directory such as `/private/tmp` received for a postinstall script to move. GPG Suite stages four of its packages that way, and its receipts are reported as having no recipe instead.
- **Careful:** if the software was moved rather than removed, the receipt still names the old place, and forgetting it is still safe: a later install writes a fresh receipt.
- **Careful:** downtimer's own receipt, `com.github.arubdesu.pkg.downtimer`, is never on this list, even with the app moved out of `/Applications`: the installer's upgrade check reads it. Light 3's details name it as not counted as orphaned.

### 41. Update a package a team or your Brewfile manages

- **Walkthrough key:** `managed-package`

1. Read the item: the package, its installed version, the newer one, and the line under it that says which manager puts it back.
2. For a team's package (*IT-managed*, *carafe* or *Workbrew*), run that team's updater: Managed Software Center for munki and carafe, Workbrew for Workbrew. There is no command to copy, because the team puts the package back whatever you run.
3. For a package of yours (*Brewfile*, or Mine ticked in **Settings → Managed Packages**), run the item's command:

   ```bash
   <command>
   ```

4. To set this newer version aside instead, open **Settings → Managed Packages** and press **Snooze** on the package's row: the row returns when upstream publishes the version after it.
5. The finding is read again on the next third-party check; **Re-check This** cannot answer for it.

#### Why this was flagged

Light 3 lists every package munki, carafe and Workbrew put back, and the formulae a Brewfile declares. munki's newer version is its own report's `ItemsToInstall`; a formula's is Homebrew's API cache, the JSON `brew` last downloaded. A team's newer version fails nothing, because downtimer has no command for it. Yours fail the light while behind, with `brew upgrade` to close them.

#### Trigger, command and verdict

- **Trigger:** a finding in *IT-managed*, *carafe*, *Workbrew* or *Brewfile*: a newer version munki's report or Homebrew's API cache names, a package whose newer version could not be read, one snoozed, or one with Check unticked.
- **Found by:** `team_managed.resolve()`, read from `team-managed.json`, which light 3's `team_managed.survey()` writes.
- **Command:** none for a team's package; for one of yours, `<prefix>/bin/brew upgrade [--cask] <name>`, and *Copy Remove Command* hands over `brew uninstall`.
- **Verdict:** `confirm` for yours; `never` for a team's, which only its updater does.
- **Careful:** a Brewfile's formula comes back on the next `brew bundle` unless its line is removed too, and a team's comes back whatever you remove.
- **Careful:** with carafe installed, a formula gets no *Copy Remove Command* while munki's report or catalogs cannot be read, since carafe may put it back through one of them; the carafe reading names what did not read.
- **Careful:** ticking Mine on a munki item takes it out of munki's exemption, so its app, tool or package is checked under the category that checks anything you installed. munki still puts it back while its manifest lists it.

### 42. Clear a build or tool cache

- **Walkthrough key:** `clear-build-cache`

1. Read the item: which tool's cache it is, its size, and, for Bazel, the checkout it was built for.
2. Run the item's command:

   ```bash
   <command>
   ```

3. Press **Re-check This**. It measures that cache again from where its tool last said it is, and the finding clears once nothing is left to list.

#### Why this was flagged

Light 3 measured each build and tool cache against its own threshold. A Bazel output base whose checkout is gone is reported at any size, because nothing can ever read it again. A pre-commit config that is gone is reported too, so `pre-commit gc` can drop it. A line that frees less than 100 MB is not reported. If you keep a large cache on purpose, raise its threshold instead.

#### Trigger, command and verdict

- **Trigger:** a cache over its threshold: Bazel's output root over `BazelCacheThresholdGB` (10 GB), Go's over `GoCacheThresholdGB` (5 GB), pip's over `PipCacheThresholdGB` (2 GB), npm's over `NpmCacheThresholdGB` (2 GB), pre-commit's store over `PreCommitCacheThresholdGB` (1 GB). Or, at any size, a Bazel output base whose checkout is gone, or a pre-commit config whose file is gone. On the development Mac on 2026-12-14: Bazel 13 GB over six output bases, Go 1.4 GB (about 19 GB that morning), pip 1.5 GB, npm 1.2 GB, pre-commit 497 MB with 3 of 10 configs gone.
- **Found by:** `build_caches.resolve()`, read from `build-caches.json`, which light 3's `build_caches.survey_all()` writes. The categories *Bazel cache*, *Go cache*, *pip cache* and *npm cache* appear only while they have findings; pre-commit's finding is in *Pre-commit*. Optional: none fails a light.
- **Command:** Bazel, checkout still here: `cd <checkout> && bazel clean --expunge_async`. Bazel, checkout gone: `chmod -R u+w <output base> && rm -rf <output base>`. Go: `go clean -cache`. pip: `pip3 cache purge` (or `pip`, whichever was asked). npm: `npm cache clean --force`. pre-commit: `pre-commit gc`.
- **Verdict:** `confirm`. Each clears what its tool rebuilds or downloads again when it next needs it.
- **Careful:** `bazel clean --expunge_async` moves the output base aside and deletes it in the background, so the folder is gone from the listing at once while its bytes take a moment to be freed. Measured by the operator on 2026-12-18: it returned in 3.9s, including starting a Bazel server.
- **Careful:** a Bazel output base whose checkout is on a disk that is not mounted, or whose server is still running, is not offered.
- **Careful:** where a cache is comes from asking its tool (`go env GOCACHE`, `pip cache dir`, `npm config get cache`), at most once a week or when the tool's binary changes. If the ask failed, the finding says the location is unknown rather than guessing a default.

### 43. Pull many repos behind their upstream in one batch

- **Walkthrough key:** `batch-pull`

1. In the Resolutions window, select a git finding whose items are pulls, such as *repos on the default branch but behind*, and press **Copy Batch Command**. The line names the batch tool and one `--path` per item.
2. Paste it into Terminal with `--dry-run` added at the end, and read the plan: what will be pulled, in which order, from which host, and what will not run and why.

   ```bash
   managed_python3 <batch_pull.py> --path <path> --path <path> --dry-run
   ```

3. Run the same line without `--dry-run`. Pulls run one at a time, with a 2-second pause between two pulls to one host. Each uses your own git credentials and never answers a prompt.
4. Read the summary. Paste any command listed as *to paste* yourself: a `gh repo sync` item, a pull that failed, or what was left when a host refused.
5. Press **Re-check This** on the finding. The items it pulled clear.

#### Why this was flagged

No check reports this task by itself. It is a way to close many *behind* items at once, for a finding whose items each hand over `git pull --ff-only`. The batch tool re-checks each item before it acts, so a repo that became dirty or already caught up is skipped. It runs nothing but fast-forward pulls, so it never makes a merge. If a host answers with a rate limit, it stops and lists what is left instead of trying again.

#### Trigger, command and verdict

- **Trigger:** a git finding with fast-forward pull items: `behind_upstream` (`git -C <repo> pull --ff-only`) or `fork_behind_project` with a project remote (`git -C <repo> pull --ff-only <project_remote> HEAD`). The report puts `batch_command` on such a finding (`batch_handover.attach`), and the window shows **Copy Batch Command** when the finding is selected.
- **Found by:** `batch_handover.attach()` in `resolutions.build_report()` and in the re-check's merge; the button is `BatchCommandButton` in `ResolutionWindow.swift`.
- **Command:** `managed_python3 <app>/Contents/Resources/sidecar/batch_pull.py --path <repo> …`, with `--dry-run` to stop after the plan and `--pause <seconds>` to change the pause. The exit codes are in *Error handling and exit code map* in [exit-codes.md](exit-codes.md).
- **Verdict:** `confirm`. The person starts it, it changes each checkout by a fast-forward only, and it reports each result in `batch.log` and `batch-pull.json`.
- **Careful:** it holds the Git light's run lock, so it refuses to start while a Git light runs, and a scheduled Git light that starts during the batch does nothing until its next interval.
- **Careful:** a pull runs the repo's own hooks, as a pasted pull does. A `gh repo sync` item is never run: it signs in to GitHub and writes to your fork.

### 44. Trust an override again after its parents changed

- **Walkthrough key:** `retrust-override`

1. Run the item's command and read what changed in each parent recipe, processor or script it names. Where the recipe repo has the commit the override was trusted at, it prints the git log and diff since then:

   ```bash
   <command>
   ```

2. If the change is one you accept, trust the override again. The pane shows the exact line under the item's command, after *After reading what changed, trust it again:*, and **Copy Trust Command** copies it:

   ```bash
   autopkg update-trust-info <override>
   ```

3. If the change is not one you accept, leave the override refused, and pin or replace the parent recipe instead.
4. Press **Re-check This**. It hashes the files the override's trust info names again, and the finding clears once they match.

#### Why this was flagged

Light 3 hashed every file each override's `ParentRecipeTrustInfo` names, the way autopkg does before every run, and one or more differed from the recorded hash. autopkg refuses to run such an override, with *Failed local trust verification*, so every `autopkg run` through it fails, including the install and check commands other findings hand over for it; those findings say so in their note. Usually the cause is a `git pull` in a recipe repo. Re-trusting without reading the diff defeats the check: it exists so that a changed parent cannot run code nobody reviewed. A finding *whose trust was not compared* means a recorded file is not at its recorded path, will not read, or the override is YAML. It blocks nothing, and its command asks autopkg itself.

#### Trigger, command and verdict

- **Trigger:** an override in a folder autopkg searches whose recorded SHA-256 for a parent recipe, non-core processor or PkgCreator script differs from the file at its recorded path. On the development Mac on 2026-12-18: `AppleGit.install`, `DFUBlaster.install` and `santa.munki` of 27.
- **Found by:** `override_trust.resolve()` in `resolutions.build_report()`, as *N overrides autopkg refuses to run until they are trusted again*, in *Overrides*. Light 3 fails with `override_trust_differs`.
- **Command:** per override, `autopkg verify-trust-info -vv <override>` to read the change, then `autopkg update-trust-info <override>`.
- **Verdict:** `confirm`. Each diff is a review only a person can do.

### 45. Repair a tool a pre-commit hook runs

- **Walkthrough key:** `precommit-hook-tools`

1. Pick an item. Its line names the tool, the repo, the state, and where the tool was found: the repo's `.venv`, a listed virtualenv, or the search path.
2. **Interpreter gone:** read the file's first line to see which Python it names:

   ```bash
   head -1 <path>
   ```

3. Reinstall the tool with the pip of a Python that exists, into the repo's `.venv` or a virtualenv you list, then delete the stale copy at `<path>` if it is not the one you reinstalled. Which Python and which virtualenv is your choice, so no command is offered.
4. **Not shown but counted:** a tool found nowhere, read without a version or an upstream figure, or found on the search path rather than in a virtualenv. If the shell you commit from activates a virtualenv that has the tool, list it, and the next check finds it there:

   ```bash
   defaults write com.github.arubdesu.downtimer GitHookToolVirtualenvs -array "<virtualenv>"
   ```
5. **Behind:** the item's command upgrades it with the pip of the virtualenv that answered: `<venv>/bin/python -m pip install -U <distribution>`.
6. Run the hooks once in the repo, then press **Re-check This**:

   ```bash
   cd <repo> && pre-commit run --all-files
   ```

#### Why this was flagged

The Git light read the `.pre-commit-config.yaml` of each repo ticked in the *Tools* column and took the first word of every `language: system` hook's `entry:`. It looked for that tool in the repo's `.venv`, then in each virtualenv `GitHookToolVirtualenvs` lists, then on the search path, as pre-commit does, and ran nothing. An interpreter that is gone means the hook fails on your next commit; it is shown and fails nothing. A version is read from pip's record beside the tool only when the file still matches it. A tool behind is shown only when it was found in a virtualenv and its pip distribution is known, with the pip line; everything else is counted at the end of the finding, never shown as current.

#### Trigger, command and verdict

- **Trigger:** a `language: system` (or `unsupported`) hook in a ticked repo names a tool whose interpreter is gone, or one in a virtualenv that is behind the upstream figure light 3 remembered for a command-line tool of the same name.
- **Found by:** `hook_tool_rows.resolve()` from `resolvers_git.resolve_precommit()`, over `hook_tools.survey()`. No light fails over it.
- **Command:** none for a gone interpreter: a reinstall runs that package's install code under a Python you pick. For a tool behind, `hook_tools.pip_command()`'s line on its item.
- **Verdict:** `never` automate. Which interpreter and which virtualenv own a tool is a decision about the repo, and a reinstall executes third-party code.

### 46. Remove what a removed app left behind

- **Walkthrough key:** `remove-app-leftovers`

1. Read the item: the bundle id it is named for, the folder it is in, its size, and what names its owner.
2. Check that the app is really gone. Installed means found in `AutopkgAppDirs` or an Application Support folder, so an app kept anywhere else reads as removed.
3. Run the item's command. A folder goes to the Trash; a preference file's domain is deleted with `defaults`; a background job is booted out and its plist and helper removed:

   ```bash
   <command>
   ```

4. Press **Re-check This**. It looks at each path again.

#### Why this was flagged

Removing an app from the Finder takes the bundle and nothing else. Light 3 found what it left behind, only where a record names the owner exactly: a container macOS made for that bundle id, or a Homebrew cask whose app is not installed. Data never fails a light: it costs disk, and it is gone for good if you reinstall. A background job whose program is gone, or a privileged helper whose app is gone, fails light 3, because removing the job is the known fix.

#### Trigger, command and verdict

- **Trigger:** light 3's `app_leftovers.survey()`. A folder in `~/Library/Containers`, `Group Containers`, `Application Support` or `Caches`, or a file in `~/Library/Preferences`, named for no installed bundle id and with an exact owner; or a plist in `~/Library/LaunchAgents`, `/Library/LaunchAgents` or `/Library/LaunchDaemons` whose program is gone (`app_leftover_running`), or that runs a program in `/Library/PrivilegedHelperTools` for an app that is gone. Measured on the development Mac on 2026-12-14: 38 Containers, 29 Group Containers, 52 preference files, 6 Application Support folders (153 MB) and 7 Caches folders (42 MB) named for no installed app, before the exact-owner rule; no job or helper.
- **Found by:** `app_leftovers.resolve()`, in the `app-leftovers` category (*Leftovers* in the sidebar), from `app-leftovers.json`, each path looked at again.
- **Command:** per item. A folder: `mv <folder> ~/.Trash/<name> (<location>)`. A preference file: `defaults delete <domain>`. A job: `{ launchctl bootout gui/<uid> <plist> || true; } && rm <plist>`, with `sudo` and the `system` domain for a LaunchDaemon, and `rm` of the helper too.
- **Verdict:** `confirm`. Data in a container or Application Support may be something you meant to keep.
- **Careful:** the size of a container or an Application Support folder is not read, because reading inside another app's data can ask for access. Moving one to the Trash can need Full Disk Access for the terminal.
- **Careful:** helper apps in Application Support are found through Spotlight. When Spotlight is off for the disk or does not answer, Preferences, Application Support and Caches are reported as not read, and no privileged helper's app is called gone, until a later light 3 run can ask again.
- **Careful:** a name that matches no installed app but has no exact owner is counted, not shown: frameworks and command-line tools write preference domains no app declares.

## I'm the problem, it's me

Not toil handed down by anyone else. Habits worth revisiting, where the current arrangement was a reasonable shortcut once and has quietly stopped paying for itself.

These are gentle by design. None is a breach, and the protections involved are weak ones — a local attacker with your session does not care about mode bits. But "it isn't impenetrable" is not an argument for skipping it. Basic precautions are cheap, and the reason to keep them is that it makes the unusual visible: when everything that should be `700` is `700`, the one that is not means something.

### Dot-directories are world-readable by default

Most of `$HOME`'s dot-directories are `755`, so any other local account can list them and read anything inside not separately locked down:

| Directory || Mode | Contains |||
| --- | --- | --- |
| `.ssh` | 755 | `config` at 644 — hosts, users, proxies |
| `.codex` | 755 | `auth.json` (600), an app bundle |
| `.pi` | 755 | `agent/auth.json` (600) |
| `.config` | 755 | assorted tool configuration |
| `.local` | 755 | binaries on `PATH` |
| `.nvm` `.tfenv` `.mint` `.cache` | 755 | toolchains and caches |

Already correct, and the proof the standard is achievable: `.aws`, `.gnupg` and `.amp` are all `700`.

The credential files themselves are fine — `.codex/auth.json` and `.pi/agent/auth.json` are both `600`, and `id_ed25519` is `600`, which is what ssh would refuse to run without. The exposure is one level up: a `755` parent means another user learns *what* you have and where, and `.ssh/config` at `644` is readable outright. Filenames and host lists are reconnaissance even when contents are sealed.

**Trigger:** `stat -f '%Lp %N' ~/.*` shows a mode ending in anything but 0.

**Command:**

```bash
chmod 700 ~/.ssh ~/.config ~/.local ~/.codex ~/.pi
chmod 600 ~/.ssh/config
```

**Automation verdict:** safe to automate for `.ssh`, which has one correct answer. For the rest, propose rather than apply — some tools genuinely expect a group-readable config, and finding out by breaking one is a poor trade for a protection this thin.

### `~/bin` is doing three jobs, none of them well

- **Walkthrough key:** `path-listed-twice`

1. Find which startup file adds each repeated entry. zsh reads these in order for a login, interactive shell:

   ```bash
   grep -n 'PATH' /etc/zprofile ~/.zprofile ~/.zshrc ~/.zlogin 2>/dev/null
   ```

2. Make each addition conditional, or remove the second one. In zsh, `typeset -U path` at the end of `~/.zshrc` keeps the first occurrence of every entry, which is what the shell already runs.
3. Open a new terminal and press **Re-check This** after the next light 3 run: the re-check reads what that run wrote, since asking the shell again means running your profile.

#### Why this was flagged

Light 3 asked your login shell for its `PATH` and found a folder listed more than once. The shell runs the first match, so nothing breaks. A repeat means a startup file adds an entry without checking, which is how an entry ends up in the wrong place. Do not reorder entries to remove a repeat: the order decides which copy of every tool runs.

#### Background, trigger and verdict

It began as somewhere to check out `tfenv` or `munkipkg` and have them just run — shell and Python, no build step, no install. That was a good instinct. What it became is 23 entries mixing four different things:

- **Real binaries**, unmanaged: `ffmpeg`, `ffprobe`, `gh`, `jq`, `rg`, `munkipkg`. Nothing updates these; nothing knows their versions.
- **Symlinks into `/usr/local/bin`** (`coderabbit`) — a redirect to somewhere already on `PATH`.
- **Symlinks into an app bundle** (`falconctl` → `Falcon.app`), which breaks whenever the app moves or is replaced.
- **Symlinks into `~/Library/Python/3.10/bin`** (`pre-commit`, `pylint`) — version-pinned into a user site directory. The symlinks resolve, but a script's shebang can name an interpreter that is gone: `pylint`'s names munki's Python 3.10, which a munkitools upgrade to 3.12 removed, so it fails with `bad interpreter`. The `black` one pointing at Python 3.8 did not resolve at all, which is how the dangling symlinks got onto the earlier task list.

The honest reading is the one you arrived at: `/usr/local/bin` for the symlinks, `/opt` for the checkouts, and let the package manager own the binaries. `~/bin` persists because it was easier at the time, not because it is sound.

**Where it sits matters more than how often.** Measured 2026-12-03 from a login shell, `~/bin` is at `PATH` position 24 of 27, behind `/usr/bin` at 5, so `/usr/bin/jq` wins over `~/bin/jq` and the copy in `~/bin` never runs. An unmanaged copy of a tool is a supply-chain decision either way; its position decides whether the decision is live.

**And entries repeat.** `PATH` has 27 entries and 22 unique:

| Duplicated entry | Times | Positions |
| --- | --- | --- |
| `/opt/local/bin` | 2 | 1, 19 |
| `/opt/local/sbin` | 2 | 2, 20 |
| `~/.orbstack/bin` | 2 | 22, 25 |
| `~/Library/Application Support/JetBrains/Toolbox/scripts` | 2 | 23, 26 |
| `~/bin` | 2 | 24, 27 |

Harmless to correctness, because the shell runs the first match, but it means shell startup files are appending without checking, and that is how an entry ends up somewhere other than where it was meant to go.

- **Trigger:** the login shell's `PATH` lists a directory more than once: `echo $PATH | tr : '\n' | sort | uniq -d` returns anything.
- **Found by:** `cli_tools.duplicated_entries`, from the same `zsh -l -i` answer the inventory resolves against, written as `search_path_duplicates` in `cli-tools.json`; `resolutions.resolve_path_duplicates` makes it a non-blocking `cli-tools` finding naming each entry, its count and its positions. A `cli_search_path` set in configuration is the operator's setting rather than their shell's, and is not reported.
- **Command:** none offered. This is a shell-profile edit and a decision about where tools should live, not a command.
- **Verdict:** `never` automate. Reordering someone's `PATH` changes which binary every future command resolves to. Report it; let a human move it.

### Why these are in this document rather than a light

None of it is drift. Nothing here is a gap that appeared — it is a standard never adopted, so there is no "was correct, now is not" to detect. A pass/fail square answers "has this changed"; these need someone to decide what the target should be first. Once decided, the mode checks are genuinely cheap to enforce, and the `PATH` order is a one-line assertion.

## What to build first, if this becomes code

1. **Task 1 alone.** One `auto` task, idempotent, no privilege, no installed software touched. It proves the plumbing — scheduling, logging, reporting what changed — against the safest possible action.
2. **The bin inventory.** Built: `cli_tools.py` records the resolved search path, every copy of every tracked tool, the `rm` for a shadowed one (task 18), the orphaned launchers (task 3) and the repeated `PATH` entries.
3. **The residue survey**, because tasks 12 and 13 both need it and it is the other missing half: light 3 knows what is installed and whether anyone opens it, and nothing yet knows what that costs on disk. It is also read-only, which makes it safe to build long before anything acts on what it finds.

The approach is settled: `downtimer-provenance` established that a small signed Swift helper emitting JSON, which the daemon reads the same way it reads an AutoPkg audit report, works and is fast. A residue survey is directory sizes and modification times — `URLResourceKey` work Swift does natively — so it should follow that pattern rather than shelling out to `du` 50 times.
4. **Nothing else until an `auto` task has run unattended for a while.** The `confirm` tasks are the majority here, and a remediation engine whose main job is asking permission is worth less than the honest suggestion list we already have.
