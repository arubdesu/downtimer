# Security policy

Downtimer reads a Mac's software and hands over the commands that update or remove it. A defect in it can mislead a person about their Mac, or hand them a command that does harm, so security reports are welcome.

## What is in scope

- **The app**: `Downtimer.app`, the `Downtimer Checks.app` helper inside it, the Python daemon in `Contents/Resources/daemon`, and the Swift helpers it runs. This includes every command the Resolutions window hands over: a command that does something other than what its row says, or that a file name or path on the disk can change, is a security defect.
- **The updater**: how the app reads the feed, downloads, verifies, swaps and rolls back a build ([docs/auto-update.md](docs/auto-update.md)).
- **The release feed and archives** at `https://upd8s.downtimer.jp.net`: `index.xml`, `releases/`, `Downtimer.dmg`, and every archive the feed names at the top level of that host, where 0.1.0's zip is, because it was published before releases had their own folders. The latest redirect in `workers/latest-redirect` is in scope as code, and is not served yet.
- **The site** at `https://downtimer.jp.net`, from `site/` in this repository.

Out of scope: defects in the tools Downtimer relies on, such as AutoPkg and its recipes, osquery, the macadmins osquery extension, MacAdmins Python, git and SOFA. Report those to their own projects. How Downtimer uses one of them is in scope.

## How to report

Report privately, through GitHub's private vulnerability reporting: on [github.com/arubdesu/downtimer](https://github.com/arubdesu/downtimer), open *Security*, then *Report a vulnerability*. The direct link is [github.com/arubdesu/downtimer/security/advisories/new](https://github.com/arubdesu/downtimer/security/advisories/new).

Do not open a public issue or pull request for a security problem. Include the build: the version and the *Built* and *Source fingerprint* lines from *About Downtimer*, or the menu's *Built … · <fingerprint>* line. Also include the macOS version, what you did, what happened, and what you expected.

Private vulnerability reporting is a setting of the repository, which its owner turns on under *Settings > Code security > Private vulnerability reporting*. It is not on yet: turning it on is a release blocker in [docs/roadmap.md](docs/roadmap.md), done before the site is deployed again. While the *Report a vulnerability* button is missing, open a public issue that asks for a private contact and says nothing about the problem.

## What to expect

One person maintains Downtimer, as a best effort and with no fixed response time.

1. The report is acknowledged in its private advisory.
2. The maintainer reproduces it and says in the advisory whether it is accepted.
3. A fix ships as a new nightly build through the nightly update feed. A copy is offered the new build if its updater is on, it reads that feed, and it can update itself (a copy owned by root on a managed Mac cannot).
4. The advisory is published after the fix ships, crediting you if you want credit.

## Supported versions

Only the newest nightly build is supported. There is no stable channel yet. A fix is not backported: it reaches you as the next nightly. [CHANGELOG.md](CHANGELOG.md) lists what changed in each release.

## If a signing credential is compromised

An update is installed only when both of these hold:

- the archive's Ed25519 signature verifies against the one public key sealed into the running copy
- the app inside is notarized by Apple and signed with the same Developer ID team as the running copy

A stolen release key alone cannot deliver an update, and neither can a stolen Developer ID alone. Either way, the maintainer stops publishing and publishes an advisory.

- **The release key.** A copy accepts exactly one release key and has no way to learn a new one. The maintainer makes a new key pair and announces it in the advisory, and every copy is installed again by hand from a new disk image built with it.
- **The Developer ID.** The updater's signature check does not ask whether a certificate is revoked, so revoking one does not make the updater refuse an archive signed with it. What stops a stolen certificate from delivering an update is the release key, which the archive also needs. The maintainer asks Apple to revoke the certificate, which makes Gatekeeper stop opening what it signed, and signs new builds with a new certificate from the same team, which the updater accepts because it checks the team. A copy Gatekeeper stops opening is installed again by hand from a new disk image.

Until a fixed build is out, a person who controls Downtimer's settings can turn the updater off, and it takes effect the next time the app starts or looks at the feed. On a Mac an organization manages, a configuration profile that sets `UpdatesDisabled` takes precedence, so ask its administrator:

```bash
defaults write com.github.arubdesu.downtimer UpdatesDisabled -bool true
```
