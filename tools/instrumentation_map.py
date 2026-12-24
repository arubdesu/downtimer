#!/usr/bin/env managed_python3
"""Print the daemon's logging and stage-timer coverage, as a table and a mermaid block.

Exists because the alternative is hand-transcribing counts that change every time a module
grows, which is how the coverage notes in docs/ went stale before. Run it and paste, or diff it
against what the docs claim.

    python3 tools/instrumentation_map.py            # markdown table
    python3 tools/instrumentation_map.py --mermaid   # mermaid flowchart
    python3 tools/instrumentation_map.py --write     # write both into docs/control-flow.md
"""

import glob
import os
import re
import sys
from typing import Dict, List, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN_GLOBS = ("daemon/*.py", "osquery-extensions/*.py")
# A stage timer is a log_stage call. Nothing else counts: time.time() appears throughout for age
# arithmetic (repo age, index age) and counting those as timers is what made the first audit of
# this wrong by a factor of four.
TIMER_PATTERN = re.compile(r"\blog_stage\(")
LOG_PATTERN = re.compile(r"\bdtcommon\.log\(|(?<![.\w])log\(")


def main(argv: List[str]) -> int:
    daemon_rows = collect(REPO_ROOT, "daemon/*.py")
    if "--mermaid" in argv:
        print(as_mermaid(daemon_rows))
        return 0
    if "--write" in argv:
        return write_into_control_flow(daemon_rows)
    print(as_table(daemon_rows))
    dark = [name for name, _, logs, timers in daemon_rows if not logs and not timers]
    if dark:
        print("\ndark daemon modules (no logging, no timers): " + ", ".join(dark))
    # Separate, because an extension is a process osqueryi launches over Thrift. It has no
    # access to the daemon's log file, so scoring it against dtcommon.log would mark it dark for
    # doing exactly what it is supposed to do.
    extension_rows = collect(REPO_ROOT, "osquery-extensions/*.py")
    print("\nosquery extensions (separate processes; the daemon's log is not theirs to write):")
    print(as_table(extension_rows))
    return 0


def collect(root: str, pattern: str = "") -> List[Tuple[str, int, int, int]]:
    """(module, lines, log calls, stage timers), heaviest module first."""
    rows: List[Tuple[str, int, int, int]] = []
    wanted = [pattern] if pattern else list(SCAN_GLOBS)
    for glob_pattern in wanted:
        for path in sorted(glob.glob(os.path.join(root, glob_pattern))):
            with open(path) as handle:
                body = handle.read()
            name = os.path.basename(path)
            # Docstrings first: log_stage's own docstring shows an example call, and counting
            # that as instrumentation credited dtcommon with a timer it does not have.
            source = re.sub(r'"""[\s\S]*?"""', "", body)
            # Definitions of log/log_stage are not calls to them.
            source = re.sub(r"^def (log|log_stage|stage_mark)\(.*$", "", source, flags=re.M)
            rows.append(
                (
                    name,
                    body.count("\n"),
                    len(LOG_PATTERN.findall(source)),
                    len(TIMER_PATTERN.findall(source)),
                )
            )
    rows.sort(key=lambda row: -row[1])
    return rows


def as_table(rows: List[Tuple[str, int, int, int]]) -> str:
    lines = ["| Module | Lines | Log calls | Stage timers |", "| --- | --- | --- | --- |"]
    for name, count, logs, timers in rows:
        timer_cell = str(timers) if timers else "**0**"
        lines.append("| `{}` | {} | {} | {} |".format(name, count, logs, timer_cell))
    return "\n".join(lines)


def as_mermaid(rows: List[Tuple[str, int, int, int]]) -> str:
    """Modules grouped by what they report, so the dark ones are visible as a cluster."""
    groups: Dict[str, List[str]] = {"timed": [], "logged": [], "dark": []}
    for name, _, logs, timers in rows:
        key = "timed" if timers else ("logged" if logs else "dark")
        groups[key].append(name)
    lines = ["flowchart LR"]
    titles = {
        "timed": "stage-timed · durations in the log",
        "logged": "logs only · no durations",
        "dark": "dark · neither",
    }
    for group, members in groups.items():
        lines.append('  subgraph {}["{}"]'.format(group, titles[group]))
        for index, name in enumerate(members):
            lines.append('    {}{}["{}"]'.format(group, index, name))
        lines.append("  end")
    lines.append("  classDef timed stroke:#1baf7a,stroke-width:2px,stroke-dasharray:2 2")
    lines.append("  classDef dark stroke:#d03b3b,stroke-width:2px")
    if groups["timed"]:
        lines.append(
            "  class "
            + ",".join("timed{}".format(index) for index in range(len(groups["timed"])))
            + " timed"
        )
    if groups["dark"]:
        lines.append(
            "  class "
            + ",".join("dark{}".format(index) for index in range(len(groups["dark"])))
            + " dark"
        )
    return "\n".join(lines)


def write_into_control_flow(
    daemon_rows: List[Tuple[str, int, int, int]], document: str = ""
) -> int:
    """Splice both renderings into docs/control-flow.md. Prints what moved, or that nothing did.

    The same inventory is drawn twice in that document - a flowchart and a table - and pasting
    them by hand is how one came to describe a tree the other did not. `docs_audit` checks
    both; this is the half that fixes them, so the audit's complaint is one command rather than
    a hunt for which block is where.
    """
    # Parameterized so a test can point it at a copy: a test that exercises this against the
    # real document would rewrite a tracked file as a side effect of running the suite.
    document = document or os.path.join(REPO_ROOT, "docs", "control-flow.md")
    with open(document) as handle:
        text = handle.read()
    original = text

    diagram = as_mermaid(daemon_rows)
    start = text.index("```mermaid\nflowchart LR\n  subgraph timed[")
    end = text.index("```", start + len("```mermaid")) + 3
    text = text[:start] + "```mermaid\n" + diagram + "\n```" + text[end:]

    # Both tables, back to back and without the prose the command prints between them: the
    # document merges the daemon and the extensions into one table on purpose, and says why
    # underneath it.
    rows = [line for line in as_table(daemon_rows).splitlines() if line.startswith("|")]
    rows += [
        line
        for line in as_table(collect(REPO_ROOT, "osquery-extensions/*.py")).splitlines()
        if line.startswith("| `")
    ]
    lines = text.splitlines()
    first = next(index for index, line in enumerate(lines) if line.startswith("| Module | Lines"))
    # The *contiguous* table, ended by the first line that is not part of one. Taking the last
    # `| \`` line in the document instead swallowed everything between this table and the
    # on-disk artifacts table at the bottom of the file - the palette, the whole timing
    # addendum - because those are tables too. A generator that rewrites a document has to
    # bound itself by structure rather than by the furthest thing that looks similar.
    last = first
    while last + 1 < len(lines) and lines[last + 1].startswith("|"):
        last += 1
    lines[first : last + 1] = rows
    text = "\n".join(lines) + "\n"

    if text == original:
        print("{} already matches this tree".format(os.path.basename(document)))
        return 0
    with open(document, "w") as handle:
        handle.write(text)
    print("rewrote the instrumentation diagram and table in {}".format(document))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
