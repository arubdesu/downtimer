# Getting started on your own Mac

This is for one person installing Downtimer on one personal Mac with Apple silicon and macOS 13 or later. A fleet that an organization manages is [deployment.md](deployment.md)'s subject, and what Downtimer does on a Mac an employer or school manages is in [work-mac.md](work-mac.md).

## What it does

Downtimer is a menu bar app that says whether this Mac is current. It draws up to three squares: Apple's software (macOS, XProtect and App Store apps), your git repositories (off until you turn it on), and third-party apps and tools. A square fails only for something you can act on, and the Resolutions window gives the command that closes each gap. Downtimer never runs that command for you: you copy it, read it, and run it yourself.

## Before you install: five tools, in order

The checks use five tools that a personal Mac usually lacks. Install them in this order, because each one after the first adds to what the one before it unlocks. The app still opens with any of them missing: a missing tool shows as a triangle in the menu bar or a line in the *Setup* menu, never as a failure it cannot explain.

| Order | Tool | What it unlocks |
| --- | --- | --- |
| 1 | MacAdmins Python 3.15 (`managed_python3`) | every check: it runs Downtimer's daemon |
| 2 | osquery (`osqueryi`) | the Apple square, and when apps were last opened |
| 3 | the macadmins osquery extension | the Apple square's comparison with the SOFA feed |
| 4 | AutoPkg | the third-party square's checks against AutoPkg recipes |
| 5 | git from the Command Line Tools | AutoPkg's recipe repositories, and the Git square if you turn it on |

### 1. MacAdmins Python 3.15

Download the newest `python_recommended_signed-3.15.*.pkg` from the [MacAdmins Python releases](https://github.com/macadmins/python/releases) and open it. On 2026-12-24 that is `python_recommended_signed-3.15.1.80795.pkg`. It installs a framework in `/Library/ManagedFrameworks/Python/` and the link `/usr/local/bin/managed_python3`. Confirm:

```bash
/usr/local/bin/managed_python3 -V
```

It prints `Python 3.15.1` or newer.

**Why 3.15, and what 3.14 would do.** Downtimer's own dependency check accepts 3.14.5 or newer (`dependencies.py`), and the osquery bindings it uses are pure Python, so a 3.14 interpreter is not refused. But this release is built and tested on 3.15 only: its precompiled bytecode and the vendored thrift extension are built for CPython 3.15, so under 3.14 every module is compiled again on each run and the extension is not loaded. The menu bar's setup bar also counts the first step as done only at 3.15 or newer. Running it under 3.14 is not tested. Install 3.15.

### 2. osquery

Download the newest `osquery-<version>.pkg` from the [osquery releases](https://github.com/osquery/osquery/releases) and open it. On 2026-12-24 the newest that is not a prerelease is 5.24.1. osquery's own [macOS install notes](https://github.com/osquery/osquery/blob/master/docs/wiki/installation/install-macos.md) say the package installs `/opt/osquery/lib/osquery.app` and the link `/usr/local/bin/osqueryi`. Downtimer runs `osqueryi` when it checks and needs no osquery daemon, so skip that page's *Post installation steps*. Confirm:

```bash
/usr/local/bin/osqueryi --version
```

It prints `osqueryi version 5.24.1` or newer.

### 3. The macadmins osquery extension

Download `macadmins_extension.zip` from the [macadmins osquery-extension releases](https://github.com/macadmins/osquery-extension/releases) (v1.5.6 on 2026-12-24) and double-click it to unzip it in Downloads. The macOS extension is `macadmins_extension/darwin/macadmins_extension.ext` inside it. Copy it to the place Downtimer looks, owned by root, because osquery refuses an extension another user can change:

```bash
sudo mkdir -p /opt/osquery-extensions
```

```bash
sudo cp ~/Downloads/macadmins_extension/darwin/macadmins_extension.ext /opt/osquery-extensions/
```

Confirm that the file is there and its signature is intact:

```bash
codesign --verify --verbose /opt/osquery-extensions/macadmins_extension.ext
```

It prints `valid on disk` and `satisfies its Designated Requirement`.

### 4. AutoPkg

Download `autopkg-<version>.pkg` from the [latest AutoPkg release](https://github.com/autopkg/autopkg/releases/latest) (3.0.0 on 2026-12-24) and open it. Confirm:

```bash
/usr/local/bin/autopkg version
```

It prints `3.0.0` or newer.

### 5. git from the Command Line Tools

Apple's Command Line Tools include the git Downtimer prefers and the git AutoPkg uses to add recipe repositories. Install them:

```bash
xcode-select --install
```

Choose *Install* in the dialog that opens. Confirm:

```bash
/Library/Developer/CommandLineTools/usr/bin/git --version
```

It prints `git version 2.` and Apple's build in parentheses.

## Install Downtimer into your own Applications folder

1. Download [`Downtimer.dmg`](https://upd8s.downtimer.jp.net/Downtimer.dmg), the newest nightly's disk image, or the `Downtimer-<version>-<build>.dmg` you were sent.
2. Open it. The window shows `Downtimer.app` and a shortcut named `Applications`.
3. **Do not drag Downtimer onto that shortcut.** It points at the Mac's shared `/Applications` folder. Instead, open your home folder's own Applications folder: in Finder, choose *Go > Home*, then open *Applications*. If there is no Applications folder in your home folder, make one:

   ```bash
   mkdir -p ~/Applications
   ```

4. Drag `Downtimer.app` from the disk image into that folder, `~/Applications`.
5. Eject the disk image, then open `~/Applications/Downtimer.app`.

**Why your own folder.** A copy in `~/Applications` belongs to you, so Downtimer's updater can replace it with no password prompt. A copy owned by the system administrator account (root) can only be updated after a one-time administrator password prompt, which the updater offers once. The shortcut in the disk image points at `/Applications` because a shortcut cannot point at each person's own home folder: its target is a fixed path, so it would name the person who built the disk image.

## The prompts you will see

In the order they usually appear:

1. **Opening a downloaded app.** macOS says Downtimer was downloaded from the internet and asks whether to open it. The disk image and the app are both notarized by Apple, so choose *Open*.
2. **Background items added.** Downtimer registers four background agents, one for the menu bar and three that run the checks on a schedule, and macOS shows a *Background Items Added* notification. They are listed in *System Settings > General > Login Items & Extensions* under *Allow in the Background*. Leave them on, or the checks stop.
3. **Documents**, only if you turn on the Git square. It reads repository metadata in the folders you list, and not your files' contents. Without access the Git square fails and says why.
4. **Desktop, Downloads and network volumes**, after all five tools are installed. One query asks for every app macOS knows about, so an app left in Downloads is not missed. Denying these costs that sweep and nothing else: every square still reaches a verdict.

Each prompt shows the reason the app gives, so you can read what it reads before you answer. [deployment.md](deployment.md#3-make-the-dialogs-go-away)'s *Make the dialogs go away* has the detail.

## What the first run shows

- **The squares.** Apple's on the left, third-party's on the right. The middle position is empty while the Git square is off, or a triangle while MacAdmins Python or AutoPkg is missing.
- **The first verdict takes a while.** Registering the agents starts each check once, and a scheduled check first waits a random interval, up to 10 minutes for the Apple square and 30 for the third-party one, so many Macs do not ask the same servers at the same moment. *Run all checks* in the menu starts them at once.
- **The *Setup* row.** While a tool is missing, a row marked △ names it, says where Downtimer looked, and says what adding it unlocks. Under it, a bar of five segments follows the five tools above. *Open Setup…* opens *Settings > Setup*, which lists every tool and, under *Advanced*, the switch that turns on the Git square.
- **A failing square** has its reasons in the menu, and *Resolutions…* opens the window with the command for each.

## How updates arrive

This build reads the nightly update feed at `https://upd8s.downtimer.jp.net/index.xml`. The updater is experimental.

1. A minute after launch, and then every 24 hours, Downtimer reads the feed.
2. A newer build is downloaded beside the app, checked against the release key sealed into this copy, and checked to be notarized and signed by the same developer. Anything that fails a check is discarded.
3. A *Restart to Update* button appears in the title bar of the Resolutions window. Nothing changes until you click it, and you can ignore it or quit the app.
4. After the restart, the new build checks itself. If its menu bar or its checks do not come up within a minute, the previous build is put back automatically.

To turn the updater off:

```bash
defaults write com.github.arubdesu.downtimer UpdatesDisabled -bool true
```

To turn it on again:

```bash
defaults delete com.github.arubdesu.downtimer UpdatesDisabled
```

[auto-update.md](auto-update.md) draws every part of the updater as charts.
