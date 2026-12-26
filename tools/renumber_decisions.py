#!/usr/bin/env managed_python3
"""Renumber `docs/decisions.md` into reading order and rewrite every citation of it.

Decision numbers are positions, not names (see that file's preamble), so reordering entries
invalidates every `decision N` written elsewhere — the README, control-flow.md, EFFICIENCY.md,
the daemon and the Swift app all cite them. Doing that by hand is how a citation quietly comes
to point at the wrong entry, which is worse than no citation at all.

Reorder the `## N. Title` blocks however you like, then:

    python3 tools/renumber_decisions.py --check    # report drift, write nothing
    python3 tools/renumber_decisions.py            # renumber and rewrite citations

A link to a decision's heading, `[N](decisions.md#N-slug)` from another file or `(#N-slug)` inside
`decisions.md`, carries the number twice, once in its text and once in GitHub's anchor, and a
renumbering that misses it leaves a link that opens the top of the page. Each such link is
matched to its heading by the slug's title words, so `--check` fails on a link whose number is
not that heading's, and a run repairs it, the link text's `[N]` included. A link whose slug names
no heading is never guessed at: `--check` and a run both list it and exit 1, and it is fixed by
hand.
"""

import argparse
import pathlib
import re
import sys
from typing import Dict, List, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DECISIONS = REPO_ROOT / "docs" / "decisions.md"
# Everything that cites a decision by number. A file listed here and containing none is fine.
# `tests/*.py` is here because a test that cites a decision is exactly the place a wrong
# number survives longest: it still passes, and its message tells the next reader to go and
# read the wrong entry. `test_git_and_pins.py` sat two renumberings out that way.
CITING_GLOBS = (
    "README.md",
    "docs/*.md",
    "daemon/*.py",
    "sidecar/*.py",
    "tests/*.py",
    "tools/*.py",
    "app/Sources/Downtimer/*.swift",
    "AGENTS.md",
    "CONTRIBUTING.md",
    "docs/help/*.md",
)
HEADING = re.compile(r"(?m)^## (\d+)\. ")
CITATION = re.compile(r"\b([Dd]ecisions?|ADR) (\d+)\b")
# A link to a decision's heading: an optional `[N]` text, then the anchor in another file's link
# to decisions.md, or in a bare `#` link inside decisions.md (repair_anchors tells them apart).
ANCHOR = re.compile(
    r"(?:\[(?P<text>\d+)\])?"
    r"\((?P<file>[^()#\s]*decisions\.md)?#(?P<number>\d+)-(?P<slug>[\w-]+)\)"
)
TITLED = re.compile(r"(?m)^## (\d+)\. (.+)$")
# Two-phase marker so a 1->9 rewrite cannot then be caught by the 9->N rule.
SENTINEL = "\x00"


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report drift, write nothing")
    arguments = parser.parse_args(argv)

    text = DECISIONS.read_text()
    mapping, out_of_order = read_mapping(text)
    if not mapping:
        print("no numbered decisions found in {}".format(DECISIONS))
        return 1
    if not out_of_order:
        broken = broken_anchors()
        if not broken:
            print(
                "decision numbering is sequential; {} citations checked".format(count_citations())
            )
            return 0
        if arguments.check:
            for problem in broken:
                print("  " + problem)
            print(
                "{} link(s) to a decision name the wrong number or no heading".format(len(broken))
            )
            return 1
        return repair_and_report(broken)
    if arguments.check:
        print(
            "decisions are out of reading order: {} would be renumbered".format(len(out_of_order))
        )
        for old, new in sorted(out_of_order.items()):
            print("  {:>2} -> {:>2}".format(old, new))
        return 1
    rewritten = apply_mapping(mapping)
    print("renumbered {} decision(s) across {} file(s)".format(len(out_of_order), rewritten))
    broken = broken_anchors()
    return repair_and_report(broken) if broken else 0


def repair_and_report(broken: List[str]) -> int:
    """Repairs every link it can; 1 when a link whose slug names no heading is left."""
    rewritten = repair_all()
    unresolved = broken_anchors()
    print(
        "repaired {} link(s) to a decision in {} file(s)".format(
            len(broken) - len(unresolved), rewritten
        )
    )
    if not unresolved:
        return 0
    for problem in unresolved:
        print("  " + problem)
    print("{} link(s) name no decision heading; fix them by hand".format(len(unresolved)))
    return 1


def heading_numbers(text: str) -> Dict[str, int]:
    """Each heading's slug without its number, as GitHub makes it, to the heading's number."""
    return {slug(title): int(number) for number, title in TITLED.findall(text)}


def slug(title: str) -> str:
    """GitHub's anchor for a heading: lowercase, anything but letters, digits, spaces, `-` and
    `_` dropped, then each space a `-`."""
    kept = re.sub(r"[^\w\- ]", "", title.lower())
    return kept.replace(" ", "-")


def repair_anchors(text: str, numbers: Dict[str, int], own: bool) -> Tuple[str, List[str]]:
    """(text with every decision link's number set to its heading's, what was wrong).

    `own` is True for decisions.md, whose links have no file. A link whose slug names no heading
    is reported and left alone, since guessing which heading it meant is how a wrong link becomes
    a plausible one."""
    problems: List[str] = []

    def fix(match: "re.Match[str]") -> str:
        if (match.group("file") is None) != own:
            return match.group(0)
        old = int(match.group("number"))
        new = numbers.get(match.group("slug"))
        text_number = match.group("text")
        if new is None:
            problems.append("#{}-{} names no decision heading".format(old, match.group("slug")))
            return match.group(0)
        if old == new and (text_number is None or int(text_number) == new):
            return match.group(0)
        problems.append("#{}-{} is decision {}".format(old, match.group("slug")[:48], new))
        label = "" if text_number is None else "[{}]".format(new)
        return "{}({}#{}-{})".format(label, match.group("file") or "", new, match.group("slug"))

    return ANCHOR.sub(fix, text), problems


def broken_anchors() -> List[str]:
    numbers = heading_numbers(DECISIONS.read_text())
    found: List[str] = []
    for path in citing_files():
        _, problems = repair_anchors(path.read_text(), numbers, path == DECISIONS)
        relative = path.relative_to(REPO_ROOT)
        found.extend("{}: {}".format(relative, problem) for problem in problems)
    return found


def repair_all() -> int:
    """Rewrites every file whose decision links name the wrong number; returns how many."""
    numbers = heading_numbers(DECISIONS.read_text())
    rewritten = 0
    for path in citing_files():
        before = path.read_text()
        after, _ = repair_anchors(before, numbers, path == DECISIONS)
        if after != before:
            path.write_text(after)
            rewritten += 1
    return rewritten


def read_mapping(text: str) -> Tuple[Dict[int, int], Dict[int, int]]:
    """(old -> new for citation rewriting, old -> new for only those that move).

    A number appearing on two headings cannot be remapped, because a `decision N` written
    elsewhere could mean either one. Such numbers are left out of the citation map and reported;
    the headings themselves are still renumbered positionally, which is what removes the
    duplicate. Keying this by old number without that guard silently collapses the pair and
    produces two headings with the same new number.
    """
    present = [int(number) for number in HEADING.findall(text)]
    seen: Dict[int, int] = {}
    duplicated = {number for number in present if present.count(number) > 1}
    for new, old in enumerate(present, start=1):
        if old not in duplicated:
            seen[old] = new
    moved = {old: new for old, new in seen.items() if old != new}
    if duplicated:
        for number in sorted(duplicated):
            print(
                "  citations to decision {} cannot be remapped: it names two headings".format(
                    number
                )
            )
            for path, line_number, line in citations_of(number):
                # Named, because "cannot be remapped" on its own is a warning somebody reads as
                # nothing to do. Every one of these has to be repointed by hand before the next
                # run, or the next renumbering moves it again from the wrong starting number.
                print("      {}:{}: {}".format(path, line_number, line.strip()[:96]))
        # Force a rewrite pass even when nothing else moved, so the duplicate is resolved.
        moved = moved or {number: number for number in sorted(duplicated)}
    return seen, moved


def citations_of(number: int) -> List[Tuple[str, int, str]]:
    """(path, line, text) for every citation of one decision, so a warning can name them."""
    wanted = re.compile(r"\b([Dd]ecisions?|ADR) {}\b".format(number))
    found: List[Tuple[str, int, str]] = []
    for path in citing_files():
        for line_number, line in enumerate(path.read_text().splitlines(), 1):
            if wanted.search(line):
                found.append((str(path.relative_to(REPO_ROOT)), line_number, line))
    return found


def citing_files() -> List[pathlib.Path]:
    found: List[pathlib.Path] = []
    for pattern in CITING_GLOBS:
        found.extend(sorted(REPO_ROOT.glob(pattern)))
    return found


def count_citations() -> int:
    return sum(len(CITATION.findall(path.read_text())) for path in citing_files())


def apply_mapping(mapping: Dict[int, int]) -> int:
    """Rewrite headings and citations. Returns how many files changed.

    A citation naming a number with no decision behind it is left alone rather than guessed at,
    because silently repointing a typo is how a wrong reference becomes a plausible one.
    """
    rewritten = 0
    for path in citing_files():
        before = path.read_text()
        after = before
        if path == DECISIONS:
            after = renumber_headings(after)
        after = CITATION.sub(lambda match: swap(match, mapping), after)
        after = after.replace(SENTINEL, "")
        if after != before:
            path.write_text(after)
            rewritten += 1
    return rewritten


def renumber_headings(text: str) -> str:
    """Number headings by their position in the file, which is the only definition that cannot
    disagree with itself. Positional rather than looked up per old number, so a duplicated old
    number resolves instead of propagating."""
    position = iter(range(1, len(HEADING.findall(text)) + 1))
    return HEADING.sub(lambda match: "## {}{}{}. ".format(SENTINEL, next(position), SENTINEL), text)


def swap(match: "re.Match[str]", mapping: Dict[int, int]) -> str:
    number = int(match.group(2))
    if number not in mapping:
        return match.group(0)
    return "{} {}{}{}".format(match.group(1), SENTINEL, mapping[number], SENTINEL)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
