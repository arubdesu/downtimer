# Contributing to downtimer

This is the orientation for a person sending a change: what the app is for, how its two halves fit, how to set up, how to run `run-tests.sh`, and how to send the change. The rules for changing or reviewing the code, and the reasons behind each one, are in [AGENTS.md](AGENTS.md). Read it before your first change, because most of its rules exist because breaking them produced a bug that shipped.

## What the app is for

A Mac accumulates software from managers that do not know about each other. Downtimer answers one question — *is this Mac current, and if not, what closes the gap* — with three squares in the menubar and a window that hands over the command. It never runs that command.

The two rules that follow from that, *a light may only fail for something with a known resolution* and *a row may only claim what was measured*, open AGENTS.md. Most defects here are a violation of one of them.

The first users outside this repository are volunteers, not testers by trade. They give the app a few distracted minutes and may notice that it does something they want. So a square that fails wrongly on a new Mac costs more than a missing feature, and first impressions come before edge cases found in review.

## How the two halves fit

- **The daemon** (`daemon/`, Python) runs the checks. Three LaunchAgents start it on a schedule, one per light, and it writes its answers as JSON artifacts to the support directory: `status.json` for the lights and `resolutions.json` for the findings in the window, among others.
- **The app** (`app/`, Swift) reads those artifacts and draws the menubar squares, the menu, the Resolutions window and Settings. It never runs a command for the person, and it never infers a pass the daemon did not write.

The daemon owns the structure of the data and the app owns how it reads, as *The contracts between the two halves* in AGENTS.md says. The [README](README.md) indexes every document, and the control-flow reference is in the `docs/` pages it lists.

## Setting up

You need macOS with a Swift toolchain (Xcode or the Command Line Tools), MacAdmins Python at `/usr/local/bin/managed_python3`, and Apple's `/usr/bin/python3`. The Python suite runs under managed_python3 alone, the interpreter the daemon runs under, so code may use syntax `/usr/bin/python3` (3.9) cannot parse. The Swift suite still needs `/usr/bin/python3`: `UpdaterTests` serves a feed from it with `http.server`.

The checks in `run-tests.sh` run from one venv whose tools are pinned in `dev-requirements.txt`. `run-tests.sh` uses the repository's `.venv`, or the venv that `DOWNTIMER_VENV` names. Build one in the repository, or point `DOWNTIMER_VENV` at an existing one:

```bash
python3 -m venv .venv
.venv/bin/pip install -r dev-requirements.txt
```

A venv made with `managed_python3` stops working when MacAdmins Python moves to a new minor version, because its packages stay in the old version's folder. `run-tests.sh` then reports every tool as not installed. Rebuild it with `managed_python3 -m venv --clear .venv` and install `dev-requirements.txt` again.

## Running the checks

```bash
./run-tests.sh
```

It is the contract, not a convenience wrapper. It checks the pinned tool versions, then runs ruff, ty, mypy, the Python suite under managed_python3, the documentation audit, `swift test` and the latest redirect's `node --test`, all at once, and prints each check's log in a fixed order. A missing tool fails its check rather than skipping it. [docs/development.md](docs/development.md) runs the same checks one at a time, for when one fails and you want it alone.

After changing daemon code, regenerate the instrumentation map, which the documentation audit compares against the code:

```bash
python3 tools/instrumentation_map.py --write
```

`./build.sh` builds `build/Downtimer.app`, including the Help book. A test needs none of it, and AGENTS.md says what a test may and may not touch on the computer that runs it.

## Reporting a problem

Open an issue at [github.com/arubdesu/downtimer/issues](https://github.com/arubdesu/downtimer/issues/new/choose) and pick a form: *Bug report* for something wrong, or *Idea or confusing thing* for a first impression. A blank issue is fine when neither fits. *Report an Issue…*, in the menu of Downtimer's square in the menu bar and in the Help menu, opens the bug report form with the version, build and macOS filled in, and nothing is sent until you submit it. Screenshots are public, so crop out repository names, host names and paths first. To talk it over instead, message @allister on the [MacAdmins Slack](https://www.macadmins.org). A security problem goes privately, as [SECURITY.md](SECURITY.md) describes.

## Sending a change

A security problem is not sent as a change or an issue: report it privately, as [SECURITY.md](SECURITY.md) describes.

- Update the document that owns what you changed. AGENTS.md's *Comments and documentation* has the table of which document owns what, and nothing is written twice.
- Add a line under *Unreleased* in [CHANGELOG.md](CHANGELOG.md) for a change a person using the app would notice.
- Run `./run-tests.sh` and include its counts: `Ran N tests` for each interpreter and `Executed N tests` for Swift. The counts date the tree a reviewer is reading.

### Sending a change for review

Send a reviewer the change and the tracked files, never a working copy: its untracked directories contain your computer's local state. AGENTS.md has the rule and the paths a reviewer never reads. These are the commands, for the person sending it:

- To show the changes: `git diff main...<branch>`, or `gh pr diff <PR number>` with GitHub access.
- To see the code around the change, the reviewer reads the working tree's tracked files, which `git ls-files` lists.
- If the reviewer needs the code as a file, archive exactly the tracked files at the branch's commit, with no history (about 1.2 MB): `git archive --format=tar.gz -o /tmp/downtimer-src.tar.gz <branch>`.
