#!/usr/bin/env managed_python3
"""The operator's recipe approvals: a file of their own beside the recipe map, never rewritten.

`approved` is a verdict on one recipe for one app, and nothing but a person may set it. It used
to live in `autopkg-recipe-map.json` beside the evidence light 3 re-derives every run, so every
run read the answers, classified, and published the map again with them copied in. Atomic
replacement stopped a torn read losing them, and the run lock stopped two runs overlapping, but
a hand edit landing between one run's read and its rename was still replaced by the copy that
run took before it. The answers now live in `autopkg-recipe-approvals.json`, in the map's
directory, and downtimer never rewrites that file, so nothing it writes can overwrite an answer.

**The one write is the move, and it can only create.** When the approvals file is absent and
the map still holds `approved` answers, the answers are written into a new approvals file once.
That write is a temp file linked into place with `os.link`, which fails if the name exists, so a
file the operator created a moment earlier is never replaced. Only after the move lands does the
map stop carrying `approved`; a move that fails leaves the map as it was, answers and all, and
says so. Every boolean moves, including an exact match's default `true`: the map never recorded
which `true` a person wrote and which the default filled in, and moving a default changes no
verdict, where leaving out a person's answer would lose it.

**An approvals file that will not parse approves nothing, and says so.** Read as empty, it would
turn every vetoed exact match back into the default approval that `--bootstrap` acts on. So an
unreadable file, a foreign schema, a malformed entry or two contradicting answers for one recipe
keep every recipe unapproved, and light 3's details and the `autopkg-overrides` row name the file
and the reason.

The path follows the map, as the search index cache beside it does: `--status` relocation moves
the map into a scratch directory and the approvals with it, and there is no preference of its own.
"""

import json
import os
from typing import Dict, Iterable, List, Mapping, Optional, TypedDict

import artifacts

APPROVALS_FILENAME = "autopkg-recipe-approvals.json"
APPROVALS_SCHEMA = 1

# What reading the approvals found. `in_map` is only ever a read-only reader's answer: the file is
# absent, so the answers are still the map's, and only light 3 moves them.
STATE_ABSENT = "absent"
STATE_FILE = "file"
STATE_MOVED = "moved"
STATE_MOVE_FAILED = "move_failed"
STATE_IN_MAP = "in_map"
STATE_UNREADABLE = "unreadable"

NOTE = (
    "Your answers on which recipe --bootstrap may turn into an override, one per app and recipe. "
    "Downtimer reads this file and never writes it, apart from creating it once from the answers "
    "the recipe map used to hold. approved=true lets --bootstrap create the override, false "
    "refuses it, and an app and recipe not listed is approved when its name matched exactly and "
    "waits for you when it matched fuzzily. A file that will not parse approves nothing."
)


class Approvals(TypedDict):
    """The answers, keyed by `key`, and what reading them found."""

    path: str
    state: str
    answers: Dict[str, bool]
    # Why the answers are not usable or could not be moved; "" otherwise.
    error: str


def key(app: str, recipe: str) -> str:
    """The one key an answer is filed under and looked up by: app and recipe together.

    A verdict is on one recipe for one app, so a veto of a recipe the app no longer matches does
    not follow it to one nobody has judged.
    """
    return "{}|{}".format(app, recipe)


def approvals_path(map_path: str) -> str:
    """Where the approvals live: beside the recipe map, so they move whenever it does."""
    return os.path.join(os.path.dirname(map_path) or ".", APPROVALS_FILENAME)


def verdict(
    answers: Mapping[str, bool], answer_key: str, confidence: str, unreadable: bool = False
) -> Optional[bool]:
    """The operator's answer, else the default: an exact match approved, a fuzzy one unjudged.

    `unreadable` is an approvals file that would not parse, which approves nothing at all: the
    default must not stand in for a veto that is in the file and cannot be read.
    """
    if unreadable:
        return None
    answer = answers.get(answer_key)
    if isinstance(answer, bool):
        return answer
    return True if confidence == "exact" else None


def answers_in_map(entries: Iterable[Mapping[str, object]]) -> Dict[str, bool]:
    """The `approved` booleans a recipe map written before the approvals file still holds."""
    answers: Dict[str, bool] = {}
    for entry in entries:
        app, recipe, approved = entry.get("app"), entry.get("recipe"), entry.get("approved")
        if app and recipe and isinstance(approved, bool):
            answers[key(str(app), str(recipe))] = approved
    return answers


def read(map_path: str, map_entries: Iterable[Mapping[str, object]], move: bool) -> Approvals:
    """The approvals for the map at `map_path`, moving the map's own answers out once if `move`.

    `map_entries` is the map as last written, read only when the approvals file is absent. Only
    light 3 passes `move`; every other reader takes the map's answers as they stand, so a window
    built before the first light 3 run after the move shows the same verdicts.
    """
    path = approvals_path(map_path) if map_path else ""
    if not path:
        return {"path": "", "state": STATE_ABSENT, "answers": {}, "error": ""}
    found = read_file(path)
    if found["state"] != STATE_ABSENT:
        return found
    answers = answers_in_map(map_entries)
    if not answers:
        return found
    if not move:
        return {"path": path, "state": STATE_IN_MAP, "answers": answers, "error": ""}
    error = create_once(path, answers)
    if error == FILE_EXISTS:
        # Created by somebody else between the read and the link: theirs is the answer.
        return read_file(path)
    if error:
        return {"path": path, "state": STATE_MOVE_FAILED, "answers": answers, "error": error}
    return {"path": path, "state": STATE_MOVED, "answers": answers, "error": ""}


def read_file(path: str) -> Approvals:
    """Parse the approvals file strictly; any doubt about one answer makes the whole file unread."""

    def unreadable(reason: str) -> Approvals:
        return {"path": path, "state": STATE_UNREADABLE, "answers": {}, "error": reason}

    try:
        with open(path) as handle:
            document = json.load(handle)
    except FileNotFoundError:
        return {"path": path, "state": STATE_ABSENT, "answers": {}, "error": ""}
    except (OSError, ValueError) as read_error:
        return unreadable("could not read {}: {}".format(path, read_error))
    if not isinstance(document, dict):
        return unreadable("{} is not an object".format(path))
    if document.get("schema") != APPROVALS_SCHEMA:
        return unreadable(
            "{} is schema {!r}, expected {}".format(path, document.get("schema"), APPROVALS_SCHEMA)
        )
    listed = document.get("approvals")
    if not isinstance(listed, list):
        return unreadable("{} has no `approvals` list".format(path))
    answers: Dict[str, bool] = {}
    for position, entry in enumerate(listed):
        if not isinstance(entry, dict):
            return unreadable("{}: approvals[{}] is not an object".format(path, position))
        app, recipe, approved = entry.get("app"), entry.get("recipe"), entry.get("approved")
        if not isinstance(app, str) or not app or not isinstance(recipe, str) or not recipe:
            return unreadable("{}: approvals[{}] needs an app and a recipe".format(path, position))
        if approved is None:
            # Written out as unjudged: the same as not listed.
            continue
        if not isinstance(approved, bool):
            return unreadable(
                "{}: approvals[{}] `approved` is {!r}, not true, false or null".format(
                    path, position, approved
                )
            )
        answer_key = key(app, recipe)
        if answers.get(answer_key, approved) != approved:
            return unreadable("{}: {} for {} is both true and false".format(path, recipe, app))
        answers[answer_key] = approved
    return {"path": path, "state": STATE_FILE, "answers": answers, "error": ""}


FILE_EXISTS = "exists"


def create_once(path: str, answers: Mapping[str, bool]) -> str:
    """Create the approvals file from `answers`, never replacing one. "" when it was created.

    Returns `FILE_EXISTS` when a file is already there, or the error. Through
    `artifacts.write_atomically` with `replace=False`, which publishes the temp file with
    `os.link`: whole, and refusing an existing name, which `os.replace` would overwrite.
    """
    document = {
        "schema": APPROVALS_SCHEMA,
        "note": NOTE,
        # A list comprehension: one object per answer, in key order so the file reads stably.
        "approvals": [
            {"app": app, "recipe": recipe, "approved": answers[answer_key]}
            for answer_key in sorted(answers)
            for app, recipe in [answer_key.rsplit("|", 1)]
        ],
    }
    error = artifacts.write_atomically(
        path, json.dumps(document, indent=2, sort_keys=True) + "\n", replace=False
    )
    return FILE_EXISTS if error == artifacts.ALREADY_EXISTS else error


def describe(approvals: Approvals) -> List[str]:
    """Light 3's details line: where the answers came from, or why none count."""
    path, count = approvals["path"], len(approvals["answers"])
    counted = "{} answer{}".format(count, "" if count == 1 else "s")
    if approvals["state"] == STATE_FILE:
        return ["  approvals: {} read from {}".format(counted, path)]
    if approvals["state"] == STATE_MOVED:
        return [
            "  approvals: moved {} out of the recipe map into {}, which downtimer only reads "
            "from now on".format(counted, path)
        ]
    if approvals["state"] == STATE_MOVE_FAILED:
        return [
            "  approvals: {} not moved out of the recipe map, so the map is left as it was this "
            "run: {}".format(counted, approvals["error"])
        ]
    if approvals["state"] == STATE_UNREADABLE:
        return [
            "  approvals: {}; no recipe is approved until it parses, so --bootstrap creates "
            "nothing".format(approvals["error"])
        ]
    if not path:
        return []
    return [
        "  approvals: none recorded in {}; an exact match is approved, a fuzzy one waits".format(
            path
        )
    ]
