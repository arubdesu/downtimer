"""The pin audits' overrides: found by parent, read for roots and report path, run by identifier.

An override writes its report under its own identifier's cache directory, so a reader that
looks only under the public identifier never sees it. Every override, report and cache here is
a fixture under a scratch HOME.
"""

import json
import os
import plistlib
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional

import checks_git
import dtcommon
import pin_reports
import resolution_model
import resolutions
import resolvers_git

TERRAFORM = pin_reports.KIND_TERRAFORM
PRECOMMIT = pin_reports.KIND_PRECOMMIT


def write_report(path: str, kind: str, roots: List[str], age_hours: float = 1.0) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age_hours * 3600))
    with open(path, "w") as handle:
        json.dump(
            {
                "schema": 1,
                "kind": kind,
                "generated_utc": stamp,
                "roots": roots,
                "totals": {"pins": 0, "stale": 0},
                "findings": [],
            },
            handle,
        )


class OverrideCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-audit-override-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.join(self.root, "home")
        self.overrides = os.path.join(self.root, "RecipeOverrides")
        for directory in (
            self.overrides,
            os.path.join(self.home, "Documents/GitHub"),
            os.path.join(self.home, "Documents/work"),
        ):
            os.makedirs(directory)
        patcher = unittest.mock.patch.dict(os.environ, {"HOME": self.home})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.roots = ["~/Documents/GitHub", "~/Documents/work"]

    def write_override(
        self,
        filename: str,
        parent: str,
        inputs: Dict[str, Any],
        identifier: str = "local.audit.TerraformLockAudit",
    ) -> str:
        path = os.path.join(self.overrides, filename)
        with open(path, "wb") as handle:
            plistlib.dump(
                {"Identifier": identifier, "ParentRecipe": parent, "Input": inputs}, handle
            )
        return path

    def terraform_override(
        self,
        inputs: Optional[Dict[str, Any]] = None,
        filename: str = "TerraformLockAudit.audit.recipe",
    ) -> str:
        return self.write_override(
            filename,
            pin_reports.AUDIT_IDENTIFIERS[TERRAFORM],
            inputs if inputs is not None else {"LOCK_SEARCH_ROOTS": ", ".join(self.roots)},
        )

    def cache_report(self, identifier: str, kind: str = TERRAFORM) -> str:
        return os.path.join(
            self.home, "Library/AutoPkg/Cache", identifier, pin_reports.REPORT_FILENAMES[kind]
        )

    def public_report(self, kind: str = TERRAFORM) -> str:
        return os.path.expanduser(pin_reports.PUBLIC_REPORT_DEFAULTS[kind])


class FindingTheOverride(OverrideCase):
    def test_it_is_found_by_parent_whatever_the_file_is_called(self) -> None:
        path = self.terraform_override(filename="my-tf-audit.recipe")
        found = pin_reports.find_audit_override(TERRAFORM, [self.overrides])
        assert found is not None
        self.assertEqual(
            (found["path"], found["identifier"], found["roots"]),
            (path, "local.audit.TerraformLockAudit", self.roots),
        )

    def test_an_override_of_another_recipe_is_not_it(self) -> None:
        self.write_override(
            "Other.audit.recipe", "com.example.other.audit", {"LOCK_SEARCH_ROOTS": "~/x"}
        )
        self.assertIsNone(pin_reports.find_audit_override(TERRAFORM, [self.overrides]))

    def test_an_unreadable_file_is_skipped_not_raised(self) -> None:
        with open(os.path.join(self.overrides, "broken.recipe"), "w") as handle:
            handle.write("Identifier: local.yaml\n")
        self.assertIsNone(pin_reports.find_audit_override(TERRAFORM, [self.overrides]))

    def test_the_pre_commit_override_reads_its_own_roots_input(self) -> None:
        self.write_override(
            "PreCommitPinAudit.audit.recipe",
            pin_reports.AUDIT_IDENTIFIERS[PRECOMMIT],
            {"CONFIG_SEARCH_ROOTS": "~/a,~/b", "LOCK_SEARCH_ROOTS": "~/wrong"},
            identifier="local.audit.PreCommitPinAudit",
        )
        found = pin_reports.find_audit_override(PRECOMMIT, [self.overrides])
        assert found is not None
        self.assertEqual(found["roots"], ["~/a", "~/b"])


class WhereTheReportIs(OverrideCase):
    def resolved(self, config: Optional[Dict[str, Any]] = None) -> str:
        override = pin_reports.find_audit_override(TERRAFORM, [self.overrides])
        return os.path.expanduser(pin_reports.report_path_for(TERRAFORM, config or {}, override))

    def test_without_an_override_the_public_cache_is_read(self) -> None:
        write_report(self.public_report(), TERRAFORM, self.roots)
        self.assertEqual(self.resolved(), self.public_report())

    def test_an_override_report_is_read_from_its_own_identifiers_cache(self) -> None:
        # The defect this exists for: the override's report was never read.
        self.terraform_override()
        write_report(self.cache_report("local.audit.TerraformLockAudit"), TERRAFORM, self.roots)
        self.assertEqual(self.resolved(), self.cache_report("local.audit.TerraformLockAudit"))

    def test_the_overrides_report_path_input_is_a_candidate(self) -> None:
        chosen = os.path.join(self.root, "reports", "tf.json")
        self.terraform_override({"LOCK_SEARCH_ROOTS": "~/Documents/GitHub", "REPORT_PATH": chosen})
        write_report(chosen, TERRAFORM, self.roots)
        self.assertEqual(self.resolved(), chosen)

    def test_the_newest_report_wins(self) -> None:
        self.terraform_override()
        write_report(self.public_report(), TERRAFORM, self.roots)
        newer = self.cache_report("local.audit.TerraformLockAudit")
        write_report(newer, TERRAFORM, self.roots)
        os.utime(self.public_report(), (time.time() - 3600, time.time() - 3600))
        self.assertEqual(self.resolved(), newer)
        os.utime(newer, (time.time() - 7200, time.time() - 7200))
        self.assertEqual(self.resolved(), self.public_report())

    def test_with_nothing_on_disk_the_override_location_is_named(self) -> None:
        self.terraform_override()
        self.assertEqual(self.resolved(), self.cache_report("local.audit.TerraformLockAudit"))

    def test_a_configured_path_wins_and_the_public_default_counts_as_unset(self) -> None:
        self.terraform_override()
        write_report(self.cache_report("local.audit.TerraformLockAudit"), TERRAFORM, self.roots)
        explicit = {"git": {"pin_reports": {"terraform_report": "/elsewhere/tf.json"}}}
        self.assertEqual(self.resolved(explicit), "/elsewhere/tf.json")
        default = {
            "git": {"pin_reports": {"terraform_report": pin_reports.TERRAFORM_REPORT_DEFAULT}}
        }
        self.assertEqual(
            self.resolved(default), self.cache_report("local.audit.TerraformLockAudit")
        )

    def test_no_override_folders_configured_asks_autopkg_nothing(self) -> None:
        refuse = unittest.mock.patch.object(
            dtcommon, "read_user_domain", side_effect=AssertionError("asked autopkg")
        )
        with refuse:
            self.assertEqual(pin_reports.configured_override_dirs({}), [])
            pin_reports.summarize_for(TERRAFORM, {}, self.roots)

    def test_a_recheck_reads_the_report_the_light_read(self) -> None:
        self.terraform_override()
        write_report(self.cache_report("local.audit.TerraformLockAudit"), TERRAFORM, self.roots)
        with unittest.mock.patch.object(
            pin_reports, "configured_override_dirs", return_value=[self.overrides]
        ):
            path, _, _ = resolutions.backing_artifact(TERRAFORM, {}, "/x/status.json")
        self.assertEqual(path, self.cache_report("local.audit.TerraformLockAudit"))


class TheCommandsComposed(OverrideCase):
    def summary(self, roots: Optional[List[str]] = None) -> pin_reports.PinSummary:
        return pin_reports.summarize_for(
            TERRAFORM, {}, self.roots if roots is None else roots, [self.overrides]
        )

    def test_an_override_is_run_by_its_identifier(self) -> None:
        self.terraform_override(filename="anything.recipe")
        summary = self.summary()
        self.assertEqual(summary["refresh_command"], "autopkg run local.audit.TerraformLockAudit")
        self.assertEqual(summary["override_missing_roots"], [])

    def test_no_override_makes_one_and_keeps_the_oneoff_alternative(self) -> None:
        summary = self.summary()
        self.assertEqual(
            summary["refresh_command"], "autopkg make-override TerraformLockAudit.audit"
        )
        self.assertEqual(
            summary["oneoff_command"],
            "autopkg run TerraformLockAudit.audit -k "
            "'LOCK_SEARCH_ROOTS=~/Documents/GitHub, ~/Documents/work'",
        )

    def test_roots_the_override_does_not_search_are_named(self) -> None:
        self.terraform_override({"LOCK_SEARCH_ROOTS": "~/Documents/GitHub"})
        self.assertEqual(self.summary()["override_missing_roots"], ["~/Documents/work"])

    def rows(self) -> List[resolution_model.Resolution]:
        config: Dict[str, Any] = {
            "git": {
                "roots": self.roots,
                "toolchain_repos": self.roots,
                "pin_reports": {"enabled": True},
            }
        }
        summary = pin_reports.summarize_for(
            TERRAFORM, config, checks_git.pin_audit_roots(config), [self.overrides]
        )
        with (
            unittest.mock.patch.object(pin_reports, "recipe_resolves", return_value=(True, "")),
            unittest.mock.patch.object(resolvers_git, "read_autopkg_preferences", return_value={}),
        ):
            return resolvers_git.stale_report_resolution(summary, config)

    def test_the_row_without_an_override_says_how_to_make_and_fill_it(self) -> None:
        row = self.rows()[0]
        self.assertEqual(row["command"], "autopkg make-override TerraformLockAudit.audit")
        self.assertIn("set LOCK_SEARCH_ROOTS in it", row["detail"])
        self.assertIn("autopkg run local.audit.TerraformLockAudit", row["detail"])
        self.assertIn("-k 'LOCK_SEARCH_ROOTS=", row["command_note"])
        # Never blocking: the terraform category is quiet whatever the report's state.
        self.assertFalse(row["blocks_light"])

    def test_the_row_names_an_overrides_missing_roots(self) -> None:
        path = self.terraform_override({"LOCK_SEARCH_ROOTS": "~/Documents/GitHub"})
        row = self.rows()[0]
        self.assertEqual(row["command"], "autopkg run local.audit.TerraformLockAudit")
        self.assertIn("{} does not search ~/Documents/work".format(path), row["detail"])

    def test_a_covering_override_adds_no_guidance(self) -> None:
        self.terraform_override()
        row = self.rows()[0]
        self.assertNotIn("does not search", row["detail"])
        self.assertNotIn("No override", row["detail"])


if __name__ == "__main__":
    unittest.main()
