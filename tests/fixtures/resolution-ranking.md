# Resolution ranking fixture

A small copy of the layout of `docs/resolution-ranking.md` with values of its own, so the parser and the wheel are tested against numbers that no edit to the real table moves. `test_resolution_ranking.py` checks that the tool turns this into `resolution-ranking.json` beside it, and the Swift `SideQuestsTests` weight the wheel from that JSON.

| Category | Kind of work | Expert | Effort | Impact | Why |
| --- | --- | --- | --- | --- | --- |
| `git-repos` | Pull | [x] | 1 | 2 | fixture |
| `pre-commit` | Move a hook pin | [x] | 1 | 2 | fixture |
| `unused-apps` | Remove an app | [ ] | 1 | 2 | fixture |
| `cli-tools` | Update a tool | [x] | 2 | 2 | fixture |
| `staged-updates` | Remove a staged update | [ ] | 1 | 3 | fixture |
| `autopkg-recipes` | Contribute a recipe | [x] | 3 | 1 | fixture |
| `mac-app-store` | Update in the App Store | [ ] | 1 | 3 | fixture |

## Any row is expert when its command contains

- `sudo`
- `rm -rf`

## How the wheel sorts

- [x] A row that clears a failing light outranks every row that does not.
- [x] Then lower effort before higher effort.
- [x] Then higher impact before lower impact.
- [ ] Then the row that closes the most findings in one visit.
- [ ] Never land on an expert row while Expert is off.
