"""Light 2 and its window agree: every reason it fails for has a blocking row that closes it.

Two failures this pins, both measured from the operator's documents on 2026-10-22:

- Six dirty recipe forks failed the light under `git-repos`, while the duplicate resolver,
  which takes precedence for them, filed them non-blocking: a failing light with nothing in the
  window to act on.
- Both pin reports were past `GitMaxReportAgeHours`, and the row's command, the bare
  `autopkg run`, audits ~/Documents/GitHub, where none of that machine's Terraform locks are.
  Since 2026-12-21 an old report fails nothing (decision *Pre-commit and Terraform findings
  never fail a light, and a repo is checked only when ticked*); its row still hands over the
  command that works as copied.

The end-to-end cases run `check_git` over real repositories in a `recheck_scenes.Scene`, publish
what it wrote the way a light does, and check both documents against
`test_light_promise.disagreements`.
"""

import contextlib
import datetime
import io
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, Generator, List, Optional, Sequence

import artifacts
import checks_git
import dtcommon
import host_guard
import pin_reports
import resolutions
import resolvers_git
import test_classification
import test_light_promise
from recheck_scenes import Scene

TERRAFORM = pin_reports.KIND_TERRAFORM
PRECOMMIT = pin_reports.KIND_PRECOMMIT
AUTOPKG_DOMAIN = "com.github.autopkg"
REPO_DIRECTORY = "com.github.autopkg." + pin_reports.AUDIT_RECIPE_REPO
# Where each recipe lives inside the repo, as arubdesu-recipes lays them out.
RECIPE_FILES = {
    TERRAFORM: "Terraform/TerraformLockAudit.audit.recipe",
    PRECOMMIT: "PreCommit/PreCommitPinAudit.audit.recipe",
}
RESOLVERS = {TERRAFORM: resolvers_git.resolve_terraform, PRECOMMIT: resolvers_git.resolve_precommit}


def stamp(hours_old: float) -> str:
    moment = dtcommon.utc_now() - datetime.timedelta(hours=hours_old)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def write_report(path: str, kind: str, hours_old: float, roots: List[str]) -> None:
    """An auditor's report with nothing behind, `hours_old`, saying it walked `roots`."""
    body: Dict[str, Any] = {
        "schema": pin_reports.SUPPORTED_SCHEMA,
        "generated_utc": stamp(hours_old),
        "roots": roots,
    }
    if kind == TERRAFORM:
        body.update(
            totals={"pins": 0, "stale": 0, "major_behind": 0, "errors": 0, "locks": 0}, locks=[]
        )
    else:
        body.update(totals={"pins": 0, "stale": 0, "errors": 0, "configs": 0}, configs=[])
    with open(path, "w") as handle:
        json.dump(body, handle)


def write_recipe_map(map_path: str, repo: str, resolvable: bool) -> None:
    """autopkg's recipe map, naming both audits when `resolvable`, and the files it names."""
    shortnames: Dict[str, str] = {}
    for kind, relative in RECIPE_FILES.items():
        recipe = os.path.join(repo, relative)
        os.makedirs(os.path.dirname(recipe), exist_ok=True)
        pathlib.Path(recipe).write_text("<plist/>\n")
        if resolvable:
            shortnames[pin_reports.AUDIT_RECIPES[kind]] = recipe
    with open(map_path, "w") as handle:
        json.dump(
            {"schema_version": 1, "identifiers": {}, "overrides": {}, "shortnames": shortnames},
            handle,
        )


@contextlib.contextmanager  # a context manager so the redirect ends with the call it covers
def quietly() -> Generator[None, None, None]:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield


class PinGate(unittest.TestCase):
    """Fresh, old, missing and partial reports, each with the recipe resolvable and not.

    The row exists exactly when the report is not evidence about now, never blocks, and the
    light's details say the same; the light has no reason for it in any cell.
    """

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-pins-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = os.path.join(self.root, "home")
        for relative in ("Documents/GitHub", "Documents/work", "Library/AutoPkg/RecipeRepos"):
            os.makedirs(os.path.join(self.home, relative))
        # `~` in the configured roots, the recipe repos and the pre-commit cache all resolve
        # under the fixture, so nothing here reads the Mac running the suite.
        for patcher in (
            unittest.mock.patch.dict(os.environ, {"HOME": self.home}),
            unittest.mock.patch.object(dtcommon, "read_user_domain", self.read_domain),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.repo = os.path.join(self.home, "Library/AutoPkg/RecipeRepos", REPO_DIRECTORY)
        self.map_path = os.path.join(self.root, "recipe_map.json")
        self.preferences: Dict[str, Any] = {
            "RECIPE_MAP_PATH": self.map_path,
            "RECIPE_REPOS": {self.repo: {}},
        }
        self.reports = {kind: os.path.join(self.root, kind + ".json") for kind in RECIPE_FILES}
        self.covered = ["~/Documents/GitHub", "~/Documents/work"]
        self.config: Dict[str, Any] = {
            "status_path": os.path.join(self.root, "support", "status.json"),
            "git": {
                # The recipe repos are walked by the light and not audited; a root that does not
                # exist is not handed to the auditor either.
                "roots": self.covered + ["~/Library/AutoPkg/RecipeRepos", "~/Documents/gone"],
                "toolchain_repos": ["~/Documents/GitHub/repo"],
                "pin_reports": {
                    "enabled": True,
                    "max_report_age_hours": 168.0,
                    "terraform_report": self.reports[TERRAFORM],
                    "precommit_report": self.reports[PRECOMMIT],
                },
            },
        }

    def read_domain(self, domain: str, keys: Sequence[str]) -> Dict[str, Any]:
        # Built per call, because `self.preferences` is assigned after the patch starts.
        return host_guard.preference_reader({AUTOPKG_DOMAIN: self.preferences})(domain, keys)

    def arrange(self, kind: str, state: str, resolvable: bool) -> None:
        write_recipe_map(self.map_path, self.repo, resolvable)
        for path in self.reports.values():
            if os.path.exists(path):
                os.unlink(path)
        other = PRECOMMIT if kind == TERRAFORM else TERRAFORM
        write_report(self.reports[other], other, 1.0, self.covered)
        if state == "fresh":
            write_report(self.reports[kind], kind, 1.0, self.covered)
        elif state == "old":
            write_report(self.reports[kind], kind, 180.0, self.covered)
        elif state == "partial":
            # What the bare command writes: fresh, and blind to every root but the default.
            write_report(self.reports[kind], kind, 1.0, ["~/Documents/GitHub"])

    def details(self, kind: str) -> List[str]:
        """The light's detail lines for `kind`'s report, from its header to the next one."""
        with quietly():
            _, lines, _ = checks_git.inspect_toolchain_pins(self.config)
        start = next(index for index, line in enumerate(lines) if line.startswith("--- " + kind))
        rest = lines[start + 1 :]
        end = next((index for index, line in enumerate(rest) if line.startswith("--- ")), None)
        return rest[:end]

    def report_rows(self, kind: str) -> List[Dict[str, Any]]:
        rows, _ = RESOLVERS[kind](self.config)
        return [dict(entry) for entry in rows if "not been measured recently" in entry["title"]]

    def expected_command(self, kind: str) -> str:
        # No override in this fixture, so the first step is making one.
        return "autopkg make-override {}".format(pin_reports.AUDIT_RECIPES[kind])

    def expected_oneoff(self, kind: str) -> str:
        return "autopkg run {} -k '{}=~/Documents/GitHub, ~/Documents/work'".format(
            pin_reports.AUDIT_RECIPES[kind], pin_reports.ROOTS_INPUTS[kind]
        )

    def test_the_grid(self) -> None:
        for kind in (TERRAFORM, PRECOMMIT):
            for state in ("fresh", "old", "missing", "partial"):
                for resolvable in (True, False):
                    with self.subTest(kind=kind, state=state, resolvable=resolvable):
                        self.arrange(kind, state, resolvable)
                        rows = self.report_rows(kind)
                        said = any("not measured recently" in line for line in self.details(kind))
                        self.assertEqual(said, state != "fresh")
                        self.assertEqual(len(rows), 0 if state == "fresh" else 1, rows)
                        if not rows:
                            continue
                        self.assertFalse(rows[0]["blocks_light"])
                        self.assertEqual(rows[0]["category"], kind)
                        if resolvable:
                            self.assertEqual(rows[0]["command"], self.expected_command(kind))
                            self.assertIn(self.expected_oneoff(kind), rows[0]["command_note"])
                            self.assertIn(
                                pin_reports.MADE_OVERRIDE_IDENTIFIERS[kind], rows[0]["detail"]
                            )
                        else:
                            self.assertEqual(
                                rows[0]["command"], "autopkg repo-update arubdesu-recipes"
                            )
                            self.assertIn("not in autopkg's recipe map", rows[0]["detail"])

    def test_an_unconfigured_repo_is_offered_repo_add_instead(self) -> None:
        self.arrange(TERRAFORM, "old", resolvable=False)
        self.preferences["RECIPE_REPOS"] = {}
        rows = self.report_rows(TERRAFORM)
        self.assertEqual(rows[0]["command"], "autopkg repo-add arubdesu-recipes")
        self.assertFalse(rows[0]["blocks_light"])

    def test_a_recipe_the_map_names_but_the_disk_lost_does_not_resolve(self) -> None:
        self.arrange(TERRAFORM, "old", resolvable=True)
        os.unlink(os.path.join(self.repo, RECIPE_FILES[TERRAFORM]))
        self.assertIn("which is gone", self.report_rows(TERRAFORM)[0]["detail"])

    def test_no_repo_ticked_reads_no_report(self) -> None:
        self.arrange(TERRAFORM, "old", resolvable=True)
        self.config["git"]["toolchain_repos"] = []
        with quietly():
            enabled, lines, fragment = checks_git.inspect_toolchain_pins(self.config)
        self.assertEqual((enabled, fragment), (False, ""))
        self.assertIn("GitToolchainRepos", lines[0])

    def test_only_the_pre_commit_audit_spends_a_credential(self) -> None:
        self.arrange(TERRAFORM, "old", resolvable=True)
        write_report(self.reports[PRECOMMIT], PRECOMMIT, 180.0, self.covered)
        terraform, precommit = self.report_rows(TERRAFORM)[0], self.report_rows(PRECOMMIT)[0]
        self.assertFalse(terraform["spends_credentials"])
        self.assertTrue(precommit["spends_credentials"])
        self.assertIn("GITHUB_TOKEN", precommit["command_note"])

    def test_old_pins_are_not_judged_from_an_old_report(self) -> None:
        # Stale pins in a report past its age are evidence about the past: the summary fragment
        # says "not measured recently", never a count of pins behind.
        self.arrange(TERRAFORM, "old", resolvable=True)
        with quietly():
            _, _, fragment = checks_git.inspect_toolchain_pins(self.config)
        self.assertIn("terraform pins not measured recently", fragment)
        self.assertNotIn("terraform pin behind", fragment)


class TheCommandWorksAsCopied(unittest.TestCase):
    """The roots are values off the configuration, so the line is quoted per argument."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-pin-command-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.hostile = os.path.join(self.root, "my repos $(touch PWNED)")
        self.plain = os.path.join(self.root, "plain")
        self.comma = os.path.join(self.root, "a,b")
        for path in (self.hostile, self.plain, self.comma):
            os.makedirs(path)

    def command(self) -> str:
        config = {"git": {"roots": [self.plain, self.hostile, self.comma]}}
        roots = checks_git.pin_audit_roots(config)
        return pin_reports.summarize(TERRAFORM, "/nonexistent.json", 1.0, roots)["oneoff_command"]

    def test_the_value_reaches_the_program_as_one_inert_argument(self) -> None:
        # A root containing a comma cannot be passed at all - the auditor splits on commas.
        expected = "LOCK_SEARCH_ROOTS={}, {}".format(self.plain, self.hostile)
        self.assertEqual(
            shlex.split(self.command()),
            ["autopkg", "run", "TerraformLockAudit.audit", "-k", expected],
        )
        # And through a real shell, the way the operator pastes it: printf stands in for
        # autopkg and must print the value untouched, with nothing executed along the way.
        line = self.command().replace("autopkg run TerraformLockAudit.audit -k", "printf %s")
        printed = subprocess.run(
            ["/bin/sh", "-c", line], cwd=self.root, capture_output=True, text=True, check=True
        ).stdout
        self.assertEqual(printed, expected)
        self.assertFalse(os.path.exists(os.path.join(self.root, "PWNED")))

    def test_no_roots_is_the_bare_command(self) -> None:
        summary = pin_reports.summarize(TERRAFORM, "/nonexistent.json", 1.0)
        self.assertEqual(summary["oneoff_command"], "autopkg run TerraformLockAudit.audit")
        self.assertEqual(
            summary["refresh_command"], "autopkg make-override TerraformLockAudit.audit"
        )

    def test_the_quoting_analyzer_reads_the_builder(self) -> None:
        # `oneoff_command` is a literal source to the analyzer wherever it is *read*, so the
        # place it is *built* has to be walked here or nothing checks it at all.
        analyzer = test_classification.ACommandHandedOverIsQuotedForTheShellThatReceivesIt()
        source = pathlib.Path(pin_reports.__file__).read_text()
        self.assertIn('"oneoff_command": shell_command(', source)
        self.assertEqual(analyzer.unquoted_commands(source=source, label="pin_reports.py"), [])
        unquoted = source.replace(
            'shell_argument("{}={}".format(ROOTS_INPUTS.get(kind, ""), ", ".join(roots)))',
            '"{}={}".format(ROOTS_INPUTS.get(kind, ""), ", ".join(roots))',
        )
        self.assertNotEqual(unquoted, source, "the builder moved; point this test at it")
        self.assertNotEqual(analyzer.unquoted_commands(source=unquoted, label="pin_reports.py"), [])


class SceneCase(unittest.TestCase):
    """A scratch machine with light 2 run for real over it."""

    templates = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each repository a scene asks for is built here once and copied into every scene.
        cls.templates = tempfile.mkdtemp(prefix="downtimer-light-two-templates-")
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-light-two-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.scene = Scene(self.root, self.templates)
        self.github = os.path.join(self.root, "GitHub")
        os.makedirs(self.github)
        self.scene.config["git"]["roots"] = [self.github]
        isolated = self.scene.isolated()
        isolated.__enter__()
        self.addCleanup(isolated.__exit__, None, None, None)

    def run_light(self) -> Dict[str, Any]:
        """`check_git` over the scene, published the way a light publishes."""
        with quietly():
            light = dict(checks_git.check_git(self.scene.config))
        self.scene.lights["git"] = light
        self.scene.publish_light_view()
        return light

    def publish_again(self) -> None:
        """Another light finishing: the whole report rebuilt from the artifacts as they stand."""
        self.assertIsNone(resolutions.publish(self.scene.status_path, self.scene.config))

    def assert_documents_agree(self) -> None:
        status, error = artifacts.load(self.scene.status_path, resolutions.STATUS_SCHEMA)
        self.assertEqual(error, "")
        payload, error = artifacts.load(self.scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
        self.assertEqual(error, "")
        self.assertEqual(
            test_light_promise.disagreements(status["lights"], payload["resolutions"]), []
        )

    def recheck(self, category: str, path: str = "") -> Dict[str, Any]:
        with quietly():
            code, outcome, output = self.scene.recheck(category, path)
        outcome["code"] = code
        outcome["output"] = output
        return outcome


class ADirtyDuplicateBlocksWhereItIsFiled(SceneCase):
    """The shape from 2026-10-22, rebuilt: a dirty fork of a recipe repo autopkg also has."""

    def setUp(self) -> None:
        super().setUp()
        self.fork = self.scene.repository("fixture-recipes", parent=self.github, branch="main")
        self.scene.add_recipe_repo("fixture-recipes")
        self.scene.remote_tips[self.fork] = self.scene.git(self.fork, "rev-parse", "HEAD").strip()
        self.local = os.path.join(self.fork, "LOCAL")
        pathlib.Path(self.local).write_text("an edit nobody committed\n")

    def blocking(self, category: str) -> List[Dict[str, Any]]:
        return [entry for entry in self.scene.rows(category) if entry["blocks_light"]]

    def test_the_reason_names_both_categories_and_the_row_blocks(self) -> None:
        light = self.run_light()
        self.assertFalse(light["passed"])
        self.assertEqual(
            [(entry["reason"], entry["category"]) for entry in light["failures"]],
            [("repos_need_attention", checks_git.REPO_CATEGORIES)],
        )
        held = self.blocking("duplicate-recipe-repos")
        self.assertEqual(
            [[item["path"] for item in entry["items"]] for entry in held], [[self.fork]]
        )
        # The duplicate row takes precedence, so the repo is not filed twice.
        self.assertEqual(self.scene.rows("git-repos"), [])
        self.assert_documents_agree()

    def test_every_repo_with_a_problem_sits_in_a_blocking_row(self) -> None:
        alpha = self.scene.repository("alpha", parent=self.github, branch="main")
        self.scene.remote_tips[alpha] = self.scene.git(alpha, "rev-parse", "HEAD").strip()
        pathlib.Path(os.path.join(alpha, "LOCAL")).write_text("dirty\n")
        self.run_light()
        records, _ = artifacts.load(
            os.path.join(self.scene.support, resolvers_git.GIT_RECORDS_FILENAME),
            checks_git.GIT_RECORDS_SCHEMA,
        )
        offending = sorted(repo["path"] for repo in records["repos"] if repo["problems"])
        self.assertEqual(offending, sorted([alpha, self.fork]))
        payload, _ = artifacts.load(self.scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
        held = sorted(
            item["path"]
            for entry in payload["resolutions"]
            if entry["blocks_light"]
            for item in entry["items"]
        )
        self.assertEqual(held, offending)
        self.assert_documents_agree()

    def test_nothing_done_is_still_open(self) -> None:
        self.run_light()
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(
            (outcome["code"], outcome["outcome"]), (1, resolutions.RECHECK_OPEN), outcome["output"]
        )
        self.assertFalse(self.scene.light("git")["passed"])

    def test_a_commit_nobody_pushed_still_holds_work(self) -> None:
        self.run_light()
        self.scene.git(self.fork, "add", "LOCAL")
        self.scene.git(self.fork, "commit", "--quiet", "-m", "local only")
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(outcome["outcome"], resolutions.RECHECK_OPEN, outcome["output"])
        self.assertFalse(self.scene.light("git")["passed"])

    def test_discarding_the_edit_clears_the_row_and_the_reason(self) -> None:
        self.run_light()
        os.unlink(self.local)
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(
            (outcome["code"], outcome["outcome"]),
            (0, resolutions.RECHECK_CLEARED),
            outcome["output"],
        )
        self.assertEqual(self.blocking("duplicate-recipe-repos"), [])
        self.assertTrue(self.scene.light("git")["passed"], outcome["output"])
        self.assertIs(outcome["light_passed"], True)
        self.assert_documents_agree()
        # Another light publishing next rebuilds from the light's records, which still say
        # dirty; the clearance keeps the row from coming back beside a passing light.
        self.publish_again()
        self.assertEqual(self.blocking("duplicate-recipe-repos"), [])
        self.assert_documents_agree()

    def test_pushing_the_edit_clears_it_too(self) -> None:
        self.run_light()
        self.scene.git(self.fork, "add", "LOCAL")
        self.scene.git(self.fork, "commit", "--quiet", "-m", "kept")
        self.scene.git(self.fork, "push", "--quiet")
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(outcome["outcome"], resolutions.RECHECK_CLEARED, outcome["output"])
        self.assertTrue(self.scene.light("git")["passed"])

    def stash_and_recheck(self, only_path: str) -> None:
        # The stash keeps the repo in the unpushed-work row, so the row stays; what blocked was the
        # dirty tree, which this re-check measured gone. Blocking read from the records the
        # light wrote before the stash kept light 2 failing for a problem nothing now has.
        self.run_light()
        self.scene.git(self.fork, "stash", "--include-untracked", "--quiet")
        outcome = self.recheck("duplicate-recipe-repos", only_path)
        rows = self.scene.rows("duplicate-recipe-repos")
        self.assertEqual(
            [[item["path"] for item in entry["items"]] for entry in rows], [[self.fork]]
        )
        self.assertEqual(self.blocking("duplicate-recipe-repos"), [], outcome["output"])
        self.assertTrue(self.scene.light("git")["passed"], outcome["output"])
        self.assert_documents_agree()
        # Another light publishing rebuilds the row from the records that still say dirty.
        self.publish_again()
        self.assertEqual(self.blocking("duplicate-recipe-repos"), [])
        self.assert_documents_agree()
        # A second re-check of the same state keeps the answer rather than dropping it.
        self.recheck("duplicate-recipe-repos", only_path)
        self.publish_again()
        self.assertEqual(self.blocking("duplicate-recipe-repos"), [])
        # The light run again agrees: a stash is local work, not a problem.
        self.assertTrue(self.run_light()["passed"])

    def test_stashing_the_edit_stops_the_row_blocking(self) -> None:
        self.stash_and_recheck("")

    def test_stashing_the_edit_stops_the_row_blocking_one_item_at_a_time(self) -> None:
        self.stash_and_recheck(self.fork)

    def test_one_item_at_a_time_clears_the_same_way(self) -> None:
        self.run_light()
        os.unlink(self.local)
        outcome = self.recheck("duplicate-recipe-repos", self.fork)
        self.assertEqual(outcome["outcome"], resolutions.RECHECK_CLEARED, outcome["output"])
        self.assertTrue(self.scene.light("git")["passed"], outcome["output"])
        self.assert_documents_agree()

    def test_a_checkout_that_cannot_be_read_is_unknown_not_cleared(self) -> None:
        self.run_light()
        shutil.rmtree(os.path.join(self.fork, ".git"))
        before = self.scene.snapshot()
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(
            (outcome["code"], outcome["outcome"]),
            (2, resolutions.RECHECK_UNKNOWN),
            outcome["output"],
        )
        self.assertIn("could not be read", outcome["note"])
        self.assertEqual(self.scene.snapshot(), before)

    def test_a_missing_root_is_a_note_and_never_fails_the_light(self) -> None:
        # Found on a clean Mac with no ~/Documents/GitHub, when that folder was a default root:
        # the square failed for a folder that held nothing to judge.
        os.unlink(self.local)
        missing = os.path.join(self.root, "nowhere")
        self.scene.config["git"]["roots"].append(missing)
        light = self.run_light()
        self.assertTrue(light["passed"], light["summary"])
        self.assertEqual(light.get("failures") or [], [])
        self.assertIn("1 location not found: " + missing, light["summary"])
        self.assertIn("{}: {}".format(missing, checks_git.MISSING_ROOT_DETAIL), light["details"])
        self.assert_documents_agree()


class AReproducibleDuplicateDoesNotFailTheLight(SceneCase):
    """The shape from 2026-12-07: development clones of recipe repos on pushed topic branches.

    The duplicate row files them as safely reproducible, so they are not filed under git-repos,
    where off default would block; the light counting their problem anyway failed with nothing
    in the window blocking. A duplicate with work no remote has still blocks under its row.
    """

    def setUp(self) -> None:
        super().setUp()
        # No grace, so a branch built moments ago is not forgiven as live work.
        self.scene.config["git"]["dirty_grace_days"] = 0
        self.fork = self.scene.repository("fixture-recipes", parent=self.github, branch="topic")
        self.scene.add_recipe_repo("fixture-recipes")
        self.scene.remote_tips[self.fork] = self.scene.git(self.fork, "rev-parse", "HEAD").strip()

    def blocking_paths(self) -> List[str]:
        payload, _ = artifacts.load(self.scene.report_path, resolutions.RESOLUTIONS_SCHEMA)
        return sorted(
            item["path"]
            for entry in payload["resolutions"]
            if entry["blocks_light"]
            for item in entry["items"]
        )

    def test_the_light_passes_beside_the_reproducible_row(self) -> None:
        light = self.run_light()
        rows = self.scene.rows("duplicate-recipe-repos")
        self.assertEqual(
            [([item["path"] for item in entry["items"]], entry["blocks_light"]) for entry in rows],
            [([self.fork], False)],
        )
        self.assertEqual(self.scene.rows("git-repos"), [])
        self.assert_documents_agree()
        self.assertTrue(light["passed"], light["summary"])
        # Its problem is still recorded, and the details say why it was not counted.
        records, _ = artifacts.load(
            os.path.join(self.scene.support, resolvers_git.GIT_RECORDS_FILENAME),
            checks_git.GIT_RECORDS_SCHEMA,
        )
        self.assertEqual([repo["problems"] for repo in records["repos"]], [["on topic not main"]])
        self.assertIn(
            "1 reproducible duplicate of autopkg's recipe repos not counted: fixture-recipes",
            light["details"],
        )

    def test_the_count_is_the_blocking_rows_beside_another_offender(self) -> None:
        alpha = self.scene.repository("alpha", parent=self.github, branch="main")
        self.scene.remote_tips[alpha] = self.scene.git(alpha, "rev-parse", "HEAD").strip()
        pathlib.Path(os.path.join(alpha, "LOCAL")).write_text("dirty\n")
        light = self.run_light()
        self.assertFalse(light["passed"])
        self.assertEqual(
            [(entry["reason"], entry["count"]) for entry in light["failures"]],
            [("repos_need_attention", 1)],
        )
        self.assertEqual(self.blocking_paths(), [alpha])
        self.assert_documents_agree()

    def test_work_no_remote_has_still_blocks_under_the_duplicate_row(self) -> None:
        self.scene.git(self.fork, "checkout", "--quiet", "-b", "local-only")
        pathlib.Path(os.path.join(self.fork, "MORE")).write_text("not pushed\n")
        self.scene.git(self.fork, "add", "MORE")
        self.scene.git(self.fork, "commit", "--quiet", "-m", "local only")
        light = self.run_light()
        self.assertFalse(light["passed"])
        self.assertEqual(
            [(entry["reason"], entry["count"]) for entry in light["failures"]],
            [("repos_need_attention", 1)],
        )
        rows = self.scene.rows("duplicate-recipe-repos")
        self.assertEqual(
            [([item["path"] for item in entry["items"]], entry["blocks_light"]) for entry in rows],
            [([self.fork], True)],
        )
        self.assertEqual(self.blocking_paths(), [self.fork])
        self.assert_documents_agree()

    def test_a_republish_and_a_recheck_do_not_raise_it_again(self) -> None:
        self.assertTrue(self.run_light()["passed"])
        self.publish_again()
        self.assertEqual(self.blocking_paths(), [])
        self.assert_documents_agree()
        # Open, because the second copy is still there; no reason is open, and none is raised.
        outcome = self.recheck("duplicate-recipe-repos")
        self.assertEqual(
            (outcome["outcome"], outcome["light_passed"], outcome["light_reasons_open"]),
            (resolutions.RECHECK_OPEN, True, 0),
            outcome["output"],
        )
        self.assertTrue(self.scene.light("git")["passed"], outcome["output"])
        self.assertEqual(self.blocking_paths(), [])
        self.assert_documents_agree()


class AChangeBackInsideItsGraceWindowStopsBlocking(SceneCase):
    """A dirty tree untouched past `GitDirtyGraceDays` blocks; touched again, it is live work."""

    def setUp(self) -> None:
        super().setUp()
        self.scene.config["git"]["dirty_grace_days"] = 7
        self.repo = self.scene.repository("alpha", parent=self.github, branch="main")
        month_ago = "2026-01-01T00:00:00Z"
        with unittest.mock.patch.dict(
            os.environ, {"GIT_COMMITTER_DATE": month_ago, "GIT_AUTHOR_DATE": month_ago}
        ):
            self.scene.git(self.repo, "commit", "--quiet", "--amend", "--no-edit")
        self.scene.git(self.repo, "push", "--quiet", "--force", "origin", "main")
        self.scene.remote_tips[self.repo] = self.scene.git(self.repo, "rev-parse", "HEAD").strip()
        self.notes = os.path.join(self.repo, "notes.txt")
        pathlib.Path(self.notes).write_text("mine\n")
        stale = dtcommon.utc_now().timestamp() - 30 * 86400
        os.utime(self.notes, (stale, stale))

    def touch_and_recheck(self, only_path: str) -> None:
        self.assertFalse(self.run_light()["passed"])
        self.assertTrue([entry for entry in self.scene.rows("git-repos") if entry["blocks_light"]])
        os.utime(self.notes)
        outcome = self.recheck("git-repos", only_path)
        rows = self.scene.rows("git-repos")
        # Still dirty, so still listed; no longer a problem, so no longer blocking.
        self.assertEqual(
            [[item["path"] for item in entry["items"]] for entry in rows], [[self.repo]]
        )
        self.assertEqual([entry for entry in rows if entry["blocks_light"]], [], outcome["output"])
        self.assertTrue(self.scene.light("git")["passed"], outcome["output"])
        self.assert_documents_agree()
        self.publish_again()
        self.assertEqual(
            [entry for entry in self.scene.rows("git-repos") if entry["blocks_light"]], []
        )
        self.assert_documents_agree()
        self.assertTrue(self.run_light()["passed"])

    def test_the_row_stays_and_stops_blocking(self) -> None:
        self.touch_and_recheck("")

    def test_one_item_at_a_time_the_same(self) -> None:
        self.touch_and_recheck(self.repo)


class AnOldReportNeverFailsTheLight(SceneCase):
    """Light 2 run for real with an old Terraform report, a resolvable recipe and a ticked repo."""

    def setUp(self) -> None:
        super().setUp()
        repo = os.path.join(self.scene.recipe_repos, REPO_DIRECTORY)
        map_path = os.path.join(self.root, "recipe_map.json")
        write_recipe_map(map_path, repo, resolvable=True)
        self.scene.autopkg_preferences["RECIPE_MAP_PATH"] = map_path
        self.reports = {
            kind: os.path.join(self.root, kind + "-report.json") for kind in RECIPE_FILES
        }
        self.scene.config["git"].update(
            toolchain_repos=[os.path.join(self.github, "repo")],
            pin_reports={
                "enabled": True,
                "max_report_age_hours": 168.0,
                "terraform_report": self.reports[TERRAFORM],
                "precommit_report": self.reports[PRECOMMIT],
            },
        )
        write_report(self.reports[TERRAFORM], TERRAFORM, 200.0, [self.github])
        write_report(self.reports[PRECOMMIT], PRECOMMIT, 1.0, [self.github])

    def refresh(self, roots: Optional[List[str]] = None) -> None:
        """What running the row's command leaves behind."""
        write_report(
            self.reports[TERRAFORM], TERRAFORM, 0.0, [self.github] if roots is None else roots
        )

    def test_the_light_passes_and_the_row_hands_over_the_audit(self) -> None:
        light = self.run_light()
        self.assertTrue(light["passed"], light["failures"])
        rows = self.scene.rows(TERRAFORM)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["blocks_light"])
        self.assertEqual(rows[0]["command"], "autopkg make-override TerraformLockAudit.audit")
        self.assertIn(
            "autopkg run TerraformLockAudit.audit -k LOCK_SEARCH_ROOTS={}".format(self.github),
            rows[0]["command_note"],
        )
        self.assert_documents_agree()

    def test_a_fresh_report_takes_the_row_away(self) -> None:
        self.run_light()
        self.refresh()
        self.recheck(TERRAFORM)
        self.assertEqual(self.scene.rows(TERRAFORM), [])
        self.assertTrue(self.scene.light("git")["passed"])
        self.assert_documents_agree()

    def test_the_bare_command_leaves_the_row(self) -> None:
        # Fresh, and blind to the root the light walks: not evidence, so the row stays.
        self.run_light()
        self.refresh(roots=["~/Documents/GitHub"])
        self.recheck(TERRAFORM)
        self.assertEqual(len(self.scene.rows(TERRAFORM)), 1)
        self.assertTrue(self.scene.light("git")["passed"])

    def test_a_report_that_cannot_be_read_is_unknown(self) -> None:
        self.run_light()
        os.unlink(self.reports[TERRAFORM])
        before = self.scene.snapshot()
        outcome = self.recheck(TERRAFORM)
        self.assertEqual(
            (outcome["code"], outcome["outcome"]),
            (2, resolutions.RECHECK_UNKNOWN),
            outcome["output"],
        )
        self.assertEqual(self.scene.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
