"""Light 3 reruns the pin audits once a report is half as old as the Git light allows.

Every override, report and cache is a fixture under a scratch HOME, and autopkg is a runner
scripted per argv that writes the report the real audit would, or raises when it must not run.
"""

import contextlib
import io
import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Sequence, Tuple

import download_gate
import github_budget
import pin_audits
import pin_reports
import resolvers_git

TERRAFORM = pin_reports.KIND_TERRAFORM
PRECOMMIT = pin_reports.KIND_PRECOMMIT
IDENTIFIERS = {
    TERRAFORM: "local.audit.TerraformLockAudit",
    PRECOMMIT: "local.audit.PreCommitPinAudit",
}
MAX_AGE = 10.0
LOW_POWER = json.dumps(
    {"status": "satisfied", "expensive": False, "constrained": False, "interfaces": [],
     "timed_out": False, "low_power": True}
)  # fmt: skip
LOW_DATA = json.dumps(
    {"status": "satisfied", "expensive": True, "constrained": False, "interfaces": ["cellular"],
     "timed_out": False, "low_power": False}
)  # fmt: skip


def stamp(age_hours: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_hours * 3600))


def report(age_hours: float, refused: int = 0, label: str = "") -> Dict[str, Any]:
    repos = {
        "owner/repo{}".format(number): {"error": "GitHub returned 403 for owner/repo releases"}
        for number in range(refused)
    }
    return {
        "schema": 1,
        "generated_utc": stamp(age_hours),
        "roots": [],
        "totals": {"pins": 1, "stale": 0, "errors": refused},
        "repos": repos,
        "label": label,
    }


def write_json(path: str, document: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        json.dump(document, handle)


def gate_answering(answer: str) -> download_gate.Gate:
    def helper(argv: List[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        return 0, answer, ""

    with contextlib.redirect_stdout(io.StringIO()):
        return download_gate.open_gate({"autopkg": {}}, "/helper", helper)


class AuditCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt pin audits ")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.join(self.root, "home")
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        self.private = os.path.join(self.root, "private cache")
        os.makedirs(self.overrides)
        os.makedirs(self.private)
        for patcher in (
            unittest.mock.patch.dict(os.environ, {"HOME": self.home}),
            unittest.mock.patch.object(
                pin_reports, "configured_override_dirs", return_value=[self.overrides]
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        for kind, identifier in IDENTIFIERS.items():
            with open(os.path.join(self.overrides, identifier + ".recipe"), "wb") as handle:
                plistlib.dump(
                    {
                        "Identifier": identifier,
                        "ParentRecipe": pin_reports.AUDIT_IDENTIFIERS[kind],
                        "Input": {},
                    },
                    handle,
                )
        self.ran: List[str] = []
        # What the scripted audit writes, by identifier; absent means it must not run.
        self.writes: Dict[str, Dict[str, Any]] = {}
        self.config: Dict[str, Any] = {
            # One repo ticked in the Tools column, or nothing reads the reports and none runs.
            "git": {
                "enabled": True,
                "toolchain_repos": [os.path.join(self.root, "repo")],
                "pin_reports": {"max_report_age_hours": MAX_AGE},
            },
            "autopkg": {"cache_dir": self.private},
        }

    def runner(self, argv: Sequence[str], timeout: int = 0, **_: Any) -> Tuple[int, str, str]:
        if list(argv[:3]) != ["/autopkg", "run", "-q"] or "--check" in argv:
            raise AssertionError("not an audit run: {}".format(argv))
        identifier = argv[3]
        if identifier not in self.writes:
            raise AssertionError("{} ran and must not have".format(identifier))
        self.ran.append(identifier)
        report_path = next(
            str(item).split("=", 1)[1] for item in argv if str(item).startswith("REPORT_PATH=")
        )
        write_json(report_path, self.writes[identifier])
        return 0, "", ""

    def operator_report(self, kind: str) -> str:
        return os.path.join(
            self.home,
            "Library/AutoPkg/Cache",
            IDENTIFIERS[kind],
            pin_reports.REPORT_FILENAMES[kind],
        )

    def kept_report(self, kind: str) -> str:
        return pin_reports.private_report_path(kind, self.private, IDENTIFIERS[kind])

    def refresh(
        self,
        downloads: Optional[download_gate.Gate] = None,
        gate: Optional[github_budget.Gate] = None,
    ) -> Dict[str, pin_audits.Outcome]:
        with contextlib.redirect_stdout(io.StringIO()):
            outcomes, why_none = pin_audits.refresh(
                self.config,
                "/autopkg",
                lambda: (os.path.join(self.home, "Library/AutoPkg"),),
                downloads,
                gate,
                self.runner,
            )
        self.assertEqual(why_none, "")
        return {outcome["kind"]: outcome for outcome in outcomes}


class OnlyWhenHalfTheMaxAge(AuditCase):
    """Rerun at half of GitMaxReportAgeHours: one missed run still leaves time."""

    def test_a_report_younger_than_half_the_max_age_is_not_rerun(self) -> None:
        for kind in (TERRAFORM, PRECOMMIT):
            write_json(self.operator_report(kind), report(MAX_AGE * 0.5 - 0.5))
        outcomes = self.refresh()
        self.assertEqual(self.ran, [])
        self.assertEqual({outcome["state"] for outcome in outcomes.values()}, {"not due"})

    def test_a_report_past_half_the_max_age_is_rerun_and_kept_where_the_git_light_reads(
        self,
    ) -> None:
        for kind in (TERRAFORM, PRECOMMIT):
            write_json(self.operator_report(kind), report(MAX_AGE * 0.5 + 0.5))
            self.writes[IDENTIFIERS[kind]] = report(0, label="fresh")
        outcomes = self.refresh()
        self.assertEqual(sorted(self.ran), sorted(IDENTIFIERS.values()))
        self.assertEqual({outcome["state"] for outcome in outcomes.values()}, {"refreshed"})
        summary = pin_reports.summarize_for(PRECOMMIT, self.config, (), [self.overrides])
        self.assertEqual(summary["path"], self.kept_report(PRECOMMIT))
        self.assertTrue(summary["fresh"])

    def test_a_missing_report_is_due(self) -> None:
        self.writes[IDENTIFIERS[TERRAFORM]] = report(0)
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0)
        outcomes = self.refresh()
        self.assertEqual(outcomes[TERRAFORM]["state"], "refreshed")


class ABudgetRefusalKeepsTheLastReport(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        write_json(self.operator_report(TERRAFORM), report(0))
        write_json(self.kept_report(PRECOMMIT), report(MAX_AGE * 0.6, label="last good"))

    def kept_label(self) -> str:
        with open(self.kept_report(PRECOMMIT)) as handle:
            return str(json.load(handle)["label"])

    def test_a_closed_gate_asks_nothing_and_keeps_the_report(self) -> None:
        reset = int(time.time()) + 600
        gate = github_budget.open_gate(
            {"reset_epoch": reset, "detail": github_budget.RATE_LIMIT_NOTE + ": refused"}
        )
        outcomes = self.refresh(gate=gate)
        self.assertEqual(self.ran, [])
        self.assertEqual(outcomes[PRECOMMIT]["state"], "not asked")
        self.assertIn(github_budget.RATE_LIMIT_NOTE, outcomes[PRECOMMIT]["note"])
        self.assertEqual(self.kept_label(), "last good")

    def test_a_refused_audit_keeps_the_report_and_fails_nothing(self) -> None:
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0, refused=3, label="refused")
        gate = github_budget.open_gate({})
        outcomes = self.refresh(gate=gate)
        self.assertEqual(self.ran, [IDENTIFIERS[PRECOMMIT]])
        self.assertEqual(outcomes[PRECOMMIT]["state"], "kept")
        self.assertEqual(self.kept_label(), "last good")
        # The refusal closes GitHub-backed asks for the rest of this run, as any refusal does.
        self.assertTrue(github_budget.closed_note(gate))
        # The stage hands back detail lines only: nothing in it is a light's failure reason.
        lines = pin_audits.describe(list(outcomes.values()), "")
        self.assertTrue(all(isinstance(line, str) for line in lines))
        self.assertTrue(any("stays" in line and "refused 3" in line for line in lines), lines)

    def test_a_refused_audit_never_replaces_a_report_even_an_old_one(self) -> None:
        write_json(self.kept_report(PRECOMMIT), report(MAX_AGE + 1, label="expired", refused=5))
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0, refused=1, label="refused")
        outcomes = self.refresh(gate=github_budget.open_gate({}))
        self.assertEqual(outcomes[PRECOMMIT]["state"], "kept")
        self.assertEqual(self.kept_label(), "expired")

    def test_a_refused_first_audit_writes_no_report(self) -> None:
        os.remove(self.kept_report(PRECOMMIT))
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0, refused=1, label="refused")
        outcomes = self.refresh(gate=github_budget.open_gate({}))
        self.assertEqual(outcomes[PRECOMMIT]["state"], "kept")
        self.assertIn("no report is written", outcomes[PRECOMMIT]["note"])
        self.assertFalse(os.path.exists(self.kept_report(PRECOMMIT)))

    def test_the_last_attempt_inside_six_hours_is_not_asked_again(self) -> None:
        attempt = pin_audits.attempt_path(self.kept_report(PRECOMMIT))
        write_json(attempt, report(1, refused=3))
        outcomes = self.refresh(gate=github_budget.open_gate({}))
        self.assertEqual(self.ran, [])
        self.assertEqual(outcomes[PRECOMMIT]["state"], "not asked")
        self.assertIn("every 6h", outcomes[PRECOMMIT]["note"])


class PowerAndConnection(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        for kind in (TERRAFORM, PRECOMMIT):
            write_json(self.operator_report(kind), report(MAX_AGE * 0.6))

    def test_low_power_mode_postpones_both(self) -> None:
        outcomes = self.refresh(downloads=gate_answering(LOW_POWER))
        self.assertEqual(self.ran, [])
        self.assertEqual({outcome["state"] for outcome in outcomes.values()}, {"postponed"})

    def test_a_low_data_connection_runs_them(self) -> None:
        for identifier in IDENTIFIERS.values():
            self.writes[identifier] = report(0)
        outcomes = self.refresh(downloads=gate_answering(LOW_DATA))
        self.assertEqual({outcome["state"] for outcome in outcomes.values()}, {"refreshed"})


class WhatIsNeverRun(AuditCase):
    def test_no_repo_ticked_runs_neither_audit(self) -> None:
        # Both reports due and both writes scripted: only the empty Tools column stops them.
        self.writes[IDENTIFIERS[TERRAFORM]] = report(0)
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0)
        self.config["git"]["toolchain_repos"] = []
        with contextlib.redirect_stdout(io.StringIO()):
            outcomes, why_none = pin_audits.refresh(
                self.config, "/autopkg", lambda: (), None, None, self.runner
            )
        self.assertEqual((outcomes, self.ran), ([], []))
        self.assertIn("GitToolchainRepos", why_none)

    def test_a_configured_report_path_is_left_to_whatever_writes_it(self) -> None:
        self.config["git"]["pin_reports"]["terraform_report"] = os.path.join(self.root, "t.json")
        self.writes[IDENTIFIERS[PRECOMMIT]] = report(0)
        outcomes = self.refresh()
        self.assertEqual(outcomes[TERRAFORM]["state"], "skipped")
        self.assertEqual(self.ran, [IDENTIFIERS[PRECOMMIT]])

    def test_a_private_cache_inside_autopkgs_own_is_refused(self) -> None:
        self.config["autopkg"]["cache_dir"] = os.path.join(self.home, "Library/AutoPkg/Cache")
        os.makedirs(self.config["autopkg"]["cache_dir"])
        with contextlib.redirect_stdout(io.StringIO()):
            outcomes, why_none = pin_audits.refresh(
                self.config,
                "/autopkg",
                lambda: (os.path.join(self.home, "Library/AutoPkg"),),
                None,
                None,
                self.runner,
            )
        self.assertEqual(outcomes, [])
        self.assertIn("overlaps", why_none)


def provider(source: str, version: str, target: str) -> Dict[str, Any]:
    return {"source": source, "version": version, "status": "stale", "latest_in_major": target}


class TheHeadingNamesSharedUpgrades(unittest.TestCase):
    """The finding heading's description names each upgrade once, with how many files share it."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt shared upgrades ")
        self.addCleanup(shutil.rmtree, self.root, True)

    def terraform_report(self) -> str:
        # aws -> 6.75.0 from two different pinned versions across four locks: one upgrade.
        locks = [
            {
                "path": os.path.join(self.root, "repo{}".format(number), ".terraform.lock.hcl"),
                "pins": [
                    provider(
                        "registry.terraform.io/hashicorp/aws",
                        "6.40.0" if number < 3 else "6.50.0",
                        "6.75.0",
                    )
                ]
                + (
                    [provider("registry.terraform.io/hashicorp/http", "3.5.0", "3.6.3")]
                    if number == 0
                    else []
                ),
            }
            for number in range(4)
        ]
        path = os.path.join(self.root, "terraform.json")
        write_json(
            path,
            {
                "schema": 1,
                "generated_utc": stamp(0),
                "roots": [],
                "totals": {"pins": 5, "stale": 5, "locks": 4},
                "locks": locks,
            },
        )
        return path

    def test_upgrades_are_counted_by_target_across_locks(self) -> None:
        self.assertEqual(
            pin_reports.shared_upgrades(TERRAFORM, self.terraform_report()),
            "aws -> 6.75.0 in 4 locks, http -> 3.6.3 in 1 lock",
        )

    def test_the_stale_row_detail_names_them(self) -> None:
        path = self.terraform_report()
        summary = pin_reports.summarize(TERRAFORM, path, 168.0)
        with unittest.mock.patch.object(pin_reports, "summarize_for", return_value=summary):
            rows, hidden = resolvers_git.resolve_terraform(
                {"git": {"pin_reports": {}, "toolchain_repos": [self.root]}}
            )
        self.assertEqual(hidden, 0)
        stale = next(row for row in rows if "behind the registry" in row["title"])
        self.assertIn(
            "Upgrades: aws -> 6.75.0 in 4 locks, http -> 3.6.3 in 1 lock.", stale["detail"]
        )
        self.assertEqual(len(stale["items"]), 4)

    def test_hook_upgrades_are_counted_in_configs(self) -> None:
        path = os.path.join(self.root, "pre-commit.json")
        configs = [
            {
                "path": os.path.join(self.root, name, ".pre-commit-config.yaml"),
                "pins": [
                    {
                        "repo": "https://github.com/astral-sh/ruff-pre-commit",
                        "github_repo": "astral-sh/ruff-pre-commit",
                        "rev": rev,
                        "status": "stale",
                        "latest_tag": "v0.9.0",
                    }
                ],
            }
            for name, rev in (("one", "v0.1.0"), ("two", "v0.2.0"))
        ]
        write_json(path, {"schema": 1, "generated_utc": stamp(0), "configs": configs})
        self.assertEqual(
            pin_reports.shared_upgrades(PRECOMMIT, path), "ruff-pre-commit -> v0.9.0 in 2 configs"
        )


if __name__ == "__main__":
    unittest.main()
