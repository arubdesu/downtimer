# Getting started on your own Mac

This is for one person installing Downtimer on one personal Mac with Apple silicon and macOS 13 or later. A fleet that an organization manages is [deployment.md](deployment.md)'s subject, and what Downtimer does on a Mac an employer or school manages is in [work-mac.md](work-mac.md).

## What it does

Downtimer is a menu bar app that says whether this Mac is current. It draws up to three squares: Apple's software (macOS, XProtect and App Store apps), your git repositories (off until you turn it on), and third-party apps and tools. A square fails only for something you can act on, and the Resolutions window gives the command that closes each gap. Downtimer never runs that command for you: you copy it, read it, and run it yourself.

## Before you install: five tools, in order

The checks use five tools that a personal Mac usually lacks. Install them in this order. The Command Line Tools come first because their git is what AutoPkg uses to add recipe repositories, and their install comes from Apple's software update feed, which can be slow or fail and need another try. AutoPkg runs on its own bundled Python, and once it has git it installs osquery and the macadmins extension with their signatures checked. Downtimer's checks run under MacAdmins Python, which needs no earlier step: start its install while the Command Line Tools install, and the checks start sooner. AutoPkg's pkg installs without the Command Line Tools too, so you can install it while you wait. The app still opens with any of them missing: a missing tool shows as a triangle in the menu bar or a line in the *Setup* menu, never as a failure it cannot explain. Each missing step in the *Setup* menu and in *Settings > Setup* has a button that opens the step's download or copies its command. Downtimer never downloads or installs anything for you.

| Order | Tool | What it unlocks |
| --- | --- | --- |
| 1 | git from the Command Line Tools | AutoPkg's recipe repositories, and the Git square if you turn it on |
| 2 | AutoPkg | the third-party square's checks against AutoPkg recipes, and installing steps 4 and 5 |
| 3 | MacAdmins Python 3.15 (`managed_python3`), which you can install while step 1 runs | every check: it runs Downtimer's daemon |
| 4 | osquery (`osqueryi`), installed with AutoPkg | the Apple square, and when apps were last opened |
| 5 | the macadmins osquery extension, installed with AutoPkg | the Apple square's comparison with the SOFA feed |

### 1. git from the Command Line Tools

Apple's Command Line Tools include the git Downtimer prefers and the git AutoPkg uses to add recipe repositories, which steps 4 and 5 need. The install comes from Apple's software update feed. If it fails, run the command again. Install them, with the command *Copy Install Command* on this step in the *Setup* menu copies:

```bash
xcode-select --install
```

It opens *Install Command Line Developer Tools*, which can open behind other windows: if nothing shows, look for it in the Dock. Choose *Install*. On a fast connection it finishes in about a minute. Confirm:

```bash
/Library/Developer/CommandLineTools/usr/bin/git --version
```

It prints `git version 2.` and Apple's build in parentheses.

### 2. AutoPkg

AutoPkg's release pkg is unsigned, so it installs from Terminal: Gatekeeper stops an unsigned pkg opened from Finder, and `installer` in Terminal does not make that check. It installs without the Command Line Tools, so you can do this step while step 1 runs. The same command then adds the `recipes` and `smithjw-recipes` recipe repos, whose recipes check AutoPkg and MacAdmins Python. Adding them runs the Command Line Tools' git, so that part needs step 1 finished.

1. Open AutoPkg's [latest release](https://github.com/autopkg/autopkg/releases/latest) and download its `autopkg-….pkg`. *Open AutoPkg's Releases Page* on this step in Downtimer's *Setup* menu opens the same page. Your browser saves it to Downloads.
2. Run this command in Terminal. *Copy Install Command* on the same step copies it. It installs the newest `autopkg-*.pkg` in `~/Downloads`, then adds the two recipe repos. If your browser saves downloads to another folder, replace `~/Downloads` with that folder. `sudo` asks for your password.

   ```bash
   sudo installer -pkg "$(ls -t ~/Downloads/autopkg-*.pkg | head -1)" -target / && autopkg repo-add recipes smithjw-recipes
   ```

   The command checks nothing about the file itself: it installs the pkg you downloaded, so download it from that page.

3. If the Command Line Tools were not finished, AutoPkg installs and adding the repos fails. Once step 1 is done, run the repo part alone. *Copy Recipe Repos Command* on the AutoPkg step copies it, and the step stays in the *Setup* menu until both repos are added.

   ```bash
   autopkg repo-add recipes smithjw-recipes
   ```

Confirm:

```bash
/usr/local/bin/autopkg version
```

It prints `3.0.0` or newer. Then confirm the repos:

```bash
autopkg repo-list
```

It lists `com.github.autopkg.recipes` and `com.github.autopkg.smithjw-recipes`.

### 3. MacAdmins Python 3.15

This step needs no earlier one, so you can do it while step 1 runs: Downtimer's checks start once it is installed. MacAdmins Python's pkg is signed by Mac Admins Open Source and notarized. Install it with the command below, which needs no Rosetta 2. The pkg does not say which processors it supports ([macadmins/python#85](https://github.com/macadmins/python/issues/85)), so on Apple silicon opening it in Finder asks for Rosetta 2, and on macOS 26 `installer` in Terminal refuses the pkg without it. The Python it installs is universal and does not need Rosetta.

1. Open MacAdmins Python's [latest release](https://github.com/macadmins/python/releases/latest) and download its `python_recommended_signed-….pkg`. *Open MacAdmins Python's Releases Page* on this step in the *Setup* menu opens the same page.
2. Run this command in Terminal. *Copy Install Command* on the same step copies it. It takes the newest `python_recommended_signed-*.pkg` in `~/Downloads`, stops unless macOS accepts its signature and notarization, then installs the package inside it. `sudo` asks for your password.

   ```bash
   (cd "$(mktemp -d)" && pkg="$(ls -t ~/Downloads/python_recommended_signed-*.pkg | head -1)" && spctl --assess --type install "$pkg" && pkgutil --expand "$pkg" full && pkgutil --flatten full/*.pkg python.pkg && sudo installer -pkg python.pkg -target /)
   ```

It installs a framework in `/Library/ManagedFrameworks/Python/` and the link `/usr/local/bin/managed_python3`. Confirm:

```bash
/usr/local/bin/managed_python3 -V
```

It prints `Python 3.15.1` or newer.

**Why 3.15, and what 3.14 would do.** Downtimer's own dependency check accepts 3.14.5 or newer (`dependencies.py`), and the osquery bindings it uses are pure Python, so a 3.14 interpreter is not refused. But this release is built and tested on 3.15 only: its precompiled bytecode and the vendored thrift extension are built for CPython 3.15, so under 3.14 every module is compiled again on each run and the extension is not loaded. The menu bar's setup bar also counts this step as done only at 3.15 or newer. Running it under 3.14 is not tested. Install 3.15.

### 4. osquery, installed with AutoPkg

AutoPkg installs osquery with the `osquery.install` recipe from the keeleysam-recipes repository (`com.github.keeleysam.recipes.osquery.install`). Its download recipe checks the package's signature, *Developer ID Installer: OSQUERY A Series of LF Projects, LLC (3522FA9PXF)*, before anything is installed. This is the command *Copy AutoPkg Install Command* on this step in the *Setup* menu copies:

```bash
autopkg repo-add keeleysam-recipes && autopkg run osquery.install
```

The package installs `/opt/osquery/lib/osquery.app` and the link `/usr/local/bin/osqueryi`. Downtimer runs `osqueryi` when it checks and needs no osquery daemon. Confirm:

```bash
/usr/local/bin/osqueryi --version
```

It prints `osqueryi version 5.24.1` or newer.

### 5. The macadmins osquery extension, installed with AutoPkg

AutoPkg installs the extension with the `macadmins-extension.install` recipe from the zentral-recipes repository (`com.github.zentralpro.install.macadmins-extension`). Its download recipe checks `macadmins_extension.ext` against a code signing requirement for the MacAdmins team, Team ID T4SK8ZXCXG, and the package it builds installs the extension to `/opt/osquery-extensions/macadmins_extension.ext`, owned by root, the place Downtimer looks. This is the command *Copy AutoPkg Install Command* on this step in the *Setup* menu copies:

```bash
autopkg repo-add zentral-recipes && autopkg run macadmins-extension.install
```

Confirm that the file is there and its signature is intact:

```bash
codesign --verify --verbose /opt/osquery-extensions/macadmins_extension.ext
```

It prints `valid on disk` and `satisfies its Designated Requirement`.

## Install Downtimer for yourself

1. Download [`Downtimer.pkg`](https://upd8s.downtimer.jp.net/Downtimer.pkg), the newest installer package published on the nightly channel, or the `Downtimer-<version>-<build>.pkg` you were sent. It installs on a Mac with Apple silicon only.
2. Open it, and follow Installer's steps.
3. When Installer asks how to install, choose **Install for me only**. Downtimer goes into the Applications folder in your home folder, `~/Applications`, with no administrator password.
4. Open `~/Applications/Downtimer.app`.

**Why for yourself.** A copy in `~/Applications` belongs to you, so Downtimer's updater can replace it with no password prompt. The other choice, *Install for all users of this computer*, puts Downtimer in `/Applications` for every account on this Mac, owned by the system administrator account (root), and asks for an administrator password. That copy can only be updated after a one-time administrator password prompt, which the updater offers once.

## The prompts you will see

In the order they usually appear:

1. **Opening a downloaded app.** macOS says Downtimer was downloaded from the internet and asks whether to open it. The package and the app are both notarized by Apple, so choose *Open*.

   ![“Downtimer” is an app downloaded from the Internet. Are you sure you want to open it?](../site/screenshots/gatekeeper-open.jpg)

2. **App Background Activity.** Downtimer registers three background agents, one for the menu bar and two that run the Apple and third-party checks on a schedule, and macOS 27 shows an *App Background Activity* notification, which earlier versions call *Background Items Added*. Turning on the Git square adds a fourth. They are listed in *System Settings > General > Login Items & Extensions* under *Allow in the Background*. Leave them on, or the checks stop.

   ![App Background Activity](../site/screenshots/background-activity.jpg)

3. **Install the command line developer tools.** Step 1, `xcode-select --install`, or anything else that asks for git before the Command Line Tools are installed, opens Apple's install dialog. It names the command that asked. Choose *Install*, then *Agree* to the license.

   ![The “git” command requires the command line developer tools. Would you like to install the tools now?](../site/screenshots/clt-install.jpg)

4. **Documents**, when you turn on the Git square, when the app search after setup looks in Documents, or when an AutoPkg recipe or override folder that Downtimer reads is in Documents, such as one `AutopkgOverrideDirs` names. It reads repository metadata and application versions, and git compares each working tree with its last commit. For each repository whose toolchain you choose to have checked, it reads `.pre-commit-config.yaml` and the programs its hooks run, and the pin audits read `.pre-commit-config.yaml` and `.terraform.lock.hcl` in the folders they search. To tell whether a remote has a copy of a commit only the reflog still has, it reads the changes of those commits and of the newer commits on the remote. Downtimer keeps the results, not the contents of your files. Without access the Git square fails and says why.

   ![“Downtimer” would like to access files in your Documents folder.](../site/screenshots/documents.jpg)

5. **Desktop, Downloads and network volumes**, after all five tools are installed. One query asks for every app macOS knows about, so an app left in Downloads is not missed. Denying these costs that sweep and nothing else: every square still reaches a verdict.

   ![“Downtimer” would like to access files in your Desktop folder.](../site/screenshots/desktop.jpg)

   ![“Downtimer” would like to access files in your Downloads folder.](../site/screenshots/downloads.jpg)

   ![“Downtimer” would like to access files on a network volume.](../site/screenshots/network-volume.jpg)

Each prompt shows the reason the app gives, so you can read what it reads before you answer. [deployment.md](deployment.md#3-make-the-dialogs-go-away)'s *Make the dialogs go away* has the detail.

## What the first run shows

- **The squares.** Apple's on the left, third-party's on the right. The middle position is empty while the Git square is off, or a triangle while MacAdmins Python or AutoPkg is missing.
- **The first verdict takes a while.** Registering the agents starts each check once, and a scheduled check first waits a random interval, up to 10 minutes for the Apple square and 30 for the third-party one, so many Macs do not ask the same servers at the same time. *Run all checks* in the menu starts them at once.
- **The *Setup* row.** While a tool is missing, a row marked △ lists each missing step by its number and name, with at most one short line, and rows that open its releases page or copy its install command. osquery and the extension say they need the Command Line Tools and AutoPkg first while either is missing. A step leaves the list once it is installed, the next time the menu opens. When a step is installed, Downtimer checks the squares it affects again by itself, and their rows say *re-checking now that Setup added …* until the check finishes. When MacAdmins Python arrives, that is the first check, and the menu says *No status yet — the first check is running* until it finishes. *Settings > Setup* shows where Downtimer looked, how each step installs, and each command in full. Under the *Setup* row, a bar of five segments follows the five tools above, in the same order. *Open Setup…* opens *Settings > Setup*, which lists every tool and, under *Advanced*, the switch that turns on the Git square.
- **A failing square** has its reasons in the menu, and *Resolutions…* opens the window with the command for each.
- **Something wrong or confusing.** *Report an Issue…* in Downtimer's menu opens a GitHub bug report form with your Downtimer and macOS versions filled in, and nothing is sent until you submit it.

## How updates arrive

This build reads the nightly update feed at `https://upd8s.downtimer.jp.net/index.xml`. The updater is experimental.

1. A minute after launch, and then every 24 hours, Downtimer reads the feed. To read it now, choose *Downtimer* → *Check for Updates…* in the menu bar while a Downtimer window is open, or hold Option while the Resolutions window is in front and click *Check for Updates* in the top right of its title bar. A window names the newer build, its date and its changelog notes before anything downloads, with *Install* and *Not Now*, or says this build is the newest, or why it could not check.
2. A newer build is downloaded beside the app, checked against the release key sealed into this copy, and checked to be notarized by Apple and signed with the same Developer ID team as this copy: Allister Banks, team `4H5SXJ6NRT`, who builds and signs every release. Anything that fails a check is discarded.
3. A *Restart to Update* button appears in the title bar of the Resolutions window. Nothing changes until you click it, and you can ignore it or quit the app. The one exception is a setting you choose: with `UpdateAutoRestart` set to true, the app restarts into the new build by itself once its menu is closed, no Downtimer window is in use and no check this copy started is running. An open window is in use while Downtimer is in front and somebody has used the Mac in the last hour, or for an hour after Downtimer was last in front. The swap then waits while any square's check holds that square's run lock, a scheduled check included. A scheduled check that is still waiting out its random start delay holds no lock yet, so it is not waited for. It is off unless you set it.
4. After the restart, the new build checks itself. It must show its menu bar within 30 seconds of the restart, and pass both of its self-checks, loading the checks' code and starting the checks helper, within 90 seconds of its menu bar appearing. If it does not, the updater puts the previous build back automatically. A forced rollback passed on clean copies of macOS 27.3.1 and 26.6.2.

To turn the updater off, on a Mac where you control Downtimer's settings:

```bash
defaults write com.github.arubdesu.downtimer UpdatesDisabled -bool true
```

On a Mac an organization manages, a configuration profile that sets `UpdatesDisabled` takes precedence over this command, so ask its administrator. The setting is read at launch and before each look at the feed.

To turn it on again:

```bash
defaults delete com.github.arubdesu.downtimer UpdatesDisabled
```

Then quit Downtimer and open it again: a copy that found the updater off at launch schedules no look at the feed until it starts again.

[auto-update.md](auto-update.md) draws every part of the updater as charts.

## What Downtimer reads, stores and sends

Downtimer's own code sends no file and no check result anywhere. It has no analytics, telemetry, crash reporting or usage counting, and no account. The AutoPkg recipes a check runs are the exception. It runs the recipe overrides already in your overrides folders, the recipes you approve or that match an app exactly, the `.download` recipes for your command-line tools and packages, and an app's `.download` recipe when the app's own update feed cannot be read. A check runs each recipe's processors, and a processor from a third-party recipe repository can make requests of its own, which Downtimer does not control. Downtimer also runs command-line tools to read their versions, on every third-party check and *Re-check*. Its tracked list is `claude`, `gh`, `glab`, `jq`, `rg`, `yq`, `ffmpeg` and `munkipkg`, or the list `AutopkgCliTools` names instead. When nothing it can read without running the tool answers, it runs each tracked tool it finds on your `PATH`, and every other copy of such a tool on your `PATH`. With `AutopkgCliDiscovery` on, which is the default, it also lists every other program on your `PATH` outside Apple's own folders. For each tracked tool that also has a copy Apple signed, it runs the copy macOS ships in `/usr/bin`, `/bin`, `/usr/sbin` or `/sbin` too, whatever `AutopkgCliExecuteVersionFlag` says. It never runs Apple's copy of a tool it only listed. For example, with your own `ssh` first on your `PATH` and `ssh` not tracked, it does not run `/usr/bin/ssh`. It never runs Apple's developer tool stubs, such as `/usr/bin/git`, `/usr/bin/python3` and `/usr/bin/make`, tracked or not, because on a Mac without the Command Line Tools each one opens their installer. With `AutopkgCliExecuteVersionFlag` on, which is off by default, it also runs other signed tools on your `PATH` whose version it cannot read otherwise. It runs each with `--version`, `-version` or `version`, and what such a tool reads or sends is the tool's. Each request that compares versions names only what it asks about, such as the App Store IDs of your App Store apps. The exceptions, each in its row: Slack's update feed is asked with this Mac's Darwin version, your git remotes are asked with your own credentials, your Node.js mirror is asked with its token, if its URL has one, AutoPkg's requests to `api.github.com` send your GitHub token, if you made one, and `git fetch`, if you turn it on, sends the IDs of commits your repositories have. Its one request to a server its developer runs is the update check in [How updates arrive](#how-updates-arrive): once after launch and then every 24 hours, it downloads `index.xml` from `upd8s.downtimer.jp.net`. The request includes your IP address, the default `User-Agent` macOS gives the app, which names Downtimer's build, the CFNetwork version and the Darwin version, such as `Downtimer/20261224.0757 CFNetwork/3896.400.1 Darwin/27.4.0`, an `Accept-Language` header with your preferred languages, and the standard `Accept` header, and `Accept-Encoding: identity`. The update session accepts no cookie and sends none.

### What it sends, and where

Every request below downloads something. None uploads a file or a check result. Most are anonymous. Every request includes your IP address. The daemon's requests go through `/usr/bin/curl`, which sends `User-Agent: curl/<version>`, except the requests to `api.github.com` and to the apps' update feeds, which send `User-Agent: downtimer`. AutoPkg, `git` and `softwareupdate` send their own. The hosts are the defaults: `SofaFeedURL` and `SofaBetaFeedURL` change the SOFA feeds Downtimer downloads itself, but not the one the osquery extension downloads (see the SOFA row), `UpdateFeedURL` changes the update feed's, and the updater downloads an archive from whatever `https` URL the feed's item names, which for the published feed is on `upd8s.downtimer.jp.net`. Five can send a credential you set up yourself: your git remotes, your Node.js mirror, AutoPkg's recipes and the pin audits, each in its row, and a `~/.curlrc` of yours. Downtimer's own curl never reads it, because every request it makes starts with `curl -q`. AutoPkg's curl reads it for every request AutoPkg makes, so a header or token in it is sent to each recipe's vendor, to `api.github.com` when a recipe or a pin audit asks GitHub, and to `registry.terraform.io`.

| Host | When | What the request contains |
| --- | --- | --- |
| `itunes.apple.com` | the Apple square, if any app came from the App Store | the App Store IDs of your installed App Store apps, up to 20 in one request, and the store country (`us` unless `MacAppStoreCountry` changes it). An app the batch does not answer is asked for by its bundle identifier, except an iPhone or iPad app running on this Mac, an app whose version cannot be read, and an older iWork app (Numbers, Pages or Keynote) whose current App Store edition is also installed. An answer to an App Store ID is kept for up to 12 hours, so a check in that time sends nothing for that app. An app answered by its bundle identifier, and an app Apple does not answer, is asked again on every check |
| Apple's software update servers | the Apple square | macOS's own `softwareupdate --list`, which sends what macOS sends whenever it looks for updates |
| `sofafeed.macadmins.io` and `sofa.macadmins.io` (SOFA) | the Apple square | a plain download of SOFA's public macOS feed. The macadmins osquery extension makes its own download of the official feed, `sofafeed.macadmins.io`, for the macOS comparison, whatever `SofaFeedURL` says: with `SofaFeedURL` set to another address, the extension answers nothing and the macOS comparison has no rows (T59). Downtimer downloads its own copy, from `SofaFeedURL`, for XProtect, sending the ETag of the last copy so an unchanged feed is not sent again. The beta feed, from `SofaBetaFeedURL`, is downloaded with curl only when the macOS comparison answers with no release for this Mac's major macOS version, as on a version Apple has not released yet, or with `SofaFeedURL` changed (T59) |
| `api.github.com` | the Git square, when you turn it on | for each repository whose remote is on GitHub, its owner and name: which project it was forked from, and how far behind that project it is. No token is sent, and `~/.curlrc` is not read, so it cannot add one. `GitAskForkParent` set to false turns these questions off, and a repository in `GitUpstreamSkipRepos` is never asked about |
| `api.github.com` | the third-party square | one question: which Homebrew casks changed since the last check. When the full cask list is downloaded and does not name the Homebrew commit it was built from, a second question asks for that commit. No token is sent, and `~/.curlrc` is not read |
| `formulae.brew.sh` (the Homebrew formulae API) | the third-party square | the full cask list (about 20 MB) once, and again at most once a week when more casks changed than GitHub's answer can list. Otherwise only the cask of each installed app that matches a changed cask, or that has no removal hints stored yet, by its cask name. `AutopkgHomebrewCaskHints` turns this off. In Low Power Mode nothing is asked and the stored answers are kept. With the default settings, on a cellular or Low Data Mode connection, the same happens when the last refresh downloaded over 200 MB or was never recorded. `SkipDownloadsOnLowData` turns that skip off, `LowDataSkipThresholdMB` changes the 200 MB, and *Check anyway* in the menu runs one check without either |
| `raw.githubusercontent.com` | the third-party square | AutoPkg's public recipe index (about 5 MB). Downtimer uses its own copy while it is under 6 hours old (24 hours on a cellular or Low Data Mode connection while `SkipDownloadsOnLowData` is on, the default, *Check anyway* included), then downloads a new one, and uses AutoPkg's own copy only if that download fails |
| `su.virtualbuddy.app`, `api2.cursor.sh`, `central.github.com`, `slack.com` | the third-party square, for VirtualBuddy, Cursor, GitHub Desktop and Slack | a question for the newest version, much as each app's own updater asks. VirtualBuddy's always asks for the release channel (`?channel=release`), and GitHub Desktop's adds `skipGuidCheck=1`, which skips GitHub's staged rollout. Slack's includes this Mac's Darwin version. Slack's and GitHub Desktop's name version `0.0.0`, not yours |
| `data.services.jetbrains.com` | the third-party square, for IDEs JetBrains Toolbox installed | the product codes of those IDEs, such as `IIU` or `PCP`, and the release channel, to get each one's newest release. For an IDE on the early access channel it asks both the `eap` and the `release` channel |
| the update feed each app names | the third-party square | the update feed an installed app names in its own Info.plist (Sparkle's `SUFeedURL`), downloaded as the app's own updater downloads it. When that feed lists a version newer than the installed app while the app's AutoPkg recipe check found it current, Downtimer also downloads the feed the recipe reads, its `SPARKLE_FEED_URL`, to show what the recipe sees |
| your Node.js mirror | the third-party square, only if you set one in Settings or `NVM_NODEJS_ORG_MIRROR` in your login shell, and once when you save one in Settings, which checks the mirror before saving it | the mirror's `index.tab`, the list `nvm` itself reads. If the mirror's URL has a token, from Settings' keychain item or from the variable, the request sends it. curl follows the mirror's redirects, so a host it redirects to also gets a request, without the token, but with any custom header your `~/.curlrc` adds other than `Authorization` and `Cookie` |
| the vendors AutoPkg's recipes name | the third-party square, with AutoPkg installed | `autopkg run --check` for each app or tool with a recipe. AutoPkg downloads what the recipe's vendor serves, often the whole installer, into Downtimer's private cache (*The private AutoPkg cache*, below). Recipes that read GitHub releases ask `api.github.com` through AutoPkg, with AutoPkg's own settings, including a `GITHUB_TOKEN` preference or `~/.autopkg_gh_token` if you made one. When a check runs the public recipe for Node.js for your `node`, that recipe asks `nodejs.org`, with a mirror set too, and may download Node.js's installer from there, because the check does not pass your mirror to AutoPkg. The mirror then decides the version Downtimer offers. In Low Power Mode every check is postponed and keeps its last answer. With the default settings, on a cellular or Low Data Mode connection, a check whose last download was over 200 MB, or was never recorded, is skipped and keeps its last answer. `SkipDownloadsOnLowData` turns that skip off, `LowDataSkipThresholdMB` changes the 200 MB, and *Check anyway* in the menu runs one check without either |
| the registries the pin audits ask | the third-party square's check, only while the Git square is on, `GitPinReportsEnabled` is on and at least one repository's toolchain is chosen to be checked. Low Power Mode postpones it. The *Tools* checkbox picks which repositories' results Downtimer shows, not what the audits ask about: each audit asks about every file under its search folders, `~/Documents/GitHub` unless your override of the audit recipe names others | AutoPkg audit recipes compare each `.pre-commit-config.yaml` hook with its GitHub releases, which sends AutoPkg's GitHub token whenever one is set, as above, and each `.terraform.lock.hcl` provider with the Terraform registry, `registry.terraform.io` |
| your git remotes | the Git square, when you turn it on | `git ls-remote` for the branch each repository in the folders you list tracks (its upstream, or the remote's default branch), with your own git credentials: your SSH key or your credential helper. If a repository's own settings name a credential helper or `core.askPass`, git runs that program as you when the remote asks to log in, and what it reads or sends is its own. A repository in `GitOverrideRepoHelpers` is asked without them, with only your own helpers. The host is whatever your remotes name, often `github.com`. A repository with a remote named `upstream`, or another name in `GitProjectRemotes`, is also asked for that remote's default branch. A repository in `GitUpstreamSkipRepos` is never asked. `git fetch` runs only if you set `GitFetchFirst`. It runs `git fetch --prune`, which sends the remote the IDs of commits your repository already has, so the remote can leave them out, and never their contents. It adds the remote's new commits to your repository and deletes remote-tracking branches the remote no longer has. Removing Downtimer's data does not undo that. If you run the command *Copy Batch Command* hands over, the batch tool runs `git pull --ff-only` in the repositories you picked, with your credentials |
| `apps.apple.com` | only when you click *Open in App Store* on an App Store app's row, or run the `open macappstore://apps.apple.com/app/id…` command it hands over | the App Store app opens that app's page, as it would from a link. Downtimer itself sends nothing to it |
| `github.com` | only when you click *Open Link* on an app's row that suggests Recipe Robot while Recipe Robot is not installed, or run the `open` command it hands over, which your browser opens | Recipe Robot's latest release page, `github.com/homebysix/recipe-robot/releases/latest`. Downtimer itself sends nothing to it |
| `git-scm.com` | only when you click its link in *Settings > Repositories*, which your browser opens | the page of Git's documentation about the security of a repository's configuration and hooks. Downtimer itself sends nothing to it |
| `upd8s.downtimer.jp.net` | the app, a minute after launch and then every 24 hours, unless `UpdatesDisabled` is true | a download of `index.xml`, then the newer build's archive if there is one. It includes your IP address, a `User-Agent` such as `Downtimer/20261224.0757 CFNetwork/3896.400.1 Darwin/27.4.0` (Downtimer's build, the CFNetwork and Darwin versions), your preferred languages in `Accept-Language`, and the standard `Accept` header, and `Accept-Encoding: identity`. Cloudflare hosts it |
| Apple's notarization service | the app, while it verifies a downloaded update, only if that build's notarization ticket is not stapled to it | macOS may look the ticket up online, by the build's code hash, as it does for any app. Published builds are stapled, so this is not expected |

The scheduled checks start after a random wait, so many Macs do not ask the same server at the same time. While `EssentialsSettings` is on, which is the default, most of the settings above are fixed at their defaults. Turn it off in *Settings* to change them.

### What it reads on this Mac

It reads to compare, and the answers stay on this Mac:

- the apps in `/Applications`, `~/Applications` and the folders you add: names, versions, signatures, and when each was last opened
- package receipts, the command-line tools on your `PATH`, Munki's records of what it manages, and the App Store's own list of pending updates
- for the Apple square: `/Library/Preferences/com.apple.SoftwareUpdate.plist`, the updates macOS last recommended, and the `Info.plist` of `XProtect.bundle` and `XProtect.app` in `/Library/Apple/System/Library/CoreServices`, for XProtect's versions
- AutoPkg's recipe overrides and recipe repositories
- with the Git square on, the metadata of each repository in the folders you list (branch, commits, uncommitted changes, remotes), and whether each has a `.pre-commit-config.yaml` or a `.terraform.lock.hcl`. For commits that only the reflog still has, it reads their changes, and those of the remote-tracking commits since they diverged (`git log -p`), locally, to tell whether a remote has a copy. *Re-check* on a repository's row in the Resolutions window reads that repository and asks its remote again in the same way, when you click it. To find `.terraform.lock.hcl` files it lists the files and folders under each folder you list, up to eight levels deep, unless the Terraform audit's report already lists them
- with the Git square on, for each repository whose toolchain you choose to have checked: the contents of its `.pre-commit-config.yaml`, and for each program a hook runs, the first 1024 bytes for its interpreter line. To read its version without running it, Downtimer reads a binary's Go build section, and the whole binary when an older Go wrote it, and reads a program that is not a Mach-O binary whole when it is 16 MB or smaller. A program pip installed is also read whole, hashed to compare with the pip `RECORD` that installed it
- with the Git square on and any repository's toolchain chosen, the AutoPkg pin audits read every `.pre-commit-config.yaml` and `.terraform.lock.hcl` under their search folders, `~/Documents/GitHub` unless your override of the audit recipe names others, whichever repositories you chose. Downtimer shows the results for only the repositories you chose
- with the Git square on, up to the first 20 lines of each of Claude Code's session records in `~/.claude/projects`, until one contains `"cwd"`. That line is parsed whole and only the folder the session started in is kept, for only that folder and when it last ran, so recent work there counts as activity
- the size of build and tool caches (Bazel, Go, pip, npm, pre-commit) and of what removed apps left in `~/Library`, and the size of AutoPkg's own cache, the folder AutoPkg's `CACHE_DIR` preference names or else `~/Library/AutoPkg/Cache`, walked file by file each time the Resolutions window's findings are built, unless `AutopkgOperatorCacheThresholdGB` is 0 (default 2). To find the caches it reads `/etc/bazel.bazelrc` and `~/.bazelrc` for Bazel's folder and pre-commit's `db.db` for the configurations it lists, and runs `go env GOCACHE`, `pip3 cache dir` or `pip cache dir`, and `npm config get cache` with the first `go`, `pip3` or else `pip`, and `npm` on your `PATH` outside `/usr/bin`, and never a link to a program in `/usr/bin`. It runs each only while that cache's size threshold (`GoCacheThresholdGB`, `PipCacheThresholdGB`, `NpmCacheThresholdGB`) is above 0, and only when that program changed since the last answer or the answer is a week old. What such a tool reads or sends is the tool's: `npm`, for one, can ask its registry whether a newer `npm` exists.
- AutoPkg's own cache again at the end of each third-party check, whatever that setting says: the prune lists the downloads there with their sizes and the download headers AutoPkg recorded, and replaces each kept download that matches one with a clone of AutoPkg's file, so the bytes are stored once. A clone needs both caches on the same APFS volume, so with either cache on another disk the two copies stay. Before cloning, the prune compares the two files byte for byte, and a file whose bytes differ is left as it is (decision *A product is cached once: its override's own `.download`, a clone of the operator's copy, and sizes that count what clearing frees*)
- the folders of the version managers that installed a command-line tool, to tell which manager owns it: nvm, tfenv, asdf, mise, pyenv, rbenv, goenv, Volta and fnm, such as `~/.nvm` and `~/.pyenv`
- Electron apps' staged updates in `~/Library/Caches/<bundle id>.ShipIt`, fnm's Node.js version folders, the per-app *Open using Rosetta* choices in Launch Services' preferences, and Homebrew's downloaded API cache in `~/Library/Caches/Homebrew`
- the paths of running processes, through osquery, so an app in use is not called unused
- Munki's app usage database, `/Library/Managed Installs/application_usage.sqlite` unless `AutopkgUsageDatabasePath` names another, through osquery: each app's bundle identifier, path and latest launch or activation
- `/Library/SystemExtensions/db.plist`, the system extensions macOS has recorded, and which app each belongs to
- your Brewfile, if there is one: the file `HOMEBREW_BUNDLE_FILE` names in the check's own environment (a scheduled check's comes from launchd, not your shell), else `~/.Brewfile` or `~/.dotfiles/Brewfile`
- for what a removed app left behind: the names of the items at the top level of `~/Library/Containers`, `~/Library/Group Containers`, `~/Library/Preferences`, `~/Library/Application Support` and `~/Library/Caches`. To know which helper apps are installed, it asks Spotlight (`mdfind -onlyin`) for apps up to three levels under `/Library/Application Support` and `~/Library/Application Support`, and reads each one's `Info.plist`. When Spotlight does not answer, it does not list `Preferences`, `Application Support` or `Caches`. It also reads the launchd property lists in `~/Library/LaunchAgents`, `/Library/LaunchAgents` and `/Library/LaunchDaemons` with the helpers in `/Library/PrivilegedHelperTools` they run
- for the removal command of each app listed as unused, needing Rosetta, or with an AutoPkg recipe, each time the Resolutions window's findings are built and on *Re-check*: whether items named for the app's bundle identifier exist in `~/Library/Preferences` (its `ByHost` folder listed by name), `Caches`, `HTTPStorages` (the `.binarycookies` file included), `WebKit`, `Saved Application State`, `Logs`, `Application Support`, `Containers` and `Group Containers` under `~/Library`, and the size of the preference and cache items. It also reads the launchd property lists in `~/Library/LaunchAgents`, `/Library/LaunchAgents` and `/Library/LaunchDaemons` for jobs that run a program inside the app or name it, checks which of the paths its Homebrew cask's `zap` and `uninstall` stanzas name exist, and runs `csrutil status`, which only reads, when the app contains a system extension
- JetBrains Toolbox's `state.json` and its channel files, for the IDEs it installed
- your `PATH` and `NVM_NODEJS_ORG_MIRROR`, read by starting `/bin/zsh` as an interactive login shell, which runs your shell's startup files as a new Terminal window does

### What it stores

| Where | Contains |
| --- | --- |
| `~/Library/Application Support/Downtimer` | each square's answer (`status.json`), the findings in the Resolutions window, the caches that save a request on the next check, your snoozes, `seen-findings.json` (which findings you have looked at), `check-mode.json` (whether a missing tool skips or fails a check), `churn.jsonl` (a line each time a check's findings change), `footprint.json` (what each check cost, with one total a day for 457 days), `batch-pull.json` (if you use the batch tool, its last 20 runs, with up to 2,000 characters of each command's output), `github-forks.json` (GitHub's answers about your repositories' forks), the AutoPkg recipe map, the private AutoPkg cache, and with `AutopkgCooldown` on, `kept-releases/`, a copy of each recent download a cooldown may hand to AutoPkg. [*What the support directory contains*](https://github.com/arubdesu/downtimer/blob/main/docs/support-files.md#what-the-support-directory-contains) lists every file. Two files there are yours rather than Downtimer's answers: `config.json`, if you made one, and `autopkg-recipe-approvals.json`, your recipe approvals |
| the folder `StatusPath` names, only if you set it | `status.json` and most of the files above, `kept-releases/` included, which follow it. The recipe map and the private AutoPkg cache stay in the default folder unless `AutopkgRecipeMapPath` and `AutopkgCacheDir` move them |
| `~/Library/Logs/Downtimer`, or the folder `DOWNTIMER_LOG_DIRECTORY` names for a run started with it, as the measuring tool in [*What a light costs*](https://github.com/arubdesu/downtimer/blob/main/docs/daemon.md#what-a-light-costs) does | what each run did: one log for each square's checks (`apple.log`, `git.log`, `thirdparty.log`), `all.log` when one run checks every square, `bootstrap.log` when the app's own program, run with `--run-checks` by a check's agent or from Terminal, could not start the checks' code, or when *Downtimer Checks* is opened directly, `batch.log` for the batch tool, if you run it, and `update.log`, which receives what the rollback watcher writes to its error output, including the outcome of a rollback. A check's log past 5 MB is renamed with `.1` and a new one started, so it keeps at most two files. `update.log` and `bootstrap.log` are not rotated |
| `.Downtimer-update.noindex`, beside the app | the updater's downloads, the build waiting for *Restart to Update*, the one previous version kept for a rollback, and its health records |
| your temporary folder (`$TMPDIR`), and `/tmp` for one item, while a step runs | items a step makes and removes when it ends, each name a prefix and random characters. `downtimer-appstore-` contains a copy of the App Store's `storeSystem.db` and its `-wal` and `-shm` files from `~/Library/Caches/com.apple.appstoreagent`. `downtimer-report-…plist` is an AutoPkg recipe check's report. `downtimer-atc-…conf` is the osquery setting that points it at Munki's app usage database. `downtimer-osq-` contains osquery's connection socket, and `downtimer-extload-…txt` names its extension. `downtimer-pkg-` contains the `Distribution` and `PackageInfo` files read out of a downloaded package. `downtimer-dmg-` is where a downloaded disk image is mounted to read its version, only with `AutopkgMountDiskImagesForVersions` on. `/tmp/dt.<process>.<random>` contains the Git square's shared SSH connection. A check that is stopped leaves its items. macOS removes old files in the temporary folder on its own schedule, and the next Git check removes a `dt.` folder whose run has ended |
| the unified log | the menu bar app's lines about registering its agents and about updates, under the subsystem `com.github.arubdesu.downtimer`. Read them with `log show --predicate 'subsystem == "com.github.arubdesu.downtimer"'`. macOS keeps and removes them on its own schedule |
| the login keychain | your Node.js mirror's token, only if you entered one in Settings |
| the first `AutopkgOverrideDirs` folder that AutoPkg also searches, `~/Library/AutoPkg/RecipeOverrides` by default, only if you run the `--bootstrap` command a finding hands over | a recipe override for each approved app that has none, made by `autopkg make-override`. The folder is created if it is missing. These are AutoPkg's files, which your own `autopkg run` uses |
| the clipboard | a command you copy with *Copy Command*, as plain text. For a Node.js mirror you set in Settings with a token in the keychain, the copied command contains that token. A mirror from your login shell's `NVM_NODEJS_ORG_MIRROR` puts no token in the command. The token stays on the clipboard until something else replaces it, even after the keychain item is deleted. A command with a token is marked for this Mac only, so Universal Clipboard does not send it to your other devices, and marked concealed and transient, which asks clipboard history apps not to keep it. Once pasted, the command is in your shell's history. Copy something else once you have pasted it, and remove the line from your shell history |
| the preference domain `com.github.arubdesu.downtimer` | the settings you change, and three of the app's own records: `LastRegisteredBuild`, the build that last registered the background agents, and `UpdateHandover`, the answer to the one-time offer to hand a root-owned copy to you, and `NvmNodejsOrgMirrorCredential`, which says whether your Node.js mirror's token is in the keychain |

Downtimer sends none of its reports or logs anywhere. The logs name apps, tools, versions and the paths of your repositories. A credential it stores, your Node.js mirror's token, is sent to that mirror, as its row in *What it sends, and where* says.

To remove what Downtimer stored, first stop it. *Quit* stops only the menu bar app: the three checks are their own background agents, and they would write their files again. Stop all four, the menu bar app included, and the updater's one-time rollback watcher, if an update left one:

```bash
launchctl list | awk '$3 ~ /^com\.github\.arubdesu\.downtimer\./ {print $3}' | while read -r label; do launchctl bootout "gui/$UID/$label" 2>/dev/null; done
```

A copy opened from the Finder is not one of those agents, so quit any Downtimer icon still in the menu bar, and check that it is gone. Quitting the menu bar app stops a check it started, such as *Run all checks* from the menu or *Re-check This* from the Resolutions window, but a batch pull you started with *Copy Batch Command* keeps running. Wait until this prints nothing before deleting anything:

```bash
pgrep -lf '(daemon/[a-z_]+|sidecar/batch_pull)\.py|Downtimer --rollback'
```

Opening Downtimer again can register the agents again, and macOS loads registered agents again at your next login, so turn Downtimer off under *System Settings > General > Login Items & Extensions > Allow in the Background* as well if you are keeping the app.

Two files contain what you wrote yourself: `config.json` in the support folder, if you made one, and `autopkg-recipe-approvals.json`, your recipe approvals, which sits beside the recipe map, in the folder `AutopkgRecipeMapPath` names if you set it. Copy those elsewhere first unless you want a full reset. To keep your snoozes too, copy `snoozes.json` from the support folder, or the folder `StatusPath` names. Then delete each of these:

- the support folder, `~/Library/Application Support/Downtimer`, with the private AutoPkg cache and `kept-releases/` in it. The next check starts over, your snoozes end, and every recipe downloads again
- if you set `StatusPath`, `AutopkgRecipeMapPath` or `AutopkgCacheDir`: only the files Downtimer wrote there, never the whole folder, which may contain other things. [*What the support directory contains*](https://github.com/arubdesu/downtimer/blob/main/docs/support-files.md#what-the-support-directory-contains) lists each file by name. In the `StatusPath` folder these include `status.json.lock` and the run locks `run-apple.lock`, `run-git.lock` and `run-thirdparty.lock`. A moved recipe map has `autopkg-search-index.json`, its `.meta.json` and `autopkg-recipe-approvals.json` beside it. A folder you made only for `AutopkgCacheDir` can go whole
- `~/Library/Logs/Downtimer`. In a folder you named in `DOWNTIMER_LOG_DIRECTORY`, only the logs Downtimer wrote there, `apple.log`, `git.log`, `thirdparty.log`, `all.log` and `batch.log`, with a rotated copy of each such as `apple.log.1`, never the whole folder
- what a stopped check left in your temporary folder, the items whose names start with `downtimer-` in `$TMPDIR`, and in `/tmp` the folders named `dt.` followed by a process number and random characters, once `pgrep` above prints nothing. Eject a `downtimer-dmg-` folder that is still a mounted disk image first, with `hdiutil detach`. Left alone, macOS removes old files in the temporary folder on its own schedule
- `.Downtimer-update.noindex` in the folder that contains `Downtimer.app`
- the keychain item for your Node.js mirror, in *Keychain Access*, if you entered a token
- the settings, with `defaults delete com.github.arubdesu.downtimer`

Recipe overrides that the `--bootstrap` command made stay in your AutoPkg overrides folder, because AutoPkg uses them. Delete the ones you made if you do not want them. The unified log's lines are not removed by these steps: macOS removes them on its own schedule.

### The private AutoPkg cache

The third-party square keeps its own AutoPkg cache at `~/Library/Application Support/Downtimer/autopkg-cache`, apart from AutoPkg's, because a check run against your own cache would use up the change your next `autopkg run` is waiting to see. It contains one folder for each recipe checked, with the installers that recipe downloaded.

- **How large.** It grows with the number of apps and tools that have a recipe, and their installers' sizes. On the developer's Mac, with 47 recipes checked, it held 9.9 GB before pruning existed (measured 2026-12-08). A read-only plan of the prune against that cache (2026-12-13) estimated 4.2 GB of newest downloads kept, of which up to 1.5 GB could become empty files. Measured after pruning on 2026-12-17, the cache took 2.5 GB of disk and its files' lengths added up to 4.9 GB, the difference being the empty files.
- **How it is kept down.** At the end of every third-party check, Downtimer keeps the newest three receipts in each recipe's folder and every download they name, plus the newest download. It removes the rest: older receipts, the downloads no kept receipt names, and leftover temporary files. Some kept downloads are replaced by an empty file of the same size, which frees their space. Decision *The private cache keeps what the next check reads, and nothing older* has the detail.
- **How to cap it.** There is no size limit to set: the prune keeps the downloads the next checks read, so the cache usually contains one installer for each app and tool checked, and sometimes several, because one receipt can name more than one download. Leaving `AutopkgVersionMemo` at `live` and `AutopkgMountDiskImagesForVersions` off, both the defaults, lets more downloads be replaced by empty files. To keep it on another disk, set `AutopkgCacheDir` to a folder there, with `EssentialsSettings` off. With `AutopkgCooldown` on, the kept copies in `kept-releases/` are APFS clones, so the cache and `kept-releases/` must be on the same APFS volume. On different volumes no copy is made, the third-party check's details say `no kept copy (clonefile: Cross-device link)`, and a cooled release that is not the newest has no copy to hand to AutoPkg. Never point it at AutoPkg's own cache: the prune refuses that folder.
- **How to clear it.** While the third-party square is not checking, move the cache folder to the Trash. The command names the default folder. If you moved it with `AutopkgCacheDir` to a folder that only Downtimer uses, move that folder instead. Leave a folder that contains other files, or that is inside or around AutoPkg's own cache, alone: the prune already refuses to work in one that overlaps AutoPkg's.

```bash
mv ~/Library/Application\ Support/Downtimer/autopkg-cache ~/.Trash/
```

With `AutopkgCooldown` on, also move `kept-releases` from the support folder, or from the folder `StatusPath` names if you set it. It contains copies of recent downloads, which cost no space until AutoPkg replaces the originals:

```bash
mv ~/Library/Application\ Support/Downtimer/kept-releases ~/.Trash/
```

The next third-party check downloads every recipe's installer again, so it takes longer and uses that much network once.

### Reporting a security problem

Report it privately, as [SECURITY.md](https://github.com/arubdesu/downtimer/blob/main/SECURITY.md) describes, and not in a public issue.
