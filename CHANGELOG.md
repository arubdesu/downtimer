# Changelog

Every release of Downtimer that is published to its update feed is listed here, newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). A nightly build has the version it was built from and a build number that is the UTC date and time of the build, such as `0.1.0 (20261224.0757)`. Each release adds its changes here before `tools/release.sh` runs, as [docs/releasing.md](docs/releasing.md) says.

## [Unreleased]

- The Git square's check uses about 50 MB of memory in place of up to 2.6 GB. To tell whether a remote has a copy of a commit only the reflog still reaches, it pipes the commits' changes from one git to the next in place of reading them all in, and it keeps the answer in `reflog-patch-matches.json`, so a run where those commits and the remote branches have not changed compares nothing. Measured on a checkout with 2,970 such commits: 2.2 GB and 3.8 s before, 48 MB and 2.7 s the first time, 35 MB and 0.35 s after.
- Setup is actionable and in the order each step can be done: AutoPkg, which runs on its own bundled Python, the Command Line Tools, MacAdmins Python, then osquery and the macadmins osquery extension installed with AutoPkg. Each missing step in the status menu's *Setup* submenu and in Settings → Setup opens its download or copies its command, and osquery and the extension say when AutoPkg or the Command Line Tools must come first. AutoPkg's release pkg is unsigned, so its step opens the pinned 3.0.0 pkg's download and copies a Terminal command that checks the downloaded pkg's SHA-256 and installs it, and MacAdmins Python's step does the same with a check for Mac Admins Open Source's signature, which also avoids the Rosetta 2 prompt that opening its pkg shows. The *Footprint* submenu says when a light's first footprint comes instead of *No footprint recorded yet*.
- The menu bar menu's header names the build by its date, in your time zone and with month, day and hour only, beside the last check's age: *Checked 3m ago · build Dec 26, 10 AM*. The separate *Built 3h ago* row with the source fingerprint under it is gone from the menu, and the fingerprint stays in the About window.
- *Check for Updates* in the Resolutions window: hold Option while the window is in front, and the button appears in the top right of the title bar, where *Restart to Update* appears. It shows a spinner while it reads the update feed, then *Up to date* or the reason it could not check, or becomes *Restart to Update* when a newer build is downloaded. A click while the daily check runs waits for that check instead of starting a second.
- `tools/clean_mac_vm.sh`, the maintainer's clean-Mac test VMs on Tart: a prepped base made once from the vanilla macOS image, a clone per test, a build installed in it, and the updater's log lines, files and restart time read back out of it.
- Known issue: `0.1.0 (20261224.0757)` on a Mac without MacAdmins Python rolls back every update and refuses it, because its own watcher judges the update and counts probes that cannot run as a failed health check. Install a newer build by hand, from `https://upd8s.downtimer.jp.net/Downtimer.dmg`. Builds from `20261226.0149` on judge an update with no interpreter as healthy.

## [0.1.0+20261226.0149] - 2026-12-26

### Added

- The nightly build `0.1.0 (20261226.0149)`, the first published under `releases/<version>/<build>/` and the first with a git tag and a GitHub release.
- A git tag and a GitHub release for each release: from this build on, `tools/release.sh` makes an annotated tag `v<version>-<build>` on GitHub, through `gh api`, on the commit each build is made from, and publishes a GitHub release of it with the disk image and the zip and this changelog's section as its notes, so the releases on GitHub match what the feed offers.
- Versioned release URLs: from this build on, each build's zip and disk image live under `releases/<version>/<build>/` on the update host, and `releases/latest.json` names the newest. 0.1.0 is published at the bucket's root and stays there. A redirect for `releases/latest/` is built and tested, and is not served yet.
- `SECURITY.md`, with private reporting through GitHub, and `/.well-known/security.txt` on the site.
- *What Downtimer reads, stores and sends* in the getting-started guide, summarized on the splash page: each host the app asks, what each request contains, what stays on the Mac, and the size of the private AutoPkg cache with how to clear it.
- This changelog.

### Changed

- Wrangler is a development dependency of the latest redirect's Worker, pinned to 4.176.0 with a lockfile that names no registry, and `tools/release.sh` uses that copy, which `npm ci` in `workers/latest-redirect` installs, when `WRANGLER` is unset. Before, it fell back to a path on the maintainer's Mac.
- Each dry run and release prints whether the pinned wrangler is npm's latest, and names the command that raises the pin when it is not. It never stops a run. Dependabot opens at most one pull request a week for a wrangler at least 7 days on npm, and merges nothing.
- The splash page links the public source, and its footer links the security policy. The site and the guide say that the updater's rollback is designed but not yet tested on a clean Mac, and name `UpdateAutoRestart` and who signs each build.
- The release documents pass the build number to one run as `BUILD_VERSION`, so the changelog and the build agree.
- The Documents permission prompt names what the Git square reads there: repository metadata, git comparing each working tree with its last commit, each chosen repository's `.pre-commit-config.yaml` and the programs its hooks run, the pin audits' `.pre-commit-config.yaml` and `.terraform.lock.hcl` files, and the changes of reflog-only commits and of the newer commits on the remote. It said it did not read the contents of your files.
- The site's light-scheme link color is darker, so links on the note and code backgrounds reach 7:1 contrast.
- Fixes from the first full review of the code, in the updater, in how reports are published, and in the removal commands the Resolutions window hands over.

## [0.1.0] - 2026-12-24

### Added

- The first public nightly build, `0.1.0 (20261224.0757)`, as a notarized disk image and zip on `https://upd8s.downtimer.jp.net`. It was published before the repository's history was squashed, so no commit on `main` is the one it was built from, and it has no git tag or GitHub release.
- Three lights in the menu bar, for Apple's software, git repositories (off until turned on) and third-party software, each failing only for something with a known resolution.
- The Resolutions window, which hands over the command that closes each gap and never runs it, with re-check, snoozes and the Side Quests window.
- Settings, the Setup tab for the five tools the checks use, and the Help book.
- The experimental self-updater, reading the nightly feed at `https://upd8s.downtimer.jp.net/index.xml`.
- The splash page at `https://downtimer.jp.net`, from `site/`, published the same day, with the download, the getting-started guide rendered on the site, and a disclosure of how the app was made.

[Unreleased]: https://github.com/arubdesu/downtimer/commits/main
[0.1.0+20261226.0149]: https://upd8s.downtimer.jp.net/releases/0.1.0/20261226.0149/Downtimer-0.1.0-20261226.0149.dmg
[0.1.0]: https://upd8s.downtimer.jp.net/Downtimer-0.1.0-20261224.0757.dmg
