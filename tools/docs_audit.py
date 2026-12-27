#!/usr/bin/env managed_python3
"""Check the docs against live state, so "are the docs current" has an answer rather than a guess.

Thirteen things, the first ten because each has gone wrong at least once:

1. every preference key in dtconfig reaches docs/configuration.md's table
2. every artifact the daemon writes is mentioned somewhere in the docs
3. the generated instrumentation table has not drifted from source
4. decision numbers are still in reading order, so citations of them are not stale
5. every source module and document, the Help book's pages included, is named in
   docs/layout.md's block
6. every `todo TN` reference names a todo that exists
7. every `decision N` reference names a decision that exists
8. the team ID the package is signed with is the one a PPPC profile grants to
9. every CodeRequirement in the PPPC profile compiles, asked of `csreq`
10. every generated block in the coverage document matches what its command produces *now*
11. the list of the code's expert rules in docs/resolution-ranking.md matches the Swift and table
12. the String Catalog's entries for the daemon's text keys match `daemon/text_keys.py`
13. every document in docs/ is named in the README's Documentation section

Twelve of those are questions about the repository and fail the audit. The tenth is not: the
coverage document is measured from one machine and is not in version control, so its blocks go
stale when a scheduled run publishes new evidence and nothing in the tree has changed. It is
reported as advisory, because a gate that a LaunchAgent can turn red teaches whoever runs it
that red means nothing.

Generated blocks are compared **without** their provenance line. That line names the source
artifact's timestamp, which a scheduled run rewrites every pass - so comparing it reports a
block as stale minutes after it was generated while the substance is identical, which trains
whoever runs this to ignore it.
"""

import glob
import os
import pathlib
import plistlib
import re
import subprocess
import sys
from typing import List

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANAGED_PYTHON = "/usr/local/bin/managed_python3"
GENERATED = re.compile(r"<!-- generated: .*--section (\w+) -->")
TABLE_ROW = re.compile(r"(?m)^\| `[\w.]+` \| \d+ \| \d+ \| (?:\*\*)?\d+(?:\*\*)? \|$")
# Asked because a requirement that does not compile grants nothing while installing cleanly.
CSREQ = "/usr/bin/csreq"
PROVENANCE = "> **Auto-generated"
# The preference table and the map of the repo, each moved out of the README into its own page.
CONFIGURATION_DOCUMENT = os.path.join("docs", "configuration.md")
LAYOUT_DOCUMENT = os.path.join("docs", "layout.md")


def main(argv: List[str]) -> int:
    del argv
    sys.path.insert(0, os.path.join(REPO_ROOT, "daemon"))
    problems: List[str] = []
    problems += undocumented_preferences()
    problems += undocumented_artifacts()
    problems += drifted_instrumentation_table()
    problems += dangling_references()
    problems += unsequenced_decisions()
    problems += unsequenced_todos()
    problems += stale_expert_rules()
    problems += stale_text_keys()
    problems += unlisted_source_files()
    problems += unindexed_documents()
    problems += mismatched_package_version()
    problems += mismatched_signing_team()
    problems += uncompilable_code_requirements()
    # The coverage document is one machine's measurement and is not in version control, so a
    # scheduled run can turn this red against an unchanged tree. Reported, never fatal: the
    # exit code is the repository's answer and nothing ambient may set it.
    advisory = stale_generated_blocks()
    for item in problems:
        print("PROBLEM: " + item)
    for item in advisory:
        print("ADVISORY: " + item)
    print("{} problem(s)".format(len(problems)) if problems else "docs are current")
    if advisory:
        print(
            "{} advisory note(s); regenerate with the command each block names".format(
                len(advisory)
            )
        )
    return 1 if problems else 0


def docs_text() -> str:
    paths = [os.path.join(REPO_ROOT, "README.md")] + sorted(
        glob.glob(os.path.join(REPO_ROOT, "docs", "*.md"))
    )
    return " ".join(pathlib.Path(path).read_text() for path in paths)


def undocumented_preferences() -> List[str]:
    import dtconfig

    table = pathlib.Path(os.path.join(REPO_ROOT, CONFIGURATION_DOCUMENT)).read_text()
    documented = set(re.findall(r"\| `(\w+)`\s+\|", table))
    return [
        "preference key not in the {} table: ".format(CONFIGURATION_DOCUMENT) + key
        for key in sorted(dtconfig.PREFERENCE_KEY_MAP)
        if key not in documented
    ]


def undocumented_artifacts() -> List[str]:
    import dtconfig

    support = os.path.dirname(os.path.expanduser(str(dtconfig.FALLBACK_DEFAULTS["status_path"])))
    if not os.path.isdir(support):
        return []
    text = docs_text()
    # A per-light file is documented once as a pattern, and `progress-<light>.json` exists only
    # while that light runs, so an exact-name check failed the contract whenever a scheduled
    # light happened to be mid-run during the audit.
    documented_patterns = [
        re.compile("^" + re.escape(pattern).replace(re.escape("<light>"), "[a-z]+") + "$")
        for pattern in re.findall(r"[\w.-]*<light>[\w.-]*", text)
    ]
    return [
        "artifact mentioned nowhere: " + name
        for name in sorted(os.listdir(support))
        if not name.endswith((".lock", ".meta.json"))
        and name not in text
        and not any(pattern.match(name) for pattern in documented_patterns)
    ]


def substance(block: str) -> str:
    """A block minus its provenance line. See the module docstring on why."""
    return "\n".join(line for line in block.split("\n") if not line.startswith(PROVENANCE))


def coverage_document() -> pathlib.Path:
    """Where coverage-gaps.md is, asked of the daemon rather than assumed.

    `CoverageReportPath` can move the one machine-specific document out of the tree, and a check
    that kept looking in `docs/` would then pass by checking nothing.
    """
    default = pathlib.Path(os.path.join(REPO_ROOT, "docs", "coverage-gaps.md"))
    if not os.path.exists(MANAGED_PYTHON):
        return default
    result = subprocess.run(
        [MANAGED_PYTHON, "daemon/coverage_report.py", "--where"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    resolved = result.stdout.strip()
    return pathlib.Path(resolved) if result.returncode == 0 and resolved else default


def mismatched_signing_team() -> List[str]:
    """The team the package is signed with, against the team a PPPC profile grants access to.

    Both are written by hand in two files, and a disagreement is silent twice over: the profile
    installs, reports success, and grants nothing, because TCC matches the requirement against
    the signature rather than the bundle identifier. Nothing in a light would notice - the
    prompts simply keep appearing on a machine that was supposed to be pre-approved.
    """
    build_info = os.path.join(REPO_ROOT, "packaging", "build-info.plist")
    deployment = os.path.join(REPO_ROOT, "docs", "deployment.md")
    if not os.path.exists(build_info) or not os.path.exists(deployment):
        return []
    with open(build_info, "rb") as handle:
        identity = str(plistlib.load(handle).get("signing_info", {}).get("identity", ""))
    signing = re.search(r"\(([A-Z0-9]{10})\)", identity)
    if not signing:
        # Ad-hoc or unset is a legitimate state: there is no team to disagree with.
        return []
    granted = set(
        # Quotes optional in the pattern, mandatory in practice: a team ID beginning with a
        # digit must be quoted to parse at all, which uncompilable_code_requirements() gates.
        re.findall(r'subject\.OU\]\s*=\s*"?([A-Z0-9]{10})"?', pathlib.Path(deployment).read_text())
    )
    if not granted:
        return ["docs/deployment.md names no team in any CodeRequirement"]
    wrong = sorted(team for team in granted if team != signing.group(1))
    return [
        "the package is signed by team {} but a CodeRequirement grants {}".format(
            signing.group(1), team
        )
        for team in wrong
    ]


def uncompilable_code_requirements() -> List[str]:
    """Every CodeRequirement in the PPPC profile, handed to the parser that will evaluate it.

    `mismatched_signing_team` compares the ten characters and cannot see that the string around
    them does not parse. All four requirements shipped with an unquoted `4H5SXJ6NRT`, and the
    grammar reads a leading digit as the start of a number: `csreq` rejects it outright with
    "unexpected token: =". The failure is silent in the worst way - the profile installs,
    reports success and grants nothing, so the only symptom is prompts that keep appearing on a
    machine that was meant to be pre-approved. Decision 66 records the same trap for osquery.

    Asked of `csreq` rather than pattern-matched, for the reason this repository keeps
    rediscovering: a requirement is judged by the OS, so the OS is what should be asked.
    """
    deployment = pathlib.Path(os.path.join(REPO_ROOT, "docs", "deployment.md"))
    if not deployment.exists():
        return []
    requirements = re.findall(
        r"<key>CodeRequirement</key>\s*<string>(.*?)</string>", deployment.read_text(), re.S
    )
    if not requirements:
        return []
    if not os.path.exists(CSREQ):
        # A missing tool is a failed gate, not a skipped one: silence here would read as four
        # requirements that compile.
        return ["{} is absent, so no CodeRequirement could be checked".format(CSREQ)]
    problems: List[str] = []
    for requirement in sorted(set(requirements)):
        compiled = subprocess.run(
            [CSREQ, "-r-", "-b", "/dev/null"],
            input=requirement,
            capture_output=True,
            text=True,
            check=False,
        )
        if compiled.returncode != 0:
            reason = " ".join(compiled.stderr.split())
            problems.append(
                "a CodeRequirement in docs/deployment.md does not compile: {}".format(reason)
            )
    return problems


def stale_generated_blocks() -> List[str]:
    path = coverage_document()
    if not path.exists() or not os.path.exists(MANAGED_PYTHON):
        return []
    text = path.read_text()
    problems: List[str] = []
    for section in GENERATED.findall(text):
        result = subprocess.run(
            [
                MANAGED_PYTHON,
                "daemon/coverage_report.py",
                "--generate-coverage",
                "--section",
                section,
            ],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
        )
        pattern = re.compile(
            r"<!-- generated: [^\n]*--section "
            + re.escape(section)
            + r" -->.*?<!-- /generated -->",
            re.S,
        )
        found = pattern.search(text)
        if not found:
            problems.append("generated block missing: " + section)
        elif substance(found.group(0).strip()) != substance(result.stdout.strip()):
            problems.append("generated block stale: " + section)
    return problems


def mismatched_package_version() -> List[str]:
    """The package version and the bundle's marketing version have to agree.

    They are set in two files by hand, and the failure is silent in the worst way: the Installer
    decides whether a package is an upgrade by comparing versions against the receipt for its
    identifier, so a package claiming 0.1.1 while containing a 0.1.2 bundle either refuses to
    install over itself or installs and reports the wrong thing to every tool that asks.
    """
    build_script = pathlib.Path(os.path.join(REPO_ROOT, "build.sh"))
    build_info = pathlib.Path(os.path.join(REPO_ROOT, "packaging", "build-info.plist"))
    if not build_script.exists() or not build_info.exists():
        return []
    app_match = re.search(r'(?m)^APP_VERSION="([^"]+)"', build_script.read_text())
    # Matched positionally off the <key>, so a version string elsewhere in the file cannot win.
    pkg_match = re.search(r"<key>version</key>\s*<string>([^<]+)</string>", build_info.read_text())
    if not app_match or not pkg_match:
        return ["could not read a version from build.sh or packaging/build-info.plist"]
    if app_match.group(1) != pkg_match.group(1):
        return [
            "package version {} does not match APP_VERSION {}".format(
                pkg_match.group(1), app_match.group(1)
            )
        ]
    return []


def unlisted_source_files() -> List[str]:
    """docs/layout.md's block reads as the map of the repo, so a module missing from it is a
    module a newcomer never learns exists."""
    with open(os.path.join(REPO_ROOT, LAYOUT_DOCUMENT)) as handle:
        text = handle.read()
    found = re.search(r"```text\n(.*?)```", text, re.S)
    if not found:
        return ["the {} block is missing".format(LAYOUT_DOCUMENT)]
    block = found.group(1)
    unlisted = []
    # The root's own documents and the Help book's pages are documents a newcomer has to find too.
    for pattern in (
        "*.md",
        "daemon/*.py",
        "sidecar/*.py",
        "tools/*.py",
        "docs/*.md",
        "docs/help/*.md",
        "app/Sources/Downtimer/*.swift",
    ):
        for path in sorted(glob.glob(os.path.join(REPO_ROOT, pattern))):
            # A `*.local.md` is a person's private agent instructions, ignored by git, not a
            # document of the repo, so the map has no place for it.
            if path.endswith(".local.md"):
                continue
            if os.path.basename(path) not in block:
                unlisted.append(os.path.relpath(path, REPO_ROOT))
    if not unlisted:
        return []
    return ["not named in the {} block: ".format(LAYOUT_DOCUMENT) + ", ".join(unlisted)]


def unindexed_documents() -> List[str]:
    """The README is the index, so a page under docs/ it does not name is a page only someone who
    lists the folder finds. Named means `docs/<name>` inside the Documentation section, as a link
    or, for the one document generated locally and not committed, in backticks."""
    with open(os.path.join(REPO_ROOT, "README.md")) as handle:
        text = handle.read()
    found = re.search(r"(?ms)^## Documentation\n(.*?)(?=^## )", text)
    if not found:
        return ["the README's Documentation section is missing"]
    section = found.group(1)
    unindexed = [
        os.path.relpath(path, REPO_ROOT)
        for path in sorted(glob.glob(os.path.join(REPO_ROOT, "docs", "*.md")))
        if "docs/" + os.path.basename(path) not in section
    ]
    if not unindexed:
        return []
    return ["not named in the README's Documentation section: " + ", ".join(unindexed)]


def unsequenced_decisions() -> List[str]:
    """Decision numbers are positions, so a reorder that skipped the renumber leaves every
    citation elsewhere pointing at the wrong entry - a failure that reads as correct."""
    result = subprocess.run(
        [sys.executable, "tools/renumber_decisions.py", "--check"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if result.returncode == 0:
        return []
    return ["decisions are out of reading order; run tools/renumber_decisions.py"]


def unsequenced_todos() -> List[str]:
    """Todo IDs are positions too, renumbered when one is removed or inserted out of order."""
    result = subprocess.run(
        [sys.executable, "tools/renumber_todos.py", "--check"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if result.returncode == 0:
        return []
    return ["todos are out of reading order; run tools/renumber_todos.py"]


def stale_expert_rules() -> List[str]:
    """The operator is responsible for what the code marks expert beyond their table only if the
    list in their document says what the code does now."""
    result = subprocess.run(
        [sys.executable, "tools/expert_rules.py", "--check"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if result.returncode == 0:
        return []
    return ["the expert rules block is stale; run tools/expert_rules.py --write"]


def stale_text_keys() -> List[str]:
    """The app renders a keyed title from its catalog, so a key or its English changed in the
    daemon and not regenerated would show the old English, or none, beside the new log line."""
    result = subprocess.run(
        [sys.executable, "tools/text_catalog.py", "--check"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if result.returncode == 0:
        return []
    return ["the String Catalog's daemon text keys are stale; run tools/text_catalog.py --write"]


def drifted_instrumentation_table() -> List[str]:
    result = subprocess.run(
        [sys.executable, "tools/instrumentation_map.py"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    live = {match.group(0) for match in TABLE_ROW.finditer(result.stdout)}
    doc = {
        match.group(0)
        for match in TABLE_ROW.finditer(
            pathlib.Path(os.path.join(REPO_ROOT, "docs", "control-flow.md")).read_text()
        )
    }
    problems: List[str] = []
    if live != doc:
        problems.append("instrumentation table drifted: {} row(s) differ".format(len(live ^ doc)))
    # The same inventory is drawn twice - a table and a flowchart - and only the table was
    # checked, so regenerating one and not the other left a diagram naming modules that had
    # since moved group and omitting every module added after it was pasted.
    diagram = subprocess.run(
        [sys.executable, "tools/instrumentation_map.py", "--mermaid"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    document = pathlib.Path(os.path.join(REPO_ROOT, "docs", "control-flow.md")).read_text()
    if substance(diagram.stdout.strip()) not in substance(document):
        problems.append("instrumentation diagram drifted from tools/instrumentation_map.py")
    return problems


def dangling_references() -> List[str]:
    todos_path = os.path.join(REPO_ROOT, "docs", "design-blockage-and-todos.md")
    todos = pathlib.Path(todos_path).read_text()
    decisions = pathlib.Path(os.path.join(REPO_ROOT, "docs", "decisions.md")).read_text()
    known_todos = set(re.findall(r"(?m)^### (T\d+) · ", todos))
    known_decisions = set(re.findall(r"(?m)^## (\d+)\.", decisions))
    problems: List[str] = []
    paths = (
        [os.path.join(REPO_ROOT, "README.md"), os.path.join(REPO_ROOT, "CONTRIBUTING.md")]
        + sorted(glob.glob(os.path.join(REPO_ROOT, "docs", "*.md")))
        + sorted(glob.glob(os.path.join(REPO_ROOT, "docs", "help", "*.md")))
    )
    for path in paths:
        body = pathlib.Path(path).read_text()
        name = os.path.basename(path)
        for ref in sorted(set(re.findall(r"todo (T\d+)", body)) - known_todos):
            problems.append("{} references {}, which does not exist".format(name, ref))
        for ref in sorted(set(re.findall(r"decision (\d+)", body)) - known_decisions):
            problems.append("{} references decision {}, which does not exist".format(name, ref))
    return problems


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
