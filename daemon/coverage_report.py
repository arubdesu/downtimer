#!/usr/bin/env managed_python3
"""Print coverage-gaps.md's measured sections as markdown, from the JSON the daemon already wrote.

Every number in those sections moves without anybody editing the document, and a stale count
reads exactly like a fresh one, so the failure is silent and has been corrected by hand more than
once. Generating them fixes the failure mode rather than the numbers: each block includes the
timestamp of the file it was measured from, so a stale block now says that it is stale.

Reads the support directory and nothing else. No check runs, nothing shells out to autopkg, and
no request leaves the machine - every input here is a file some earlier light already wrote.

Placement. tools/instrumentation_map.py is the precedent for "a script that prints markdown", but
this lives in daemon/ instead, because the input decides the home: instrumentation_map.py reads
repo source, which makes it a developer tool, while this reads machine state out of the support
directory - which is resolutions.py's and pin_reports.py's job description, and those live here.
So does the only path that can find that directory (dtconfig.SUPPORT_DIR), which was the argument
for making this a daemon flag in the first place; importing dtconfig gets it without the flag.
daemon/*.py is also what build.sh copies into the app bundle, so this ships beside the
`managed_python3 daemon/...` refresh commands coverage-gaps.md already prints. A
`--generate-coverage` flag on downtimer.py was the alternative and was rejected: the orchestrator
imports every check module, and every dependency they need, to run the one path that reads three
files. dtconfig.load_config() is deliberately not used either - it logs the preference layer it
applied to stdout, and stdout here is markdown somebody is about to paste.

    managed_python3 daemon/coverage_report.py --generate-coverage
    managed_python3 daemon/coverage_report.py --generate-coverage --section apps,git
    managed_python3 daemon/coverage_report.py --generate-coverage --support-dir <dir>
    managed_python3 daemon/coverage_report.py --where            # where the document lives
"""

import contextlib
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional, Set, Tuple

import child_usage
import dtcommon
import dtconfig
import recipe_index

SECTION_NEXT = "next"
SECTION_APPS = "apps"
SECTION_GIT = "git"
SECTION_INDEX = "index"
ALL_SECTIONS: Tuple[str, ...] = (SECTION_NEXT, SECTION_APPS, SECTION_GIT, SECTION_INDEX)
RESOLUTIONS_FILENAME = "resolutions.json"
# The four tiers, as decision 25 defines them. Named here rather than imported so this stays a
# reader of published artifacts with no dependency on the module that produced them.
TIER_HEADINGS = {
    1: "one command, no judgment needed",
    2: "one command, then read what it says",
    3: "a decision or a diff per item",
    4: "needs a decision nobody has made, or new code",
}
RECIPE_MAP_FILENAME = "autopkg-recipe-map.json"
GIT_RECORDS_FILENAME = "git-repos.json"
SEARCH_INDEX_FILENAME = "autopkg-search-index.json"
# Fatal exits, ascending in the order they can first be reached.
EXIT_BAD_ARGUMENTS = 1
EXIT_NO_SUPPORT_DIR = 2
EXIT_UNREADABLE_RESOLUTIONS = 3
EXIT_UNREADABLE_RECIPE_MAP = 4
EXIT_UNREADABLE_GIT_RECORDS = 5
EXIT_UNREADABLE_SEARCH_INDEX = 6
# (state, counts toward the in-scope denominator, meaning). The strings mirror
# checks_autopkg's state constants and are duplicated rather than imported, because that module
# pulls osquery, munki and autopkg dependencies in to supply its labels. In-scope is the honest
# denominator: an app the App Store, macOS, munki or Toolbox patches, one built in-house, a
# bundle with no executable of its own, or a browser's web-app shim was never autopkg's job, so
# counting it as uncovered reports a classification result as a coverage gap.
APP_STATES: Tuple[Tuple[str, bool, str], ...] = (
    ("ready", True, "`.install` override exists"),
    ("needs_override", True, "recipe in a repo you have"),
    ("needs_repo", True, "recipe exists, repo not added"),
    ("no_install_recipe", True, "recipes exist, no `.install`"),
    ("no_recipe", True, "nothing matched in the org"),
    ("mac_app_store", False, "MAS receipt — the apple light's job"),
    ("munki_managed", False, "already managed by munki"),
    ("toolbox_managed", False, "installed by JetBrains Toolbox, which updates it"),
    ("in_house", False, "in-house signature, no upstream"),
    ("updates_itself", False, "Downtimer itself, kept current by its own updater"),
    ("updates_off", False, "Downtimer itself, with its updater turned off"),
    ("apple_bundled", False, "Apple-signed, ships with the OS"),
    ("no_executable", False, "no executable of its own, nothing to patch"),
    ("browser_web_app", False, "a browser's web-app shim, which the browser keeps"),
    # In scope: the suite's recipe is autopkg's, and this app is patched with the suite.
    ("suite_component", True, "one part of a suite the org has recipes for"),
)
ACTIONABLE_STATES = ("needs_override", "needs_repo")
UNRECIPEABLE_STATES = ("no_install_recipe", "no_recipe")
# Ordered by how safely a human can act, which is resolutions.py's order; the two quiet classes
# last, because neither is a class of work: `clean` is the outcome, and `upstream_declined` is
# nothing local to report on a repo whose upstream the operator chose not to have asked.
GIT_CLASS_ORDER: Tuple[str, ...] = (
    "unpushed_commits",
    "unmeasured_topic_branch",
    "pushed_topic_branch",
    "behind_upstream",
    "fork_behind_project",
    "upstream_unknown",
    "autopkg_recipe_repo",
    "dirty_tree",
    "other",
    "upstream_declined",
    "clean",
)
GIT_CLASS_CLEAN = "clean"
GIT_CLASS_DECLINED = "upstream_declined"


# `docs/coverage-gaps.md` relative to the checkout, which is where it has always been and the
# only default that needs no configuration. `CoverageReportPath` moves it.
COVERAGE_DOC_DEFAULT = "docs/coverage-gaps.md"


def resolve_coverage_path(config: Dict[str, Any], repo_root: str) -> str:
    """Where coverage-gaps.md is, honoring `CoverageReportPath` through every settings layer.

    One resolver, because two would disagree: `docs_audit.py` checks the document's generated
    blocks are current and has to look in the same place the person regenerating them writes to.
    An absolute override wins; empty falls back to the checkout's own `docs/`.
    """
    configured = str(config.get("coverage_report_path", "") or "")
    if configured:
        return os.path.abspath(os.path.expanduser(configured))
    return os.path.join(repo_root, COVERAGE_DOC_DEFAULT)


def main(argv: List[str]) -> int:
    if "--where" in argv:
        # The path on stdout and nothing else, so a caller can use it directly. Settings
        # resolution logs as it goes and those lines go to stdout like every other progress
        # line, which made the first version of this print a path with two log lines glued to
        # it: `docs_audit.py` then looked for a file of that name, did not find one, and skipped
        # the staleness check entirely - passing by checking nothing.
        with contextlib.redirect_stdout(sys.stderr):
            config, _ = dtconfig.load_config(dtconfig.DEFAULT_CONFIG_PATH)
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        print(resolve_coverage_path(config, repo_root))
        return 0
    start = progress("coverage report: reading support directory")
    support_dir = flag_value(argv, "--support-dir") or dtconfig.SUPPORT_DIR
    support_dir = os.path.expanduser(support_dir)
    requested = flag_value(argv, "--section")
    sections = [name.strip() for name in requested.split(",")] if requested else list(ALL_SECTIONS)
    unknown = [name for name in sections if name not in ALL_SECTIONS]
    if unknown or not sections:
        progress("unknown --section {!r}; known: {}".format(unknown, ", ".join(ALL_SECTIONS)))
        return EXIT_BAD_ARGUMENTS
    if not os.path.isdir(support_dir):
        progress("no support directory at {}".format(support_dir))
        return EXIT_NO_SUPPORT_DIR

    # Every input is read, and every failure returned, before a single line prints. A block that
    # renders from half its inputs and pastes cleanly into the document is exactly the silent
    # staleness this replaces, so a missing file has to fail before it can be printed around.
    resolutions: Dict[str, Any] = {}
    if SECTION_NEXT in sections:
        resolutions, error = read_document(os.path.join(support_dir, RESOLUTIONS_FILENAME))
        if error:
            progress("FATAL " + error)
            return EXIT_UNREADABLE_RESOLUTIONS
    recipe_map: Dict[str, Any] = {}
    git_records: Dict[str, Any] = {}
    search_index: Dict[str, Any] = {}
    sentinel: Dict[str, Any] = {}
    if SECTION_APPS in sections:
        recipe_map, error = read_document(os.path.join(support_dir, RECIPE_MAP_FILENAME))
        if error:
            progress("FATAL " + error)
            return EXIT_UNREADABLE_RECIPE_MAP
    # The index section needs the git records too: the count of recipe repos autopkg can search
    # is a count of checkouts on disk, and only the git light writes those down.
    if SECTION_GIT in sections or SECTION_INDEX in sections:
        git_records, error = read_document(os.path.join(support_dir, GIT_RECORDS_FILENAME))
        if error:
            progress("FATAL " + error)
            return EXIT_UNREADABLE_GIT_RECORDS
    if SECTION_INDEX in sections:
        index_path = os.path.join(support_dir, SEARCH_INDEX_FILENAME)
        search_index, error = read_document(index_path)
        if error:
            progress("FATAL " + error)
            return EXIT_UNREADABLE_SEARCH_INDEX
        # Freshness comes from the sentinel recipe_index writes on a successful fetch, not from
        # the index file's mtime, which os.replace() and any restore re-stamp with today. Only
        # a sentinel that names the index on disk (`recipe_index.read_sentinel`): an old one
        # left beside a replaced index dated it by the fetch before.
        sentinel = recipe_index.read_sentinel(index_path) or {}
    # The record counts are the loop metric for everything below: each renderer walks one of
    # these three collections exactly once, so a surprising output size is visible here first.
    mark = progress(
        "coverage report: inputs read - {}, {}, {}".format(
            dtcommon.counted(len(recipe_map.get("entries", [])), "app entry", "app entries"),
            dtcommon.counted(len(git_records.get("repos", [])), "repo"),
            dtcommon.counted(len(search_index.get("shortnames", {})), "shortname key"),
        ),
        start,
    )

    renderers = {
        SECTION_NEXT: lambda: render_next(resolutions),
        SECTION_APPS: lambda: render_apps(recipe_map),
        SECTION_GIT: lambda: render_git(git_records),
        SECTION_INDEX: lambda: render_index(search_index, sentinel, git_records),
    }
    for position, section in enumerate(sections):
        if position:
            print("")
        print(wrap_generated(section, renderers[section]()))
        mark = progress("coverage report: rendered {}".format(section), mark)
    progress("coverage report: {} total".format(dtcommon.counted(len(sections), "section")), start)
    return 0


def progress(message: str, mark: Optional[float] = None) -> float:
    """Timestamped line to stderr - stdout is the markdown - and a fresh perf mark, so stages
    chain the way dtcommon.log_stage does without also writing into the payload."""
    now = time.perf_counter()
    elapsed = "" if mark is None else " ({:.1f}s)".format(now - mark)
    print("{} {}{}".format(dtcommon.utc_stamp(), message, elapsed), file=sys.stderr, flush=True)
    return now


def flag_value(argv: List[str], flag: str) -> str:
    """The argument after `flag`, or "" - a flag given with nothing after it reads as absent."""
    if flag not in argv:
        return ""
    position = argv.index(flag) + 1
    return argv[position] if position < len(argv) else ""


def read_document(path: str) -> Tuple[Dict[str, Any], Optional[str]]:
    """(payload, error). A missing or malformed input is the caller's fatal, never a warning."""
    try:
        with open(path) as handle:
            payload = json.load(handle)
    except (OSError, ValueError) as read_error:
        return {}, "{}: {}".format(path, read_error)
    if not isinstance(payload, dict):
        return {}, "{}: top level must be a JSON object".format(path)
    return payload, None


# Whether a light is failing for a finding is a different question from how much effort it takes,
# and it is the one somebody answers first. Tier orders work *within* an answer to it.
BLOCKING_HEADING = "Blocking — a light stays failing until these are done"
OPTIONAL_HEADING = "Optional — worth doing, and no light fails for them"


def render_next(resolutions: Dict[str, Any]) -> str:
    """The work, split by whether a light is blocked, then by tier inside each half.

    Hand-maintaining this list was the original sin of this document: the tiers were transcribed
    prose that drifted from what the daemon actually found, while `build_report` had already
    sorted the real thing cheapest-first. This renders that array instead, so the document and
    the menubar agree by construction rather than by somebody remembering.

    Tier alone was not enough to read it by. Effort says what a finding costs; `blocks_light`
    says whether anything is wrong until it is done, and a tier-1 optional tidy-up sat above a
    tier-3 finding blocking a light. The two questions are now nested in the order they get
    asked, which also makes the first heading a to-do list and the second a backlog.
    """
    rows = [item for item in resolutions.get("resolutions", []) if isinstance(item, dict)]
    if not rows:
        return "Nothing to do: no resolver found anything on the last run."
    blocking = [row for row in rows if row.get("blocks_light")]
    optional = [row for row in rows if not row.get("blocks_light")]
    lines = [
        "Measured from `resolutions.json`, written {}. {}: {} blocking a light, "
        "{} optional. Cheapest first inside each half.".format(
            resolutions.get("generated_utc", "at an unknown time"),
            dtcommon.counted(len(rows), "finding"),
            len(blocking),
            len(optional),
        )
    ]
    for heading, group in ((BLOCKING_HEADING, blocking), (OPTIONAL_HEADING, optional)):
        if not group:
            continue
        lines.append("")
        lines.append("### {}".format(heading))
        for tier in sorted(TIER_HEADINGS):
            in_tier = [row for row in group if int(row.get("tier", 0)) == tier]
            if not in_tier:
                continue
            lines.append("")
            lines.append("**Tier {} — {}**".format(tier, TIER_HEADINGS[tier]))
            lines.append("")
            for row in in_tier:
                count = row.get("count") or 0
                lines.append(
                    "- **{}**{} — light {}{}".format(
                        row.get("title", "(untitled)"),
                        " ({})".format(count) if count else "",
                        row.get("light", "?"),
                        ", `{}`".format(row["command"])
                        if row.get("command")
                        else ", no single command",
                    )
                )
    unknown = [row for row in rows if int(row.get("tier", 0)) not in TIER_HEADINGS]
    if unknown:
        # Surfaced rather than dropped: a row with a tier nobody recognizes would otherwise
        # vanish from the only list that claims to be complete.
        lines.append("")
        lines.append(
            "**Unrecognized tier** — {}: {}".format(
                dtcommon.counted(len(unknown), "row"),
                ", ".join(str(row.get("title", "?")) for row in unknown),
            )
        )
    return "\n".join(lines)


def render_apps(recipe_map: Dict[str, Any]) -> str:
    """The per-state table and the in-scope denominator, from autopkg-recipe-map.json."""
    entries = [item for item in recipe_map.get("entries", []) if isinstance(item, dict)]
    counts: Dict[str, int] = {}
    for entry in entries:
        state = str(entry.get("state", "unclassified"))
        counts[state] = counts.get(state, 0) + 1
    known = {state for state, _, _ in APP_STATES}
    # A state the classifier grows later must still appear, or the table would drop apps and
    # still add up to a plausible-looking total.
    extra = sorted(state for state in counts if state not in known)
    covered_elsewhere = sum(counts.get(state, 0) for state, scope, _ in APP_STATES if not scope)
    # Subtraction rather than a sum over the in-scope states, so an unrecognized state lands in
    # scope. That is the conservative direction: an app nobody has classified is autopkg's
    # problem until something proves otherwise.
    in_scope = len(entries) - covered_elsewhere
    ready = counts.get("ready", 0)
    actionable = sum(counts.get(state, 0) for state in ACTIONABLE_STATES)
    needs_authoring = sum(counts.get(state, 0) for state in UNRECIPEABLE_STATES)
    suite_parts = counts.get("suite_component", 0)
    # Named only when there is one, so the usual sentence reads as it always has.
    suite_clause = ""
    if suite_parts:
        suite_clause = "{} one part of a suite the org has recipes for, ".format(suite_parts)
    lines = [
        "Measured from `{}`, written {}. {} installed. {} are patched by somebody other "
        "than autopkg — the App Store, macOS itself, munki or JetBrains Toolbox — or are built "
        "in-house with no upstream to track, or have no executable of their own, so {} are in "
        "scope: {} ready, {} "
        "closable with one command, {}{} needing recipe authoring or upstream work.".format(
            RECIPE_MAP_FILENAME,
            written_stamp(recipe_map),
            dtcommon.counted(len(entries), "app"),
            covered_elsewhere,
            in_scope,
            ready,
            actionable,
            suite_clause,
            needs_authoring,
        ),
        "",
        "| State | Apps | Meaning |",
        "| --- | --- | --- |",
    ]
    for state, _, meaning in APP_STATES:
        lines.append("| `{}` | {} | {} |".format(state, counts.get(state, 0), meaning))
    for state in extra:
        lines.append(
            "| `{}` | {} | **unrecognized state** — counted in scope |".format(state, counts[state])
        )
    return "\n".join(lines)


def written_stamp(payload: Dict[str, Any]) -> str:
    """The producer's own timestamp, which is the whole point: a block that says when it was
    measured is one somebody can tell is stale."""
    return str(payload.get("generated_utc") or payload.get("fetched_utc") or "an unstamped file")


def render_git(git_records: Dict[str, Any]) -> str:
    """Repos inspected, where they live, and the remediation split, from git-repos.json."""
    repos = [item for item in git_records.get("repos", []) if isinstance(item, dict)]
    by_class: Dict[str, int] = {}
    by_parent: Dict[str, int] = {}
    recipe_checkouts = 0
    for repo in repos:
        remediation = str(repo.get("remediation_class", "other"))
        by_class[remediation] = by_class.get(remediation, 0) + 1
        parent = contract_home(os.path.dirname(str(repo.get("path", ""))))
        by_parent[parent] = by_parent.get(parent, 0) + 1
        if repo.get("is_recipe_repo"):
            recipe_checkouts += 1
    # Neither clean nor needing attention: in GitUpstreamSkipRepos with nothing local to report.
    declined = by_class.get(GIT_CLASS_DECLINED, 0)
    offenders = len(repos) - by_class.get(GIT_CLASS_CLEAN, 0) - declined
    lines = [
        "Measured from `{}`, written {}. {} inspected across {}; "
        "{} clean and {} needing attention{}. {} are AutoPkg recipe-repo checkouts, managed by "
        "`autopkg repo-update` rather than by hand.".format(
            GIT_RECORDS_FILENAME,
            written_stamp(git_records),
            dtcommon.counted(len(repos), "repo"),
            dtcommon.counted(len(by_parent), "parent directory", "parent directories"),
            by_class.get(GIT_CLASS_CLEAN, 0),
            offenders,
            "; {} more skipped by GitUpstreamSkipRepos, with nothing local to report".format(
                declined
            )
            if declined
            else "",
            recipe_checkouts,
        ),
        "",
        "| Parent directory | Repos |",
        "| --- | --- |",
    ]
    for parent in sorted(by_parent):
        lines.append("| `{}` | {} |".format(parent, by_parent[parent]))
    lines.extend(["", "| Remediation class | Repos |", "| --- | --- |"])
    # Ordered, not sorted by count: the order is how safely a human can act on each class, and a
    # class that found nothing still prints, because a zero there is a result.
    for remediation in GIT_CLASS_ORDER:
        lines.append("| `{}` | {} |".format(remediation, by_class.get(remediation, 0)))
    for remediation in sorted(set(by_class) - set(GIT_CLASS_ORDER)):
        lines.append(
            "| `{}` (**unrecognized class**) | {} |".format(remediation, by_class[remediation])
        )
    return "\n".join(lines)


def contract_home(path: str) -> str:
    """The inverse of expanduser, so a pasted block names `~` rather than one operator's home."""
    home = os.path.expanduser("~")
    return "~" + path[len(home) :] if path.startswith(home) else path


def render_index(
    search_index: Dict[str, Any], sentinel: Dict[str, Any], git_records: Dict[str, Any]
) -> str:
    """The size of the autopkg search index, and how much of it this Mac can already reach."""
    shortnames = search_index.get("shortnames", {})
    identifiers = search_index.get("identifiers", {})
    bases: Set[str] = set()
    recipe_types: Set[str] = set()
    malformed = 0
    for shortname in shortnames:
        if "." not in shortname:
            malformed += 1
            continue
        base, recipe_type = shortname.rsplit(".", 1)
        bases.add(recipe_index.normalize(base))
        recipe_types.add(recipe_type.lower())
    repos: Set[str] = set()
    for record in identifiers.values():
        if isinstance(record, dict):
            repos.add(str(record.get("repo", "")).split("/")[-1])
    recipe_repos = {name for name in repos if name.endswith("-recipes")}
    configured = sum(
        1
        for repo in git_records.get("repos", [])
        if isinstance(repo, dict) and repo.get("is_recipe_repo")
    )
    lines = [
        "Measured from `{}`, fetched {} from `{}`. Counted from the document itself rather than "
        "from the counts its sentinel recorded at fetch time, so a replaced file cannot report "
        "the size of the one before it.".format(
            SEARCH_INDEX_FILENAME,
            written_stamp(sentinel),
            str(sentinel.get("source") or recipe_index.INDEX_RAW_URL),
        ),
        "",
        "| Measure | Count |",
        "| --- | --- |",
        "| shortname keys (`Base.type`) | {:,} |".format(len(shortnames)),
        "| recipe identifiers | {:,} |".format(len(identifiers)),
        "| distinct recipe types | {:,} |".format(len(recipe_types)),
        "| normalized shortname bases | {:,} |".format(len(bases)),
        "| repos publishing recipes | {:,} |".format(len(repos)),
        "| ... of those, named `*-recipes` | {:,} |".format(len(recipe_repos)),
        "| recipe repos checked out on this Mac | {:,} |".format(configured),
    ]
    if malformed:
        lines.append("| shortname keys with no type | {:,} |".format(malformed))
    lines.extend(
        [
            "",
            "Shortname bases are what app matching searches: `Base.type` keys collapse to a "
            "normalized base, so the base count is far below the key count. The last row counts "
            "checkouts under `~/Library/AutoPkg/RecipeRepos` from `{}`, which is the existence "
            "test `configured_repos()` applies; a repo named in `RECIPE_SEARCH_DIRS` whose "
            "directory is absent is correctly not counted, and one on disk but named in neither "
            "preference would be counted here and not by autopkg.".format(GIT_RECORDS_FILENAME),
        ]
    )
    return "\n".join(lines)


def wrap_generated(section: str, body: str) -> str:
    """Fence the block, and open it with a callout that survives rendering.

    The HTML comments are for machines - they are what a future replace-in-place would match on -
    and markdown renderers drop them, which is the problem: in a rendered preview there was no
    sign at all that a block was generated, so it looked exactly like the hand-written prose it
    replaced. The blockquote is the human half. It absorbs the renderer's own provenance line
    rather than repeating it, so a block still states its source and timestamp exactly once.
    """
    command = "managed_python3 daemon/coverage_report.py --generate-coverage --section " + section
    provenance, _, remainder = body.partition("\n")
    callout = "> **Auto-generated, do not edit.** {}\n> Re-run: `{}`".format(provenance, command)
    # Blank line after the callout, or CommonMark's lazy continuation swallows the first line
    # of the body into the blockquote.
    return "<!-- generated: {} -->\n{}\n\n{}\n<!-- /generated -->".format(
        command, callout, remainder.lstrip("\n")
    )


if __name__ == "__main__":
    # Its children run in sessions of their own, so a stop meant for this process stops them too.
    child_usage.stop_children_on_signals()
    sys.exit(main(sys.argv[1:]))
