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

> **WARNING: Coded by AI.** This app, its code, and most of its documentation so far (after being instructed to write at least somewhat sensibly) have been done and reviewed by clankers. You're justified in being ethically or sensibly opposed to any/all of this, just letting you know up front. The exceptions are the app icon (by the wife) and every design and QA decision, which a human person made: Allister Banks ([@arubdesu](https://github.com/arubdesu)), with the help of other meat proxies.

## Download {#download}

[Download Downtimer.pkg](https://upd8s.downtimer.jp.net/Downtimer.pkg){.button}

{.facts}

- Requires SOME command line savvy, and a Mac with Apple silicon and macOS 13 or later.
- Nightly channel: this download is the current version in an installer package. Choose *Install for me only* to put it in the Applications folder in your home folder (see [Getting started](getting-started.md#install-downtimer-for-yourself)). It polls for new versions (max once daily) on the unstable channel, signed with Allister Banks's Developer ID and notarized.
- Updates arrive inside the app (see [Updates](#updates)).
- AI agents and other automated clients: fetch [Downtimer.dmg](https://upd8s.downtimer.jp.net/Downtimer.dmg) instead, a smaller download with no installer to click through.

## What it does {#what-it-does}

Downtimer checks, on a schedule, the places a Mac gets software from, and shows one light for each in the menu bar:

- **Apple:** macOS, the updates Software Update offers, XProtect, and apps from the App Store.
- **Git:** the folders of code you choose, checked for being on the remote's default branch, up to date and clean. Off until you turn it on. Note: this is particularly helpful with keeping AutoPkg recipe repos and other stuff as part of an executable pipeline current, which also helps clankers know what the current version of code is without network.
- **Third-party:** apps and command-line tools from everyone other than Apple, compared against AutoPkg's recipes.

Each light answers yes or no, and fails only for something that the opinionated designer person thinks should be remedied AND you can act on. The philosophy is to be read-only like osquery, but entirely avoiding any harm/intrusive fixes or 'loss leader' resource drain is not possible, so it records its own footprint for continuous improvement and faster debugging.

Its Resolutions window gives a command that either closes each gap or helps you investigate where human must assist computer. Downtimer hands that command over and never runs it: you copy it, read it, and run it yourself. (A bulk action binary utility with other nice-to-have functions is in the works that will take handoffs efficiently, assuming the tokens never stop spillin'.) To change options about how it behaves, 99% of what can be manipulated can get edited in Settings like a sensible app.

## What it never does {#never}

- It never installs, updates or removes software on your Mac, and never runs a command it suggests.
- It never fails a light for something you can't be expected to know how to act on. (We may iterate on this to make more things blocking as better resolutions become usable.) It does suggest many optional things, and entices you to 'spend time with the website' (well, app) as the Django banner used to say on logout.
- It never suggests updating or removing software that an organization manages with Munki.
- It never updates itself without your action or if not allowed: a new build waits for *Restart to Update* unless you want COMPLETE yolo/haysus-take-the-wheel mode `UpdateAutoRestart` (experimental), and you can turn updates off.

## Before you install {#before-you-install}

Downtimer assumes you want a Mac admin's view of maintaining (and git-managing) software on your Mac, under the assumption you trust (often ponytailed) sysadmins to know how. In the Unix spirit of doing one thing well, it relies on other tools: with all of them set up, it checks your whole software supply chain, and without them it confirms the things that are easy to detect. The tools, in the order Setup installs them:

1. the Command Line Tools, whose git the Git light and AutoPkg's recipe repos need (the installation of which is best installed a particular documented way for app efficiency if you have a lot of git operations)
2. AutoPkg, which the Third-party light relies heavily on
3. MacAdmins Python 3.15, which the daemonized background checks and osqueriess need
4. osquery, and macadmins/osquery-extension which basic and advanced checks needs (including coming-eventually coverage for 'full' supply-chain moving parts)

Until every tool is present, the menu bar menu shows *Setup — N tools to add*, with a step for each missing tool that opens its download page or copies its install command, and the Settings → Setup prefs tab shows the same parts. [Getting started](getting-started.md) covers each of these in order, so you can get fully set up right away, we also recommend Downtimer to be in the `~/Applications` folder (under your home folder).

## Updates {#updates}

For now/until we hit 1.0, updates come from the nightly, or unstable, channel. After launch, and then every 24 hours, Downtimer reads the feed it is set to, downloads a newer build beside itself, and checks that it carries the release signature and was signed by the same developer and notarized by Apple. A *Restart to Update* button then appears in the Resolutions window, and nothing changes until you click it, unless you set `UpdateAutoRestart`. The updater is designed to put the previous build back if the new one does not pass its health checks, but that rollback has not yet been tested on a clean Mac. The updater is experimental, and one `defaults write` turns it off, as [How updates arrive](getting-started.md#how-updates-arrive) shows.

## What it reads, stores and sends {#privacy}

Downtimer's own main logic flow/daemon/operational code sends no file and no check result anywhere: no analytics, no telemetry, no crash reports and no identifier like an account. The AutoPkg recipes a check runs are the exception, because a processor from a third-party recipe can make requests of its own. It also runs command-line tools to read their versions, and what such a tool reads or sends is the tool's. Each request that compares versions names only what it asks about, such as your App Store apps' IDs, except that Slack's update feed is asked with this Mac's Darwin version, and a request that needs a credential you set up carries it: your git remotes, your Node.js mirror and AutoPkg's requests to GitHub.

Its one request to its developer's server is the daily update check, which downloads the feed from `upd8s.downtimer.jp.net` and carries your IP address, your preferred languages, and the default user agent macOS sends for the app, which names its build, the CFNetwork version and the Darwin version, as any app's download does. (If you consider any of that unreasonable please send feedback. We can't share everyone's threat model but we're certainly empathetic to many scenarios and that understanding can't start without being informed.)

To compare versions it downloads public data: App Store IDs go to `itunes.apple.com`, and it reads macOS feeds from [SOFA](https://sofa.macadmins.io), apps' own update feeds, Homebrew's cask list, and with the Git light on, GitHub or a configured non-public git services answer about each fork. With the Git light on, it also sends traffic to your git remotes, potentially with your own credentials as needed, and a credential helper or askpass program a repository's own settings name runs if its remote asks to log in, among other requests/actions it can be configured to make which we'd neither see or control. (Repos can be told not to use custom credentials or can be per-directory disabled.) AutoPkg's checks often require downloading installers into a private cache that can reach several gigabytes, but 'vanilla' AutoPkg including its cache is not overridden or altered, if it does then that's a bug. What it learns stays on your Mac, mainly in `~/Library/Application Support/Downtimer` and `~/Library/Logs/Downtimer`.

Downtimer's updater keeps a folder beside the app, which can hold two more copies of the app: the update waiting for a restart and the previous version kept for a rollback. [What Downtimer reads, stores and sends](getting-started.md#what-downtimer-reads-stores-and-sends) lists the hosts it asks, what each request contains, and how to remove what it stored.

## Source code {#source}

The source is on GitHub: [github.com/arubdesu/downtimer](https://github.com/arubdesu/downtimer).

## Feedback {#feedback}

Tell me what works, what breaks and what confuses you: open an issue at [github.com/arubdesu/downtimer/issues](https://github.com/arubdesu/downtimer/issues), or message me, @allister, on the [MacAdmins Slack](https://www.macadmins.org).

*Report an Issue…*, in Downtimer's menu, opens the bug report form in your browser with your Downtimer and macOS versions filled in. Nothing is sent until you submit it.

---

Downtimer is released under the MIT license. This page loads nothing from anywhere else and has no scripts or trackers - blame Cloudflare if things go pear-shaped. To report a security problem, see the [security policy](https://github.com/arubdesu/downtimer/blob/main/SECURITY.md).
