# downtimer

**Website: [downtimer.jp.net](https://downtimer.jp.net)**, with the download, what the app does and never does, and the getting-started guide.

Downtimer is a macOS menubar app that says whether your Mac is current. Three squares answer for Apple's software, for third-party software and command-line tools, and for the git repositories you work in. Its Resolutions window lists each gap with the command that closes it.

Downtimer never runs that command. It hands the command to you, and you decide whether to run it. It also never fails a square for something you cannot act on.

**Install it.** The newest installer package published on the nightly channel is at [https://upd8s.downtimer.jp.net/Downtimer.pkg](https://upd8s.downtimer.jp.net/Downtimer.pkg), linked from [downtimer.jp.net](https://downtimer.jp.net): choose *Install for me only*. AI agents and other automated clients can fetch the smaller [Downtimer.dmg](https://upd8s.downtimer.jp.net/Downtimer.dmg) instead. Each build is also kept as `Downtimer-<version>-<build>.pkg` and `.dmg`, where `<build>` is the UTC date and time of the build, such as `20261224.0757`, and the feed `https://upd8s.downtimer.jp.net/index.xml` names the newest. Downtimer needs five tools before its squares can pass, so start with [docs/getting-started.md](docs/getting-started.md): it covers the tools, the installer package, the prompts and the first run.

**Warning: written by AI.** The app, its code, most of its documentation and its web page were written by AI, a large language model that was instructed on how to write sensibly. The exceptions are the app icon (by the wife) and every design and QA decision, which a human person made: Allister Banks ([@arubdesu](https://github.com/arubdesu)), with the help of other meat proxies.

**Security and privacy.** Report a security problem privately, as [SECURITY.md](SECURITY.md) describes, never in a public issue. Downtimer's own code sends no file and no check result anywhere (the processors of an AutoPkg recipe a check runs can make their own requests, and so can a command-line tool it runs to read its version), each request that compares versions names only what it asks about (except Slack's feed, asked with the Darwin version, and a request that needs a credential you set up, which sends it: git remotes, a Node.js mirror and AutoPkg's requests to GitHub), and its one request to its developer's server is the daily update check: [*What Downtimer reads, stores and sends*](docs/getting-started.md#what-downtimer-reads-stores-and-sends) names the hosts it asks and what each request contains, and `tests/test_site.py` fails if the host of a quoted URL literal in `daemon/*.py` or `app/Sources` (but an XML namespace and a placeholder), the update host, `registry.terraform.io`, which AutoPkg's audit recipes ask, `nodejs.org`, which the Node.js recipe asks, or `apps.apple.com`, which an App Store finding's `open macappstore://` command opens, is missing from its request table. Other hosts reached through a setting, a git remote or a recipe are named by their row, and no test checks them. [CHANGELOG.md](CHANGELOG.md) lists what changed in each release.

| To | Read |
| --- | --- |
| install it on your own Mac | [docs/getting-started.md](docs/getting-started.md) |
| see how often each light is checked, and why | [docs/help/lights.md](docs/help/lights.md#how-often-each-light-is-checked) |
| deploy it to managed Macs and stop the consent prompts | [docs/deployment.md](docs/deployment.md) |
| understand how updates are published and installed | [docs/auto-update.md](docs/auto-update.md) |
| publish a release or change the splash page | [docs/releasing.md](docs/releasing.md) |

The reference, the control flow of each light and the reasoning behind what the code does now, is in the pages under `docs/` that [Documentation](#documentation) lists. You do not need it to install or use the app.

An auditing app to monitor your 1st party Apple software, 3rd party anything-binaries, and even git code repos (which can have a concept of being 'current', too!) are up-to-date with their contents and related executables. Running in the background as a python daemon, it's smart about how it reliably gets what it needs, and knows if you're on a managed Mac or patch from the vendor's utility (or coming soon, a system like brew). Its related Swift menubar shows three lights, each one a pass/fail verdict on whether the basics are up to date:

1. **Apple** — orange indicates the OS (release or beta track), XProtect, `softwareupdate` and Mac App Store apps need to be updated.
2. **Third-party** — reminding you to use autopkg for software with known install recipes (soon to include everything 'traditional' cli or GUI tool, soon after to extend to all executable code of any kind, meaning tf providers, precommit, brew) or otherwise get them patches. Helps you decide to either a. purge unused software or b. remove duplicates if they're not first in PATH and old
3. **Git** — every repo under 'code work' folders you choose is on the remote's default branch, at HEAD, clean. Same as the a. and b. guidance in the Third-party section above when it comes to e.g forks, local versions forks being the upstream remote after your contributions are accepted are also candidates to clean up

Its SwiftUI Resolution view with buttons to jump to more-urgent and meh-optional tasks guides you through efficient 'remediation' steps. Each light and solid outlined button in that Resolutions view is strictly yes/no binary about actions for the must-have things, with no partial credit. Each menu listing under the menubar app for a light can be re-checked in isolation.

Git repos on your computer shouldn't be mid-edit forgotten about, so this checks for various ways you can make sure things are in their best, 'concientious' state for things like clankers to analyze or easily starting new contributions for the repos whose remotes you have write access to.

Things we can't point to clear remediation yet, but CAN reliably detect and report on, are mentioned in Resolutions but don't block the pass/fail light. We hope to fill the gap with more guidance or actionable mechanisms as development iterates.

## Documentation

Each document answers one question, so start from the one that matches what you are asking.

| Document | Answers | Read it when |
| --- | --- | --- |
| [docs/getting-started.md](docs/getting-started.md) | how one person installs it on their own Mac: the five tools, the installer package, the prompts and the first run | you are installing it for yourself, not for a fleet |
| [docs/deployment.md](docs/deployment.md) | how to install it, load the agents, and stop the consent prompts | you are setting it up on a Mac |
| [docs/auto-update.md](docs/auto-update.md) | every part of the updater and the release, drawn as charts | you are publishing a release or tracing an update |
| [docs/releasing.md](docs/releasing.md) | the operator's steps: publish a nightly build, change and deploy the splash page, attach `downtimer.jp.net`, remove old deploys and builds | you are publishing a release or changing the splash page |
| [docs/landing.md](docs/landing.md) | what a visitor to `downtimer.jp.net` reads, and the download it links, rendered into `site/index.html` | you are changing the splash page's copy or deploying it ([*The splash page*](docs/build-and-delivery.md#publishing-an-update-experimental)) |
| [docs/decisions.md](docs/decisions.md) | why it is built this way | a design looks arbitrary and you want the constraint behind it |
| [docs/control-flow.md](docs/control-flow.md) | what runs in what order | you are tracing a light or adding a stage |
| [docs/EFFICIENCY.md](docs/EFFICIENCY.md) | what each dependency costs and uniquely buys | you are weighing an alternative, or wondering where the time goes |
| [docs/native-code.md](docs/native-code.md) | what Rust, Go and Swift can do in place of Python, measured: the dependency checks, osquery, AutoPkg and folder access | you are moving a check out of Python, or choosing a language for one |
| [docs/own-python.md](docs/own-python.md) | what a Python built only for downtimer adds to each download, and how to build, sign and update it | you are working on including Python in the app |
| [docs/layout.md](docs/layout.md) | where each source module and document lives, and what it contains | you are looking for the file that does something |
| [docs/daemon.md](docs/daemon.md) | the control flow of each light, and the parts the lights share: dependencies, scheduling, log levels, snoozes, artifacts, signing, retries, and what a light costs | you are changing a check, or tracing why a light reads as it does |
| [docs/app.md](docs/app.md) | the control flow of the menubar app and its windows, and the privacy prompts and the process macOS attributes each one to | you are changing the menu or a window, or a prompt appears that you did not expect |
| [docs/configuration.md](docs/configuration.md) | every preference key, its default and what it changes | you are setting a preference, or adding one |
| [docs/support-files.md](docs/support-files.md) | each file in the support directory, and the contracts of `status.json`, `dependencies.json` and `resolutions.json` | you are reading or deleting a file the daemon wrote, or changing what the app reads |
| [docs/closing-gaps.md](docs/closing-gaps.md) | how each gap a light finds is closed, and the command each finding hands you | you are changing a resolver or a finding's command |
| [docs/exit-codes.md](docs/exit-codes.md) | what each non-zero exit of the daemon and its other entry points means | a run exited non-zero, or you are adding a fatal error |
| [docs/build-and-delivery.md](docs/build-and-delivery.md) | how `build.sh` builds, signs, notarizes and packages the app, how an update is published, and the clean-Mac test VMs | you are building, signing or publishing a release |
| [docs/development.md](docs/development.md) | every `run-tests.sh` check one at a time, why each exists, and the pre-commit chain | a check fails and you want to run it alone |
| [SECURITY.md](SECURITY.md) | what is in scope for a security report, how to report one privately, what happens next, which versions are supported, and what a compromised release key means | you found a security problem, or are publishing a release |
| [CHANGELOG.md](CHANGELOG.md) | what changed in each release | you are deciding whether to update, or are publishing a release |
| [CONTRIBUTING.md](CONTRIBUTING.md) | what the app is for, how to set up, run `run-tests.sh` and send a change | you are about to make your first change |
| [AGENTS.md](AGENTS.md) | the rules specific to this program, and why each exists | you are about to change or review this code, model or otherwise |
| [docs/help/](docs/help/front-page.md) | the Help book's own pages, written for a person using the app | you are changing what *Help* says, or want the user's view of the lights |
| [docs/ux-status.md](docs/ux-status.md) | what the interface supports, and where it is going | you are changing the menu or a window, or deciding what to build next |
| [docs/icon-design-brief.md](docs/icon-design-brief.md) | what the app icon has to say and the constraints it lives under | you are drawing or reviewing the icon |
| [docs/design-blockage-and-todos.md](docs/design-blockage-and-todos.md) | what is left to build | you are picking up a todo |
| [docs/roadmap.md](docs/roadmap.md) | what blocks a first release, and what waits until after | you are deciding what to work on before a release |
| [docs/design-complexity.md](docs/design-complexity.md) | the settings and states counted against the purpose, and an easier mode sketched | you are adding a setting or a state, or making one go away |
| [docs/ux-guided-flow.md](docs/ux-guided-flow.md) | why the work exists, the categories by kind of work, and the Side Quests plan | you are changing how the Resolutions window orders or groups work |
| [docs/common-downtime-tasks.md](docs/common-downtime-tasks.md) | the repeatable work, starting with putting the pin audits into service | you are doing a chore, or automating one |
| [docs/resolution-ranking.md](docs/resolution-ranking.md) | how much expertise, effort and impact each category of work has | you are changing what the Side Quests wheel favors |
| [docs/glossary-tour.md](docs/glossary-tour.md) | the names of the interface's parts: categories, section labels, headings, the pane | you are naming a part of a window in a review, a comment or a doc |
| [docs/work-mac.md](docs/work-mac.md) | what downtimer does on a Mac an employer or school manages | you run it on a computer you don't own, or push its settings by profile |
| [docs/open-sourcing.md](docs/open-sourcing.md) | what other projects and recipe maintainers should get from this one: issues, patches, recipe changes, each with evidence, draft text and status | you found a defect in someone else's code, or are about to file one |
| `docs/coverage-gaps.md` | what the lights cover on *this* Mac | after a scan, to see what nothing covers |

`coverage-gaps.md` is the exception: it is measured from one Mac's `resolutions.json` and is not in version control, so a fresh clone will not have it. Generate your own with `managed_python3 daemon/coverage_report.py --generate-coverage --section next`. `CoverageReportPath` moves it — set it to an absolute path such as `~/Documents/Downtimer/coverage-gaps.md` and the repository tree contains no measurement from one Mac at all. The default is empty, meaning `docs/` beside the checkout, because that is the only location expressible without knowing where the checkout is: the daemon runs from an app bundle as often as from a clone. `daemon/coverage_report.py --where` prints the resolved path, and `docs_audit.py` asks it rather than assuming, so a moved document is still checked for stale blocks. That check is advisory: the document is one Mac's measurement, so a scheduled run can make it stale against an unchanged tree, and nothing ambient may fail the suite. This README is the index; detail belongs in the document that owns it, never duplicated here.

## Upstream issues worth filing

Every defect found in another project while building this, with its evidence and draft text, is in [`docs/open-sourcing.md`](docs/open-sourcing.md).

## Development

The checks in `run-tests.sh` run from one venv whose tools are pinned in `dev-requirements.txt`. Build it, or link an existing venv to `.venv`, then run every check at once:

```bash
python3 -m venv .venv && .venv/bin/pip install -r dev-requirements.txt
./run-tests.sh
```

`run-tests.sh` is the contract a change has to pass. [docs/development.md](docs/development.md) has each check one at a time, why each exists, and the pre-commit chain, and [CONTRIBUTING.md](CONTRIBUTING.md) has how to send a change.

## Security and license

Report a security problem privately, as [SECURITY.md](SECURITY.md) describes, never in a public issue. Downtimer is released under the MIT license in [LICENSE](LICENSE).
