# Setup without Rosetta 2 VM tests, 2026-12-29

MacAdmins Python 3.15.1.80795 and AutoPkg 3.0.0, in clean VMs where `arch -x86_64 /usr/bin/true` answers *Bad CPU type in executable*. A `/Library/Apple/usr/libexec/oah` folder does not mean Rosetta 2 is installed: macOS 27.3.1 has one with only `RosettaLinux` in it.

| | macOS 27.3.1 | macOS 26.6.2 |
| --- | --- | --- |
| Pass | 14 | 12 |
| Not run | 0 | 0 |
| Fail | 0 | 2 |

## Installing MacAdmins Python

| ID | Case | Expected | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- |
| P01 | Control: `sudo installer -pkg` on the pkg as downloaded | It installs | pass | fail: *This package requires Rosetta 2 to be installed* |
| P02 | Control: an AutoPkg recipe with only the `Installer` step | It installs, or AutoPkg reports a failure | pass | fail: Python is not installed, and `autopkg run` exits 0 |
| P03 | The one component pkg inside, flattened with `pkgutil` and installed | It installs, and `managed_python3` runs natively | pass, through P04 | pass |
| P04 | Setup's *Copy Install Command*, which checks the pkg with `spctl` and then does P03 | It installs, and Terminal stays in its folder | pass | pass |
| P05 | P04 with a newer pkg in Downloads whose signature is gone | `spctl` rejects it, exit 3, nothing is installed | pass | pass |
| P06 | P04 with no pkg in Downloads | It stops, exit 1, nothing is installed | pass | pass |
| P07 | The recipe that unpacks and flattens before `Installer` ([smithjw-recipes#99](https://github.com/autopkg/smithjw-recipes/pull/99)) | It installs | pass | pass |

## The guide's other steps

| ID | Case | Expected | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- |
| S01 | The Command Line Tools, installed with `softwareupdate` | `git --version` answers | pass | pass |
| S02 | AutoPkg's pkg, then `autopkg repo-add recipes smithjw-recipes` | Both repos are added | pass | pass |
| S03 | `autopkg repo-add keeleysam-recipes && autopkg run osquery.install` | `osqueryi --version` prints 5.24.1 | pass | pass |
| S04 | `autopkg repo-add zentral-recipes && autopkg run macadmins-extension.install` | The extension's signature is valid | pass | pass |
| S05 | Build 20261229.0332 opened, then the Apple and third-party checks run | Both finish with no tool missing | pass | pass |

## What Setup and the checks tell people to run

| ID | Case | Expected | 27.3.1 | 26.6.2 |
| --- | --- | --- | --- | --- |
| C01 | `sudo installer` on AutoPkg's unsigned pkg with a Safari quarantine attribute on it | It installs with no Gatekeeper prompt | pass | pass |
| C02 | `sudo xprotect update` | It runs, and says what it did. SOFA listed 5380 | pass, from 5287 to 5377 | pass, already on 5377, *already up to date* |

## Not tested

- macOS 13 to 15.
- The dialogs. Everything ran over SSH, and the Command Line Tools were installed with `softwareupdate`, not from their dialog.
