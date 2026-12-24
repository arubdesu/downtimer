"""Pre-commit and Terraform findings fail no light, come only from ticked repos, and show only items
with a known fix.

Decisions *Pre-commit and Terraform findings never fail a light, and a repo is checked only when
ticked* and *A pre-commit or Terraform item is shown only when downtimer knows its fix*, and the
`topics` each `git-repos.json` record carries for the Repositories tab's switches. Every repo,
report and interpreter is built in a temporary directory under `recheck_scenes.Scene.isolated`.
"""

import contextlib
import datetime
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, cast

import categories
import checks_git
import dtcommon
import hook_tools
import pin_reports
import resolvers_git
import toolchain_scope
from recheck_scenes import Scene

TERRAFORM = pin_reports.KIND_TERRAFORM
PRECOMMIT = pin_reports.KIND_PRECOMMIT
QUIET = (TERRAFORM, PRECOMMIT)
# A hook whose tool is looked for on the configured search path, as a `language: system` hook is.
HOOK_CONFIG = """\
repos:
  - repo: local
    hooks:
      - id: pylint
        entry: pylint
        language: system
"""


def stamp(hours_old: float) -> str:
    moment = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours_old)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def terraform_pin(status: str) -> Dict[str, Any]:
    return {
        "source": "registry.terraform.io/hashicorp/aws",
        "version": "5.0.0",
        "status": status,
        "latest_in_major": "5.1.0",
        "latest_stable": "6.0.0",
    }


def precommit_pin(status: str) -> Dict[str, Any]:
    return {
        "repo": "https://github.com/pre-commit/pre-commit-hooks",
        "github_repo": "pre-commit/pre-commit-hooks",
        "rev": "v4.0.0",
        "status": status,
        "latest_tag": "v5.0.0",
        "hooks": ["end-of-file-fixer"],
    }


def write_report(path: str, kind: str, entries: Dict[str, List[str]], hours_old: float) -> str:
    """An auditor's report: each config or lock path with its pins' statuses, `hours_old`."""
    pin = terraform_pin if kind == TERRAFORM else precommit_pin
    section = "locks" if kind == TERRAFORM else "configs"
    body: Dict[str, Any] = {
        "schema": pin_reports.SUPPORTED_SCHEMA,
        "generated_utc": stamp(hours_old),
        # Totals as the auditor writes them; `pin_reports.scoped` recounts over the ticked repos.
        "totals": {"pins": 0, "stale": 0, "errors": 0, section: len(entries)},
        section: [
            {"path": entry, "pins": [pin(status) for status in statuses]}
            for entry, statuses in entries.items()
        ],
    }
    with open(path, "w") as handle:
        json.dump(body, handle)
    return path


@contextlib.contextmanager  # a context manager so the redirect ends with the call it covers
def quietly() -> Generator[None, None, None]:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield


class SceneCase(unittest.TestCase):
    """A scratch Mac with one committed, pushed repo under the light's root."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-toolchain-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.scene = Scene(self.root)
        self.github = os.path.join(self.root, "GitHub")
        os.makedirs(self.github)
        self.scene.config["git"]["roots"] = [self.github]
        isolated = self.scene.isolated()
        isolated.__enter__()
        self.addCleanup(isolated.__exit__, None, None, None)
        self.repo = self.scene.repository("project", self.github, branch="main")
        self.reports = {kind: os.path.join(self.root, kind + "-report.json") for kind in QUIET}
        self.scene.config["git"].update(
            toolchain_repos=[self.repo],
            pin_reports={
                "enabled": True,
                "max_report_age_hours": 168.0,
                "terraform_report": self.reports[TERRAFORM],
                "precommit_report": self.reports[PRECOMMIT],
            },
        )

    def report(self, kind: str, statuses: List[str], hours_old: float = 1.0) -> None:
        name = ".terraform.lock.hcl" if kind == TERRAFORM else ".pre-commit-config.yaml"
        entry = os.path.join(self.repo, "modules", "network", name)
        write_report(self.reports[kind], kind, {entry: statuses}, hours_old)

    def publish(self) -> Dict[str, Any]:
        with quietly():
            self.scene.publish_light_view()
        with open(self.scene.report_path) as handle:
            report: Dict[str, Any] = json.load(handle)
        return report

    def commit(self, relative: str, text: str) -> None:
        """A file committed and pushed, so the repo stays clean and level for the light."""
        with open(os.path.join(self.repo, relative), "w") as handle:
            handle.write(text)
        self.scene.git(self.repo, "add", relative)
        self.scene.git(self.repo, "commit", "--quiet", "-m", "add " + relative)
        self.scene.git(self.repo, "push", "--quiet")


class NeverFailsALight(SceneCase):
    def test_both_categories_are_quiet(self) -> None:
        by_key = {entry["key"]: entry for entry in categories.CATEGORIES}
        for key in QUIET:
            with self.subTest(category=key):
                self.assertFalse(by_key[key]["blocks"], "{} can block a light".format(key))
                self.assertIn(key, categories.QUIET_CATEGORIES)

    def test_the_git_light_passes_with_stale_pins_an_old_report_and_a_gone_interpreter(
        self,
    ) -> None:
        self.report(TERRAFORM, ["stale"])
        self.report(PRECOMMIT, ["stale"], hours_old=400.0)
        self.commit(hook_tools.CONFIG_NAME, HOOK_CONFIG)
        search_path = os.path.join(self.root, "path-bin")
        os.makedirs(search_path)
        tool = os.path.join(search_path, "pylint")
        with open(tool, "w") as handle:
            handle.write("#!{}\nprint('x')\n".format(os.path.join(self.root, "gone", "python3")))
        os.chmod(tool, os.stat(tool).st_mode | stat.S_IXUSR)
        self.scene.config["autopkg"]["cli_search_path"] = [search_path]
        with quietly():
            light = checks_git.check_git(self.scene.config)
        self.assertTrue(light["passed"], "the git light failed: {}".format(light["summary"]))
        self.assertEqual(light["failures"], [])
        # The findings were seen, so the pass is not over nothing.
        self.assertIn("1 terraform pin behind", light["summary"])
        self.assertIn("interpreter gone", light["summary"])

    def test_no_row_in_either_category_blocks(self) -> None:
        self.report(TERRAFORM, ["stale"])
        self.report(PRECOMMIT, ["stale"], hours_old=400.0)
        rows = self.publish()["resolutions"]
        for key in QUIET:
            with self.subTest(category=key):
                mine = [row for row in rows if row["category"] == key]
                self.assertTrue(mine, "the fixture has to give {} a row".format(key))
                blocking = [row["title"] for row in mine if row["blocks_light"]]
                self.assertEqual(blocking, [], "{} rows block a light".format(key))


class OnlyTickedRepos(SceneCase):
    def test_no_repo_ticked_yields_no_rows(self) -> None:
        self.report(TERRAFORM, ["stale"])
        self.report(PRECOMMIT, ["stale"])
        self.scene.config["git"]["toolchain_repos"] = []
        report = self.publish()
        found = [row["title"] for row in report["resolutions"] if row["category"] in QUIET]
        self.assertEqual(found, [], "rows from a repo nobody ticked")
        self.assertFalse(set(QUIET) & set(report["checked"]), "called examined with none ticked")

    def test_a_lock_nested_under_a_ticked_repo_gives_a_row(self) -> None:
        self.report(TERRAFORM, ["stale"])
        self.report(PRECOMMIT, ["stale"])
        rows = self.publish()["resolutions"]
        for key in QUIET:
            with self.subTest(category=key):
                self.assertTrue(any(row["category"] == key for row in rows), "no row for " + key)

    def test_a_sibling_sharing_the_prefix_is_not_ticked(self) -> None:
        sibling = self.repo + "bar"
        write_report(
            self.reports[TERRAFORM],
            TERRAFORM,
            {os.path.join(sibling, ".terraform.lock.hcl"): ["stale"]},
            1.0,
        )
        in_scope = toolchain_scope.scope_of(self.scene.config)
        self.assertTrue(in_scope(os.path.join(self.repo, "a", "b.hcl")))
        self.assertTrue(in_scope(self.repo))
        self.assertFalse(in_scope(sibling), "{} read as under {}".format(sibling, self.repo))
        rows, _ = resolvers_git.resolve_terraform(self.scene.config)
        self.assertEqual([row["title"] for row in rows], [], "a sibling's pins were shown")


class OnlyAKnownFixIsShown(SceneCase):
    def test_hidden_and_unknown_statuses_are_counted_apart_from_the_pins(self) -> None:
        statuses = ["stale", "current", "major_behind", "ahead", "no_such_status"]
        self.report(TERRAFORM, statuses)
        with quietly():
            report, error = pin_reports.load_report(
                self.reports[TERRAFORM], TERRAFORM, toolchain_scope.scope_of(self.scene.config)
            )
        self.assertEqual(error, "")
        self.assertEqual(
            {key: report["totals"][key] for key in ("pins", "stale", "hidden")},
            {"pins": 5, "stale": 1, "hidden": 3},
            "major_behind, ahead and an unknown status are the hidden three",
        )

    def test_hidden_items_are_out_of_the_total_and_said_in_one_sentence(self) -> None:
        self.report(TERRAFORM, ["stale", "current", "major_behind", "unchecked_host"])
        with quietly():
            summary = pin_reports.summarize_for(
                TERRAFORM, self.scene.config, scope=toolchain_scope.scope_of(self.scene.config)
            )
            rows, hidden = resolvers_git.resolve_terraform(self.scene.config)
        self.assertEqual((summary["total_pins"], summary["hidden_pins"]), (2, 2))
        self.assertEqual(hidden, 2)
        self.assertEqual([row["count"] for row in rows], [1], "only the stale pin is a row's")
        self.assertIn(
            "2 items were not shown here because their fix is not known yet.", rows[0]["detail"]
        )

    def test_a_category_whose_every_item_is_hidden_is_not_called_checked(self) -> None:
        self.report(TERRAFORM, ["major_behind", "ahead"])
        self.report(PRECOMMIT, ["current"])
        report = self.publish()
        self.assertNotIn(TERRAFORM, report["checked"], "hidden-only read as checked and clean")
        self.assertIn(PRECOMMIT, report["checked"], "a clean category is still checked")
        self.report(TERRAFORM, ["major_behind", "stale"])
        self.assertIn(TERRAFORM, self.publish()["checked"])


class Topics(SceneCase):
    def records(self) -> List[Dict[str, Any]]:
        return [{"name": "project", "path": self.repo}, {"name": "other", "path": self.other}]

    def setUp(self) -> None:
        super().setUp()
        # A sibling sharing the ticked repo's prefix, with no config and no lock of its own.
        self.other = os.path.join(self.github, "projectbar")
        os.makedirs(self.other)

    def annotate(self) -> List[Dict[str, Any]]:
        records = self.records()
        with unittest.mock.patch.object(dtcommon, "log"):
            toolchain_scope.annotate_topics(self.scene.config, records)
        return records

    def test_pre_commit_comes_from_the_config_at_the_top(self) -> None:
        self.commit(hook_tools.CONFIG_NAME, HOOK_CONFIG)
        topics = {record["name"]: record["topics"] for record in self.annotate()}
        self.assertEqual(topics, {"project": [toolchain_scope.TOPIC_PRECOMMIT], "other": []})

    def test_terraform_comes_from_the_report_when_it_walked_every_root(self) -> None:
        # Listed by the report and absent on disk, so only the report can have named it.
        lock = os.path.join(self.repo, "deep", "stack", ".terraform.lock.hcl")
        write_report(self.reports[TERRAFORM], TERRAFORM, {lock: ["current"]}, 1.0)
        self.add_roots(self.reports[TERRAFORM], [self.github])
        with quietly():
            locks, source = toolchain_scope.terraform_locks(self.scene.config, [self.github])
        self.assertEqual((locks, source), ([lock], toolchain_scope.LOCKS_FROM_REPORT))
        topics = {record["name"]: record["topics"] for record in self.annotate()}
        self.assertEqual(topics, {"project": [toolchain_scope.TOPIC_TERRAFORM], "other": []})

    def test_the_walk_answers_when_the_report_missed_a_root(self) -> None:
        lock = os.path.join(self.repo, "infra", ".terraform.lock.hcl")
        os.makedirs(os.path.dirname(lock))
        with open(lock, "w") as handle:
            handle.write("# lock\n")
        write_report(self.reports[TERRAFORM], TERRAFORM, {}, 1.0)
        self.add_roots(self.reports[TERRAFORM], [os.path.join(self.root, "elsewhere")])
        with quietly():
            locks, source = toolchain_scope.terraform_locks(self.scene.config, [self.github])
        self.assertEqual((locks, source), ([lock], toolchain_scope.LOCKS_FROM_WALK))

    def add_roots(self, path: str, roots: List[str]) -> None:
        with open(path) as handle:
            body = json.load(handle)
        body["roots"] = roots
        with open(path, "w") as handle:
            json.dump(body, handle)


class ThePipLine(unittest.TestCase):
    def tool(self, **fields: str) -> hook_tools.HookTool:
        values: Dict[str, Any] = {
            "repo": "/r",
            "config": "/r/.pre-commit-config.yaml",
            "hook": "lint",
            "name": "linttool",
            "state": hook_tools.STATE_BEHIND,
            "path": "/r/.venv/bin/linttool",
            "found_in": "/r/.venv/bin",
            "version": "1.0",
            "version_source": "record",
            "distribution": "linttool",
            "venv": "/r/.venv",
            "upstream": "2.0",
            "upstream_fetched_epoch": 0,
            "interpreter": "/r/.venv/bin/python",
            "note": "",
        }
        values.update(fields)
        # A cast: every key is filled above, and `fields` only replaces some of them.
        return cast(hook_tools.HookTool, values)

    def test_a_pip_line_needs_the_virtualenv_and_the_distribution(self) -> None:
        self.assertEqual(
            hook_tools.pip_command(self.tool()), "/r/.venv/bin/python -m pip install -U linttool"
        )
        for missing in ("venv", "distribution"):
            with self.subTest(missing=missing):
                tool = self.tool(**{missing: ""})
                self.assertEqual(hook_tools.pip_command(tool), "", "a pip line without " + missing)
                self.assertFalse(hook_tools.shown(tool))
                self.assertEqual(hook_tools.hidden([tool]), 1)
        self.assertEqual(hook_tools.pip_command(self.tool(state=hook_tools.STATE_CURRENT)), "")


if __name__ == "__main__":
    unittest.main()
