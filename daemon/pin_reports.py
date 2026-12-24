"""Offline reads of the pin-currency reports written by arubdesu-recipes' AutoPkg auditors.

The split this module exists to preserve: asking "is this pin current" needs the network and a
GitHub token, and the git light is deliberately offline. So autopkg answers the question on its
own schedule and leaves a JSON report behind; this reads that file and judges nothing upstream.

Two reports, one shape each:
  * TerraformLockAuditor  - every .terraform.lock.hcl vs the provider registry
  * PreCommitPinAuditor   - every .pre-commit-config.yaml vs GitHub releases-then-tags

A missing report is not a finding about pins. It means nobody has run the audit, which is a
different statement from "your pins are stale", and conflating the two is how a check starts
lying. Age is therefore reported as a first-class field, so a consumer can distinguish fresh
evidence of staleness from stale evidence of anything.

Nothing read here fails a light or is shown for a repo nobody opted in. Every reader takes a
`scope`, `toolchain_scope.scope_of(config)`, and keeps only the configs and locks inside a repo
ticked in Settings → Repositories, with the totals counted again over what is left. Of those, a
pin is shown only when downtimer knows the command that moves it: `stale` in both reports, moved
by `pre-commit autoupdate --repo` or `terraform init -upgrade`. Every other status but the quiet
ones is *hidden*: counted in `hidden_pins` and said as a count beside the rows, never as zero
and never as current (decision *A pre-commit or Terraform item is shown only when downtimer
knows its fix*).

Where the report is, and what refreshes it, follow from the operator's override of each audit
recipe, because that is where the roots belong: the recipes default to ~/Documents/GitHub, and
an override sets the folders once rather than on every command line. AutoPkg names a recipe's
cache directory after the identifier that *ran*, so an override writes its report under its own
identifier, never under the public one - `report_path_for` looks in both and reads the newest.
"""

import datetime
import json
import os
import plistlib
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple, TypedDict

import dtcommon
import resolution_model
from resolution_model import shell_argument, shell_command

KIND_TERRAFORM = "terraform"
KIND_PRECOMMIT = "pre-commit"
# AutoPkg derives a recipe's cache directory from its identifier, so these paths are a
# consequence of the recipe identifiers in arubdesu-recipes, not a convention we chose.
AUTOPKG_CACHE = "~/Library/AutoPkg/Cache"
TERRAFORM_REPORT_DEFAULT = (
    AUTOPKG_CACHE + "/com.github.autopkg.arubdesu-recipes.terraformprovider.audit"
    "/terraform-lock-report.json"
)
PRECOMMIT_REPORT_DEFAULT = (
    AUTOPKG_CACHE + "/com.github.autopkg.arubdesu-recipes.precommit.audit"
    "/pre-commit-pin-report.json"
)
# The public identifiers, which an override names as its ParentRecipe. Matched on that rather
# than on a file name: an override can be called anything, and composing a name from the recipe
# is how a row came to run the wrong recipe once already.
AUDIT_IDENTIFIERS = {
    KIND_TERRAFORM: "com.github.autopkg.arubdesu-recipes.terraformprovider.audit",
    KIND_PRECOMMIT: "com.github.autopkg.arubdesu-recipes.precommit.audit",
}
REPORT_FILENAMES = {
    KIND_TERRAFORM: "terraform-lock-report.json",
    KIND_PRECOMMIT: "pre-commit-pin-report.json",
}
PUBLIC_REPORT_DEFAULTS = {
    KIND_TERRAFORM: TERRAFORM_REPORT_DEFAULT,
    KIND_PRECOMMIT: PRECOMMIT_REPORT_DEFAULT,
}
CONFIG_REPORT_KEYS = {KIND_TERRAFORM: "terraform_report", KIND_PRECOMMIT: "precommit_report"}
# What `autopkg make-override` names each override, measured with autopkg 3.0.0. Only ever
# shown as what to run *after* making one; a row with an override on disk runs that file's own
# identifier, whatever it is.
MADE_OVERRIDE_IDENTIFIERS = {
    KIND_TERRAFORM: "local.audit.TerraformLockAudit",
    KIND_PRECOMMIT: "local.audit.PreCommitPinAudit",
}
# The recipe each report comes from, and the Input its search roots arrive in. Both recipes
# default those roots to ~/Documents/GitHub, so the bare `autopkg run` audits whatever lives
# there - on the machine this was measured on, none of the Terraform locks - and writes a report
# that reads as a clean audit. The command is therefore always built with the roots spelled out.
AUDIT_RECIPES = {
    KIND_TERRAFORM: "TerraformLockAudit.audit",
    KIND_PRECOMMIT: "PreCommitPinAudit.audit",
}
ROOTS_INPUTS = {KIND_TERRAFORM: "LOCK_SEARCH_ROOTS", KIND_PRECOMMIT: "CONFIG_SEARCH_ROOTS"}
# The repo both recipes live in, for the remedy when autopkg cannot find them.
AUDIT_RECIPE_REPO = "arubdesu-recipes"
# Where autopkg keeps its recipe map unless its RECIPE_MAP_PATH preference says otherwise.
AUTOPKG_RECIPE_MAP_DEFAULT = "~/Library/AutoPkg/recipe_map.json"
# The autopkg preferences `recipe_resolves` reads, so a caller can ask for exactly these.
RECIPE_MAP_KEYS = ("DISABLE_RECIPE_MAP", "RECIPE_MAP_PATH")
SUPPORTED_SCHEMA = 1
DEFAULT_MAX_REPORT_AGE_HOURS = 168.0  # one week; the audits are cheap but not free
# Taken from here by dtconfig.FALLBACK_DEFAULTS, which this module cannot read: dtconfig imports it.
REPORTS_ENABLED_DEFAULT = True
# The file pre-commit reads when no `-c` is given; any other name has to be passed to both
# commands, or they act on a config the audit never read.
PRECOMMIT_DEFAULT_CONFIG = ".pre-commit-config.yaml"
# Both platforms, so a lock written on Apple silicon still verifies on a linux_amd64 runner.
TERRAFORM_LOCK_PLATFORMS = ("darwin_arm64", "linux_amd64")
# Offender lines are for a human reading a light's details, so the list is capped - and the
# truncation is always stated, because a silently truncated list reads as a complete one.
MAX_OFFENDER_LINES = 12
EXIT_NO_REPORTS = 1
# Every `pins[].status` the auditors emit, split three ways. The producer's vocabulary changes
# independently of ours - `schema` stays 1 while statuses are added - and `load_report` guards only
# the schema, so a status in none of the three is logged and counted hidden, never dropped.
# Shown: a command moves it, `autoupdate --repo` or `init -upgrade` inside the constraint.
SHOWN_STATUSES = ("stale",)
# Quiet: `current` is the good case, `ignored` was asked for in the recipe, and pre-commit's
# `local` is a `repo: local` hook with no pin, whose tool `hook_tools` reads instead.
TERRAFORM_QUIET = ("current", "ignored")
PRECOMMIT_QUIET = ("current", "ignored", "local")
# Hidden, because no command here is known to close them: a major line behind needs the
# constraint raised by hand, a pin ahead or with no stable release has nothing to move to, an
# unparsable pin and a frozen SHA have no version to compare, a lookup error has no upstream
# figure, and a private registry or another host publishes no public latest.
TERRAFORM_HIDDEN = (
    "major_behind",
    "ahead",
    "no_stable_release",
    "unparsable_pin",
    "unchecked_host",
)
PRECOMMIT_HIDDEN = ("ahead", "frozen_sha", "error", "unchecked_host")
# A path filter, `toolchain_scope.scope_of`'s answer. None reads every config and lock, which
# only the audit scheduler and the `__main__` summary do.
Scope = Optional[Callable[[str], bool]]


class PinSummary(TypedDict):
    """One report's worth of state, flattened for a light, a resolution, or --json."""

    kind: str
    path: str
    present: bool
    error: str
    generated_utc: str
    age_hours: float
    fresh: bool
    # Over the configs or locks in scope, the hidden pins left out of `total_pins`.
    total_pins: int
    stale_pins: int
    hidden_pins: int
    headline: str
    offenders: List[str]
    # The first command to run: the override by its identifier, or `make-override` when none
    # exists. `oneoff_command` is the alternative that needs no override, roots on the line.
    refresh_command: str
    oneoff_command: str
    # The override of this audit recipe, if one is on disk, and the light's roots its roots
    # input does not name. Empty strings and lists when there is no override.
    override_path: str
    override_identifier: str
    override_missing_roots: List[str]
    # Configured roots the report did not walk. A report written by the bare command is fresh and
    # covers none of them, and reading it as a measurement is the clean audit that never ran.
    uncovered_roots: List[str]


class PinWork(TypedDict):
    """One file's worth of pin work: where it is, what is behind, and the line that moves it."""

    directory: str
    name: str
    # "" when no command moves it: a major line behind needs the constraint raised by hand.
    # Named `*_command` so the quoting walk in test_classification checks how it is built.
    pin_command: str


class AuditOverride(TypedDict):
    """An operator's override of one audit recipe, as far as the report and the command care."""

    path: str
    identifier: str
    roots: List[str]
    report_path: str


def summarize(
    kind: str,
    path: str,
    max_age_hours: float,
    roots: Sequence[str] = (),
    override: Optional[AuditOverride] = None,
    scope: Scope = None,
) -> PinSummary:
    """Entry point for both consumers. Never raises: an unreadable report is a described state.

    `roots` are the folders the audit should have walked, as configured; empty asks no coverage
    question and builds the recipe's bare command. `override` is find_audit_override's answer:
    with one, the refresh is that override run by its identifier; without, it is making one.
    `scope` keeps the configs or locks in opted-in repos; the counts are made over those.
    """
    expanded = os.path.expanduser(path)
    recipe = AUDIT_RECIPES.get(kind, kind)
    # The override file's own identifier; its stem only when the file has none.
    target = (
        (override["identifier"] or os.path.basename(override["path"]).split(".recipe")[0])
        if override
        else ""
    )
    summary: PinSummary = {
        "kind": kind,
        "path": expanded,
        "present": False,
        "error": "",
        "generated_utc": "",
        "age_hours": -1.0,
        "fresh": False,
        "total_pins": 0,
        "stale_pins": 0,
        "hidden_pins": 0,
        "headline": "",
        "offenders": [],
        "refresh_command": shell_command("autopkg run", shell_argument(target))
        if override
        else shell_command("autopkg make-override", shell_argument(recipe)),
        # Built here, inline, so every surface includes the same alternative. One `-k` with a
        # comma-separated list, because that is the auditors' input format; the roots go over as
        # configured, `~` included, and the auditor expands.
        "oneoff_command": shell_command(
            "autopkg run",
            shell_argument(recipe),
            "-k" if roots else "",
            shell_argument("{}={}".format(ROOTS_INPUTS.get(kind, ""), ", ".join(roots)))
            if roots
            else "",
        ),
        "override_path": override["path"] if override else "",
        "override_identifier": override["identifier"] if override else "",
        "override_missing_roots": missing_roots(override["roots"], roots) if override else [],
        "uncovered_roots": [],
    }
    report, error = load_report(expanded, kind, scope)
    if error:
        summary["error"] = error
        summary["headline"] = "no usable report ({})".format(error)
        return summary

    summary["present"] = True
    totals = report.get("totals") or {}
    summary["generated_utc"] = str(report.get("generated_utc") or "")
    summary["age_hours"] = report_age_hours(summary["generated_utc"])
    summary["fresh"] = 0 <= summary["age_hours"] <= max_age_hours
    summary["stale_pins"] = int(totals.get("stale") or 0)
    summary["hidden_pins"] = int(totals.get("hidden") or 0)
    summary["total_pins"] = int(totals.get("pins") or 0) - summary["hidden_pins"]
    summary["offenders"] = offender_lines(kind, report)
    summary["uncovered_roots"] = uncovered_roots(report, roots)
    summary["headline"] = headline(kind, summary, totals)
    return summary


def missing_roots(searched: Sequence[str], roots: Sequence[str]) -> List[str]:
    """The light's roots an override's roots input does not name, compared as expanded paths."""
    named = {os.path.realpath(os.path.expanduser(item)) for item in searched}
    # A list comprehension keeping each configured root, as written, that no searched root is.
    return [root for root in roots if os.path.realpath(os.path.expanduser(root)) not in named]


def split_roots(value: Any) -> List[str]:
    """The auditors' roots input: one comma-separated string, or a list from a hand-edited plist."""
    items = value if isinstance(value, list) else str(value or "").split(",")
    # A list comprehension trimming each entry and dropping blanks.
    return [str(item).strip() for item in items if str(item).strip()]


def find_audit_override(kind: str, override_dirs: Sequence[str]) -> Optional[AuditOverride]:
    """The first plist override, in search order, whose ParentRecipe is this audit recipe.

    YAML overrides are not read: plistlib cannot parse them, so one is not found here and the
    row says to make an override, which is a wrong answer for that operator but not a silent one.
    """
    parent = AUDIT_IDENTIFIERS.get(kind, "")
    for override_dir in override_dirs:
        expanded_dir = os.path.expanduser(override_dir)
        if not os.path.isdir(expanded_dir):
            continue
        for entry_name in sorted(os.listdir(expanded_dir)):
            if ".recipe" not in entry_name:
                continue
            path = os.path.join(expanded_dir, entry_name)
            try:
                with open(path, "rb") as override_handle:
                    contents = plistlib.load(override_handle)
            except dtcommon.PLIST_READ_ERRORS:
                continue
            if not isinstance(contents, dict) or contents.get("ParentRecipe") != parent:
                continue
            raw_inputs = contents.get("Input")
            inputs: Dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
            found: AuditOverride = {
                "path": path,
                "identifier": str(contents.get("Identifier", "")),
                "roots": split_roots(inputs.get(ROOTS_INPUTS.get(kind, ""), "")),
                "report_path": str(inputs.get("REPORT_PATH") or ""),
            }
            return found
    return None


def report_candidates(
    kind: str, override: Optional[AuditOverride], private_cache: str = ""
) -> List[str]:
    """Where this report may be, in order: the override's REPORT_PATH, its AutoPkg cache, its
    copy in downtimer's private cache (`private_report_path`), the public one."""
    candidates: List[str] = []
    if override and override["report_path"]:
        candidates.append(override["report_path"])
    if override and override["identifier"]:
        candidates.append(
            os.path.join(AUTOPKG_CACHE, override["identifier"], REPORT_FILENAMES.get(kind, ""))
        )
        if private_cache:
            candidates.append(private_report_path(kind, private_cache, override["identifier"]))
    candidates.append(PUBLIC_REPORT_DEFAULTS.get(kind, ""))
    return candidates


def private_report_path(kind: str, private_cache: str, identifier: str) -> str:
    """Where light 3's own run of an audit leaves the report it kept (`pin_audits`)."""
    return os.path.join(private_cache, identifier, REPORT_FILENAMES.get(kind, ""))


def configured_report_path(kind: str, config: Dict[str, Any]) -> str:
    """`GitTerraformReportPath` or `GitPreCommitReportPath` when set to anything but the public
    default, which is what the setting falls back to; "" otherwise."""
    settings = config.get("git", {}).get("pin_reports", {})
    configured = str(settings.get(CONFIG_REPORT_KEYS.get(kind, ""), "") or "")
    return "" if configured == PUBLIC_REPORT_DEFAULTS.get(kind) else configured


def report_path_for(kind: str, config: Dict[str, Any], override: Optional[AuditOverride]) -> str:
    """The report to read: a configured path as given, else the newest candidate on disk.

    With no candidate on disk, the first one is named, so "no report at" points where the next
    run of the operator's override will write it.
    """
    configured = configured_report_path(kind, config)
    if configured:
        return configured
    private_cache = str(config.get("autopkg", {}).get("cache_dir", "") or "")
    candidates = report_candidates(kind, override, private_cache)
    # (mtime, path) for each candidate that exists, so the newest wins.
    present = [
        (os.path.getmtime(os.path.expanduser(path)), path)
        for path in candidates
        if os.path.isfile(os.path.expanduser(path))
    ]
    return max(present)[1] if present else candidates[0]


def configured_override_dirs(config: Dict[str, Any]) -> List[str]:
    """The override folders autopkg searches, or none when none are configured.

    Short-circuits before asking autopkg's preferences: a config naming no override folders has
    nothing to search, and the preference read is the host question a test must not ask.
    """
    if not config.get("autopkg", {}).get("override_dirs"):
        return []
    reachable, _ = resolution_model.reachable_override_dirs(config)
    return reachable


def summarize_for(
    kind: str,
    config: Dict[str, Any],
    roots: Sequence[str] = (),
    override_dirs: Optional[Sequence[str]] = None,
    scope: Scope = None,
) -> PinSummary:
    """One report as configured: its override found, its path resolved, then summarize()."""
    settings = config.get("git", {}).get("pin_reports", {})
    max_age = float(settings.get("max_report_age_hours", DEFAULT_MAX_REPORT_AGE_HOURS))
    dirs = configured_override_dirs(config) if override_dirs is None else override_dirs
    override = find_audit_override(kind, dirs)
    path = report_path_for(kind, config, override)
    return summarize(kind, path, max_age, roots, override, scope)


def uncovered_roots(report: Dict[str, Any], roots: Sequence[str]) -> List[str]:
    """Every root in `roots` the report does not say it walked, compared expanded.

    A report that records no roots cannot be judged on this and is not failed for it: the field
    is the auditor's, and failing over its absence would be failing on absent evidence.
    """
    walked = report.get("roots")
    if not isinstance(walked, list):
        return []
    # A set comprehension over the report's roots, normalized the way the auditor expands them.
    reported = {os.path.normpath(os.path.expanduser(str(root))) for root in walked}
    return [
        root for root in roots if os.path.normpath(os.path.expanduser(str(root))) not in reported
    ]


def measured(summary: PinSummary) -> bool:
    """Whether the report is evidence about the pins now: present, fresh, covering every root."""
    return summary["present"] and summary["fresh"] and not summary["uncovered_roots"]


def recipe_resolves(recipe: str, preferences: Dict[str, Any]) -> Tuple[bool, str]:
    """(whether `autopkg run <recipe>` would find it, why not), from autopkg's own recipe map.

    The map rather than a walk of the recipe repos: it is what `autopkg run` consults, and it
    names an override of the same shortname too. The path it names must still exist - a repo
    removed since the map was written leaves an entry pointing at nothing.
    """
    if preferences.get("DISABLE_RECIPE_MAP"):
        return False, (
            "autopkg's recipe map is disabled (DISABLE_RECIPE_MAP), so nothing here can say "
            "whether {} resolves".format(recipe)
        )
    path = os.path.expanduser(str(preferences.get("RECIPE_MAP_PATH") or AUTOPKG_RECIPE_MAP_DEFAULT))
    try:
        with open(path) as map_handle:
            recipe_map = json.load(map_handle)
    except FileNotFoundError:
        return False, "autopkg has written no recipe map at {}".format(path)
    except (OSError, ValueError) as read_error:
        return False, "autopkg's recipe map at {} could not be read: {}".format(path, read_error)
    if not isinstance(recipe_map, dict):
        return False, "autopkg's recipe map at {} is not a JSON object".format(path)
    # A list comprehension over both sections, override first, keeping the paths each names.
    named = [
        str(entries[recipe])
        for entries in (recipe_map.get("overrides"), recipe_map.get("shortnames"))
        if isinstance(entries, dict) and entries.get(recipe)
    ]
    if any(os.path.isfile(os.path.expanduser(found)) for found in named):
        return True, ""
    if named:
        return False, "autopkg's recipe map names {} for {}, which is gone".format(
            named[-1], recipe
        )
    return False, "{} is not in autopkg's recipe map".format(recipe)


def load_report(
    expanded_path: str, kind: str = "", scope: Scope = None
) -> Tuple[Dict[str, Any], str]:
    """(report, error). A schema we do not know is an error, not something to guess through.

    With `kind` given, the report's configs or locks are kept to `scope` and its totals counted
    again over them by `scoped`: the auditor's own totals cover every repo under its roots.
    """
    if not os.path.exists(expanded_path):
        return {}, "not written yet"
    try:
        with open(expanded_path) as report_handle:
            report = json.load(report_handle)
    except (OSError, ValueError) as read_error:
        return {}, str(read_error)
    if not isinstance(report, dict):
        return {}, "top level is not a JSON object"
    schema = report.get("schema")
    if schema != SUPPORTED_SCHEMA:
        return {}, "schema {} is not the expected {}".format(schema, SUPPORTED_SCHEMA)
    return (scoped(report, kind, scope) if kind else report), ""


def scoped(report: Dict[str, Any], kind: str, scope: Scope) -> Dict[str, Any]:
    """A copy of `report` with only the entries `scope` accepts, and `totals` counted over them.

    `pins` is every pin kept, `stale` the shown ones, `hidden` those no known command closes.
    A status this module does not know is hidden and logged, so a vocabulary change arrives as a
    count rather than as silence.
    """
    terraform = kind == KIND_TERRAFORM
    section = "locks" if terraform else "configs"
    quiet = TERRAFORM_QUIET if terraform else PRECOMMIT_QUIET
    known = quiet + SHOWN_STATUSES + (TERRAFORM_HIDDEN if terraform else PRECOMMIT_HIDDEN)
    # A list comprehension keeping each entry whose path is in scope, or every entry without one.
    entries = [
        entry
        for entry in report.get(section) or []
        if scope is None or scope(str(entry.get("path") or ""))
    ]
    pins = [pin for entry in entries for pin in entry.get("pins") or []]
    statuses = [str(pin.get("status") or "") for pin in pins]
    unknown: Dict[str, int] = {}
    for status in statuses:
        if status not in known:
            unknown[status or "(empty)"] = unknown.get(status or "(empty)", 0) + 1
    note_unknown_statuses(kind, unknown)
    totals = {
        "pins": len(pins),
        section: len(entries),
        "stale": sum(status in SHOWN_STATUSES for status in statuses),
        "hidden": sum(status not in quiet and status not in SHOWN_STATUSES for status in statuses),
    }
    return dict(report, **{section: entries, "totals": totals})


def lock_paths(expanded_path: str) -> List[str]:
    """Every lock file the Terraform report lists, whatever its pins say."""
    report, error = load_report(expanded_path)
    if error:
        return []
    # A list comprehension over the report's locks, keeping each path it names.
    return [str(lock.get("path")) for lock in report.get("locks") or [] if lock.get("path")]


def report_age_hours(generated_utc: str) -> float:
    """Hours since the report was written; -1.0 when the stamp is missing or unparsable."""
    if not generated_utc:
        return -1.0
    try:
        written = datetime.datetime.strptime(generated_utc, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return -1.0
    written = written.replace(tzinfo=datetime.timezone.utc)
    return (dtcommon.utc_now() - written).total_seconds() / 3600.0


def offender_lines(kind: str, report: Dict[str, Any]) -> List[str]:
    """One line per shown pin movement, collapsed across the files that pin it."""
    if kind == KIND_TERRAFORM:
        lines = terraform_offenders(report)
    else:
        lines = precommit_offenders(report)
    if len(lines) <= MAX_OFFENDER_LINES:
        return lines
    return lines[:MAX_OFFENDER_LINES] + [
        "... and {} more, see {}".format(len(lines) - MAX_OFFENDER_LINES, "the report")
    ]


def short_name(identifier: str) -> str:
    """The last path part of a hook repo or provider source, which is what a person calls it."""
    return identifier.rstrip("/").rsplit("/", 1)[-1] or identifier


def precommit_work(expanded_path: str, scope: Scope = None) -> List[PinWork]:
    """One item per config in scope with a stale pin, with the one line that bumps all of them.

    Every stale hook repo of a config goes into one `autoupdate`, each as its own `--repo`, so
    the diff is exactly the pins the report found behind and nothing else in the file moves.
    """
    report, error = load_report(expanded_path, KIND_PRECOMMIT, scope)
    if error:
        return []
    work: List[PinWork] = []
    for config in sorted(report.get("configs") or [], key=lambda entry: str(entry.get("path"))):
        path = str(config.get("path") or "")
        # A list comprehension keeping only the pins the audit measured as behind.
        stale = [pin for pin in config.get("pins") or [] if pin.get("status") == "stale"]
        if not path or not stale:
            continue
        directory, filename = os.path.split(path)
        urls: List[str] = []
        for pin in stale:
            url = str(pin.get("repo") or "")
            if url and url not in urls:
                urls.append(url)
        moves = "; ".join(
            "{} {} -> {}".format(
                short_name(str(pin.get("github_repo") or pin.get("repo") or "")),
                pin.get("rev") or "(unpinned)",
                pin.get("latest_tag") or "?",
            )
            for pin in stale
        )
        work.append(
            {
                "directory": directory,
                "name": "{}: {}".format(os.path.basename(directory) or directory, moves),
                "pin_command": shell_command(
                    "cd",
                    shell_argument(directory),
                    "&&",
                    "pre-commit autoupdate",
                    # Both commands name the config only when it is not the default file name.
                    ""
                    if filename == PRECOMMIT_DEFAULT_CONFIG
                    else shell_command("-c", shell_argument(filename)),
                    # A generator over the URLs, each passed as its own quoted `--repo`.
                    " ".join(shell_command("--repo", shell_argument(url)) for url in urls),
                    "&&",
                    "pre-commit install-hooks",
                    ""
                    if filename == PRECOMMIT_DEFAULT_CONFIG
                    else shell_command("-c", shell_argument(filename)),
                ),
            }
        )
    return work


def terraform_work(expanded_path: str, scope: Scope = None) -> List[PinWork]:
    """Per lock in scope, the command that moves its stale providers.

    `providers lock` cannot move a pin: it keeps every selection already in the lock and only adds
    checksums (`providers_lock.go`: "honor any existing version selections"). `init -upgrade` is
    what re-selects the newest version each constraint allows, `-backend=false` keeps it away from
    state and the backend's credentials, and the `providers lock` after it adds the other
    platforms' checksums, since `init` records only the one it ran on. A pin a major line behind
    is already the newest its constraint allows, and nothing moves it until somebody raises the
    constraint in the module - so it has no command, and is hidden.
    """
    report, error = load_report(expanded_path, KIND_TERRAFORM, scope)
    if error:
        return []
    bumps: List[PinWork] = []
    for lock in sorted(report.get("locks") or [], key=lambda entry: str(entry.get("path"))):
        path = str(lock.get("path") or "")
        if not path:
            continue
        directory = os.path.dirname(path)
        label = os.path.basename(directory) or directory
        # A list comprehension keeping the lock's pins a command moves.
        stale = [pin for pin in lock.get("pins") or [] if pin.get("status") == "stale"]
        if stale:
            bumps.append(
                {
                    "directory": directory,
                    "name": "{}: {}".format(
                        label,
                        "; ".join(
                            "{} {} -> {}".format(
                                short_name(str(pin.get("source") or "")),
                                pin.get("version"),
                                pin.get("latest_in_major"),
                            )
                            for pin in stale
                        ),
                    ),
                    "pin_command": shell_command(
                        "terraform",
                        shell_argument("-chdir=" + directory),
                        "init -upgrade -backend=false &&",
                        "terraform",
                        shell_argument("-chdir=" + directory),
                        "providers lock",
                        # A generator over the platforms the lock must have checksums for.
                        " ".join(
                            shell_argument("-platform=" + platform)
                            for platform in TERRAFORM_LOCK_PLATFORMS
                        ),
                    ),
                }
            )
    return bumps


def shared_upgrades(kind: str, expanded_path: str, scope: Scope = None) -> str:
    """Each upgrade the stale pins call for and how many files share it, most shared first.

    `aws -> 6.75.0 in 4 locks`: the unit of work is the upgrade, whatever version each file moves
    from, while the row's items stay one per file, which is the unit of walking to it. Capped at
    MAX_OFFENDER_LINES with the rest counted, as the offender lines are.
    """
    report, error = load_report(expanded_path, kind, scope)
    if error:
        return ""
    terraform = kind == KIND_TERRAFORM
    files: Dict[Tuple[str, str], Set[str]] = {}
    for entry in report.get("locks" if terraform else "configs") or []:
        path = str(entry.get("path") or "")
        for pin in entry.get("pins") or []:
            if pin.get("status") != "stale":
                continue
            if terraform:
                key = (short_name(str(pin.get("source") or "")), str(pin.get("latest_in_major")))
            else:
                upstream = str(pin.get("github_repo") or pin.get("repo") or "")
                key = (short_name(upstream), str(pin.get("latest_tag") or "?"))
            files.setdefault(key, set()).add(path)
    # Most shared first, then by name and target, so the order is stable between runs.
    ranked = sorted(files.items(), key=lambda pair: (-len(pair[1]), pair[0]))
    noun = "lock" if terraform else "config"
    phrases = [
        "{} -> {} in {}".format(name, target, dtcommon.counted(len(paths), noun))
        for (name, target), paths in ranked
    ]
    if len(phrases) > MAX_OFFENDER_LINES:
        phrases = phrases[:MAX_OFFENDER_LINES] + [
            "and {} more".format(dtcommon.counted(len(phrases) - MAX_OFFENDER_LINES, "upgrade"))
        ]
    return ", ".join(phrases)


def note_unknown_statuses(kind: str, seen: Dict[str, int]) -> None:
    """Say which statuses were dropped, so a vocabulary change is visible rather than silent."""
    if not seen:
        return
    described = ", ".join("{} x{}".format(name, count) for name, count in sorted(seen.items()))
    dtcommon.log(
        "{} report: ignoring unrecognized pin {}: {}".format(
            kind, dtcommon.plural_form(len(seen), "status", "statuses"), described
        )
    )


def terraform_offenders(report: Dict[str, Any]) -> List[str]:
    """Stale pins grouped by provider and pinned version, since one pin across repos is one fix."""
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for lock in report.get("locks") or []:
        for pin in lock.get("pins") or []:
            if str(pin.get("status") or "") not in SHOWN_STATUSES:
                continue
            key = (str(pin.get("source") or ""), str(pin.get("version") or ""))
            entry = grouped.setdefault(
                key,
                {
                    "target": str(pin.get("latest_in_major") or ""),
                    "latest": str(pin.get("latest_stable") or ""),
                    "count": 0,
                },
            )
            entry["count"] += 1
    lines: List[str] = []
    for (source, pinned), entry in sorted(grouped.items()):
        # Deliberately not "safe": semver reserves breaking changes for the minor below 1.0, and
        # the claim the data supports is only that the constraint already permits it.
        lines.append(
            "{}: {} -> {}, inside the line the constraint permits (newest overall {}) "
            "across {}".format(
                source.split("/", 1)[-1],
                pinned,
                entry["target"],
                entry["latest"],
                dtcommon.counted(entry["count"], "lock"),
            )
        )
    return lines


def precommit_offenders(report: Dict[str, Any]) -> List[str]:
    """Stale pins grouped by hook repo and pinned rev, since one pin in 6 configs is one bump."""
    grouped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for config in report.get("configs") or []:
        for pin in config.get("pins") or []:
            if str(pin.get("status") or "") not in SHOWN_STATUSES:
                continue
            key = (str(pin.get("github_repo") or ""), str(pin.get("rev") or ""))
            entry = grouped.setdefault(
                key, {"latest": str(pin.get("latest_tag") or ""), "count": 0}
            )
            entry["count"] += 1
    return [
        "{}: {} -> {} in {}".format(
            repo.rsplit("/", 1)[-1] or repo,
            pinned or "(unpinned)",
            entry["latest"],
            dtcommon.counted(entry["count"], "config"),
        )
        for (repo, pinned), entry in sorted(grouped.items())
    ]


def headline(kind: str, summary: PinSummary, totals: Dict[str, Any]) -> str:
    """The one line a light's summary or a log entry can include verbatim."""
    age = "{:.0f}h old".format(summary["age_hours"]) if summary["age_hours"] >= 0 else "age unknown"
    if kind == KIND_TERRAFORM:
        counted = "{} stale of {} in {}".format(
            summary["stale_pins"],
            dtcommon.counted(summary["total_pins"], "provider pin"),
            dtcommon.counted(int(totals.get("locks") or 0), "lock"),
        )
    else:
        counted = "{} stale of {} in {}".format(
            summary["stale_pins"],
            dtcommon.counted(summary["total_pins"], "hook pin"),
            dtcommon.counted(int(totals.get("configs") or 0), "config"),
        )
    if not summary["fresh"]:
        note = " - REPORT IS OLD, rerun `{}`".format(summary["refresh_command"])
    elif summary["uncovered_roots"]:
        note = " - REPORT DOES NOT COVER {}, rerun `{}`".format(
            ", ".join(summary["uncovered_roots"]), summary["refresh_command"]
        )
    else:
        note = ""
    if summary["hidden_pins"]:
        note += " - {} not shown, fix not known yet".format(
            dtcommon.counted(summary["hidden_pins"], "pin")
        )
    return "{} ({}){}".format(counted, age, note)


def summarize_configured(
    config: Dict[str, Any], roots: Sequence[str] = (), scope: Scope = None
) -> List[PinSummary]:
    """Both reports, as configured under the git section. Order is terraform then pre-commit."""
    dirs = configured_override_dirs(config)
    # A list comprehension over the two kinds, in the order every surface lists them.
    return [
        summarize_for(kind, config, roots, dirs, scope) for kind in (KIND_TERRAFORM, KIND_PRECOMMIT)
    ]


if __name__ == "__main__":
    SUMMARIES = summarize_configured({})
    if "--json" in sys.argv:
        print(json.dumps(SUMMARIES, indent=2, sort_keys=True))
        sys.exit(0 if any(item["present"] for item in SUMMARIES) else EXIT_NO_REPORTS)
    for ITEM in SUMMARIES:
        dtcommon.log("{}: {}".format(ITEM["kind"], ITEM["headline"]))
        for LINE in ITEM["offenders"]:
            dtcommon.log("  " + LINE)
    sys.exit(0 if any(item["present"] for item in SUMMARIES) else EXIT_NO_REPORTS)
