"""Pin rows hand over one exact command per config or lock, never a `<url>` placeholder.

Every report here is a fixture written in a temporary directory, with paths that contain spaces so
the quoting is exercised. The rows were measured against real reports first: 46 stale hook pins
and 19 provider pins arrived as two rows with no items and a template command, so nothing told
anybody which repo to open or what to type in it.
"""

import datetime
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List

import pin_reports
import resolvers_git
import toolchain_scope


def now_stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hook(url: str, rev: str, status: str, latest: str = "", error: str = "") -> Dict[str, Any]:
    owner_name = url.split("github.com/", 1)[-1]
    return {
        "repo": url,
        "github_repo": owner_name,
        "rev": rev,
        "status": status,
        "latest_tag": latest,
        "error": error,
        "hooks": ["a-hook"],
    }


def provider(
    source: str,
    version: str,
    status: str,
    in_major: str = "",
    stable: str = "",
    constraints: str = "",
) -> Dict[str, Any]:
    return {
        "source": source,
        "version": version,
        "status": status,
        "latest_in_major": in_major,
        "latest_stable": stable,
        "constraints": constraints,
    }


class PinWorkCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="dt pin work ")
        self.addCleanup(shutil.rmtree, self.root)
        self.repo = os.path.join(self.root, "My Repo")
        self.other = os.path.join(self.root, "other")
        self.module = os.path.join(self.root, "infra mod")
        self.only_major = os.path.join(self.root, "legacy")

    def write(self, name: str, document: Dict[str, Any]) -> str:
        path = os.path.join(self.root, name)
        document.setdefault("schema", pin_reports.SUPPORTED_SCHEMA)
        document.setdefault("generated_utc", now_stamp())
        document.setdefault("roots", [])
        with open(path, "w") as handle:
            json.dump(document, handle)
        return path

    def precommit_report(self) -> str:
        return self.write(
            "pre-commit.json",
            {
                "totals": {"pins": 6, "stale": 3, "errors": 2, "configs": 2},
                "configs": [
                    {
                        "path": os.path.join(self.repo, ".pre-commit-config.yaml"),
                        "pins": [
                            hook("https://github.com/psf/black", "24.1.0", "stale", "26.10.1"),
                            # The same hook repo twice, as additional_dependencies variants appear.
                            hook("https://github.com/psf/black", "24.1.0", "stale", "26.10.1"),
                            hook("https://github.com/pycqa/flake8", "7.5.0", "current", "7.5.0"),
                            hook(
                                "https://github.com/pylint-dev/pylint",
                                "v2.17.2",
                                "error",
                                error="GitHub returned 403 for pylint-dev/pylint releases",
                            ),
                        ],
                    },
                    {
                        "path": os.path.join(self.other, "hooks.yaml"),
                        "pins": [
                            hook(
                                "https://github.com/astral-sh/ruff-pre-commit",
                                "v0.1.0",
                                "stale",
                                "v0.17.3",
                            ),
                            hook(
                                "https://github.com/pylint-dev/pylint",
                                "v3.0.0",
                                "error",
                                error="GitHub returned 403 for pylint-dev/pylint releases",
                            ),
                        ],
                    },
                ],
            },
        )

    def terraform_report(self) -> str:
        return self.write(
            "terraform.json",
            {
                "totals": {"pins": 5, "stale": 2, "major_behind": 2, "locks": 2},
                "locks": [
                    {
                        "path": os.path.join(self.module, ".terraform.lock.hcl"),
                        "pins": [
                            provider(
                                "registry.terraform.io/hashicorp/aws",
                                "6.40.0",
                                "stale",
                                "6.71.0",
                                "6.71.0",
                                "~> 6.0",
                            ),
                            provider(
                                "registry.terraform.io/hashicorp/null",
                                "3.2.4",
                                "stale",
                                "3.3.2",
                                "3.3.2",
                                ">= 3.0.0",
                            ),
                            provider(
                                "registry.terraform.io/datadog/datadog",
                                "3.91.0",
                                "major_behind",
                                "3.91.0",
                                "4.27.0",
                                "~> 3.0",
                            ),
                            provider(
                                "terraform.example.com/team/private", "1.0.0", "unchecked_host"
                            ),
                        ],
                    },
                    {
                        "path": os.path.join(self.only_major, ".terraform.lock.hcl"),
                        "pins": [
                            provider(
                                "registry.terraform.io/hashicorp/tfe",
                                "0.58.1",
                                "major_behind",
                                "0.58.1",
                                "0.82.0",
                                ">= 0.53.0",
                            ),
                        ],
                    },
                ],
            },
        )


class PreCommitWork(PinWorkCase):
    def test_one_item_per_config_with_every_stale_hook_on_one_quoted_line(self) -> None:
        work = pin_reports.precommit_work(self.precommit_report())
        self.assertEqual([entry["directory"] for entry in work], [self.repo, self.other])
        self.assertEqual(
            work[0]["pin_command"],
            "cd '{}' && pre-commit autoupdate --repo https://github.com/psf/black && "
            "pre-commit install-hooks".format(self.repo),
        )
        self.assertEqual(
            work[0]["name"], "My Repo: black 24.1.0 -> 26.10.1; black 24.1.0 -> 26.10.1"
        )

    def test_a_config_not_at_the_default_name_is_named_to_both_commands(self) -> None:
        work = pin_reports.precommit_work(self.precommit_report())
        self.assertEqual(
            work[1]["pin_command"],
            "cd {} && pre-commit autoupdate -c hooks.yaml "
            "--repo https://github.com/astral-sh/ruff-pre-commit && "
            "pre-commit install-hooks -c hooks.yaml".format(pin_reports.shell_argument(self.other)),
        )

    def test_current_and_unread_pins_are_never_in_a_bump(self) -> None:
        commands = " ".join(
            entry["pin_command"] for entry in pin_reports.precommit_work(self.precommit_report())
        )
        self.assertNotIn("flake8", commands)
        self.assertNotIn("pylint", commands)

    def test_a_config_outside_the_scope_gets_no_item(self) -> None:
        scope = toolchain_scope.scope_of({"git": {"toolchain_repos": [self.repo]}})
        work = pin_reports.precommit_work(self.precommit_report(), scope)
        self.assertEqual([entry["directory"] for entry in work], [self.repo])


class TerraformWork(PinWorkCase):
    def test_stale_providers_of_a_lock_share_one_upgrade_then_lock_command(self) -> None:
        bumps = pin_reports.terraform_work(self.terraform_report())
        self.assertEqual(len(bumps), 1)
        self.assertEqual(bumps[0]["directory"], self.module)
        self.assertEqual(
            bumps[0]["pin_command"],
            "terraform '-chdir={0}' init -upgrade -backend=false && "
            "terraform '-chdir={0}' providers lock -platform=darwin_arm64 "
            "-platform=linux_amd64".format(self.module),
        )

    def test_a_major_line_behind_is_in_no_item(self) -> None:
        # No command moves it, so it is hidden: decision *A pre-commit or Terraform item is shown
        # only when downtimer knows its fix*.
        rendered = json.dumps(pin_reports.terraform_work(self.terraform_report()))
        self.assertNotIn("datadog", rendered)
        self.assertNotIn(self.only_major, rendered)

    def test_a_private_registry_pin_is_in_no_item(self) -> None:
        rendered = json.dumps(pin_reports.terraform_work(self.terraform_report()))
        self.assertNotIn("terraform.example.com", rendered)


class Rows(PinWorkCase):
    """The rows the window shows, built from the fixture reports, every repo opted in."""

    def rows(self, kind: str, path: str) -> List[Dict[str, Any]]:
        rows, self.hidden = self.resolved(kind, path)
        return rows

    def resolved(self, kind: str, path: str) -> Any:
        config: Dict[str, Any] = {"git": {"pin_reports": {}, "toolchain_repos": [self.root]}}
        summary = pin_reports.summarize(kind, path, 168.0, scope=toolchain_scope.scope_of(config))
        resolver = (
            resolvers_git.resolve_terraform
            if kind == pin_reports.KIND_TERRAFORM
            else resolvers_git.resolve_precommit
        )
        with (
            unittest.mock.patch.object(pin_reports, "summarize_for", return_value=summary),
            unittest.mock.patch.object(resolvers_git, "resolve_precommit_cache", return_value=[]),
        ):
            rows, hidden = resolver(config)
        return [dict(row) for row in rows], hidden

    def test_the_stale_terraform_row_has_an_item_per_lock_and_no_template(self) -> None:
        rows = self.rows(pin_reports.KIND_TERRAFORM, self.terraform_report())
        stale = next(row for row in rows if "behind the registry" in row["title"])
        self.assertEqual(stale["title"], "2 provider pins behind the registry")
        self.assertEqual(stale["command"], "")
        self.assertEqual([entry["path"] for entry in stale["items"]], [self.module])
        self.assertNotIn("<source>", json.dumps(rows))

    def test_major_lines_and_a_private_registry_are_counted_not_shown(self) -> None:
        rows = self.rows(pin_reports.KIND_TERRAFORM, self.terraform_report())
        self.assertEqual(len(rows), 1, [row["title"] for row in rows])
        self.assertEqual(self.hidden, 3)
        self.assertIn(
            "3 items were not shown here because their fix is not known yet.", rows[0]["detail"]
        )

    def test_no_terraform_row_blocks(self) -> None:
        rows = self.rows(pin_reports.KIND_TERRAFORM, self.terraform_report())
        self.assertEqual({row["blocks_light"] for row in rows}, {False})

    def test_the_stale_hook_row_has_an_item_per_config_and_no_template(self) -> None:
        rows = self.rows(pin_reports.KIND_PRECOMMIT, self.precommit_report())
        stale = next(row for row in rows if "behind upstream" in row["title"])
        self.assertEqual([entry["path"] for entry in stale["items"]], [self.repo, self.other])
        self.assertTrue(all(entry["command"] for entry in stale["items"]))
        self.assertNotIn("<url>", stale["command"])

    def test_unread_pins_are_counted_on_the_stale_row_not_given_one(self) -> None:
        rows = self.rows(pin_reports.KIND_PRECOMMIT, self.precommit_report())
        self.assertFalse(any("could not be read" in row["title"] for row in rows))
        self.assertEqual(self.hidden, 2)
        self.assertIn("2 items were not shown", rows[0]["detail"])
        self.assertFalse(rows[0]["blocks_light"])

    def test_nothing_hidden_says_nothing_about_it(self) -> None:
        path = self.write(
            "answered.json",
            {
                "totals": {"pins": 1, "stale": 1, "errors": 0, "configs": 1},
                "configs": [
                    {
                        "path": os.path.join(self.repo, ".pre-commit-config.yaml"),
                        "pins": [
                            hook("https://github.com/psf/black", "24.1.0", "stale", "26.10.1"),
                        ],
                    }
                ],
            },
        )
        rows = self.rows(pin_reports.KIND_PRECOMMIT, path)
        self.assertEqual(self.hidden, 0)
        self.assertFalse(any("not shown" in row["detail"] for row in rows))


class HookCacheChecker(unittest.TestCase):
    """The cache row offers the configured checker, and says the tools are unmeasured without it.

    `GitPreCommitCheckerPath` has no default, so on most Macs the `entry:` tools are measured by
    nothing; the row must say so rather than drop out and read as nothing to check.
    """

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer hook cache ")
        self.addCleanup(shutil.rmtree, self.root, True)
        database = os.path.join(self.root, "db.db")
        connection = sqlite3.connect(database)
        connection.execute("create table repos (repo text, ref text)")
        connection.executemany(
            "insert into repos values (?, ?)",
            [("https://github.com/a/hooks", "v1"), ("https://github.com/a/hooks", "v2")],
        )
        connection.commit()
        connection.close()
        patcher = unittest.mock.patch.object(resolvers_git, "PRECOMMIT_CACHE_DB", database)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.checker = os.path.join(self.root, "check tools.py")

    def row(self, checker_path: str) -> Dict[str, Any]:
        config = {"git": {"precommit_checker_path": checker_path}}
        (only,) = resolvers_git.resolve_precommit_cache(config)
        self.assertFalse(only["blocks_light"])
        return dict(only)

    def test_unset_offers_nothing_and_points_at_the_hook_tool_rows(self) -> None:
        row = self.row("")
        self.assertEqual(row["command"], "")
        self.assertIn("No pre-commit tool checker of your own is configured", row["detail"])
        self.assertIn("hook tool rows", row["detail"])
        self.assertIn("GitPreCommitCheckerPath", row["command_note"])

    def test_a_configured_checker_that_is_missing_is_said(self) -> None:
        row = self.row(self.checker)
        self.assertEqual(row["command"], "")
        self.assertIn("does not exist.", row["detail"])

    def test_a_configured_checker_is_offered_quoted(self) -> None:
        with open(self.checker, "w") as handle:
            handle.write("")
        row = self.row(self.checker)
        self.assertEqual(row["command"], "cd <repo> && '{}'".format(self.checker))
        self.assertNotIn("not measured", row["detail"])
        self.assertTrue(row["spends_credentials"])


if __name__ == "__main__":
    unittest.main()
