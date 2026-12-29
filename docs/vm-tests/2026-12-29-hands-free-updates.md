# Hands-free update VM tests, 2026-12-29

Published builds from the nightly feed, no local build: `0.1.1 (20261228.0505)`, commit `6f380bda`, updating to `0.1.1 (20261228.0930)`, commit `1cc85682`. `UpdateAutoRestart` was set to true with `defaults write` before the app was installed in `/Applications` and opened. Nothing in the VM's window was clicked. There was no control build, because no code changed between runs.

| | macOS 27.3.1 |
| --- | --- |
| Pass | 6 |
| Not run | 0 |
| Fail | 1 |

## Updating with no clicks

| ID | Case | Expected | 27.3.1 |
| --- | --- | --- | --- |
| U01 | No MacAdmins Python, so no check can run | The newer build is staged about a minute after launch, installed at once and judged healthy on the menu bar alone. The restart took 1.64 seconds | pass |
| U02 | MacAdmins Python installed, both checks still starting and not yet holding `checks.lock` | The newer build is staged, installed at once and judged healthy. The restart took 1.57 seconds | pass |
| U03 | The third-party check asleep in a start delay of 699.7 seconds, on a build that holds `checks.lock` through the delay | The install is put off and tried again every 5 minutes, at 10:36, 10:41 and 10:46, then goes through at 10:51, after the check ended at 10:47. Judged healthy | pass |

## The check agents after a swap

| ID | Case | Expected | 27.3.1 |
| --- | --- | --- | --- |
| A01 | After U02, with two of the old build's checks still running | The new build registers both agents again, and `launchctl print` shows its build as `parent bundle version`. Both answered *Operation not permitted* and kept 20261228.0505, while the app recorded the new build as registered | fail |
| A02 | The Apple agent started with `launchctl kickstart` after A01 | It runs the new build's daemon | pass |
| A03 | After U03, with no check running | Both agents registered again under the new build | pass |
| A04 | The bundle replaced by hand under two sleeping checks and opened with `open -n`, as `build.sh` opens it | Both agents registered again, the sleeping checks ended and new ones started | pass |

What A01 costs is a changed agent plist: launchd keeps the old schedule and arguments until a later build registers with no check running. The two builds here have the same plists, so nothing else differed. Why A04 registered and A01 did not is not known.

## The next nightly, from the live feed

Published `0.1.1 (20261228.0930)` updating to `0.1.1 (20261229.0800)`, commit `3b6f8c74`, minutes after its release, with MacAdmins Python installed by Setup's repackaging command and no Rosetta 2.

| ID | Case | Expected | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- |
| L01 | `UpdateAutoRestart` true, the feed the build sealed | The new build installs with no click and is judged healthy, with both probes true | pass | pass |
| L02 | After L01 | Both check agents are registered under the new build | pass | pass |

## Not tested

- A build that fails its health check or times out, and the rollback. Both need signed test builds.
- An open menu or window holding the install back.
- U01 to A04 on macOS 26.6.2.
- `build.sh` itself in a VM. A04 repeats its swap and its `open` by hand.
