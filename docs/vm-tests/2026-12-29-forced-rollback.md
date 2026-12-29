# Forced rollback VM tests, 2026-12-29

Two signed and notarized builds from `tools/release.sh --local`, neither published. The healthy one is `0.1.1 (20261229.0332)`, commit `9761bb5f`. The broken one is `0.1.1 (20261229.0343)`, the same commit with a line that raises at the end of `daemon/rosetta.py`, so its version ends in `-mod`. Each VM ran the published `0.1.1 (20261228.0930)` first, with MacAdmins Python installed, `UpdateAutoRestart` true, and `UpdateFeedURL` set to a feed served on the VM's own loopback. The VMs ran with no window and nothing was clicked.

| | macOS 27.3.1 | macOS 26.6.2 |
| --- | --- | --- |
| Pass | 7 | 6 |
| Not run | 0 | 1 |
| Fail | 0 | 0 |

## Update and rollback

| ID | Case | Expected | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- |
| R01 | Control: the healthy build is in the feed | It installs with no click and is judged healthy, with both probes true | pass | pass |
| R02 | The broken build is added to the feed | It installs with no click, both probes fail, and the watcher logs `rolledBack` with the import and dry run failures | pass | pass |
| R03 | After R02 | The healthy build is installed and running about 11 seconds after the swap | pass | pass |
| R04 | After R03 | The restored app's signature is valid and Gatekeeper accepts it | pass | pass |
| R05 | The next look, a minute after the rollback | *build 20261229.0343 failed its health check here*, and nothing is staged | pass | pass |
| R06 | After R02 and R03 | The check agents are registered to the build that is installed, with no error | pass | pass |
| R07 | R02 with both checks of the healthy build asleep in their start delay | The install does not wait for them | pass | not run, the checks' state was not read |

`launchctl bootout` stopped the published build's two check agents before R01, because that build waits for a check asleep in its start delay.

## Not tested

- A build that times out, which is offered once more before it is refused.
- A rollback while a check runs, or after a restart or a logout.
- Whether starting the watcher shows a Background Items notification. The VMs had no window to capture.
- macOS 13 to 15.
