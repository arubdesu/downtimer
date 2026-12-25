"""The batch tool: re-check first, fast-forward pulls only, one per host with a pause, stop on a
refusal, and a dry run that runs nothing.

Nothing here runs git. The re-check and the runner are fakes scripted per question, and the runner
raises on any argv it was not scripted for, so *never ran* is an assertion rather than a hope.
"""

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import artifacts
import batch_handover
import dtcommon
import dtconfig
import recheck_scenes
import resolution_model
import resolutions

SIDECAR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sidecar")
if SIDECAR not in sys.path:
    sys.path.insert(0, SIDECAR)

import batch_pull  # noqa: E402

PAUSE = 2.0


def pull(path: str) -> str:
    return resolution_model.shell_command(
        "git -C", resolution_model.shell_argument(path), "pull --ff-only"
    )


class Machine:
    """A scratch support directory, a scripted re-check and a scripted runner sharing a clock."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.support = os.path.join(root, "support")
        os.makedirs(self.support)
        self.status_path = os.path.join(self.support, "status.json")
        self.git = os.path.join(root, "git")
        with open(self.git, "w") as handle:
            handle.write("#!/bin/sh\nexit 99\n")
        os.chmod(self.git, stat.S_IRWXU)
        self.config: Dict[str, Any] = {
            "status_path": self.status_path,
            "tool_paths": {"git": self.git},
        }
        self.config_error: Optional[str] = None
        # What dependencies.verify_dependency answers for git: the signature pin's verdict.
        self.git_verdict: Tuple[bool, str] = (True, "git: fake, pin not evaluated")
        self.verified: List[str] = []
        # path -> the command the report lists for it
        self.report: Dict[str, str] = {}
        # path -> what the re-check answers: a command (still open), "cleared", "unknown", "refiled"
        self.fresh: Dict[str, str] = {}
        self.urls: Dict[str, str] = {}
        # path -> `remote.<name>.url` as configured, when an `insteadOf` rule rewrites it
        self.configured: Dict[str, str] = {}
        # path -> (exit code, stdout, stderr) of its pull
        self.pull_answers: Dict[str, Tuple[int, str, str]] = {}
        self.events: List[Tuple[str, str]] = []
        self.pull_starts: List[Tuple[float, str]] = []
        self.pull_ends: List[Tuple[float, str]] = []
        self.now = 1000.0
        self.slept: List[float] = []

    def write_report(self) -> None:
        # One item per selected path, with the command the report lists for it.
        items = [
            {"name": os.path.basename(path), "path": path, "command": command}
            for path, command in self.report.items()
        ]
        error = artifacts.publish(
            os.path.join(self.support, resolutions.RESOLUTIONS_FILENAME),
            resolutions.RESOLUTIONS_SCHEMA,
            {"resolutions": [{"category": "git-repos", "title": "behind", "items": items}]},
        )
        assert not error, error

    def recheck(
        self,
        category: str,
        config: Dict[str, Any],
        status_path: str,
        only_path: str,
        refiled: Dict[str, Dict[str, Any]],
        measured: Any,
    ) -> Tuple[List[Any], str, bool]:
        self.events.append(("recheck", only_path))
        answer = self.fresh[only_path]
        if answer == "unknown":
            return [], "git-repos: its remote would not answer, so nothing was verified", False
        if answer == "cleared":
            return [], "git-repos: re-inspected", True
        if answer == "refiled":
            refiled[only_path] = {"path": only_path}
            return [], "git-repos: re-inspected", True
        row = {"category": category, "items": [{"path": only_path, "command": answer}]}
        return [row], "git-repos: re-inspected", True

    def run(self, argv: List[str], **keywords: Any) -> Tuple[int, str, str]:
        path = str(keywords.get("cwd", ""))
        if argv[0] != self.git:
            raise AssertionError("ran something other than the configured git: {}".format(argv))
        if "ls-remote" in argv:
            return 0, self.urls.get(path, "https://github.com/x/y.git") + "\n", ""
        # `pull_urls`' reads: the branch, its remote (none set: origin), the configured URL.
        if "symbolic-ref" in argv:
            return 0, "main\n", ""
        if "--get" in argv:
            return 1, "", ""
        if "--get-all" in argv:
            url = self.configured.get(path) or self.urls.get(path, "https://github.com/x/y.git")
            return 0, url + "\n", ""
        if "pull" in argv:
            self.events.append(("pull", path))
            self.pull_starts.append((self.now, path))
            self.now += 1.0
            self.pull_ends.append((self.now, path))
            return self.pull_answers.get(path, (0, "Fast-forward\n", ""))
        raise AssertionError("unscripted argv: {}".format(argv))

    def verify(self, name: str, config: Dict[str, Any]) -> Tuple[bool, str]:
        self.verified.append(name)
        return self.git_verdict

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds

    def clock(self) -> float:
        return self.now

    def main(self, *arguments: str) -> Tuple[int, str]:
        self.write_report()
        captured = io.StringIO()
        with (
            unittest.mock.patch.object(dtcommon, "open_log_file", lambda label: None),
            unittest.mock.patch.object(
                dtconfig, "load_config", lambda path: (dict(self.config), self.config_error)
            ),
            contextlib.redirect_stdout(captured),
        ):
            code = batch_pull.main(
                list(arguments) + ["--status", self.status_path, "--config", "unused.json"],
                recheck=self.recheck,
                runner=self.run,
                sleep=self.sleep,
                clock=self.clock,
                verify=self.verify,
            )
        return code, captured.getvalue()

    def pulled(self) -> List[str]:
        return [path for kind, path in self.events if kind == "pull"]

    def record(self) -> Dict[str, Any]:
        with open(os.path.join(self.support, batch_pull.RECORD_FILENAME)) as handle:
            runs = json.load(handle)["runs"]
        return dict(runs[-1])


class TheBatchTool(unittest.TestCase):
    def setUp(self) -> None:
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.machine = Machine(self.scratch.name)

    def select(self, path: str, command: str, fresh: Optional[str] = None) -> str:
        self.machine.report[path] = command
        self.machine.fresh[path] = command if fresh is None else fresh
        return path

    def paths(self) -> List[str]:
        # One `--path` per selected item, as the copied line passes them.
        return [word for path in self.machine.report for word in ("--path", path)]

    def test_only_fast_forward_pulls_of_the_items_own_path_run(self) -> None:
        plain = self.select("/src/plain", pull("/src/plain"))
        fork = self.select("/src/fork", pull("/src/fork") + " upstream HEAD")
        self.select("/src/synced", "gh repo sync me/synced && " + pull("/src/synced"))
        self.select("/src/merge", "git -C /src/merge pull")
        self.select("/src/rebase", "git -C /src/rebase pull --ff-only --rebase")
        self.select("/src/other", pull("/src/elsewhere"))
        self.select("/src/option", pull("/src/option") + " --upload-pack=x HEAD")
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, 0, output)
        self.assertEqual(self.machine.pulled(), [plain, fork])
        verdicts = {item["path"]: item["verdict"] for item in self.machine.record()["items"]}
        for path in ("/src/synced", "/src/merge", "/src/rebase", "/src/other", "/src/option"):
            self.assertEqual(verdicts[path], batch_pull.NOT_RUN, path)
        self.assertIn("to paste (not run by the batch tool): gh repo sync me/synced", output)

    def test_the_pull_runs_hardened_in_the_repo_with_exactly_the_items_arguments(self) -> None:
        fork = self.select("/src/a b", pull("/src/a b") + " upstream HEAD")
        seen: List[Tuple[List[str], Dict[str, Any]]] = []
        original = self.machine.run

        def watching(argv: List[str], **keywords: Any) -> Tuple[int, str, str]:
            seen.append((argv, keywords))
            return original(argv, **keywords)

        self.machine.run = watching  # type: ignore[method-assign]
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, 0, output)
        (argv, keywords), *_ = [(each, kept) for each, kept in seen if "pull" in each]
        # The item's arguments, with no other remote and no submodule fetched.
        self.assertEqual(
            argv[-6:],
            ["fetch.all=false", "pull", "--no-recurse-submodules", "--ff-only", "upstream", "HEAD"],
        )
        self.assertEqual(argv[argv.index("fetch.all=false") - 1], "-c")
        # The URLs its output is cleaned against are the remote the pull named.
        self.assertEqual(seen[-1][0][-3:], ["config", "--get-all", "remote.upstream.url"])
        self.assertEqual(keywords["cwd"], fork)
        self.assertEqual(keywords["extra_env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertIn("protocol.allow=never", argv)

    def test_every_item_is_rechecked_first_and_the_fresh_command_decides(self) -> None:
        first = self.select("/src/first", pull("/src/first"))
        # The report offered a pull; the tree became dirty since, and the re-check files it
        # with a look instead.
        self.select("/src/dirty", pull("/src/dirty"), fresh="git -C /src/dirty status --short")
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, 0, output)
        self.assertEqual(
            self.machine.events,
            [("recheck", first), ("recheck", "/src/dirty"), ("pull", first)],
        )
        self.assertIn("not run by the batch tool: /src/dirty: git -C /src/dirty status", output)

    def test_an_item_already_cleared_is_skipped_and_said_so(self) -> None:
        self.select("/src/done", pull("/src/done"), fresh="cleared")
        kept = self.select("/src/kept", pull("/src/kept"))
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, 0, output)
        self.assertEqual(self.machine.pulled(), [kept])
        self.assertIn("already cleared: /src/done", output)

    def test_an_item_the_recheck_could_not_look_at_or_refiled_is_not_run(self) -> None:
        self.select("/src/unasked", pull("/src/unasked"), fresh="unknown")
        self.select("/src/moved", pull("/src/moved"), fresh="refiled")
        code, output = self.machine.main(*self.paths(), "--path", "/src/absent")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.machine.pulled(), [])
        self.assertIn("not re-checked: /src/unasked: git-repos: its remote would not", output)
        self.assertIn("filed elsewhere: /src/moved", output)
        self.assertIn("not in the report: /src/absent", output)

    def test_a_dry_run_prints_the_plan_and_runs_nothing(self) -> None:
        planned = self.select("/src/one", pull("/src/one"))
        self.select("/src/two", pull("/src/two"))
        code, output = self.machine.main(*self.paths(), "--dry-run")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.machine.pulled(), [])
        self.assertIn("1. {} [github.com]: {}".format(planned, pull(planned)), output)
        self.assertIn("dry run: nothing runs", output)
        self.assertTrue(self.machine.record()["dry_run"])

    def test_one_pull_per_host_at_a_time_with_the_pause_between_pulls_to_one_host(self) -> None:
        hub_one = self.select("/src/hub-one", pull("/src/hub-one"))
        hub_two = self.select("/src/hub-two", pull("/src/hub-two"))
        hub_three = self.select("/src/hub-three", pull("/src/hub-three"))
        lab = self.select("/src/lab", pull("/src/lab"))
        self.machine.urls[lab] = "git@gitlab.example.org:team/lab.git"
        code, output = self.machine.main(*self.paths(), "--pause", str(PAUSE))
        self.assertEqual(code, 0, output)
        # Interleaved across hosts, selection order kept within each.
        self.assertEqual(self.machine.pulled(), [hub_one, lab, hub_two, hub_three])
        hosts = dict.fromkeys([hub_one, hub_two, hub_three], "github.com")
        hosts[lab] = "gitlab.example.org"
        ends: Dict[str, float] = {}
        for (start, path), (end, _) in zip(self.machine.pull_starts, self.machine.pull_ends):
            previous = ends.get(hosts[path])
            if previous is not None:
                self.assertGreaterEqual(start - previous, PAUSE, path)
            self.assertTrue(all(other <= start for other in ends.values()), "two at once")
            ends[hosts[path]] = end
        # The first pause overlapped the other host's pull, so it waited only the remainder.
        self.assertEqual(self.machine.slept, [1.0, PAUSE])

    def test_a_rate_limit_answer_stops_the_run_and_says_what_is_left(self) -> None:
        ran = self.select("/src/ran", pull("/src/ran"))
        refused = self.select("/src/refused", pull("/src/refused"))
        left = self.select("/src/left", pull("/src/left"))
        self.machine.pull_answers[refused] = (
            128,
            "",
            "fatal: unable to access 'https://github.com/x/y.git/': "
            "The requested URL returned error: 429\n",
        )
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, batch_pull.EXIT_RATE_LIMITED, output)
        self.assertEqual(self.machine.pulled(), [ran, refused])
        record = self.machine.record()
        verdicts = {item["path"]: item["verdict"] for item in record["items"]}
        self.assertEqual(
            [verdicts[ran], verdicts[refused], verdicts[left]],
            [batch_pull.PULLED, batch_pull.REFUSED, batch_pull.LEFT],
        )
        self.assertIn("returned error: 429", record["stopped_by"])
        self.assertIn("to paste (left): " + pull(left), output)

    def test_the_daemons_own_refusal_wording_stops_it_too(self) -> None:
        self.assertTrue(batch_pull.refusal_line("remote: API rate limit exceeded for 1.2.3.4"))
        self.assertTrue(batch_pull.refusal_line("error: Unexpected status code 403 from GitHub"))
        self.assertEqual(batch_pull.refusal_line("fatal: Not possible to fast-forward"), "")
        self.assertEqual(batch_pull.refusal_line("The requested URL returned error: 403"), "")

    def test_an_ordinary_failure_is_reported_and_the_run_goes_on(self) -> None:
        diverged = self.select("/src/diverged", pull("/src/diverged"))
        after = self.select("/src/after", pull("/src/after"))
        self.machine.pull_answers[diverged] = (128, "", "fatal: Not possible to fast-forward\n")
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, batch_pull.EXIT_PULL_FAILED, output)
        self.assertEqual(self.machine.pulled(), [diverged, after])

    def test_a_credential_in_git_output_is_never_stored_or_logged(self) -> None:
        failed = self.select("/src/failed", pull("/src/failed"))
        refused = self.select("/src/refused", pull("/src/refused"))
        self.machine.pull_answers[failed] = (
            128,
            "",
            "fatal: unable to access 'https://user:ghp_secret@example.invalid/x.git/': gone\n",
        )
        self.machine.pull_answers[refused] = (
            128,
            "",
            "fatal: unable to access 'https://ghp_other@example.invalid/y.git/': "
            "The requested URL returned error: 429\n",
        )
        code, output = self.machine.main(*self.paths())
        self.assertEqual(code, batch_pull.EXIT_RATE_LIMITED, output)
        record = json.dumps(self.machine.record())
        for secret in ("ghp_secret", "ghp_other"):
            self.assertNotIn(secret, record, "batch-pull.json")
            self.assertNotIn(secret, output, "the log")
        self.assertIn("example.invalid/x.git", record, "the output is kept, without the token")

    def test_a_token_an_insteadof_rule_put_in_the_path_is_never_stored_or_logged(self) -> None:
        # git names the URL it used, which `url.<base>.insteadOf` rewrote with a token in its
        # path; the stored output and the refusal name the configured one instead.
        rewritten = "https://example.invalid/oauth2/ghp_secret/o/r.git"
        for answer in (
            (128, "", "fatal: unable to access '{}/': gone\n".format(rewritten)),
            (128, "", "fatal: unable to access '{}/': error: 429\n".format(rewritten)),
            (0, "From {}\n * branch main -> FETCH_HEAD\n".format(rewritten), ""),
        ):
            with self.subTest(answer=answer):
                self.machine.report.clear()
                self.machine.fresh.clear()
                path = self.select("/src/rewritten", pull("/src/rewritten"))
                self.machine.urls[path] = rewritten
                self.machine.configured[path] = "https://example.invalid/o/r.git"
                self.machine.pull_answers[path] = answer
                _, output = self.machine.main(*self.paths())
                record = json.dumps(self.machine.record())
                self.assertNotIn("ghp_secret", record, "batch-pull.json")
                self.assertNotIn("ghp_secret", output, "the log")
                self.assertIn("https://example.invalid/o/r.git", record)

    def test_each_fatal_exit_is_its_own_code_in_the_order_it_is_met(self) -> None:
        self.select("/src/one", pull("/src/one"))
        self.machine.config_error = "not JSON"
        self.assertEqual(self.machine.main(*self.paths())[0], batch_pull.EXIT_BAD_CONFIG)
        self.machine.config_error = None
        self.machine.config["tool_paths"] = {"git": os.path.join(self.scratch.name, "no-git")}
        self.assertEqual(self.machine.main(*self.paths())[0], batch_pull.EXIT_NO_GIT)
        self.machine.config["tool_paths"] = {"git": self.machine.git}
        with artifacts.run_lock(self.machine.support, "git") as holder:
            self.assertEqual(holder, "")
            code, _ = self.machine.main(*self.paths())
        self.assertEqual(code, batch_pull.EXIT_GIT_LIGHT_RUNNING)
        self.assertEqual(self.machine.events, [], "acted while the Git light held its lock")
        with unittest.mock.patch.object(artifacts, "load", lambda path, schema: ({}, "torn")):
            self.assertEqual(self.machine.main(*self.paths())[0], batch_pull.EXIT_REPORT_UNREADABLE)
        codes = [
            batch_pull.EXIT_UNEXPECTED,
            batch_pull.EXIT_USAGE,
            batch_pull.EXIT_BAD_CONFIG,
            batch_pull.EXIT_REPORT_UNREADABLE,
            batch_pull.EXIT_NO_GIT,
            batch_pull.EXIT_GIT_LIGHT_RUNNING,
            batch_pull.EXIT_RATE_LIMITED,
            batch_pull.EXIT_PULL_FAILED,
        ]
        self.assertEqual(codes, list(range(1, len(codes) + 1)))

    def test_a_git_the_signature_pin_refuses_runs_nothing(self) -> None:
        self.select("/src/one", pull("/src/one"))
        self.machine.git_verdict = (False, "git: signed by another team")
        code, _ = self.machine.main(*self.paths())
        self.assertEqual(code, batch_pull.EXIT_NO_GIT)
        self.assertEqual(self.machine.verified, ["git"])
        self.assertEqual(self.machine.events, [], "pulled with a git the pin refused")

    def test_the_host_is_read_from_https_scp_and_ssh_urls(self) -> None:
        cases = {
            "https://github.com/x/y.git": "github.com",
            "git@GitHub.com:x/y.git": "github.com",
            "ssh://git@gitlab.example.org:2222/x/y.git": "gitlab.example.org",
            "": batch_pull.UNREAD_HOST,
        }
        for url, host in cases.items():
            item: Any = {"path": "/src/x", "pull": ["pull", "--ff-only"]}

            def answer(argv: List[str], url: str = url, **keywords: Any) -> Tuple[int, str, str]:
                return (0, url + "\n", "") if url else (2, "", "no remote")

            self.assertEqual(batch_pull.remote_host(item, self.machine.git, answer), host, url)


class TheBatchCommandOnAFinding(unittest.TestCase):
    def test_a_row_with_pull_items_gets_one_quoted_line_naming_only_those(self) -> None:
        rows: List[Dict[str, Any]] = [
            {
                "category": "git-repos",
                "items": [
                    {"path": "/src/a b", "command": pull("/src/a b")},
                    {"path": "/src/sync", "command": "gh repo sync me/x && " + pull("/src/sync")},
                    {"path": "/src/c", "command": pull("/src/c") + " upstream HEAD"},
                ],
            },
            {"category": "unused-apps", "items": [{"path": "/A.app", "command": "open -a /A.app"}]},
            {"category": "git-repos", "items": [], "batch_command": "stale"},
        ]
        batch_handover.attach(rows)
        self.assertEqual(
            rows[0]["batch_command"],
            "managed_python3 {} --path '/src/a b' --path /src/c".format(
                batch_handover.SIDECAR_ENTRY_POINT
            ),
        )
        self.assertNotIn("batch_command", rows[1])
        self.assertNotIn("batch_command", rows[2])

    def test_the_entry_point_is_the_sidecar_beside_the_daemon(self) -> None:
        self.assertEqual(batch_handover.SIDECAR_ENTRY_POINT, os.path.join(SIDECAR, "batch_pull.py"))
        self.assertTrue(os.path.isfile(batch_handover.SIDECAR_ENTRY_POINT))


class ARealPullStoresNoRewrittenToken(unittest.TestCase):
    """A real `git pull` through `run_pulls`: git's `From` line names the URL an `insteadOf`
    rule rewrote, without userinfo, a trailing `/` or `.git`, so matching the URL as configured
    or as `ls-remote --get-url` prints it misses it."""

    def test_the_from_line_is_cleaned(self) -> None:
        item = self.pulled(fetch_all=False)
        self.assertEqual(item["exit_code"], 0, item["output"])
        self.assertIn("From ", item["output"], "the state this test is about")
        self.assertNotIn("ghp_secret", item["output"])
        self.assertIn("https://example.invalid/o/r", item["output"])

    def test_fetch_all_fetches_no_other_remote(self) -> None:
        # With `fetch.all` set, the pull fetched every remote, and the output was cleaned
        # against the pulled one's URL only: another remote's rewritten token stayed.
        item = self.pulled(fetch_all=True)
        self.assertNotIn("ghp_other", item["output"], item["output"])
        self.assertEqual(item["exit_code"], 0, item["output"])

    def pulled(self, fetch_all: bool) -> batch_pull.Item:
        root = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-from-line-"))
        self.addCleanup(shutil.rmtree, root, True)
        git = recheck_scenes.GIT
        environment = dict(
            os.environ,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="F",
            GIT_AUTHOR_EMAIL="f@example.invalid",
            GIT_COMMITTER_NAME="F",
            GIT_COMMITTER_EMAIL="f@example.invalid",
        )

        def run(cwd: str, *arguments: str) -> None:
            subprocess.run(
                [git, "-c", "commit.gpgsign=false", *arguments],
                cwd=cwd,
                env=environment,
                check=True,
                capture_output=True,
            )

        hidden = os.path.join(root, "oauth2", "ghp_secret")
        origin = os.path.join(hidden, "o", "r.git")
        run(root, "init", "--quiet", "--bare", "--initial-branch=main", origin)
        seed = os.path.join(root, "seed")
        run(root, "clone", "--quiet", origin, seed)
        with open(os.path.join(seed, "README"), "w") as handle:
            handle.write("one\n")
        run(seed, "add", "README")
        run(seed, "commit", "--quiet", "-m", "one")
        run(seed, "push", "--quiet", "origin", "HEAD:main")
        work = os.path.join(root, "work")
        run(root, "clone", "--quiet", origin, work)
        run(work, "remote", "set-url", "origin", "https://example.invalid/o/r.git")
        run(work, "config", "url.{}/.insteadOf".format(hidden), "https://example.invalid/")
        if fetch_all:
            run(work, "remote", "add", "mirror", "review:o/r")
            run(work, "config", "url.oauth2/ghp_other/.insteadOf", "review:")
            run(work, "config", "fetch.all", "true")
        with open(os.path.join(seed, "README"), "a") as handle:
            handle.write("two\n")
        run(seed, "commit", "--quiet", "-am", "two")
        run(seed, "push", "--quiet", "origin", "HEAD:main")
        item: batch_pull.Item = {
            "path": work,
            "category": "git-repos",
            "command": pull(work),
            "verdict": batch_pull.PLANNED,
            "note": "",
            "host": "example.invalid",
            "pull": ["pull", "--ff-only"],
            "exit_code": -1,
            "output": "",
        }
        with (
            unittest.mock.patch.dict(os.environ, environment),
            unittest.mock.patch.object(
                batch_pull.checks_git, "ALLOWED_PROTOCOLS", ("https", "ssh", "file")
            ),
        ):
            batch_pull.run_pulls(
                [item], git, 0.0, dtcommon.run, lambda seconds: None, time.monotonic
            )
        return item


if __name__ == "__main__":
    unittest.main()
