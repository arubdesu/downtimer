"""A fork's lag behind its parent, asked of GitHub anonymously and measured against the checkout.

Measured on one machine: of 16 GitHub forks, `osquery-extension` had no project remote and was
24 behind on GitHub while the report said nothing, and six more read "at least 1" where GitHub
counted up to 683. Real git against local bare remotes, as `test_project_upstream` builds them;
GitHub is a scripted fetcher that raises on any URL it was not told to answer, so a stray ask
fails the test rather than reaching a network.
"""

import json
import os
import shutil
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import checks_git
import github_forks
import resolutions
import resolvers_git
from test_project_upstream import Forks, rows_for
from test_upstream_state import GIT, quietly

FORK = "me/thing"
PARENT = "them/thing"
FORK_URL = "https://github.com/Me/thing.git"
LOOKUP = github_forks.GITHUB_API + "/repos/" + FORK
# Read once, so a test that sets GitHub's remaining budget to the reserve keeps that number even
# if the module's constant is changed underneath it.
RESERVE = github_forks.RESERVE_FOR_LIGHT_THREE


def compare_url(fork_default: str = "main", parent_default: str = "main") -> str:
    return "{}/repos/{}/compare/{}...them:{}".format(
        github_forks.GITHUB_API, FORK, fork_default, parent_default
    )


def ok(payload: Dict[str, Any]) -> github_forks.Response:
    return 200, {}, json.dumps(payload), ""


def lookup(fork_default: str = "main", parent_default: str = "main") -> github_forks.Response:
    return ok(
        {
            "fork": True,
            "default_branch": fork_default,
            "parent": {"full_name": "Them/thing", "default_branch": parent_default},
        }
    )


def compared(parent_lead: int, tip: str, fork_lead: int = 0) -> github_forks.Response:
    return ok({"ahead_by": parent_lead, "behind_by": fork_lead, "base_commit": {"sha": tip}})


def limited(reset: Optional[int] = None) -> github_forks.Response:
    """GitHub's refusal for the anonymous limit, resetting an hour from now unless told."""
    epoch = reset if reset is not None else int(time.time()) + 3600
    return (
        403,
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(epoch)},
        '{"message": "API rate limit exceeded"}',
        "",
    )


def with_budget(response: github_forks.Response, remaining: int) -> github_forks.Response:
    """The same answer, with the rate-limit headers GitHub sends on every response."""
    status, headers, body, error = response
    headers = dict(
        headers,
        **{
            "x-ratelimit-remaining": str(remaining),
            "x-ratelimit-reset": str(int(time.time()) + 1800),
        },
    )
    return status, headers, body, error


def scripted(answers: Dict[str, github_forks.Response], asked: List[str]) -> github_forks.Fetcher:
    """A fetcher answering only the URLs it was given; anything else is a failed assertion."""

    def fetch(url: str) -> github_forks.Response:
        asked.append(url)
        if url not in answers:
            raise AssertionError("asked GitHub something unscripted: " + url)
        return answers[url]

    return fetch


class ForkCase(Forks):
    """A fork clone whose `origin` is presented as the GitHub fork `me/thing`."""

    def config(self, **git: Any) -> Dict[str, Any]:
        return {"status_path": os.path.join(self.root, "status.json"), "git": git}

    def annotated(
        self,
        record: Dict[str, Any],
        answers: Dict[str, github_forks.Response],
        config: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], List[str], str]:
        record["remote_url"] = FORK_URL
        asked: List[str] = []
        line = quietly(
            lambda: checks_git.annotate_forks(
                [record], config or self.config(), GIT, scripted(answers, asked)
            )
        )
        return record, asked, line

    def tip(self, work: str) -> str:
        return self.run_git(work, "rev-parse", "refs/heads/main")


class AForkWithNoProjectRemote(ForkCase):
    """osquery-extension's case: nothing local names the project, so only GitHub can say."""

    def test_github_counts_it_and_it_is_filed_behind_the_project(self) -> None:
        work = self.fork("solo", project_remote="")
        record, _ = self.inspected(work)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN, "the old answer")
        record, asked, line = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(24, self.tip(work))}
        )
        self.assertEqual(asked, [LOOKUP, compare_url()])
        self.assertEqual(record["fork_state"], github_forks.STATE_ASKED)
        self.assertEqual((record["fork_parent"], record["fork_behind"]), (PARENT, 24))
        self.assertTrue(record["fork_local_level"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        self.assertEqual(record["problems"], [], "advisory: nothing runs from this checkout")
        self.assertIn("1 fork, 1 behind their parent", line)
        rows = rows_for(self, [record])
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["spends_credentials"], "gh repo sync signs in as the operator")
        self.assertEqual(
            rows[0]["items"][0]["command"],
            "gh repo sync me/thing && git -C {} pull --ff-only".format(work),
        )
        self.assertIn(
            "local main at the fork's tip, so 24 behind them/thing", rows[0]["items"][0]["name"]
        )

    def test_an_executed_checkout_has_a_problem_and_fails_its_light(self) -> None:
        work = self.fork("ran", project_remote="")
        record, _ = self.inspected(work, executed=True)
        record["runs_from_checkout"] = True
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(3, self.tip(work))}
        )
        self.assertEqual(record["problems"], ["3 behind project them/thing"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_PROJECT_BEHIND)
        self.assertNotIn("clean @ HEAD", record["description"])

    def test_a_checkout_not_at_the_forks_tip_is_not_said_to_be_behind(self) -> None:
        # GitHub compared the fork's server branch. A checkout somewhere else is told about the
        # fork's lag as the fork's, and keeps its own class.
        work = self.fork("elsewhere", project_remote="")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(24, "0" * 40)}
        )
        self.assertFalse(record["fork_local_level"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertIn("fork me/thing on GitHub 24 behind them/thing", record["description"])
        self.assertEqual(
            resolvers_git.lag_extras(record), ["fork me/thing on GitHub 24 behind them/thing"]
        )

    def test_a_fork_level_with_its_parent_changes_nothing(self) -> None:
        work = self.fork("level", project_remote="")
        record, _ = self.inspected(work)
        description = record["description"]
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(0, self.tip(work))}
        )
        self.assertEqual(record["fork_behind"], 0)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertEqual(record["description"], description)

    def test_a_repository_that_is_not_a_fork_is_asked_once_and_not_compared(self) -> None:
        work = self.fork("original", project_remote="")
        record, _ = self.inspected(work)
        record, asked, _ = self.annotated(
            record, {LOOKUP: ok({"fork": False, "default_branch": "main"})}
        )
        self.assertEqual(asked, [LOOKUP])
        self.assertEqual(record["fork_state"], github_forks.STATE_NOT_A_FORK)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)


class TheFloorIsReplacedByGithubsCount(ForkCase):
    """`autopkg` read "at least 1 behind project upstream"; GitHub counted 443."""

    def test_an_exact_count_replaces_at_least_one(self) -> None:
        work = self.fork("floored")
        self.advance_project("floored")
        record, _ = self.inspected(work)
        self.assertTrue(record["project_behind_is_floor"], "the tip was never fetched here")
        # The project remote, as the operator's clone spells it: the same repository GitHub
        # names as the parent.
        self.run_git(work, "remote", "set-url", "upstream", "git@github.com:them/thing.git")
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(443, self.tip(work))}
        )
        self.assertEqual(record["project_behind"], 443)
        self.assertFalse(record["project_behind_is_floor"])
        self.assertEqual(
            resolvers_git.lag_extras(record),
            ["443 behind project upstream (counted by GitHub)"],
            "said once, as the project's number",
        )
        rows = rows_for(self, [record])
        self.assertTrue(rows[0]["items"][0]["command"].startswith("gh repo sync me/thing && "))

    def test_a_project_remote_that_is_another_repository_keeps_its_own_floor(self) -> None:
        work = self.fork("different")
        self.advance_project("different")
        record, _ = self.inspected(work)
        self.run_git(work, "remote", "set-url", "upstream", "https://github.com/else/thing")
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(443, self.tip(work))}
        )
        self.assertTrue(record["project_behind_is_floor"])
        self.assertNotIn("project_counted_by_github", record)


class WhenGithubWouldRefuseTheSync(ForkCase):
    """No command that fails: the row says why instead."""

    def test_differently_named_default_branches_get_no_sync(self) -> None:
        # munki's case: the fork's default is `master`, the parent's `main`.
        work = self.fork("renamed", project_remote="")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record,
            {
                LOOKUP: lookup("main", "trunk"),
                compare_url("main", "trunk"): compared(86, self.tip(work)),
            },
        )
        self.assertEqual(record["fork_behind"], 86, "the count is still GitHub's to give")
        rows = rows_for(self, [record])
        self.assertEqual(rows[0]["items"][0]["command"], "")
        self.assertFalse(rows[0]["spends_credentials"])
        self.assertIn(
            "the fork's default branch is main and them/thing's is trunk",
            rows[0]["items"][0]["name"],
        )

    def test_a_fork_with_commits_of_its_own_gets_no_sync(self) -> None:
        work = self.fork("diverged", project_remote="")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(5, self.tip(work), fork_lead=2)}
        )
        rows = rows_for(self, [record])
        self.assertEqual(rows[0]["items"][0]["command"], "")
        self.assertIn("has 2 commits them/thing lacks", rows[0]["items"][0]["name"])

    def test_with_a_project_remote_the_pull_from_it_stays(self) -> None:
        # The project moved and was never fetched, so its count is a floor GitHub may replace;
        # a project remote level by its own live count would win outright and file nothing.
        # The pull names the project's HEAD, the tip it was compared with: its default here is
        # `trunk`, and pulling the local `main` from it fails with "couldn't find remote ref".
        work = self.fork("pullable")
        self.advance_project("pullable")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record,
            {
                LOOKUP: lookup("main", "trunk"),
                compare_url("main", "trunk"): compared(4, self.tip(work)),
            },
        )
        rows = rows_for(self, [record])
        self.assertEqual(
            rows[0]["items"][0]["command"], "git -C {} pull --ff-only upstream HEAD".format(work)
        )


class UnknownIsNotZero(ForkCase):
    """Every way of not getting an answer is recorded as not asked, with nothing counted."""

    def test_a_private_fork_is_unknown_not_level(self) -> None:
        work = self.fork("private", project_remote="")
        record, _ = self.inspected(work)
        record, _, line = self.annotated(record, {LOOKUP: (404, {}, "{}", "")})
        self.assertEqual(record["fork_state"], github_forks.STATE_NOT_ASKED)
        self.assertIsNone(record["fork_behind"])
        self.assertEqual(record["fork_skip_detail"], github_forks.NOT_VISIBLE)
        self.assertIn("GitHub fork check not answered", record["description"])
        self.assertIn("not answered: 1 " + github_forks.NOT_VISIBLE, line)
        self.assertEqual(
            resolvers_git.lag_extras(record),
            ["GitHub fork check unknown: " + github_forks.NOT_VISIBLE],
        )

    def test_a_rate_limit_stops_every_further_ask_this_run(self) -> None:
        work = self.fork("limited", project_remote="")
        other = self.fork("cached", project_remote="")
        first, _ = self.inspected(work)
        second, _ = self.inspected(other)
        second["remote_url"] = "https://github.com/me/other"
        # `me/other` is a known fork, so its compare goes first; refused, `me/thing`'s lookup
        # must not follow it.
        cache = {
            "repos": {
                "me/other": {
                    "checked_epoch": int(time.time()),
                    "fork": True,
                    "default": "main",
                    "parent": "them/other",
                    "parent_default": "main",
                }
            },
            "compares": {},
        }
        github_forks.save_cache(self.root, cache)
        other_compare = github_forks.GITHUB_API + "/repos/me/other/compare/main...them:main"
        first["remote_url"] = FORK_URL
        asked: List[str] = []
        quietly(
            lambda: checks_git.annotate_forks(
                [first, second], self.config(), GIT, scripted({other_compare: limited()}, asked)
            )
        )
        self.assertEqual(asked, [other_compare], "one refusal, and nothing asked after it")
        for record in (first, second):
            self.assertEqual(record["fork_state"], github_forks.STATE_NOT_ASKED)
            self.assertIsNone(record["fork_behind"])
            self.assertTrue(record["fork_skip_detail"].startswith(github_forks.RATE_LIMITED))

    def test_a_malformed_answer_is_unknown(self) -> None:
        work = self.fork("odd", project_remote="")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): ok({"status": "diverged"})}
        )
        self.assertEqual(record["fork_state"], github_forks.STATE_NOT_ASKED)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)


class WhatIsNeverAsked(ForkCase):
    """The settings that stop the question, and the repos it is never put for."""

    def never_asked(self, config: Dict[str, Any], state: str, **record_fields: Any) -> None:
        work = self.fork("quiet-" + state, project_remote="")
        record, _ = self.inspected(work)
        record.update(record_fields)
        record, asked, _ = self.annotated(record, {}, config)
        self.assertEqual(asked, [])
        self.assertEqual(record["fork_state"], state)
        self.assertIsNone(record["fork_behind"])

    def test_the_preference_off(self) -> None:
        self.never_asked(self.config(ask_fork_parent=False), github_forks.STATE_OFF)

    def test_a_zero_remote_tip_window(self) -> None:
        self.never_asked(self.config(remote_tip_ttl_hours=0), github_forks.STATE_OFF)

    def test_a_repo_on_the_skip_list(self) -> None:
        work_path = os.path.join(self.root, "repos", "quiet-" + github_forks.STATE_DECLINED)
        self.never_asked(self.config(upstream_skip_repos=[work_path]), github_forks.STATE_DECLINED)

    def test_a_recipe_repo(self) -> None:
        self.never_asked(self.config(), github_forks.STATE_NOT_GITHUB, is_recipe_repo=True)

    def test_a_remote_that_is_not_githubs(self) -> None:
        work = self.fork("corp", project_remote="")
        record, _ = self.inspected(work)
        asked: List[str] = []
        record["remote_url"] = "git@code.corp.example.com:team/thing.git"
        quietly(
            lambda: checks_git.annotate_forks([record], self.config(), GIT, scripted({}, asked))
        )
        self.assertEqual((asked, record["fork_state"]), ([], github_forks.STATE_NOT_GITHUB))


class TheAnswersAreCached(ForkCase):
    def test_a_second_pass_inside_the_window_asks_nothing(self) -> None:
        work = self.fork("again", project_remote="")
        record, _ = self.inspected(work)
        answers = {LOOKUP: lookup(), compare_url(): compared(2, self.tip(work))}
        self.annotated(record, answers)
        again, _ = self.inspected(work)
        again, asked, line = self.annotated(again, answers)
        self.assertEqual(asked, [])
        self.assertEqual(again["fork_behind"], 2)
        self.assertIn("0 answers live, 1 from cache", line)

    def test_an_expired_compare_is_asked_again_and_the_parent_is_not(self) -> None:
        work = self.fork("expired", project_remote="")
        record, _ = self.inspected(work)
        answers = {LOOKUP: lookup(), compare_url(): compared(2, self.tip(work))}
        self.annotated(record, answers)
        cache = github_forks.load_cache(self.root)
        cache["compares"][FORK]["checked_epoch"] -= 13 * 3600
        github_forks.save_cache(self.root, cache)
        again, _ = self.inspected(work)
        _, asked, _ = self.annotated(again, answers)
        self.assertEqual(asked, [compare_url()])


class TheAskCarriesNoCredential(unittest.TestCase):
    """The promise is anonymity, so the argv is pinned: `-q` first, and no Authorization."""

    def test_curl_reads_no_curlrc_and_sends_no_token(self) -> None:
        calls: List[List[str]] = []

        def fake_run(argv: List[str], **_: Any) -> Tuple[int, str, str]:
            calls.append(list(argv))
            return 0, "HTTP/2 200\nx-ratelimit-remaining: 59\n\n{}", ""

        with unittest.mock.patch.object(github_forks.dtcommon, "run", fake_run):
            status, headers, body, error = github_forks.curl_fetch(LOOKUP)
        self.assertEqual(
            (status, headers["x-ratelimit-remaining"], body, error), (200, "59", "{}", "")
        )
        argv = calls[0]
        self.assertEqual(argv[1], "-q", "a ~/.curlrc is read unless -q comes first")
        self.assertFalse([part for part in argv if "authorization" in part.lower()])
        self.assertNotIn("-n", argv)
        self.assertNotIn("--netrc", argv)

    def test_remote_urls_name_the_repository_and_nothing_else(self) -> None:
        for url, expected in (
            ("https://github.com/Me/Thing.git", "me/thing"),
            ("https://token@github.com/me/thing", "me/thing"),
            ("git@github.com:me/thing.git", "me/thing"),
            ("ssh://git@github.com/me/thing.git", "me/thing"),
            ("https://gist.github.com/me/abc", ""),
            ("https://github.example.com/me/thing", ""),
            ("/tmp/thing.git", ""),
        ):
            self.assertEqual(github_forks.github_repo(url), expected, url)


class AReCheckDoesNotClearWhatItCouldNotAsk(ForkCase):
    """The re-check corollary: a fork filed behind on GitHub's count is not cleared by silence."""

    def test_github_silent_keeps_the_repo_and_says_why(self) -> None:
        work = self.fork("rechecked", project_remote="")
        record, _ = self.inspected(work)
        record, _, _ = self.annotated(
            record, {LOOKUP: lookup(), compare_url(): compared(7, self.tip(work))}
        )
        self.assertTrue(checks_git.fork_local_behind(record))
        self.assertTrue(checks_git.holds_upstream_finding(record))
        config = self.config()
        answers = quietly(lambda: checks_git.upstream_answers([work], GIT, self.root, config))
        # The fresh read's remote is the fixture path, so GitHub is not asked at all: exactly
        # the "could not look" a re-check must not report as cleared.
        held, why = quietly(lambda: resolutions.repo_standing(work, GIT, config, answers, record))
        self.assertTrue(held)
        self.assertTrue(why)

    def test_the_guard_is_what_holds_it(self) -> None:
        # Proves the test above fails when the guard is gone: without a recorded GitHub count
        # the same clean fork clears.
        work = self.fork("unguarded", project_remote="")
        record, _ = self.inspected(work)
        config = self.config()
        answers = quietly(lambda: checks_git.upstream_answers([work], GIT, self.root, config))
        held, _ = quietly(lambda: resolutions.repo_standing(work, GIT, config, answers, record))
        self.assertFalse(held)


class TheBudgetIsSpentInOrderAndNotToTheLastAsk(ForkCase):
    """Reset-aware, ordered, reserved and carried: what the anonymous limit costs and keeps."""

    def cached_fork(
        self, name: str, compare_age_hours: float = 13.0, behind: int = 4, tip: str = "0" * 40
    ) -> None:
        cache = github_forks.load_cache(self.root)
        now = int(time.time())
        cache["repos"]["me/" + name] = {
            "checked_epoch": now,
            "fork": True,
            "default": "main",
            "parent": "them/" + name,
            "parent_default": "main",
        }
        cache["compares"]["me/" + name] = {
            "checked_epoch": now - int(compare_age_hours * 3600),
            "behind": behind,
            "ahead": 0,
            "fork_tip": tip,
            "question": "main...them:main",
        }
        github_forks.save_cache(self.root, cache)

    def test_a_refusal_records_the_reset_and_nothing_is_asked_before_it(self) -> None:
        work = self.fork("waits", project_remote="")
        record, _ = self.inspected(work)
        self.annotated(record, {LOOKUP: limited()})
        self.assertTrue(github_forks.load_cache(self.root)["limit"]["reset_epoch"] > time.time())
        again, _ = self.inspected(work)
        again, asked, line = self.annotated(again, {})
        self.assertEqual(asked, [], "the ask would be refused, so it is not made")
        self.assertTrue(again["fork_skip_detail"].startswith(github_forks.RATE_LIMITED))
        self.assertIn(github_forks.RATE_LIMITED, line)

    def test_after_the_reset_the_ask_is_made_and_the_stop_cleared(self) -> None:
        work = self.fork("resumes", project_remote="")
        record, _ = self.inspected(work)
        self.annotated(record, {LOOKUP: limited(reset=int(time.time()) - 1)})
        again, _ = self.inspected(work)
        again, asked, _ = self.annotated(
            again, {LOOKUP: lookup(), compare_url(): compared(3, self.tip(work))}
        )
        self.assertEqual(asked, [LOOKUP, compare_url()])
        self.assertEqual(again["fork_behind"], 3)
        self.assertEqual(github_forks.load_cache(self.root)["limit"], {})

    def test_an_unrenewed_compare_is_carried_and_labeled(self) -> None:
        work = self.fork("carried", project_remote="")
        record, _ = self.inspected(work)
        self.cached_fork("thing", behind=4, tip=self.tip(work))
        record, asked, line = self.annotated(record, {compare_url(): limited()})
        self.assertEqual(asked, [compare_url()])
        self.assertEqual(record["fork_state"], github_forks.STATE_ASKED)
        self.assertEqual(record["fork_behind"], 4)
        self.assertTrue(record["fork_carried_from_utc"])
        self.assertIn("as of " + record["fork_carried_from_utc"], record["description"])
        self.assertTrue(record["fork_skip_detail"].startswith(github_forks.RATE_LIMITED))
        self.assertIn("1 kept from an earlier compare", line)
        self.assertTrue(any("as of" in extra for extra in resolvers_git.lag_extras(record)))

    def test_a_404_on_the_compare_is_not_carried(self) -> None:
        # GitHub answered about the question itself, so the old count is not evidence.
        work = self.fork("gone", project_remote="")
        record, _ = self.inspected(work)
        self.cached_fork("thing", behind=4, tip=self.tip(work))
        record, _, _ = self.annotated(record, {compare_url(): (404, {}, "{}", "")})
        self.assertEqual(record["fork_state"], github_forks.STATE_NOT_ASKED)
        self.assertIsNone(record["fork_behind"])
        self.assertFalse(record["fork_carried_from_utc"])

    def test_known_forks_are_renewed_before_unseen_repos_are_looked_up(self) -> None:
        work = self.fork("ordered", project_remote="")
        record, _ = self.inspected(work)
        known, _ = self.inspected(self.fork("known", project_remote=""))
        known["remote_url"] = "https://github.com/me/known"
        self.cached_fork("known")
        known_compare = github_forks.GITHUB_API + "/repos/me/known/compare/main...them:main"
        record["remote_url"] = FORK_URL
        asked: List[str] = []
        quietly(
            lambda: checks_git.annotate_forks(
                [record, known],
                self.config(),
                GIT,
                scripted(
                    {
                        known_compare: compared(1, "1" * 40),
                        LOOKUP: lookup(),
                        compare_url(): compared(0, self.tip(work)),
                    },
                    asked,
                ),
            )
        )
        self.assertEqual(asked, [known_compare, LOOKUP, compare_url()])

    def test_asking_stops_at_the_reserve_and_carries_the_rest(self) -> None:
        work = self.fork("reserved", project_remote="")
        record, _ = self.inspected(work)
        known, _ = self.inspected(self.fork("known", project_remote=""))
        known["remote_url"] = "https://github.com/me/known"
        self.cached_fork("known", behind=2)
        known_compare = github_forks.GITHUB_API + "/repos/me/known/compare/main...them:main"
        record["remote_url"] = FORK_URL
        asked: List[str] = []
        at_reserve = with_budget(compared(1, "1" * 40), RESERVE)
        line = quietly(
            lambda: checks_git.annotate_forks(
                [record, known], self.config(), GIT, scripted({known_compare: at_reserve}, asked)
            )
        )
        self.assertEqual(asked, [known_compare], "the reserve is left for light 3")
        self.assertEqual(known["fork_behind"], 1)
        self.assertEqual(record["fork_state"], github_forks.STATE_NOT_ASKED)
        self.assertIn("kept for light 3", record["fork_skip_detail"])
        self.assertIn("kept for light 3", line)
        self.assertIn("kept for light 3", github_forks.load_cache(self.root)["limit"]["detail"])

    def test_a_private_repo_is_asked_once_a_day_not_every_run(self) -> None:
        work = self.fork("private-daily", project_remote="")
        record, _ = self.inspected(work)
        self.annotated(record, {LOOKUP: (404, {}, "{}", "")})
        again, _ = self.inspected(work)
        again, asked, _ = self.annotated(again, {})
        self.assertEqual(asked, [])
        self.assertEqual(again["fork_skip_detail"], github_forks.NOT_VISIBLE)
        cache = github_forks.load_cache(self.root)
        cache["repos"][FORK]["checked_epoch"] -= 25 * 3600
        github_forks.save_cache(self.root, cache)
        third, _ = self.inspected(work)
        _, asked, _ = self.annotated(third, {LOOKUP: (404, {}, "{}", "")})
        self.assertEqual(asked, [LOOKUP])

    def test_parent_expiry_is_spread_across_two_days_either_side_of_a_week(self) -> None:
        names = ["me/repo{}".format(index) for index in range(40)]
        hours = {github_forks.parent_ttl_hours(name, {}) for name in names}
        self.assertTrue(all(7 * 24 - 48 <= value <= 7 * 24 + 48 for value in hours))
        self.assertGreater(len(hours), 20, "a constant window would expire them all together")
        self.assertEqual(
            github_forks.parent_ttl_hours("me/repo1", {}),
            github_forks.parent_ttl_hours("me/repo1", {}),
        )


class ACarriedCountDoesNotClearAReCheck(unittest.TestCase):
    """The re-check corollary for a kept count: it is not GitHub answering now."""

    def standing(self, carried_from: str) -> Tuple[bool, str]:
        recorded = {
            "fork_state": github_forks.STATE_ASKED,
            "fork_local_level": True,
            "fork_behind": 5,
        }
        # The fields `inspect_repo` writes that `classify_repo` reads, for a clean checkout on its
        # default branch whose upstream was asked and is level: only the fork count is left.
        fresh_record = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "unmerged_commits": 0,
            "dirty_count": 0,
            "off_default": False,
            "default_branch": "main",
            "upstream_state": checks_git.UPSTREAM_ASKED,
            "fork_state": github_forks.STATE_ASKED,
            "fork_local_level": False,
            "fork_behind": 5,
            "fork_carried_from_utc": carried_from,
            "fork_skip_detail": "GitHub rate limit (resets soon)",
        }
        # A checkout of its own, so the test does not depend on the tree it runs from being one:
        # `is_checkout` asks for `.git`, which an exported or archived tree does not have.
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        os.mkdir(os.path.join(directory, ".git"))
        with (
            unittest.mock.patch.object(resolutions, "recipe_repo_unmeasured", return_value=False),
            unittest.mock.patch.object(checks_git, "reinspect", return_value=fresh_record),
        ):
            self.assertEqual(checks_git.classify_repo(fresh_record), checks_git.CLASS_CLEAN)
            return resolutions.repo_standing(directory, GIT, {}, {}, recorded)

    def test_a_carried_count_keeps_the_row(self) -> None:
        held, why = self.standing("2026-10-29T07:12:20Z")
        self.assertTrue(held)
        self.assertIn("rate limit", why)

    def test_the_carried_stamp_is_what_holds_it(self) -> None:
        # The same fresh record measured this run clears: the guard above is what kept it.
        held, _ = self.standing("")
        self.assertFalse(held)


if __name__ == "__main__":
    unittest.main()
