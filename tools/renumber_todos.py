#!/usr/bin/env managed_python3
"""Renumber `docs/design-blockage-and-todos.md`'s `### T<n>` todos into reading order and rewrite
every `T<n>` citation of them.

That file removes a finished todo and renumbers the survivors (its preamble says so), and it is
ordered by kind and effort, so a todo inserted where it belongs takes a number out of sequence.
The README, roadmap, decisions, tasks document, daemon, tests and Swift app cite todos by ID, so
renumbering by hand is how a citation comes to point at the wrong entry. Citation rewriting
shares `renumber_decisions`'s two-phase sentinel and its rule that an unknown number is left
alone; only the patterns differ.

    python3 tools/renumber_todos.py --check    # report drift, write nothing
    python3 tools/renumber_todos.py            # renumber and rewrite citations
"""

import argparse
import re
import sys
from typing import Dict, List

import renumber_decisions

TODOS = renumber_decisions.REPO_ROOT / "docs" / "design-blockage-and-todos.md"
HEADING = re.compile(r"(?m)^### T(\d+) · ")
# A word-bounded `T` and one or two digits. A timestamp's `T00` matches too, but no todo is 0,
# and a number with no todo behind it is never rewritten.
CITATION = re.compile(r"\bT(\d{1,2})\b")
SENTINEL = renumber_decisions.SENTINEL


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report drift, write nothing")
    arguments = parser.parse_args(argv)
    present = [int(number) for number in HEADING.findall(TODOS.read_text())]
    if not present:
        print("no numbered todos found in {}".format(TODOS))
        return 1
    duplicated = sorted({number for number in present if present.count(number) > 1})
    if duplicated:
        # A citation of a duplicated ID could mean either entry; repoint those by hand first.
        print("todo IDs used twice, so their citations cannot be remapped: {}".format(duplicated))
        return 1
    # Old ID -> position in the file, for every todo; `moved` is only those that change.
    mapping = {old: new for new, old in enumerate(present, start=1)}
    moved = {old: new for old, new in mapping.items() if old != new}
    if not moved:
        print("todo numbering is sequential: T{} to T{}".format(1, len(present)))
        return 0
    if arguments.check:
        print("todos are out of reading order: {} would be renumbered".format(len(moved)))
        for old, new in sorted(moved.items()):
            print("  T{:<2} -> T{}".format(old, new))
        return 1
    rewritten = apply_mapping(mapping)
    print("renumbered {} todo(s) across {} file(s)".format(len(moved), rewritten))
    return 0


def apply_mapping(mapping: Dict[int, int]) -> int:
    """Rewrite headings by position and citations by the map. Returns how many files changed."""
    rewritten = 0
    for path in renumber_decisions.citing_files():
        before = path.read_text()
        after = before
        if path == TODOS:
            after = renumber_headings(after)
        after = re.sub(
            r"(\x00T\d+\x00)|" + CITATION.pattern,
            lambda match: match.group(1) or swap(match, mapping),
            after,
        )
        after = after.replace(SENTINEL, "")
        if after != before:
            path.write_text(after)
            rewritten += 1
    return rewritten


def renumber_headings(text: str) -> str:
    """Each heading takes its position, marked so the citation pass leaves it alone."""
    position = iter(range(1, len(HEADING.findall(text)) + 1))
    return HEADING.sub(
        lambda match: "### {}T{}{} · ".format(SENTINEL, next(position), SENTINEL), text
    )


def swap(match: "re.Match[str]", mapping: Dict[int, int]) -> str:
    number = int(match.group(2))
    if number not in mapping:
        return match.group(0)
    return "{}T{}{}".format(SENTINEL, mapping[number], SENTINEL)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
