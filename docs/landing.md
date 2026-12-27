---
title: "Downtimer: Does your Mac need updates?"
description: Downtimer is a macOS menu bar app that says whether your Mac is current and hands you the command that closes each gap.
---

<!--
This file renders to site/index.html, the page at https://downtimer.jp.net, with tools/site_pages.py. Never edit site/index.html by hand. The conventions, which "The splash page" in docs/build-and-delivery.md describes:
- the front matter's title is the browser tab's title, and its description is the page's meta description
- the "# " heading is the page's name, and the paragraph under it is the tagline beside the icon
- the "> " block is the AI disclosure, and its first bold text is the disclosure's heading
- each "## Heading {#id}" is a section with that id, so index.html#id links to it, and a "{#id}" never changes once published
- "{.button}" right after a link, and a paragraph of only "{.facts}" before a list, give that link or list that CSS class
- everything after the line "---" is the footer
-->

# Downtimer

Does your Mac need updates? Lights in the menu bar answer, and hand you the command(s) that close each gap.

> **WARNING: Coded by AI.** This app, its code, and most of its documentation so far (after being instructed to write sensibly) have been done and reviewed by clankers. You're justified in being ethically or sensibly opposed to this, so just letting you know up front. The exceptions are the app icon and every design and QA decision, which a person made: Allister Banks ([@arubdesu](https://github.com/arubdesu)), with the help of other meat proxies.

## Download {#download}

[Download Downtimer.dmg](https://upd8s.downtimer.jp.net/Downtimer.dmg){.button}

{.facts}

- Requires a Mac with Apple silicon and macOS 13 or later.
- Nightly channel: the download is the newest disk image published on the nightly channel, signed with Allister Banks's Developer ID and notarized by Apple.
- Updates arrive inside the app (see [Updates](#updates)).

## What it does {#what-it-does}

Downtimer checks, on a schedule, the places a Mac gets software from, and shows one light for each in the menu bar:

- **Apple:** macOS, the updates Software Update offers, XProtect, and apps from the App Store.
- **Git:** the folders of code you choose, checked for being on the remote's default branch, up to date and clean. Off until you turn it on.
- **Third-party:** apps and command-line tools from everyone other than Apple, compared against AutoPkg's recipes.

Each light answers yes or no, and fails only for something you can act on. Its Resolutions window gives the command that closes each gap. Downtimer hands that command over and never runs it: you copy it, read it, and run it yourself. To change how it behaves, 99% of what can be set has an option in Settings.

## What it never does {#never}

- It never installs, updates or removes software on your Mac, and never runs a command it suggests.
- It never fails a light for something you can't be expected to act on. It does suggest many optional things.
- It never suggests updating or removing software that an organization manages with Munki.
- It never updates itself without your action: a new build waits for *Restart to Update* unless you set `UpdateAutoRestart`, and you can turn updates off.

## Before you install {#before-you-install}

Downtimer assumes you want a Mac admin's view of maintaining and writing software on your Mac, under the assumption you trust sysadmins to know how. In the Unix spirit of doing one thing well, it relies on other tools: with all of them set up, it checks your whole software supply chain, and without them it confirms the things that are easy to detect. The tools, in the order Setup installs them:

1. the Command Line Tools, whose git the Git light and AutoPkg's recipe repos need (which is best installed a particular documented way)
2. AutoPkg, which the Third-party relies heavily on
3. MacAdmins Python 3.15, which the background checks need
4. osquery, which other advanced checks needs
5. the macadmins/osquery-extension, which other advanced checks needs with osquery

Until every tool is present, the menu bar menu shows *Setup — N tools to add*, with a step for each missing tool that opens its download page or copies its install command, and Settings → Setup shows the same steps. [Getting started](getting-started.md) covers each of these in order, so you can get fully set up right away, then expects Downtimer in the `~/Applications` folder (under your home folder).

## Updates {#updates}

For now/until we hit 1.0, updates come from the nightly, or unstable, channel. After launch, and then every 24 hours, Downtimer reads the feed it is set to, downloads a newer build beside itself, and checks that it carries the release signature and was signed by the same developer and notarized by Apple. A *Restart to Update* button then appears in the Resolutions window, and nothing changes until you click it, unless you set `UpdateAutoRestart`. The updater is designed to put the previous build back if the new one does not pass its health checks, but that rollback has not yet been tested on a clean Mac. The updater is experimental, and one `defaults write` turns it off, as [How updates arrive](getting-started.md#how-updates-arrive) shows.

## What it reads, stores and sends {#privacy}

Downtimer's own code sends no file and no check result anywhere: no analytics, no telemetry, no crash reports and no account. The AutoPkg recipes a check runs are the exception, because a processor from a third-party recipe can make requests of its own. It also runs command-line tools to read their versions, and what such a tool reads or sends is the tool's. Each request that compares versions names only what it asks about, such as your App Store apps' IDs, except that Slack's update feed is asked with this Mac's Darwin version, and a request that needs a credential you set up carries it: your git remotes, your Node.js mirror and AutoPkg's requests to GitHub. Its one request to its developer's server is the daily update check, which downloads the feed from `upd8s.downtimer.jp.net` and carries your IP address, your preferred languages, and the default user agent macOS sends for the app, which names its build, the CFNetwork version and the Darwin version, as any app's download does. To compare versions it downloads public data: App Store IDs go to `itunes.apple.com`, and it reads macOS feeds from SOFA, apps' own update feeds, Homebrew's cask list and, with the Git light on, GitHub's answer about each fork. With the Git light on, it also asks your git remotes with your own credentials, and a credential helper or askpass program a repository's own settings name runs if its remote asks to log in, and can make requests of its own. AutoPkg's checks download installers into a private cache that can reach several gigabytes. What it learns stays on your Mac, mainly in `~/Library/Application Support/Downtimer` and `~/Library/Logs/Downtimer`. The updater keeps a folder beside the app, which can hold two more copies of the app: the update waiting for a restart and the previous version kept for a rollback. [What Downtimer reads, stores and sends](getting-started.md#what-downtimer-reads-stores-and-sends) lists the hosts it asks, what each request contains, and how to remove what it stored.

## Source code {#source}

The source is on GitHub: [github.com/arubdesu/downtimer](https://github.com/arubdesu/downtimer).

## Feedback {#feedback}

Tell me what works, what breaks and what confuses you: open an issue at [github.com/arubdesu/downtimer/issues](https://github.com/arubdesu/downtimer/issues), or message me, @allister, on the [MacAdmins Slack](https://www.macadmins.org).

---

Downtimer is released under the MIT license. This page loads nothing from anywhere else and has no scripts or trackers. To report a security problem, see the [security policy](https://github.com/arubdesu/downtimer/blob/main/SECURITY.md).
