#!/usr/bin/env managed_python3
"""Turn docs/resolution-ranking.md into the JSON the Side Quests window weights its wheel from.

The operator edits the Markdown; build.sh runs this and copies the output into the bundle's
Resources, so a table the parser cannot read fails the build instead of shipping a wheel that
weights nothing. Three parts are read, each found by its heading or header row, never by position:

- the table whose header names `Category`, `Expert`, `Effort` and `Impact`;
- the backticked bullets under the heading that contains "command contains" (expert words);
- the checkbox bullets under the heading that contains "wheel sorts" (the sort rules, in order).

A rule is recognized by what it talks about, so the operator can reword it, reorder it, untick it
or flip "lower" and "higher": "failing light" is the blocking rule, "effort" and "impact" sort by
that column in the direction whichever of "lower" or "higher" comes first names, "most findings"
prefers the thing that closes the most findings in one visit, and "Expert is off" keeps expert
things off the wheel while Expert is off. A rule naming none of those fails the build.

    python3 tools/resolution_ranking.py docs/resolution-ranking.md resolution-ranking.json

Standard library only, because build.sh runs it under managed_python3 with no venv.
"""

import argparse
import json
import re
import sys
from typing import Dict, List, Optional, Union

RANKING_SCHEMA = 1
REQUIRED_COLUMNS = ("Category", "Expert", "Effort", "Impact")
EXPERT_WORDS_HEADING = "command contains"
RULES_HEADING = "wheel sorts"
CHECKBOX = re.compile(r"^- \[([ xX])\] (.+)$")
BACKTICKED_BULLET = re.compile(r"^- `([^`]+)`")
Rule = Dict[str, Union[str, bool]]


class RankingError(Exception):
    """The document does not say something the wheel needs; the message names what."""


def main(argv: List[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("markdown", help="the ranking document, docs/resolution-ranking.md")
    parser.add_argument("output", help="where to write the JSON")
    arguments = parser.parse_args(argv)
    with open(arguments.markdown) as handle:
        markdown = handle.read()
    try:
        ranking = parse(markdown)
    except RankingError as error:
        print("resolution_ranking: {}: {}".format(arguments.markdown, error), file=sys.stderr)
        return 1
    with open(arguments.output, "w") as handle:
        handle.write(render(ranking))
    return 0


def render(ranking: Dict[str, object]) -> str:
    return json.dumps(ranking, indent=1, sort_keys=True) + "\n"


def parse(markdown: str) -> Dict[str, object]:
    lines = markdown.splitlines()
    return {
        "schema": RANKING_SCHEMA,
        "categories": category_rows(lines),
        "expert_words": section_bullets(lines, EXPERT_WORDS_HEADING),
        "rules": sort_rules(lines),
    }


def cells(line: str) -> List[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def category_rows(lines: List[str]) -> Dict[str, Dict[str, object]]:
    header: Optional[List[str]] = None
    rows: Dict[str, Dict[str, object]] = {}
    for line in lines:
        if not line.strip().startswith("|"):
            if rows:
                break
            header = None
            continue
        row = cells(line)
        if header is None:
            if all(column in row for column in REQUIRED_COLUMNS):
                header = row
            continue
        # The `| --- |` separator under the header.
        if all(set(cell) <= set("-: ") for cell in row):
            continue
        if len(row) != len(header):
            raise RankingError(
                "a table row has {} cells, not {}: {}".format(len(row), len(header), line.strip())
            )
        named = dict(zip(header, row))
        key = named["Category"].strip("`")
        if key in rows:
            raise RankingError("{} is in the table twice".format(key))
        rows[key] = {
            "expert": checkbox(named["Expert"], key),
            "effort": score(named["Effort"], key, "Effort"),
            "impact": score(named["Impact"], key, "Impact"),
        }
    if not rows:
        raise RankingError("no table names the columns " + ", ".join(REQUIRED_COLUMNS))
    return rows


def checkbox(cell: str, key: str) -> bool:
    if cell.lower() == "[x]":
        return True
    if cell == "[ ]":
        return False
    raise RankingError("{}'s Expert cell is {!r}, not [x] or [ ]".format(key, cell))


def score(cell: str, key: str, column: str) -> int:
    if cell not in ("1", "2", "3"):
        raise RankingError("{}'s {} is {!r}, not 1, 2 or 3".format(key, column, cell))
    return int(cell)


def section(lines: List[str], heading_contains: str) -> List[str]:
    """The lines under the first heading containing `heading_contains`, up to the next heading."""
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if line.startswith("#") and heading_contains in line
        ),
        None,
    )
    if start is None:
        raise RankingError("no heading contains {!r}".format(heading_contains))
    body: List[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("#"):
            break
        body.append(line.strip())
    return body


def section_bullets(lines: List[str], heading_contains: str) -> List[str]:
    # Each bullet's backticked word, in document order.
    words = [
        found.group(1)
        for found in map(BACKTICKED_BULLET.match, section(lines, heading_contains))
        if found
    ]
    if not words:
        raise RankingError("no backticked bullets under {!r}".format(heading_contains))
    return words


def sort_rules(lines: List[str]) -> List[Rule]:
    rules: List[Rule] = []
    for line in section(lines, RULES_HEADING):
        found = CHECKBOX.match(line)
        if found:
            rules.append(rule(found.group(2), ticked=found.group(1) != " "))
    if not rules:
        raise RankingError("no checkbox rules under {!r}".format(RULES_HEADING))
    return rules


def rule(text: str, ticked: bool) -> Rule:
    lowered = text.lower()
    parsed: Rule = {"text": text, "ticked": ticked}
    if "failing light" in lowered:
        parsed["key"] = "blocking"
    elif "expert is off" in lowered:
        parsed["key"] = "expert-off"
    elif "most findings" in lowered:
        parsed["key"] = "findings"
    elif "effort" in lowered or "impact" in lowered:
        parsed["key"] = "effort" if "effort" in lowered else "impact"
        lower, higher = lowered.find("lower"), lowered.find("higher")
        if lower < 0 and higher < 0:
            raise RankingError("rule {!r} says neither lower nor higher first".format(text))
        ascending = higher < 0 or (0 <= lower < higher)
        parsed["order"] = "ascending" if ascending else "descending"
    else:
        raise RankingError("rule {!r} names nothing the wheel can sort by".format(text))
    return parsed


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
