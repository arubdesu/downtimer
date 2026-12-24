"""A fork is asked about the project it was forked from, not only about its own remote.

Measured on one machine: 13 of 99 repos had `origin` and a remote named `upstream`, and every one
was compared with `origin` alone. `~/Documents/GitHub/autopkg` tracks the operator's fork, which
answered level, so the repo was filed clean while `upstream/master` was a different commit.

Real git against local bare remotes under a temporary directory, as `test_upstream_state` does
it, with the allowlist widened to `file` only by the tests that say so. Nothing reaches a
network: every remote here is a path, and a refused one is a helper URL nothing runs.
"""

import json
import os
import shlex
import shutil
import tempfile
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import artifacts
import checks_git
import dtconfig
import resolutions
import resolvers_git
from fixture_templates import copy_template, templated
from test_upstream_state import GIT, WITH_FILE, ThrowawayRepos, git_recorder, quietly

# The value the quoting test hands every substituted slot: a space, an apostrophe and a command
# substitution, each of which a shell would act on if it reached one unquoted.
HOSTILE = "it's a $(touch x) repo"


def ls_remotes(asked: List[List[str]]) -> List[str]:
    """The remote each recorded `ls-remote` asked, in order."""
    # A list comprehension over recorded argument lists, keeping the name after `--`.
    return [
        arguments[arguments.index("--") + 1]
        for arguments in asked
        if arguments[:1] == ["ls-remote"] and "--" in arguments
    ]


def rows_for(case: unittest.TestCase, records: List[Dict[str, Any]]) -> List[Any]:
    """The git rows `resolve_git_repos` draws from these records, published as the light would."""
    directory = tempfile.mkdtemp(prefix="downtimer-fork-rows-")
    case.addCleanup(shutil.rmtree, directory, True)
    artifacts.publish(
        os.path.join(directory, resolvers_git.GIT_RECORDS_FILENAME),
        checks_git.GIT_RECORDS_SCHEMA,
        {"repos": records},
    )
    return resolvers_git.resolve_git_repos(os.path.join(directory, "status.json"))


class Forks(ThrowawayRepos):
    """A project, a fork of it on its own remote, and a clone of the fork with both remotes."""

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)

    @classmethod
    def build_fork(cls, directory: str, project_remote: str) -> None:
        """The four repositories `fork` hands out, built in place under `directory`."""
        project = os.path.join(directory, "project.git")
        seed = os.path.join(directory, "seed")
        fork = os.path.join(directory, "fork.git")
        work = os.path.join(directory, "work")
        os.makedirs(seed)
        cls.template_git(directory, "init", "-q", "--bare", project)
        cls.template_git(seed, "init", "-q")
        cls.template_git(seed, "commit", "-q", "--allow-empty", "-m", "first")
        cls.template_git(seed, "remote", "add", "origin", project)
        cls.template_git(seed, "push", "-q", "-u", "origin", "main")
        cls.template_git(directory, "clone", "-q", "--bare", project, fork)
        cls.template_git(directory, "clone", "-q", fork, work)
        if project_remote:
            cls.template_git(work, "remote", "add", project_remote, project)

    def fork(self, name: str, project_remote: str = "upstream") -> str:
        """The clone of a fork, `origin` its fork and `project_remote` the project, all level.

        A copy of the class's template for `project_remote`, since nothing in it depends on the
        name. Every remote URL in it - the seed's and the fork's `origin`, the clone's two - is
        pointed at this copy's own repositories before anything reads them.
        """
        template = templated(
            os.path.join(self.templates, "fork-" + (project_remote or "alone")),
            # A lambda: the build, deferred until the first test in the class needs it.
            lambda directory: self.build_fork(directory, project_remote),
        )
        remotes = os.path.join(self.root, "remotes")
        project = os.path.join(remotes, name + "-project.git")
        seed = os.path.join(self.root, "seeds", name)
        fork = os.path.join(remotes, name + ".git")
        work = os.path.join(self.root, "repos", name)
        copy_template(os.path.join(template, "project.git"), project)
        copy_template(os.path.join(template, "seed"), seed)
        copy_template(os.path.join(template, "fork.git"), fork)
        copy_template(os.path.join(template, "work"), work)
        self.run_git(seed, "remote", "set-url", "origin", project)
        self.run_git(fork, "remote", "set-url", "origin", project)
        self.run_git(work, "remote", "set-url", "origin", fork)
        if project_remote:
            self.run_git(work, "remote", "set-url", project_remote, project)
        return work

    def project_path(self, name: str) -> str:
        return os.path.join(self.root, "remotes", name + "-project.git")

    def advance_project(self, name: str) -> str:
        """The project takes a commit the fork does not have. Returns the new tip."""
        seed = os.path.join(self.root, "seeds", name)
        self.run_git(seed, "commit", "-q", "--allow-empty", "-m", "the project moved")
        self.run_git(seed, "push", "-q", "origin", "main")
        return self.run_git(seed, "rev-parse", "HEAD")

    def inspected(
        self,
        work: str,
        config: Optional[Dict[str, Any]] = None,
        executed: bool = False,
    ) -> Tuple[Dict[str, Any], List[List[str]]]:
        """The record the light would write, and every git argument list that produced it."""
        settings = config or {}
        asked: List[List[str]] = []
        with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
            answers = checks_git.upstream_answers([work], GIT, self.root, settings)
            _, _, record = checks_git.inspect_repo(
                work,
                False,
                GIT,
                0,
                7,
                executed,
                answers[work],
                project_remote_names=checks_git.project_remotes(settings),
            )
        return record, asked


class AForkIsComparedWithItsProject(Forks):
    """The defect: level with `origin`, behind the project, and filed clean."""

    def test_level_with_origin_and_behind_the_project(self) -> None:
        work = self.fork("autopkg")
        self.advance_project("autopkg")
        record, asked = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertEqual(record["behind"], 0, "origin really is level")
        self.assertEqual(record["project_remote"], "upstream")
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_ASKED)
        self.assertEqual((record["project_behind"], record["project_behind_is_floor"]), (1, True))
        self.assertIsNotNone(record["project_age_hours"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        self.assertEqual(record["problems"], [], "advisory for a repo nothing runs from")
        self.assertIn("at least 1 behind project upstream", record["description"])
        self.assertEqual(ls_remotes(asked), ["origin", "upstream"])
        self.assertIn(
            ["ls-remote", "--upload-pack=git-upload-pack", "--", "upstream", "HEAD"],
            asked,
            "the project's default branch, through the same hardened ask",
        )

    def test_a_fetched_project_tip_gives_an_exact_count(self) -> None:
        work = self.fork("counted")
        self.advance_project("counted")
        self.advance_project("counted")
        self.run_git(work, "fetch", "-q", "upstream")
        record, _ = self.inspected(work)
        self.assertEqual((record["project_behind"], record["project_behind_is_floor"]), (2, False))

    def test_level_with_both_is_clean(self) -> None:
        record, _ = self.inspected(self.fork("level"))
        self.assertEqual(
            (record["project_state"], record["project_behind"]), (checks_git.UPSTREAM_ASKED, 0)
        )
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)

    def test_a_project_that_could_not_be_asked_is_unknown_with_its_reason(self) -> None:
        work = self.fork("unreachable")
        self.run_git(work, "remote", "set-url", "upstream", os.path.join(self.root, "nope.git"))
        record, _ = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED, "origin answered")
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_NOT_ASKED)
        self.assertEqual(record["project_skip_reason"], checks_git.SKIP_ASK_FAILED)
        self.assertIsNone(record["project_behind"], "unknown is not zero")
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)
        self.assertIn("project upstream not asked: ls-remote exited", record["description"])
        self.assertIn(
            "project upstream unknown: ls-remote exited", resolvers_git.repo_row_name(record)
        )

    def test_the_default_branch_is_compared_not_head(self) -> None:
        # On a topic branch cut from the project's newest commit: HEAD is level with the project
        # and `main`, which is what a new branch would come from, is one behind it.
        work = self.fork("topic")
        self.advance_project("topic")
        self.run_git(work, "fetch", "-q", "upstream")
        self.run_git(work, "checkout", "-q", "-b", "side", "upstream/main")
        self.run_git(work, "push", "-q", "-u", "origin", "side")
        record, _ = self.inspected(work)
        self.assertEqual(record["branch"], "side")
        self.assertEqual(
            checks_git.compare_with_tip(
                work, GIT, self.run_git(work, "rev-parse", "upstream/main")
            ),
            (0, False),
            "control: HEAD itself is level with the project",
        )
        self.assertEqual((record["project_behind"], record["project_behind_is_floor"]), (1, False))
        self.assertEqual(
            record["remediation_class"],
            checks_git.CLASS_PUSHED_TOPIC,
            "off default is the closer remedy",
        )
        self.assertIn("1 behind project upstream", resolvers_git.repo_row_name(record))

    def test_a_default_with_no_local_branch_is_not_counted_as_behind(self) -> None:
        # The tip is absent from this disk, which alone would read as "at least 1 behind" - for
        # a branch that does not exist here.
        work = self.fork("nomain")
        self.advance_project("nomain")
        self.run_git(work, "checkout", "-q", "-b", "side")
        self.run_git(work, "push", "-q", "-u", "origin", "side")
        self.run_git(work, "branch", "-q", "-D", "main")
        record, _ = self.inspected(work)
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_NOT_ASKED)
        self.assertEqual(record["project_skip_reason"], checks_git.SKIP_COMPARE_FAILED)
        self.assertIn("no local main branch", record["project_skip_detail"])

    def test_a_repo_with_no_project_remote_changes_nothing(self) -> None:
        record, asked = self.inspected(self.fork("plain", project_remote=""))
        self.assertEqual(record["project_remote"], "")
        self.assertNotIn("project_state", record)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertEqual(ls_remotes(asked), ["origin"])


class OnlyTheNamedRemotesAreTheProject(Forks):
    """`wip` and `fork` are one repo's arrangement each; only the preference says "project"."""

    def test_wip_and_fork_are_never_asked(self) -> None:
        work = self.fork("wip-and-fork", project_remote="wip")
        self.run_git(work, "remote", "add", "fork", self.project_path("wip-and-fork"))
        self.advance_project("wip-and-fork")
        record, asked = self.inspected(work)
        self.assertEqual(record["project_remote"], "")
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertEqual(ls_remotes(asked), ["origin"])
        # Control: the same repo with `fork` named in the preference is asked, so the silence
        # above is the preference and not the fixture.
        named, asked = self.inspected(work, {"git": {"project_remotes": ["fork"]}})
        self.assertEqual(named["project_remote"], "fork")
        self.assertEqual(named["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        self.assertEqual(ls_remotes(asked), ["fork"], "origin's tip comes from the cache")

    def test_the_first_listed_remote_is_the_project(self) -> None:
        work = self.fork("two", project_remote="upstream")
        self.run_git(work, "remote", "add", "canonical", self.project_path("two"))
        record, asked = self.inspected(
            work, {"git": {"project_remotes": ["canonical", "upstream"]}}
        )
        self.assertEqual(record["project_remote"], "canonical")
        self.assertEqual(ls_remotes(asked), ["origin", "canonical"])

    def test_a_project_that_is_the_branchs_own_upstream_is_not_a_second_question(self) -> None:
        work = self.fork("tracks-project")
        self.run_git(work, "fetch", "-q", "upstream")
        self.run_git(work, "branch", "-q", "--set-upstream-to", "upstream/main")
        record, asked = self.inspected(work)
        self.assertEqual(record["upstream_remote"], "upstream")
        self.assertEqual(record["project_remote"], "")
        self.assertEqual(ls_remotes(asked), ["upstream"])


class TheProjectIsAskedUnderTheSamePolicy(Forks):
    """Every setting that stops the upstream question stops the project's, and says so."""

    def test_the_skip_list_declines_both_questions(self) -> None:
        work = self.fork("unchecked")
        self.advance_project("unchecked")
        record, asked = self.inspected(work, {"git": {"upstream_skip_repos": [work]}})
        self.assertEqual(ls_remotes(asked), [])
        self.assertEqual(
            [arguments for arguments in asked if "--show-scope" in arguments],
            [],
            "the question is never framed",
        )
        self.assertEqual(record["project_remote"], "upstream", "read locally, never asked")
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_DECLINED)
        self.assertEqual(record["project_skip_reason"], checks_git.SKIP_UNCHECKED)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_DECLINED)

    def test_ask_upstream_off_is_stale_and_asks_nobody(self) -> None:
        work = self.fork("off")
        self.advance_project("off")
        record, asked = self.inspected(work, {"git": {"ask_upstream": False}})
        self.assertEqual(ls_remotes(asked), [])
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_STALE)
        self.assertEqual(record["project_skip_reason"], checks_git.SKIP_ASK_OFF)
        self.assertIsNone(record["project_behind"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)
        self.assertNotIn(
            "project upstream",
            resolvers_git.repo_row_name(record),
            "a setting is said once, in the row's detail",
        )

    def test_a_zero_ttl_is_stale_too(self) -> None:
        record, asked = self.inspected(self.fork("zero"), {"git": {"remote_tip_ttl_hours": 0}})
        self.assertEqual(ls_remotes(asked), [])
        self.assertEqual(
            (record["project_state"], record["project_skip_reason"]),
            (checks_git.UPSTREAM_STALE, checks_git.SKIP_TTL_ZERO),
        )

    def test_a_refused_project_remote_is_never_handed_to_ls_remote(self) -> None:
        work = self.fork("refused")
        self.run_git(work, "remote", "set-url", "upstream", "probe::anything")
        self.run_git(work, "config", "remote.upstream.uploadpack", "touch pwned")
        record, asked = self.inspected(work)
        self.assertEqual(ls_remotes(asked), ["origin"])
        self.assertEqual(record["project_skip_reason"], checks_git.SKIP_REMOTE_HELPER)
        self.assertEqual(record["project_state"], checks_git.UPSTREAM_NOT_ASKED)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)
        self.assertIn(
            "repo config sets remote.upstream.uploadpack; overridden for the ask",
            record["upstream_warnings"],
        )
        self.assertFalse(os.path.exists(os.path.join(work, "pwned")))
        row = rows_for(self, [record])[0]
        command = row["items"][0]["command"]
        self.assertIn("config --show-origin --get-regexp", command)
        self.assertNotIn("ls-remote", command, "a shell has no allowlist")

    def test_a_re_check_of_one_repo_asks_its_project_with_the_preference_off(self) -> None:
        work = self.fork("override")
        asked: List[List[str]] = []
        with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
            answers = checks_git.upstream_answers(
                [work], GIT, self.root, {"git": {"ask_upstream": False}}, work
            )
        self.assertEqual(ls_remotes(asked), ["origin", "upstream"])
        self.assertTrue(answers[work]["project"]["sha"])


class TheProjectsTipIsCachedPerQuestion(Forks):
    """Its own key in `remote-tips.json`, reused only for the question it answered."""

    def test_cached_under_its_own_key_and_reused(self) -> None:
        work = self.fork("cached")
        self.inspected(work)
        with open(os.path.join(self.root, checks_git.REMOTE_TIPS_FILENAME)) as handle:
            tips = json.load(handle)["tips"]
        self.assertEqual(
            tips[checks_git.PROJECT_TIP_KEY_PREFIX + work]["question"], "upstream HEAD"
        )
        self.assertEqual(tips[work]["question"], "origin refs/heads/main")
        _, asked = self.inspected(work)
        self.assertEqual(ls_remotes(asked), [], "both answered from the cache")
        # Control: the same two entries a day old are asked again, each under its own key.
        for entry in tips.values():
            entry["checked_epoch"] -= 86400
        with open(os.path.join(self.root, checks_git.REMOTE_TIPS_FILENAME), "w") as handle:
            json.dump({"tips": tips}, handle)
        _, asked = self.inspected(work)
        self.assertEqual(ls_remotes(asked), ["origin", "upstream"])


class AnExecutedForkBlocks(Forks):
    """Behind the project is a problem only for a checkout something runs from."""

    def test_an_executed_fork_fails_and_a_plain_one_does_not(self) -> None:
        work = self.fork("tfenv")
        self.advance_project("tfenv")
        executed, _ = self.inspected(work, executed=True)
        self.assertEqual(executed["problems"], ["1 behind project upstream"])
        self.assertEqual(executed["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        plain, _ = self.inspected(work)
        self.assertEqual(plain["problems"], [])
        rows = rows_for(self, [executed])
        self.assertTrue(rows[0]["blocks_light"])
        rows = rows_for(self, [plain])
        self.assertFalse(rows[0]["blocks_light"])

    def test_the_light(self) -> None:
        self.fork("tfenv")
        self.advance_project("tfenv")
        status = os.path.join(self.root, "support", "status.json")
        os.makedirs(os.path.dirname(status))
        logged: List[str] = []

        def light(**git_settings: Any) -> Dict[str, Any]:
            config: Dict[str, Any] = {
                "status_path": status,
                "tool_paths": {"git": GIT},
                "git": dict(
                    {
                        "roots": [os.path.join(self.root, "repos")],
                        "pin_reports": {"enabled": False},
                    },
                    **git_settings,
                ),
            }
            # No recipe repos configured, so no repo here is a duplicate of one.
            with (
                unittest.mock.patch.object(
                    checks_git.dependencies, "verify_for_light", lambda key, settings: ([], [])
                ),
                unittest.mock.patch.object(checks_git.dtcommon, "log", logged.append),
                unittest.mock.patch.object(checks_git, "autopkg_repo_names", return_value=set()),
            ):
                return dict(quietly(lambda: checks_git.check_git(config)))

        self.assertFalse(light(executed_repos=["tfenv"])["passed"])
        passed = light()
        self.assertTrue(passed["passed"])
        self.assertIn("Project remotes: 1 asked, 0 stale, 0 not asked", passed["details"])
        stage = [line for line in logged if line.startswith("git: upstream:")]
        self.assertIn("1 project remote among them, 0 asked live, 1 from cache", stage[-1])
        unknown = light(ask_upstream=False)
        self.assertIn("1 with upstream unknown", unknown["summary"])


class TheRowsCarryTheProject(unittest.TestCase):
    """The row's command is quoted per argument, and the class is accounted for everywhere."""

    def test_the_command_survives_a_shell(self) -> None:
        directory = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-fork-quote-"))
        self.addCleanup(shutil.rmtree, directory, True)
        path = os.path.join(directory, HOSTILE)
        os.makedirs(path)
        rows = rows_for(
            self,
            [
                {
                    "name": HOSTILE,
                    "path": path,
                    "problems": [],
                    "default_branch": "it's $(main)",
                    "remediation_class": checks_git.CLASS_PROJECT_BEHIND,
                    "upstream_state": checks_git.UPSTREAM_ASKED,
                    "project_remote": "up'$(stream)",
                    "project_state": checks_git.UPSTREAM_ASKED,
                    "project_behind": 2,
                }
            ],
        )
        self.assertEqual(rows[0]["title"], "1 fork behind its upstream project")
        self.assertFalse(rows[0]["blocks_light"])
        command = rows[0]["items"][0]["command"]
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        self.assertEqual(
            list(lexer),
            [
                "git",
                "-C",
                path,
                "pull",
                "--ff-only",
                "up'$(stream)",
                "HEAD",
            ],
        )
        # The project's HEAD is what was compared, so the fork's own branch name is not pulled.
        self.assertNotIn("main", command)
        self.assertNotIn('"$', command)
        self.assertIn("refuses rather than inventing a merge", rows[0]["command_note"])
        self.assertIn("Pushing to origin afterwards", rows[0]["command_note"])

    def test_an_unknown_project_hands_over_its_own_question(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-fork-unknown-")
        self.addCleanup(shutil.rmtree, directory, True)
        rows = rows_for(
            self,
            [
                {
                    "name": "fork",
                    "path": directory,
                    "problems": [],
                    "remediation_class": checks_git.CLASS_UPSTREAM_UNKNOWN,
                    "upstream_state": checks_git.UPSTREAM_ASKED,
                    "upstream_remote": "origin",
                    "upstream_ref": "refs/heads/main",
                    "project_remote": "it's",
                    "project_state": checks_git.UPSTREAM_NOT_ASKED,
                    "project_skip_reason": checks_git.SKIP_ASK_FAILED,
                    "project_skip_detail": "ls-remote exited 128",
                }
            ],
        )
        self.assertEqual(
            shlex.split(rows[0]["items"][0]["command"]),
            ["git", "-C", directory, "ls-remote", "--", "it's", "HEAD"],
        )

    def test_every_surface_knows_the_class(self) -> None:
        import coverage_report

        self.assertIn(checks_git.CLASS_PROJECT_BEHIND, dict(resolvers_git.GIT_CLASS_ORDER))
        self.assertIn(checks_git.CLASS_PROJECT_BEHIND, coverage_report.GIT_CLASS_ORDER)
        order = [state for state, _ in resolvers_git.GIT_CLASS_ORDER]
        self.assertEqual(
            order.index(checks_git.CLASS_PROJECT_BEHIND), order.index(checks_git.CLASS_BEHIND) + 1
        )


class ClassificationOfAFork(unittest.TestCase):
    """The closer remedy wins, clean needs both answers, and measured outranks unknown."""

    def record(self, **overrides: Any) -> Dict[str, Any]:
        base: Dict[str, Any] = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "dirty_count": 0,
            "off_default": False,
            "default_branch": "main",
            "tracking_note": "",
            "upstream_state": checks_git.UPSTREAM_ASKED,
            "project_remote": "upstream",
            "project_state": checks_git.UPSTREAM_ASKED,
            "project_behind": 3,
        }
        base.update(overrides)
        return base

    def classified(self, **overrides: Any) -> str:
        return checks_git.classify_repo(self.record(**overrides))

    def test_behind_the_project_alone(self) -> None:
        self.assertEqual(self.classified(), checks_git.CLASS_PROJECT_BEHIND)
        self.assertEqual(
            self.classified(problems=["3 behind project upstream"]),
            checks_git.CLASS_PROJECT_BEHIND,
            "executed: the same class, blocking",
        )

    def test_every_closer_remedy_comes_first(self) -> None:
        cases: Dict[str, Dict[str, Any]] = {
            checks_git.CLASS_UNPUSHED: {"ahead": 1, "problems": ["1 ahead"]},
            checks_git.CLASS_DIRTY: {"dirty_count": 2, "problems": ["2 dirty path(s)"]},
            checks_git.CLASS_PUSHED_TOPIC: {"off_default": True, "problems": ["on x not main"]},
            checks_git.CLASS_BEHIND: {"behind": 2, "behind_is_advisory": True},
        }
        for expected, overrides in cases.items():
            with self.subTest(expected):
                self.assertEqual(self.classified(**overrides), expected)
        self.assertEqual(self.classified(behind=2, problems=["2 behind"]), checks_git.CLASS_BEHIND)

    def test_other_is_never_hidden_behind_it(self) -> None:
        self.assertEqual(
            self.classified(default_branch="", problems=["no default branch resolvable"]),
            checks_git.CLASS_OTHER,
        )
        self.assertEqual(
            self.classified(
                tracking_note="no upstream",
                problems=["no upstream"],
                upstream_state=checks_git.UPSTREAM_NOT_ASKED,
            ),
            checks_git.CLASS_OTHER,
        )

    def test_clean_needs_both_answers(self) -> None:
        self.assertEqual(self.classified(project_behind=0), checks_git.CLASS_CLEAN)
        for state in (checks_git.UPSTREAM_NOT_ASKED, checks_git.UPSTREAM_STALE):
            with self.subTest(state):
                self.assertEqual(
                    self.classified(project_state=state, project_behind=None),
                    checks_git.CLASS_UPSTREAM_UNKNOWN,
                )
        self.assertEqual(
            self.classified(project_state=None, project_behind=None),
            checks_git.CLASS_UPSTREAM_UNKNOWN,
            "a record without the field",
        )
        self.assertEqual(
            self.classified(project_remote="", project_state=None),
            checks_git.CLASS_CLEAN,
            "no project question, nothing changes",
        )

    def test_a_number_beside_anything_but_asked_moves_nothing(self) -> None:
        self.assertEqual(
            self.classified(project_state=checks_git.UPSTREAM_STALE),
            checks_git.CLASS_UPSTREAM_UNKNOWN,
        )

    def test_measured_behind_outranks_an_unknown_own_upstream(self) -> None:
        self.assertEqual(
            self.classified(upstream_state=checks_git.UPSTREAM_NOT_ASKED),
            checks_git.CLASS_PROJECT_BEHIND,
        )

    def test_the_skip_list_stays_declined(self) -> None:
        self.assertEqual(
            self.classified(
                upstream_state=checks_git.UPSTREAM_DECLINED,
                project_state=checks_git.UPSTREAM_DECLINED,
                project_behind=None,
            ),
            checks_git.CLASS_UPSTREAM_DECLINED,
        )

    def test_it_holds_an_upstream_finding(self) -> None:
        self.assertTrue(
            checks_git.holds_upstream_finding(
                {"remediation_class": checks_git.CLASS_PROJECT_BEHIND}
            )
        )
        self.assertTrue(
            checks_git.holds_upstream_finding(
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "project_state": "asked",
                    "project_behind": 2,
                }
            ),
            "measured behind the project under a closer class",
        )
        self.assertFalse(
            checks_git.holds_upstream_finding(
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "project_state": "stale",
                    "project_behind": None,
                }
            )
        )


class AReCheckAsksTheProjectAgain(Forks):
    """Cleared only by the project's own answer; could not ask is unknown, never cleared."""

    def setUp(self) -> None:
        super().setUp()
        self.status = os.path.join(self.root, "support", "status.json")
        os.makedirs(os.path.dirname(self.status))
        self.work = self.fork("refork")
        self.advance_project("refork")
        record, _ = self.inspected(self.work)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        artifacts.publish(
            os.path.join(os.path.dirname(self.status), resolvers_git.GIT_RECORDS_FILENAME),
            checks_git.GIT_RECORDS_SCHEMA,
            {"repos": [record]},
        )
        self.rows = resolvers_git.resolve_git_repos(self.status)

    def recheck(self, **git_settings: Any) -> Tuple[List[Any], Dict[str, str], List[List[str]]]:
        config = {"tool_paths": {"git": GIT}, "git": git_settings}
        asked: List[List[str]] = []
        rows = json.loads(json.dumps(self.rows))
        with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
            kept, unmeasured, _ = resolutions.narrow_git_rows_measured(rows, config, self.status)
        return kept, unmeasured, asked

    def test_still_behind_stays_open_as_a_measurement(self) -> None:
        kept, unmeasured, asked = self.recheck()
        self.assertEqual(len(kept), 1)
        self.assertEqual(unmeasured, {})
        self.assertIn("upstream", ls_remotes(asked), "the re-check asked the project")

    def test_pulled_and_pushed_clears(self) -> None:
        self.run_git(self.work, "pull", "-q", "--ff-only", "upstream", "main")
        self.run_git(self.work, "push", "-q", "origin", "main")
        kept, unmeasured, _ = self.recheck()
        self.assertEqual((kept, unmeasured), ([], {}))

    def test_could_not_ask_is_unknown_not_cleared(self) -> None:
        self.run_git(self.work, "pull", "-q", "--ff-only", "upstream", "main")
        self.run_git(self.work, "push", "-q", "origin", "main")
        # Level now, and nothing can say so: the project does not answer.
        self.run_git(
            self.work, "remote", "set-url", "upstream", os.path.join(self.root, "nope.git")
        )
        kept, unmeasured, _ = self.recheck()
        self.assertEqual(len(kept), 1)
        self.assertEqual(unmeasured, {self.work: checks_git.SKIP_ASK_FAILED})

    def test_ask_upstream_off_is_unknown_not_cleared(self) -> None:
        kept, unmeasured, asked = self.recheck(ask_upstream=False)
        self.assertEqual(ls_remotes(asked), [])
        self.assertEqual(len(kept), 1)
        self.assertEqual(unmeasured, {self.work: checks_git.SKIP_ASK_OFF})

    def test_the_skip_list_clears_without_asking(self) -> None:
        kept, _, asked = self.recheck(upstream_skip_repos=[self.work])
        self.assertEqual(ls_remotes(asked), [])
        self.assertEqual(kept, [])


class ThePreferenceExists(unittest.TestCase):
    """`GitProjectRemotes`, defaulting to `upstream`, read the way the light reads it."""

    def test_the_default_and_the_mapping(self) -> None:
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["GitProjectRemotes"], ("git", "project_remotes")
        )
        self.assertEqual(dtconfig.FALLBACK_DEFAULTS["git"]["project_remotes"], ["upstream"])
        self.assertEqual(checks_git.project_remotes({}), ["upstream"])
        merged: Dict[str, Any] = {}
        dtconfig.apply_preference_layer(merged, {"GitProjectRemotes": ["canonical", " ", "up"]})
        self.assertEqual(checks_git.project_remotes(merged), ["canonical", "up"])
        self.assertEqual(checks_git.project_remotes({"git": {"project_remotes": "solo"}}), ["solo"])
        self.assertEqual(checks_git.project_remotes({"git": {"project_remotes": []}}), [])


if __name__ == "__main__":
    unittest.main()
