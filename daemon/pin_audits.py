"""Light 3 reruns the pin audits the Git light reads, once a report is half as old as it allows.

The Git light judges Terraform and pre-commit pins from two reports the arubdesu-recipes audit
recipes write, and never asks upstream itself. Nothing else runs those audits, so light 3, which
already runs AutoPkg on a schedule, runs each operator override of them when its report is older
than half of `GitMaxReportAgeHours` (decision *Light 3 reruns a pin audit once its report is half
as old as the Git light allows*). Half, so one missed run, the Mac asleep or offline, still
leaves time before the report counts as old.

Each audit runs with its report sent to an attempt file in downtimer's private cache, and the
attempt replaces the kept report only when GitHub refused none of its lookups. A refused audit
never replaces a report, even an old one: what got through is a partial audit nothing should be
concluded from. Nothing here fails a light, and nothing runs while no repo is ticked in the
Settings → Repositories *Tools* column (`GitToolchainRepos`): the Git light's own *not measured
recently* row is what hands over the command once a report is old.

The pre-commit audit asks GitHub about every hook repo anonymously, so it goes through light 3's
GitHub budget (`github_budget`): not while a refusal's reset stands or after the first refusal
this run, and not within MIN_GITHUB_REASK_SECONDS of its last attempt. The Terraform audit asks
the Terraform registry, not GitHub. Low Power Mode postpones both, as it does every recipe check;
a low data connection does not, because an audit downloads no installer.
"""

import os
import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, TypedDict

import artifacts
import cache_prune
import download_gate
import dtcommon
import dtconfig
import github_budget
import pin_reports
import toolchain_scope

Runner = Callable[..., Tuple[int, str, str]]

STAGE = "autopkg: pin audits"
# The rerun age as a share of GitMaxReportAgeHours rather than a setting of its own, so raising
# the age the Git light allows spaces the reruns out with it.
RERUN_FRACTION = 0.5
# The audit's report goes here first, beside the kept one, and stays as the record of the last
# attempt, which is what the GitHub re-ask interval is measured from.
ATTEMPT_SUFFIX = ".attempt.json"
# 26 hook repos at up to two GitHub calls each, sequentially, with curl's own retries.
AUDIT_TIMEOUT = 900
# The pre-commit auditor writes a refused lookup as `GitHub returned 403 for <repo> releases`
# (PreCommitPinAuditor.fetch_tag_list), which cli_tools.GITHUB_REFUSAL's `status code` does not
# match.
AUDIT_REFUSAL = re.compile(r"\bGitHub returned (?:403|429)\b|rate limit", re.IGNORECASE)
GITHUB_BACKED = (pin_reports.KIND_PRECOMMIT,)

STATE_REFRESHED = "refreshed"
STATE_KEPT = "kept"
STATE_NOT_DUE = "not due"
STATE_NOT_ASKED = "not asked"
STATE_POSTPONED = "postponed"
STATE_SKIPPED = "skipped"
STATE_FAILED = "failed"


class Outcome(TypedDict):
    """One audit's answer for this run, for the details and the log."""

    kind: str
    identifier: str
    state: str
    note: str


def refresh(
    config: Dict[str, Any],
    autopkg: str,
    protected: Callable[[], Sequence[str]],
    downloads: Optional[download_gate.Gate],
    gate: Optional[github_budget.Gate],
    runner: Runner = dtcommon.run,
) -> Tuple[List[Outcome], str]:
    """(each audit's outcome, why none was considered). Never raises; fails no light.

    `protected` answers AutoPkg's own cache and ~/Library/AutoPkg, asked only once the reports are
    read at all, since finding that cache reads autopkg's preferences: the private cache must
    overlap neither, because AutoPkg's cache is never written.
    """
    if not dtconfig.setting(config, "git", "enabled"):
        return [], "the Git light is off (GitLightEnabled), so nothing reads the reports"
    if not dtconfig.setting(config, "git", "pin_reports", "enabled"):
        return [], "GitPinReportsEnabled is off, so nothing reads the reports"
    if not toolchain_scope.any_opted_in(config):
        # No repo produces a pin row, so an audit would spend GitHub's budget for nobody.
        return [], "no repo is ticked in the Tools column ({}), so nothing reads them".format(
            toolchain_scope.PREFERENCE_KEY
        )
    private_cache = os.path.expanduser(str(config.get("autopkg", {}).get("cache_dir", "") or ""))
    refusal = cache_prune.root_refusal(private_cache, protected())
    if refusal:
        return [], "no private cache to write them in: " + refusal
    override_dirs = pin_reports.configured_override_dirs(config)
    max_age = float(dtconfig.setting(config, "git", "pin_reports", "max_report_age_hours"))
    # Terraform first: it asks no GitHub, so a refusal in the pre-commit audit cannot stop it.
    outcomes = [
        refresh_one(
            kind, config, autopkg, private_cache, override_dirs, max_age, downloads, gate, runner
        )
        for kind in (pin_reports.KIND_TERRAFORM, pin_reports.KIND_PRECOMMIT)
    ]
    for outcome in outcomes:
        dtcommon.log(describe([outcome], "")[0].strip())
    return outcomes, ""


def refresh_one(
    kind: str,
    config: Dict[str, Any],
    autopkg: str,
    private_cache: str,
    override_dirs: Sequence[str],
    max_age: float,
    downloads: Optional[download_gate.Gate],
    gate: Optional[github_budget.Gate],
    runner: Runner,
) -> Outcome:
    """Decide, and run when due, one audit; the checks in the order docs/daemon.md lists them."""
    outcome: Outcome = {"kind": kind, "identifier": "", "state": STATE_SKIPPED, "note": ""}
    configured = pin_reports.configured_report_path(kind, config)
    if configured:
        outcome["note"] = "its report path is set to {}, which downtimer does not write".format(
            configured
        )
        return outcome
    override = pin_reports.find_audit_override(kind, override_dirs)
    if override is None or not override["identifier"]:
        outcome["note"] = (
            "no override of {} with an identifier; the Git light's row says how".format(
                pin_reports.AUDIT_RECIPES[kind]
            )
        )
        return outcome
    identifier = override["identifier"]
    outcome["identifier"] = identifier
    summary = pin_reports.summarize_for(kind, config, (), override_dirs)
    rerun_after = max_age * RERUN_FRACTION
    if summary["present"] and 0 <= summary["age_hours"] < rerun_after:
        outcome["state"] = STATE_NOT_DUE
        outcome["note"] = "report {:.0f}h old, rerun after {:.0f}h".format(
            summary["age_hours"], rerun_after
        )
        return outcome
    postponed = download_gate.skip_note(downloads, None) if low_power(downloads) else ""
    if postponed:
        outcome["state"] = STATE_POSTPONED
        outcome["note"] = postponed
        return outcome
    final = pin_reports.private_report_path(kind, private_cache, identifier)
    attempt = attempt_path(final)
    if kind in GITHUB_BACKED:
        attempted = load_quietly(attempt).get("generated_utc", "")
        not_asked = github_budget.closed_note(gate) or github_budget.interval_note(str(attempted))
        if not_asked:
            outcome["state"] = STATE_NOT_ASKED
            outcome["note"] = not_asked
            return outcome
    error = run_audit(autopkg, override["path"], identifier, private_cache, attempt, runner)
    if error:
        outcome["state"] = STATE_FAILED
        outcome["note"] = error
        return outcome
    fresh, read_error = pin_reports.load_report(attempt)
    if read_error:
        outcome["state"] = STATE_FAILED
        outcome["note"] = "the audit's report is unusable: " + read_error
        return outcome
    refused = refusals(fresh)
    if refused:
        github_budget.note_refusal(gate, refused[0])
    if refused:
        kept_from = (
            "the report kept from {} stays".format(summary["generated_utc"])
            if summary["present"]
            else "no report is written"
        )
        outcome["state"] = STATE_KEPT
        outcome["note"] = "GitHub refused {} of this audit's lookups, so {} ({})".format(
            len(refused), kept_from, github_budget.RATE_LIMIT_NOTE
        )
        return outcome
    with open(attempt, "rb") as attempt_handle:
        content = attempt_handle.read()
    write_error = artifacts.write_atomically(final, content)
    if write_error:
        outcome["state"] = STATE_FAILED
        outcome["note"] = "could not keep the report: " + write_error
        return outcome
    outcome["state"] = STATE_REFRESHED
    outcome["note"] = "{} written {}{}".format(
        final,
        fresh.get("generated_utc", "?"),
        ", {} refused by GitHub".format(dtcommon.counted(len(refused), "lookup"))
        if refused
        else "",
    )
    return outcome


def low_power(downloads: Optional[download_gate.Gate]) -> bool:
    """Low Power Mode postpones the audits; a low data connection alone does not."""
    return (
        download_gate.skips(downloads)
        and downloads is not None
        and download_gate.primary_reason(downloads) == download_gate.REASON_LOW_POWER
    )


def attempt_path(final: str) -> str:
    stem, extension = os.path.splitext(final)
    return stem + ATTEMPT_SUFFIX if extension == ".json" else final + ATTEMPT_SUFFIX


def load_quietly(path: str) -> Dict[str, Any]:
    report, _ = pin_reports.load_report(path)
    return report


def run_audit(
    autopkg: str,
    override_path: str,
    identifier: str,
    private_cache: str,
    attempt: str,
    runner: Runner,
) -> str:
    """Run one override by identifier, its report sent to `attempt`; "" or why it failed.

    No `--check`: autopkg cuts a recipe at EndOfCheckPhase and refuses one without it, and the
    audit recipes have none, since they download nothing. CACHE_DIR is the private cache, so the
    receipts land there and AutoPkg's own cache is never written. The override's folder alone is
    passed, as for the recipe checks (`checks_autopkg.override_dirs_for`).
    """
    if not autopkg:
        return "autopkg was not found"
    try:
        os.makedirs(os.path.dirname(attempt), exist_ok=True)
    except OSError as make_error:
        return "cannot make {}: {}".format(os.path.dirname(attempt), make_error)
    started = dtcommon.stage_mark()
    before = mtime(attempt)
    argv = [
        autopkg,
        "run",
        "-q",
        identifier,
        "-k",
        "CACHE_DIR=" + private_cache,
        "-k",
        "REPORT_PATH=" + attempt,
        "--override-dir=" + os.path.dirname(override_path),
    ]
    code, stdout, stderr = runner(argv, timeout=AUDIT_TIMEOUT)
    dtcommon.log(
        "autopkg: pin audit {} exited {} in {:.1f}s".format(
            identifier, code, dtcommon.stage_mark() - started
        )
    )
    if code != 0:
        lines = (stderr.strip() or stdout.strip() or "no output").splitlines()
        return "autopkg exited {}: {}".format(code, lines[-1][:200])
    if mtime(attempt) <= before:
        return "autopkg exited 0 and wrote no report at {}".format(attempt)
    return ""


def mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def refusals(report: Dict[str, Any]) -> List[str]:
    """Each hook repo lookup GitHub refused, from the report's own `repos` errors."""
    repos = report.get("repos")
    if not isinstance(repos, dict):
        return []
    # A list comprehension keeping each recorded error that is GitHub's refusal.
    return [
        str(entry.get("error"))
        for _, entry in sorted(repos.items())
        if isinstance(entry, dict) and AUDIT_REFUSAL.search(str(entry.get("error") or ""))
    ]


def describe(outcomes: List[Outcome], why_none: str) -> List[str]:
    """Light 3's detail lines, one per audit; none of them is a reason the light fails."""
    if why_none:
        return ["  pin audits: none run, " + why_none]
    return [
        "  pin audit {}{}: {}{}".format(
            outcome["kind"],
            " ({})".format(outcome["identifier"]) if outcome["identifier"] else "",
            outcome["state"],
            ", " + outcome["note"] if outcome["note"] else "",
        )
        for outcome in outcomes
    ]
