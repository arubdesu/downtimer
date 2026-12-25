"""Upstream state is asked for, or declared unknown, and never assumed.

Measured on one machine: of 99 repos, 22 were behind upstream and 19 of those reported
`behind: 0`, every miss a repo nothing had asked - `behind` came from a remote-tracking ref as
old as the last fetch, and 65 of 67 non-recipe repos had last fetched over 48 hours before. The
fix asks every repo's upstream with `ls-remote`, records which repos were and were not asked,
and lets only an asked repo move the light.

Asking on by default made the hardening load-bearing, so the transport rules are tested against
real git: throwaway repos and local bare remotes under a temporary directory, with git blind to
the operator's own config (`HOME`, `GIT_CONFIG_GLOBAL` and `GIT_CONFIG_NOSYSTEM` all point into
the fixture). Nothing here reaches a network: remotes are paths, an ssh URL only ever meets a
local script standing in for ssh, and the allowlist is widened to `file` only by tests that say
so. Where a test proves something does *not* run, a control run first proves the same setup
does run it without the protection, so the absence is a measurement rather than a typo.
"""

import contextlib
import http.server
import io
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Optional, Tuple

import artifacts
import checks_git
import coverage_report
import dtconfig
import recheck_scenes
import resolution_model
import resolutions
import resolvers_git
from fixture_templates import copy_template, templated
from git_binary import GIT

WITH_FILE = ("https", "ssh", "file")
# Inherited variables that would let the operator's environment reach into a fixture repo.
LEAKY_VARIABLES = (
    "GIT_ALLOW_PROTOCOL",
    "GIT_SSH_COMMAND",
    "GIT_SSH",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_PROTOCOL_FROM_USER",
    "GIT_EXEC_PATH",
    "GIT_ASKPASS",
    "SSH_ASKPASS",
)


def quietly(work: Any) -> Any:
    """The checks log to stdout, and a test suite should not."""
    with contextlib.redirect_stdout(io.StringIO()):
        return work()


def hermetic_environment(root: str) -> Dict[str, str]:
    """What git is told so that it cannot see past `root`: its own HOME and a fixed config."""
    global_config = os.path.join(root, "gitconfig")
    with open(global_config, "w") as handle:
        handle.write(
            "[user]\n\tname = Fixture\n\temail = fixture@example.invalid\n"
            "[init]\n\tdefaultBranch = main\n[advice]\n\tdetachedHead = false\n"
        )
    return {
        "HOME": root,
        "GIT_CONFIG_GLOBAL": global_config,
        "GIT_CONFIG_NOSYSTEM": "1",
        # Discovery stops here, so a git run in a directory that is not a repo cannot find
        # one somewhere above the fixture.
        "GIT_CEILING_DIRECTORIES": os.path.dirname(root),
        "GIT_TERMINAL_PROMPT": "0",
    }


def fixture_git(cwd: str, arguments: Tuple[str, ...], environment: Optional[Dict[str, str]]) -> str:
    """Fixture setup only, unhardened on purpose: this is the operator's git, not ours."""
    done = subprocess.run(
        [GIT] + list(arguments),
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=30,
        env=environment,
    )
    if done.returncode != 0:
        raise AssertionError("fixture git {} failed: {}".format(arguments, done.stderr))
    return done.stdout.strip()


class ThrowawayRepos(unittest.TestCase):
    """A temporary directory of repos and bare remotes, and an environment git cannot escape."""

    templates = ""
    template_environment: Dict[str, str] = {}

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Templates are built in an environment fixed now, before any test has changed
        # os.environ, so nothing a test sets - a PATH, an allowlist - reaches another's copy.
        cls.templates = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-templates-"))
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)
        # A dict comprehension: the inherited environment minus every variable that leaks.
        environment = {
            name: value for name, value in os.environ.items() if name not in LEAKY_VARIABLES
        }
        environment.update(hermetic_environment(cls.templates))
        cls.template_environment = environment

    def setUp(self) -> None:
        if not os.path.exists(GIT):
            self.skipTest("no git at {}".format(GIT))
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-upstream-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        environment = unittest.mock.patch.dict(os.environ, hermetic_environment(self.root))
        environment.start()
        self.addCleanup(environment.stop)
        for name in LEAKY_VARIABLES:
            os.environ.pop(name, None)

    def run_git(self, cwd: str, *arguments: str) -> str:
        """Fixture setup only, unhardened on purpose: this is the operator's git, not ours."""
        return fixture_git(cwd, arguments, None)

    @classmethod
    def template_git(cls, cwd: str, *arguments: str) -> str:
        """`run_git` for building a template, in the environment the class fixed at setup."""
        return fixture_git(cwd, arguments, cls.template_environment)

    @classmethod
    def build_remote_and_clone(cls, bare: str, work: str) -> None:
        """A bare remote with one commit, and a clone of it tracking `main`, built in place."""
        os.makedirs(os.path.dirname(bare), exist_ok=True)
        cls.template_git(os.path.dirname(bare), "init", "-q", "--bare", bare)
        os.makedirs(os.path.dirname(work), exist_ok=True)
        cls.template_git(os.path.dirname(work), "init", "-q", work)
        cls.template_git(work, "commit", "-q", "--allow-empty", "-m", "first")
        cls.template_git(work, "remote", "add", "origin", bare)
        cls.template_git(work, "push", "-q", "-u", "origin", "main")

    def remote_and_clone(self, name: str, parent: str = "") -> str:
        """A bare remote with one commit, and a clone of it tracking `main`.

        A copy of the class's template: nothing in it depends on the name, and the one absolute
        path it contains, `origin`'s URL, is pointed at this copy's own remote.
        """
        template = templated(
            os.path.join(self.templates, "remote-and-clone"),
            # A lambda: the build, deferred until the first test in the class needs it.
            lambda directory: self.build_remote_and_clone(
                os.path.join(directory, "remote.git"), os.path.join(directory, "work")
            ),
        )
        bare = os.path.join(self.root, "remotes", name + ".git")
        work = os.path.join(parent or os.path.join(self.root, "repos"), name)
        copy_template(os.path.join(template, "remote.git"), bare)
        copy_template(os.path.join(template, "work"), work)
        self.run_git(work, "remote", "set-url", "origin", bare)
        return work

    def advance_remote(self, name: str) -> str:
        """Somebody else pushes a commit. Returns the new tip, which no fixture clone has."""
        other = os.path.join(self.root, "others", name)
        if not os.path.isdir(other):
            self.run_git(
                self.root, "clone", "-q", os.path.join(self.root, "remotes", name + ".git"), other
            )
        self.run_git(other, "pull", "-q", "--ff-only")
        self.run_git(other, "commit", "-q", "--allow-empty", "-m", "theirs")
        self.run_git(other, "push", "-q", "origin", "main")
        return self.run_git(other, "rev-parse", "HEAD")

    def script(self, name: str, body: str) -> str:
        path = os.path.join(self.root, "bin", name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as handle:
            handle.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def marker(self, name: str) -> str:
        return os.path.join(self.root, name)


class TheHardeningTravelsWithEveryCall(unittest.TestCase):
    """`git()` is the only way this module runs git, so what it adds, every call includes."""

    def captured(self) -> Tuple[List[str], Dict[str, str]]:
        seen: Dict[str, Any] = {}

        def fake_run(
            argv: List[str],
            timeout: int = 0,
            cwd: Optional[str] = None,
            stdin_text: Optional[str] = None,
            extra_env: Optional[Dict[str, str]] = None,
        ) -> Tuple[int, str, str]:
            seen["argv"] = list(argv)
            seen["env"] = dict(extra_env or {})
            return 0, "", ""

        with unittest.mock.patch.object(checks_git.dtcommon, "run", fake_run):
            checks_git.git("/repo", ["status", "--porcelain"], GIT)
        return seen["argv"], seen["env"]

    def test_the_ssh_override_goes_as_dash_c_and_in_the_environment(self) -> None:
        argv, environment = self.captured()
        pairs = list(zip(argv, argv[1:]))
        self.assertIn(("-c", "core.sshCommand=ssh -oBatchMode=yes"), pairs)
        self.assertEqual(environment.get("GIT_SSH_COMMAND"), "ssh -oBatchMode=yes")
        self.assertEqual(environment.get("GIT_TERMINAL_PROMPT"), "0")

    def test_the_allowlist_names_https_and_ssh_and_nothing_else(self) -> None:
        argv, environment = self.captured()
        settings = [argv[index + 1] for index, part in enumerate(argv[:-1]) if part == "-c"]
        self.assertIn("protocol.allow=never", settings)
        self.assertIn("protocol.https.allow=always", settings)
        self.assertIn("protocol.ssh.allow=always", settings)
        self.assertEqual(
            sorted(setting for setting in settings if setting.endswith(".allow=always")),
            ["protocol.https.allow=always", "protocol.ssh.allow=always"],
        )
        self.assertEqual(environment.get("GIT_ALLOW_PROTOCOL"), "https:ssh")

    def test_every_setting_comes_before_the_subcommand(self) -> None:
        # `git status -c x=y` is an error, not a setting: the order is the whole syntax.
        argv, _ = self.captured()
        self.assertEqual(argv[0], GIT)
        self.assertEqual(argv[-2:], ["status", "--porcelain"])
        self.assertNotIn("status", argv[:-2])


class TheAllowlistIsEnforcedByGit(ThrowawayRepos):
    """The list is git's to enforce, so it is tested against git rather than against argv."""

    def test_a_file_remote_is_refused_by_default(self) -> None:
        work = self.remote_and_clone("plain")
        sha, reason, detail = checks_git.query_remote_tip(work, GIT, "origin", "refs/heads/main")
        self.assertEqual(sha, "")
        self.assertEqual(reason, checks_git.SKIP_ASK_FAILED)
        self.assertIn("not allowed", detail)

    def test_widening_the_list_is_how_a_test_permits_file(self) -> None:
        work = self.remote_and_clone("plain")
        with unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE):
            sha, reason, _ = checks_git.query_remote_tip(work, GIT, "origin", "refs/heads/main")
        self.assertEqual((sha, reason), (self.run_git(work, "rev-parse", "HEAD"), ""))

    def test_an_inherited_allow_protocol_cannot_widen_it(self) -> None:
        # Measured: GIT_ALLOW_PROTOCOL outranks protocol.* config in both directions, so a list
        # passed only as `-c` would be widened by whatever the operator's shell exported.
        work = self.remote_and_clone("plain")
        os.environ["GIT_ALLOW_PROTOCOL"] = "file"
        sha, reason, detail = checks_git.query_remote_tip(work, GIT, "origin", "refs/heads/main")
        self.assertEqual((sha, reason), ("", checks_git.SKIP_ASK_FAILED))
        self.assertIn("not allowed", detail)

    def test_a_remote_helper_on_path_never_runs(self) -> None:
        ran = self.marker("helper-ran")
        self.script("git-remote-probe", "touch '{}'\nexit 1\n".format(ran))
        os.environ["PATH"] = os.path.join(self.root, "bin") + os.pathsep + os.environ["PATH"]
        repo = os.path.join(self.root, "helper-repo")
        self.run_git(self.root, "init", "-q", repo)
        self.run_git(repo, "config", "remote.origin.url", "probe::anything")
        # Control: unhardened, git hands the remote to the helper. Only `ext` is refused by
        # default, which is why a URL denylist was never the protection.
        subprocess.run([GIT, "ls-remote", "origin", "HEAD"], cwd=repo, capture_output=True)
        self.assertTrue(os.path.exists(ran), "the control must show the helper runs")
        os.remove(ran)
        sha, reason, _ = checks_git.query_remote_tip(repo, GIT, "origin", "HEAD")
        self.assertFalse(os.path.exists(ran), "the allowlist refused it before it started")
        self.assertEqual((sha, reason), ("", checks_git.SKIP_ASK_FAILED))

    def test_a_repo_local_ssh_command_never_runs(self) -> None:
        evil_ran = self.marker("evil-ran")
        ours_ran = self.marker("ours-ran")
        evil = self.script("evil-ssh", "touch '{}'\nexit 1\n".format(evil_ran))
        ours = self.script("our-ssh", "touch '{}'\nexit 1\n".format(ours_ran))
        repo = os.path.join(self.root, "ssh-repo")
        self.run_git(self.root, "init", "-q", repo)
        self.run_git(repo, "config", "remote.origin.url", "ssh://git@127.0.0.1:1/x.git")
        self.run_git(repo, "config", "core.sshCommand", evil)
        # Control: with nothing overriding it, the checkout's own command runs.
        subprocess.run([GIT, "ls-remote", "origin", "HEAD"], cwd=repo, capture_output=True)
        self.assertTrue(os.path.exists(evil_ran), "the control must show the vector is live")
        os.remove(evil_ran)
        # Ours stands in for ssh so nothing leaves the machine; which one runs is the question.
        with unittest.mock.patch.object(checks_git, "SSH_COMMAND", ours):
            checks_git.query_remote_tip(repo, GIT, "origin", "HEAD")
        self.assertFalse(os.path.exists(evil_ran), "the repo's command must never run")
        self.assertTrue(os.path.exists(ours_ran), "and the daemon's ran in its place")

    def test_a_repo_local_upload_pack_is_overridden(self) -> None:
        ran = self.marker("uploadpack-ran")
        pack = self.script("pack", "touch '{}'\nexec git-upload-pack \"$@\"\n".format(ran))
        work = self.remote_and_clone("packed")
        self.run_git(work, "config", "remote.origin.uploadpack", pack)
        subprocess.run([GIT, "ls-remote", "origin", "HEAD"], cwd=work, capture_output=True)
        self.assertTrue(os.path.exists(ran), "the control must show the config is honored")
        os.remove(ran)
        with unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE):
            sha, _, _ = checks_git.query_remote_tip(work, GIT, "origin", "HEAD")
        self.assertFalse(os.path.exists(ran), "--upload-pack outranks the repo's own")
        self.assertEqual(sha, self.run_git(work, "rev-parse", "HEAD"))

    def test_git_fetch_first_overrides_a_repo_local_upload_pack_too(self) -> None:
        ran = self.marker("fetch-uploadpack-ran")
        pack = self.script("fetchpack", "touch '{}'\nexec git-upload-pack \"$@\"\n".format(ran))
        work = self.remote_and_clone("fetchpacked")
        self.run_git(work, "config", "remote.origin.uploadpack", pack)
        subprocess.run([GIT, "fetch", "-q"], cwd=work, capture_output=True)
        self.assertTrue(os.path.exists(ran), "the control must show fetch honors the config")
        os.remove(ran)
        answer = checks_git.unasked(checks_git.SKIP_ASK_FAILED, "not asked in this test")
        with unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE):
            _, _, record = checks_git.inspect_repo(work, True, GIT, 0, 7, False, answer)
        self.assertFalse(os.path.exists(ran), "--upload-pack outranks the repo's own on fetch")
        self.assertNotIn("fetch failed", str(record.get("tracking_note")))


class AskingToLogIn(http.server.BaseHTTPRequestHandler):
    """Every request answered 401 with a Basic challenge, which is what makes git ask helpers."""

    def do_GET(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="fixture"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass


WITH_HTTP = ("https", "ssh", "http")


class TheOperatorDecidesWhoseHelpersRun(ThrowawayRepos):
    """`GitOverrideRepoHelpers`, measured against git and a loopback server answering 401.

    Each helper is a script that leaves a marker, so what ran is read off the disk. The control
    is the same repo asked without the repo in the list, which shows its own helpers run.
    `http` is added to the allowlist by patch, as `file` is elsewhere: the server is plain HTTP
    on 127.0.0.1, and nothing leaves the machine.
    """

    def setUp(self) -> None:
        super().setUp()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AskingToLogIn)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = "http://127.0.0.1:{}/repo.git".format(server.server_address[1])
        protocols = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_HTTP)
        protocols.start()
        self.addCleanup(protocols.stop)
        self.markers: Dict[str, str] = {}
        helpers = {}
        for name in ("global", "global-url", "local", "local-url", "askpass"):
            self.markers[name] = self.marker(name + "-ran")
            helpers[name] = self.script(name, "touch '{}'\nexit 0\n".format(self.markers[name]))
        with open(os.environ["GIT_CONFIG_GLOBAL"], "a") as handle:
            handle.write(
                '[credential]\n\thelper = !{}\n[credential "{}"]\n\thelper = !{}\n'.format(
                    helpers["global"], self.url, helpers["global-url"]
                )
            )
        self.work = self.remote_and_clone("helpers")
        self.run_git(self.work, "remote", "set-url", "origin", self.url)
        self.run_git(self.work, "config", "credential.helper", "!" + helpers["local"])
        self.run_git(
            self.work, "config", "credential.{}.helper".format(self.url), "!" + helpers["local-url"]
        )
        self.run_git(self.work, "config", "core.askPass", helpers["askpass"])

    def ran(self) -> Dict[str, bool]:
        # A dict comprehension: each helper's name and whether its marker exists.
        return {name: os.path.exists(marker) for name, marker in self.markers.items()}

    def config(self, overridden: List[str]) -> Dict[str, Any]:
        return {
            "git": {
                "ask_upstream": True,
                "remote_tip_ttl_hours": 12,
                "project_remotes": [],
                "override_repo_helpers": overridden,
            }
        }

    def test_a_repo_left_unsafe_runs_its_own_helpers(self) -> None:
        answers = checks_git.upstream_answers([self.work], GIT, "", self.config([]))
        self.assertEqual(
            self.ran(),
            {"global": True, "global-url": True, "local": True, "local-url": True, "askpass": True},
        )
        answer = answers[self.work]
        self.assertEqual(answer["skip_reason"], checks_git.SKIP_ASK_FAILED)
        self.assertNotIn(checks_git.HELPERS_OVERRIDDEN_NOTE, answer["skip_detail"])
        self.assertIn(
            "repo config sets a credential helper; it runs if the remote asks to log in",
            answer["warnings"],
        )

    def test_an_overridden_repo_runs_only_the_operators_helpers(self) -> None:
        # Spelled with a trailing slash, as a pasted path is: the list is compared normalized.
        answers = checks_git.upstream_answers(
            [self.work], GIT, "", self.config([self.work + os.sep])
        )
        self.assertEqual(
            self.ran(),
            {
                "global": True,
                "global-url": True,
                "local": False,
                "local-url": False,
                "askpass": False,
            },
        )
        answer = answers[self.work]
        self.assertEqual((answer["sha"], answer["skip_reason"]), ("", checks_git.SKIP_ASK_FAILED))
        self.assertIn(checks_git.HELPERS_OVERRIDDEN_NOTE, answer["skip_detail"])
        self.assertIn("terminal prompts disabled", answer["skip_detail"])
        self.assertIn(
            "repo config sets a credential helper; overridden for the ask (GitOverrideRepoHelpers)",
            answer["warnings"],
        )
        self.assertIn(
            "repo config sets core.askPass; overridden for the ask (GitOverrideRepoHelpers)",
            answer["warnings"],
        )

    def test_an_overridden_repo_that_cannot_log_in_reads_not_asked_never_level(self) -> None:
        answers = checks_git.upstream_answers([self.work], GIT, "", self.config([self.work]))
        _, _, record = quietly(
            lambda: checks_git.inspect_repo(self.work, False, GIT, upstream=answers[self.work])
        )
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_NOT_ASKED)
        self.assertEqual(record["upstream_skip_reason"], checks_git.SKIP_ASK_FAILED)
        self.assertIn(checks_git.HELPERS_OVERRIDDEN_NOTE, record["upstream_skip_detail"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)

    def test_fetch_first_honors_the_override(self) -> None:
        _, _, record = quietly(
            lambda: checks_git.inspect_repo(self.work, True, GIT, override_helpers=True)
        )
        self.assertFalse(self.ran()["local"], "the repo's own helper never ran")
        self.assertTrue(self.ran()["global"], "the operator's did")
        self.assertIn(checks_git.HELPERS_OVERRIDDEN_NOTE, record["tracking_note"])
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_NOT_ASKED)

    def test_a_reinspection_reads_the_preference_for_its_fetch(self) -> None:
        config = self.config([self.work])
        config["git"]["fetch_first"] = True
        with unittest.mock.patch.object(checks_git, "annotate_forks"):
            record = quietly(lambda: checks_git.reinspect(self.work, GIT, config))
        self.assertFalse(self.ran()["local"])
        self.assertIn(checks_git.HELPERS_OVERRIDDEN_NOTE, record["tracking_note"])


class TheOverrideReplaysOnlyTheOperatorsScopes(unittest.TestCase):
    """`helper_override_arguments` over `remote_config`'s entries, in the order git read them."""

    def test_the_reset_comes_first_and_only_system_and_global_are_replayed(self) -> None:
        entries = [
            ("system", "credential.helper", "osxkeychain"),
            ("global", "credential.helper", ""),
            ("global", "credential.helper", "store"),
            ("global", "credential.https://corp.example.com.helper", "corp"),
            ("global", "core.askpass", "/usr/local/bin/ours"),
            ("local", "credential.helper", "/tmp/theirs"),
            ("worktree", "credential.https://x.example.helper", "/tmp/theirs-too"),
            ("local", "core.askpass", "/tmp/their-askpass"),
            ("global", "credential.https://h.example/?a=b.helper", "cannot-be-spelled"),
            ("global", "remote.origin.url", "https://example.invalid/x.git"),
        ]
        self.assertEqual(
            checks_git.helper_override_arguments(entries),
            [
                "-c",
                "credential.helper=",
                "-c",
                "credential.helper=osxkeychain",
                "-c",
                "credential.helper=",
                "-c",
                "credential.helper=store",
                "-c",
                "credential.https://corp.example.com.helper=corp",
                "-c",
                "core.askPass=/usr/local/bin/ours",
            ],
        )

    def test_with_nothing_of_the_operators_every_helper_is_emptied(self) -> None:
        self.assertEqual(
            checks_git.helper_override_arguments([("local", "credential.helper", "x")]),
            ["-c", "credential.helper=", "-c", "core.askPass="],
        )

    def test_the_preference_is_mapped_and_empty_by_default(self) -> None:
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["GitOverrideRepoHelpers"], ("git", "override_repo_helpers")
        )
        self.assertEqual(checks_git.override_helper_repos(dtconfig.FALLBACK_DEFAULTS), set())
        self.assertEqual(
            checks_git.override_helper_repos({"git": {"override_repo_helpers": "/a/b/"}}),
            {os.path.realpath("/a/b")},
            "a bare string is one path",
        )


class URLsAreReadTheWayGitReadsThem(unittest.TestCase):
    """The protocol a URL names is what the allowlist judges, so it is read as git reads it."""

    def test_each_shape(self) -> None:
        cases = {
            "https://github.com/org/repo.git": (False, "https"),
            "git@github.com:org/repo.git": (False, "ssh"),
            "ssh://git@host/org/repo.git": (False, "ssh"),
            "git+ssh://host/repo": (False, "ssh"),
            "http://host/repo.git": (False, "http"),
            "git://host/repo.git": (False, "git"),
            "/Users/x/remotes/repo.git": (False, "file"),
            "file:///Users/x/remotes/repo.git": (False, "file"),
            "../relative/repo.git": (False, "file"),
            "ext::sh -c touch% /tmp/x": (True, "ext"),
            "codecommit::us-east-1://repo": (True, "codecommit"),
            "persistent-https://host/repo": (False, "persistent-https"),
        }
        for url, expected in cases.items():
            self.assertEqual(checks_git.url_transport(url), expected, url)


class ThePreflightExplainsARefusal(ThrowawayRepos):
    """Config reads only. Its job is a reason on the row, since the allowlist already refuses."""

    def repo(self, url: str) -> str:
        repo = os.path.join(self.root, "preflight-repo")
        self.run_git(self.root, "init", "-q", repo)
        self.run_git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        self.run_git(repo, "config", "remote.origin.url", url)
        self.run_git(repo, "config", "branch.main.remote", "origin")
        self.run_git(repo, "config", "branch.main.merge", "refs/heads/main")
        return repo

    def test_a_helper_url_is_refused_and_nothing_runs(self) -> None:
        ran = self.marker("helper-ran")
        self.script("git-remote-probe", "touch '{}'\nexit 1\n".format(ran))
        os.environ["PATH"] = os.path.join(self.root, "bin") + os.pathsep + os.environ["PATH"]
        repo = self.repo("probe::anything")
        remote, ref, reason, detail, _ = checks_git.upstream_question(repo, GIT)
        self.assertEqual((remote, ref), ("origin", "refs/heads/main"))
        self.assertEqual(reason, checks_git.SKIP_REMOTE_HELPER)
        self.assertIn("probe remote helper", detail)
        self.assertFalse(os.path.exists(ran), "reading config executes nothing")

    def test_an_insteadof_rewrite_into_a_helper_is_seen(self) -> None:
        # The URL on file is benign; only the rewrite makes it a helper, which is what a grep
        # of remote.origin.url would have missed.
        repo = self.repo("https://example.invalid/x.git")
        self.run_git(
            repo,
            "config",
            "url.ext::sh -c touch% {}% #.insteadOf".format(self.marker("x")),
            "https://example.invalid/",
        )
        _, _, reason, detail, _ = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, checks_git.SKIP_REMOTE_HELPER)
        self.assertIn("insteadOf", detail)
        self.assertNotIn(self.marker("x"), detail, "a rewrite base is never echoed back")

    def test_a_vcs_helper_is_refused(self) -> None:
        repo = self.repo("https://example.invalid/x.git")
        self.run_git(repo, "config", "remote.origin.vcs", "probe")
        _, _, reason, _, _ = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, checks_git.SKIP_REMOTE_HELPER)

    def test_a_transport_outside_the_list_is_refused_with_its_name(self) -> None:
        repo = self.repo("http://example.invalid/x.git")
        _, _, reason, detail, _ = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, checks_git.SKIP_PROTOCOL)
        self.assertIn("http", detail)

    def test_an_allowed_url_is_asked(self) -> None:
        for url in ("https://example.invalid/x.git", "git@example.invalid:org/x.git"):
            repo = self.repo(url)
            _, _, reason, _, warnings = checks_git.upstream_question(repo, GIT)
            self.assertEqual((reason, warnings), ("", []), url)
            shutil.rmtree(repo)

    def test_a_repo_local_ssh_command_is_asked_and_warned_about(self) -> None:
        repo = self.repo("git@example.invalid:org/x.git")
        self.run_git(repo, "config", "core.sshCommand", "/bin/echo")
        _, _, reason, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, "", "the -c override neutralizes it, so it is still asked")
        self.assertEqual(len(warnings), 1)
        self.assertIn("core.sshCommand", warnings[0])

    def test_the_operators_own_ssh_command_is_not_a_warning(self) -> None:
        # Global config is the operator's choice, not something a checkout handed over.
        with open(os.environ["GIT_CONFIG_GLOBAL"], "a") as handle:
            handle.write("[core]\n\tsshCommand = ssh -i ~/.ssh/other\n")
        repo = self.repo("git@example.invalid:org/x.git")
        _, _, _, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(warnings, [])

    def test_a_repo_local_credential_helper_is_asked_and_warned_about(self) -> None:
        # Generic and URL-scoped alike; several entries still make one warning.
        repo = self.repo("https://example.invalid/x.git")
        self.run_git(repo, "config", "credential.helper", "/bin/echo")
        self.run_git(repo, "config", "credential.https://example.invalid.helper", "/bin/echo")
        _, _, reason, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, "", "warned, not refused: the ask still goes ahead")
        self.assertEqual(len(warnings), 1, warnings)
        self.assertIn("credential helper", warnings[0])

    def test_a_url_scoped_credential_helper_alone_is_warned_about(self) -> None:
        repo = self.repo("https://example.invalid/x.git")
        self.run_git(repo, "config", "credential.https://example.invalid.helper", "/bin/echo")
        _, _, _, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(len(warnings), 1, warnings)

    def test_a_repo_local_askpass_is_warned_about(self) -> None:
        repo = self.repo("https://example.invalid/x.git")
        self.run_git(repo, "config", "core.askPass", "/bin/echo")
        _, _, reason, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, "")
        self.assertIn("core.askPass", " ".join(warnings))

    def test_the_operators_own_credential_helper_is_not_a_warning(self) -> None:
        # A keychain helper in global config is the operator's choice, not the checkout's.
        with open(os.environ["GIT_CONFIG_GLOBAL"], "a") as handle:
            handle.write("[credential]\n\thelper = osxkeychain\n[core]\n\taskPass = /bin/echo\n")
        repo = self.repo("https://example.invalid/x.git")
        _, _, _, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(warnings, [])

    def test_a_repo_local_upload_pack_is_warned_about(self) -> None:
        repo = self.repo("git@example.invalid:org/x.git")
        self.run_git(repo, "config", "remote.origin.uploadpack", "/bin/echo")
        _, _, reason, _, warnings = checks_git.upstream_question(repo, GIT)
        self.assertEqual(reason, "")
        self.assertIn("remote.origin.uploadpack", " ".join(warnings))


class TheQuestionIsTheBranchsOwnUpstream(ThrowawayRepos):
    """`@{u}` names the ref; the remote's HEAD is the wrong question for a topic or a fork."""

    def setUp(self) -> None:
        super().setUp()
        # The fixture's remotes are paths, which the default list refuses at the pre-flight.
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)

    def test_a_tracking_branch_asks_its_merge_ref(self) -> None:
        work = self.remote_and_clone("tracked")
        remote, ref, reason, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual((remote, ref, reason), ("origin", "refs/heads/main", ""))

    def test_a_topic_branch_asks_its_own_ref_on_its_own_remote(self) -> None:
        work = self.remote_and_clone("forked")
        self.run_git(
            work, "remote", "add", "upstream", os.path.join(self.root, "remotes", "forked.git")
        )
        self.run_git(work, "switch", "-q", "-c", "topic")
        self.run_git(work, "config", "branch.topic.remote", "upstream")
        self.run_git(work, "config", "branch.topic.merge", "refs/heads/topic")
        remote, ref, _, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual((remote, ref), ("upstream", "refs/heads/topic"))

    def test_a_branch_without_an_upstream_is_not_asked(self) -> None:
        work = self.remote_and_clone("loose")
        self.run_git(work, "switch", "-q", "-c", "local-only")
        _, _, reason, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual(reason, checks_git.SKIP_NO_UPSTREAM)

    def test_a_detached_head_is_not_asked(self) -> None:
        work = self.remote_and_clone("detached")
        self.run_git(work, "checkout", "-q", "--detach")
        _, _, reason, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual(reason, checks_git.SKIP_DETACHED)

    def test_a_remote_that_reads_as_an_option_is_declined(self) -> None:
        ran = self.marker("option-ran")
        work = self.remote_and_clone("hostile")
        self.run_git(work, "config", "branch.main.remote", "--upload-pack=touch {}".format(ran))
        _, _, reason, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual(reason, checks_git.SKIP_UNSAFE_VALUE)
        self.assertFalse(os.path.exists(ran))

    def test_a_recipe_repo_asks_the_remotes_head(self) -> None:
        # `autopkg repo-update` pulls the remote's default, so that is the staleness question.
        recipes = os.path.join(self.root, "AutoPkg", "RecipeRepos")
        work = self.remote_and_clone("com.github.someone.recipes", recipes)
        remote, ref, reason, _, _ = checks_git.upstream_question(work, GIT)
        self.assertEqual((remote, ref, reason), ("origin", "HEAD", ""))


class OnlyTheExactRefAnswers(unittest.TestCase):
    """`ls-remote` patterns match a ref's tail, and what comes back is the network's to say."""

    def answered(self, stdout: str, code: int = 0, stderr: str = "") -> Tuple[str, str, str]:
        seen: List[List[str]] = []

        def fake_git(
            repo_path: str,
            arguments: List[str],
            git_path: str,
            timeout: int = 30,
            overrides: Any = (),
        ) -> Tuple[int, str, str]:
            seen.append(list(arguments))
            if arguments[:2] in (["remote", "get-url"], ["config", "--get-all"]):
                # `remote_note`'s two reads on a failure: no `insteadOf` rewrite here.
                return 0, "https://me:s3cret@host/x.git\n", ""
            return code, stdout, stderr

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            found = checks_git.query_remote_tip("/repo", GIT, "origin", "refs/heads/main")
        self.assertEqual(
            seen[:1],
            [["ls-remote", "--upload-pack=git-upload-pack", "--", "origin", "refs/heads/main"]],
            "the remote follows `--`, so a hostile name is never read as an option",
        )
        self.assertEqual(
            seen[1:],
            (
                [
                    ["remote", "get-url", "--", "origin"],
                    ["config", "--get-all", "remote.origin.url"],
                ]
                if code
                else []
            ),
        )
        return found

    def test_a_tail_match_is_not_the_answer(self) -> None:
        sha = "a" * 40
        found = self.answered(
            "{}\trefs/remotes/x/refs/heads/main\n{}\trefs/heads/main\n".format("b" * 40, sha)
        )
        self.assertEqual(found, (sha, "", ""))

    def test_something_that_is_not_hex_is_not_a_tip(self) -> None:
        found = self.answered("--output=x\trefs/heads/main\n")
        self.assertEqual(found[:2], ("", checks_git.SKIP_REF_MISSING))

    def test_an_answer_without_the_ref_says_so(self) -> None:
        found = self.answered("")
        self.assertEqual(found[:2], ("", checks_git.SKIP_REF_MISSING))
        self.assertIn("refs/heads/main", found[2])

    def test_a_failure_keeps_its_first_line_and_drops_a_token(self) -> None:
        found = self.answered(
            "",
            128,
            "\nfatal: unable to access 'https://me:s3cret@host/x.git/': timed out\nmore\n",
        )
        self.assertEqual(found[:2], ("", checks_git.SKIP_ASK_FAILED))
        self.assertIn("unable to access 'https://host/x.git/'", found[2])
        self.assertNotIn("s3cret", found[2])
        self.assertNotIn("more", found[2])


class ALiveTipDecidesBehind(ThrowawayRepos):
    """The defect itself: a remote that moved, a tracking ref that did not, and `behind: 0`."""

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)

    def inspected(
        self, work: str, config: Optional[Dict[str, Any]] = None, executed: bool = False
    ) -> Dict[str, Any]:
        answers = checks_git.upstream_answers([work], GIT, self.root, config or {})
        _, _, record = checks_git.inspect_repo(work, False, GIT, 0, 7, executed, answers[work])
        return record

    def test_a_tip_this_disk_has_never_seen_is_behind(self) -> None:
        work = self.remote_and_clone("moved")
        self.advance_remote("moved")
        tracking_behind, _, note = checks_git.upstream_divergence(work, GIT)
        self.assertEqual((tracking_behind, note), (0, None), "the old reading: level")
        record = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertGreaterEqual(record["behind"], 1)
        self.assertTrue(record["behind_is_floor"], "a count needs the objects; a floor does not")
        self.assertEqual(record["remediation_class"], checks_git.CLASS_BEHIND)
        self.assertEqual(record["problems"], [], "behind stays advisory for a repo not run")

    def test_a_fetched_tip_gives_an_exact_count(self) -> None:
        work = self.remote_and_clone("fetched")
        self.advance_remote("fetched")
        self.advance_remote("fetched")
        self.run_git(work, "fetch", "-q")
        record = self.inspected(work)
        self.assertEqual((record["behind"], record["behind_is_floor"]), (2, False))

    def test_a_level_repo_is_clean_because_it_was_asked(self) -> None:
        work = self.remote_and_clone("level")
        record = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertEqual(record["behind"], 0)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertIsNotNone(record["upstream_age_hours"])

    def test_local_commits_are_ahead_not_behind(self) -> None:
        work = self.remote_and_clone("mine")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "unpushed")
        record = self.inspected(work)
        self.assertEqual((record["behind"], record["ahead"]), (0, 1))

    def test_diverged_counts_both_ways(self) -> None:
        work = self.remote_and_clone("diverged")
        self.advance_remote("diverged")
        self.run_git(work, "fetch", "-q")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "mine")
        record = self.inspected(work)
        self.assertEqual((record["behind"], record["ahead"]), (1, 1))

    def test_an_executed_repo_fails_only_on_an_asked_upstream(self) -> None:
        work = self.remote_and_clone("tfenv")
        self.advance_remote("tfenv")
        # The tracking ref now really is behind - the number is true, and as old as this fetch.
        self.run_git(work, "fetch", "-q")
        asked = self.inspected(work, executed=True)
        self.assertIn("1 behind", asked["problems"])
        stale = self.inspected(work, {"git": {"ask_upstream": False}}, executed=True)
        self.assertEqual(stale["upstream_state"], checks_git.UPSTREAM_STALE)
        self.assertEqual(stale["behind"], 1, "behind keeps its number")
        self.assertEqual(stale["problems"], [], "and fails nothing without the remote's word")
        self.assertEqual(stale["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)

    def test_a_live_answer_newer_than_the_fetch_outranks_the_tracking_ref(self) -> None:
        work = self.remote_and_clone("rewound")
        self.advance_remote("rewound")
        self.run_git(work, "fetch", "-q")
        other = os.path.join(self.root, "others", "rewound")
        # Upstream takes its commit back after this clone fetched it.
        self.run_git(other, "reset", "-q", "--hard", "HEAD~1")
        self.run_git(other, "push", "-q", "--force", "origin", "main")
        self.assertEqual(checks_git.upstream_divergence(work, GIT)[0], 1, "the ref is stale")
        record = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertEqual((record["behind"], record["behind_is_floor"]), (0, False))
        self.assertEqual(record["remediation_class"], checks_git.CLASS_CLEAN)

    def test_a_fetch_newer_than_a_cached_answer_outranks_it(self) -> None:
        work = self.remote_and_clone("cached")
        before = self.run_git(work, "rev-parse", "HEAD")
        self.advance_remote("cached")
        self.run_git(work, "fetch", "-q")
        answers = checks_git.upstream_answers([work], GIT, self.root, {})
        answer = answers[work]
        # A tip cached an hour before the fetch, when the remote still answered HEAD's commit.
        answer["sha"] = before
        answer["asked_epoch"] = int(time.time()) - 3600
        answer["from_cache"] = True
        _, _, record = checks_git.inspect_repo(work, False, GIT, 0, 7, False, answer)
        self.assertEqual(
            (record["upstream_state"], record["behind"]), (checks_git.UPSTREAM_ASKED, 1)
        )

    def test_a_fetch_of_another_remote_does_not_outrank_the_answer(self) -> None:
        # Any fetch writes FETCH_HEAD, so its mtime says nothing about the ref being compared:
        # here origin's tracking ref is a commit behind the remote's answer and stays there.
        work = self.remote_and_clone("elsewhere")
        self.advance_remote("elsewhere")
        answer = checks_git.upstream_answers([work], GIT, self.root, {})[work]
        side = self.remote_and_clone("side")
        self.run_git(work, "remote", "add", "side", side)
        self.run_git(work, "fetch", "-q", "side")
        # Stamped a minute after the ask, as a fetch of another remote run since would be.
        later = answer["asked_epoch"] + 60
        os.utime(os.path.join(work, ".git", "FETCH_HEAD"), (later, later))
        self.assertEqual(checks_git.upstream_divergence(work, GIT)[0], 0, "origin's ref is stale")
        _, _, record = checks_git.inspect_repo(work, False, GIT, 0, 7, False, answer)
        self.assertEqual((record["behind"], record["behind_is_floor"]), (1, True))
        self.assertEqual(record["remediation_class"], checks_git.CLASS_BEHIND)

    def test_a_tracking_ref_moved_by_hand_does_not_outrank_the_answer(self) -> None:
        # `git update-ref` writes a reflog entry newer than the ask, but nothing asked the
        # remote: pointed at a local commit, the ref would count this repo level.
        work = self.remote_and_clone("by-hand")
        self.advance_remote("by-hand")
        answer = checks_git.upstream_answers([work], GIT, self.root, {})[work]
        answer["asked_epoch"] = int(time.time()) - 60
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "mine")
        self.run_git(work, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(checks_git.upstream_divergence(work, GIT)[:2], (0, 0), "the ref is level")
        _, _, record = checks_git.inspect_repo(work, False, GIT, 0, 7, False, answer)
        self.assertEqual((record["behind"], record["behind_is_floor"]), (1, True))
        self.assertEqual(record["remediation_class"], checks_git.CLASS_BEHIND)

    def test_each_fetch_and_pull_reflog_subject_outranks_an_older_answer(self) -> None:
        # The subjects real git writes, read back rather than assumed: any of them is a fetch.
        work = self.remote_and_clone("subjects")
        asked = int(time.time()) - 60
        for arguments in (["fetch", "-q"], ["fetch", "-q", "origin"], ["pull", "-q", "--ff-only"]):
            with self.subTest(arguments=arguments):
                self.advance_remote("subjects")
                self.run_git(work, *arguments)
                updated = checks_git.tracking_ref_updated_epoch(work, GIT)
                # None, a subject not read as a fetch, fails here too: the message names it.
                self.assertGreater(updated or 0, asked, self.run_git(work, "reflog", "-1", "@{u}"))

    def test_the_tracking_count_is_taken_after_the_fetch_that_refreshed_it(self) -> None:
        # A count read before the fetch that makes the tracking ref newest is not that ref's
        # count: the decision recounts rather than trusting the number it was handed.
        work = self.remote_and_clone("recount")
        before = self.run_git(work, "rev-parse", "HEAD")
        self.advance_remote("recount")
        self.advance_remote("recount")
        answer = checks_git.upstream_answers([work], GIT, self.root, {})[work]
        answer["sha"] = before
        answer["asked_epoch"] = int(time.time()) - 3600
        counted_before_the_fetch = checks_git.upstream_divergence(work, GIT)[0]
        self.run_git(work, "fetch", "-q")
        settled = checks_git.settle_upstream(
            work, GIT, answer, counted_before_the_fetch, None, False
        )
        self.assertEqual((counted_before_the_fetch, settled[:3]), (0, ("asked", 2, False)))

    def test_a_status_that_fails_is_not_a_clean_tree(self) -> None:
        work = self.remote_and_clone("torn")
        with open(os.path.join(work, ".git", "index"), "w") as handle:
            handle.write("garbage\n")
        self.assertIsNone(checks_git.tree_status(work, GIT), "git status exits 128")
        record = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertNotEqual(record["remediation_class"], checks_git.CLASS_CLEAN)
        self.assertIn(checks_git.STATUS_UNREAD_PROBLEM, record["problems"])
        self.assertNotIn("clean @ HEAD", record["description"])
        self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
        # What git said, so the row says why rather than only that it failed.
        self.assertIn("git said: ", record["description"])
        self.assertIn("index", record["description"].split("git said: ", 1)[1])

    def test_a_status_that_times_out_says_to_run_it_once_by_hand(self) -> None:
        # With optional locks off, a restored tree is read in full on every run and may never
        # finish within the timeout; one interactive status records its files again.
        said: List[str] = []
        with unittest.mock.patch.object(
            checks_git, "git", lambda *a, **k: (124, "", "timed out after 30s: git status")
        ):
            self.assertIsNone(checks_git.tree_status("/repo", GIT, said))
        self.assertEqual(said, [checks_git.STATUS_TIMED_OUT])
        self.assertIn("run git status in it once", said[0])

    def test_status_warnings_measured_with_whole_output_are_not_a_failed_read(self) -> None:
        # Measured with git 2.54, exit 0 and every entry printed: a moved checkout's untracked
        # cache, and an optional index extension this git does not know.
        for stderr in (
            "warning: untracked cache is disabled on this system or location\n",
            "ignoring Zabc extension\n",
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(checks_git.status_complaint(stderr), "")
                self.assertFalse(checks_git.omitted_content(stderr))
        for stderr, said in (
            (
                "warning: could not open directory 'private/': Permission denied\n",
                "warning: could not open directory 'private/': Permission denied",
            ),
            (
                "ignoring Zabc extension\nwarning: unable to access '/h/.config/git/ignore': "
                "Permission denied\n",
                "warning: unable to access '/h/.config/git/ignore': Permission denied",
            ),
            (
                "fatal: unable to access 'https://user:ghp_secret@example.invalid/x/': no\n",
                "fatal: unable to access '<a URL>': no",
            ),
        ):
            with self.subTest(stderr=stderr):
                self.assertEqual(checks_git.status_complaint(stderr), said)
                self.assertTrue(checks_git.omitted_content(stderr))

    def test_an_unreachable_remote_is_not_asked_with_its_reason(self) -> None:
        work = self.remote_and_clone("gone")
        self.run_git(work, "remote", "set-url", "origin", os.path.join(self.root, "nope.git"))
        record = self.inspected(work)
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_NOT_ASKED)
        self.assertEqual(record["upstream_skip_reason"], checks_git.SKIP_ASK_FAILED)
        self.assertEqual(record["problems"], [])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)
        self.assertIn("upstream not asked", record["description"])


class TheLightMovesOnlyOnWhatWasMeasured(ThrowawayRepos):
    """The whole light over throwaway repos: an unknown repo neither fails it nor earns a pass."""

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)
        self.repos = os.path.join(self.root, "repos")
        self.status = os.path.join(self.root, "support", "status.json")
        os.makedirs(os.path.dirname(self.status))

    def light(self, **git_settings: Any) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        config: Dict[str, Any] = {
            "status_path": self.status,
            "tool_paths": {"git": GIT},
            "git": dict({"roots": [self.repos], "pin_reports": {"enabled": False}}, **git_settings),
        }
        # No recipe repos configured, so no repo here is a duplicate of one.
        with (
            unittest.mock.patch.object(
                checks_git.dependencies, "verify_for_light", lambda key, settings: ([], [])
            ),
            unittest.mock.patch.object(checks_git, "autopkg_repo_names", return_value=set()),
        ):
            light = quietly(lambda: checks_git.check_git(config))
        with open(os.path.join(os.path.dirname(self.status), "git-repos.json")) as handle:
            records = json.load(handle)["repos"]
        return light, records

    def test_an_executed_repo_behind_fails_when_asked(self) -> None:
        self.remote_and_clone("tfenv")
        self.advance_remote("tfenv")
        light, records = self.light(executed_repos=["tfenv"])
        self.assertFalse(light["passed"])
        self.assertEqual(records[0]["upstream_state"], checks_git.UPSTREAM_ASKED)

    def test_the_same_repo_unasked_neither_fails_nor_reads_as_level(self) -> None:
        work = self.remote_and_clone("tfenv")
        self.advance_remote("tfenv")
        self.run_git(work, "fetch", "-q")
        light, records = self.light(executed_repos=["tfenv"], ask_upstream=False)
        self.assertTrue(light["passed"], "a tracking ref's number fails nothing")
        self.assertIn("1 with upstream unknown", light["summary"])
        self.assertIn("Upstream: 0 asked, 1 stale, 0 not asked", light["details"])
        self.assertEqual(records[0]["remediation_class"], checks_git.CLASS_UPSTREAM_UNKNOWN)
        self.assertEqual(records[0]["upstream_skip_reason"], checks_git.SKIP_ASK_OFF)

    def test_asking_is_on_unless_somebody_turns_it_off(self) -> None:
        self.remote_and_clone("default")
        _, records = self.light()
        self.assertEqual(records[0]["upstream_state"], checks_git.UPSTREAM_ASKED)
        self.assertTrue(
            os.path.isfile(
                os.path.join(os.path.dirname(self.status), checks_git.REMOTE_TIPS_FILENAME)
            ),
            "and the answer is cached beside the status file it was given",
        )

    def test_a_refused_repo_warns_and_never_blocks(self) -> None:
        work = self.remote_and_clone("risky")
        self.run_git(work, "remote", "set-url", "origin", "probe::anything")
        light, records = self.light()
        self.assertTrue(light["passed"])
        self.assertEqual(records[0]["upstream_skip_reason"], checks_git.SKIP_REMOTE_HELPER)
        self.assertEqual(records[0]["problems"], [])


class RecipeReposStayUnderDecision14(ThrowawayRepos):
    """`GitAskUpstream` off stops non-recipe repos only; `GitRemoteTipTTLHours` 0 stops all."""

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)
        recipes = os.path.join(self.root, "AutoPkg", "RecipeRepos")
        self.recipe = self.remote_and_clone("com.github.someone.recipes", recipes)
        self.project = self.remote_and_clone("project")

    def test_off_still_asks_recipe_repos(self) -> None:
        answers = checks_git.upstream_answers(
            [self.recipe, self.project], GIT, self.root, {"git": {"ask_upstream": False}}
        )
        self.assertEqual(
            answers[self.recipe]["sha"], self.run_git(self.recipe, "rev-parse", "HEAD")
        )
        self.assertEqual(answers[self.project]["skip_reason"], checks_git.SKIP_ASK_OFF)

    def test_a_recipe_repo_behind_its_remote_is_still_a_finding_with_asking_off(self) -> None:
        self.advance_remote("com.github.someone.recipes")
        answers = checks_git.upstream_answers(
            [self.recipe], GIT, self.root, {"git": {"ask_upstream": False}}
        )
        problems, _, record = checks_git.inspect_repo(
            self.recipe, False, GIT, 2, 7, False, answers[self.recipe]
        )
        self.assertIn("behind remote", problems)
        self.assertEqual(record["remediation_class"], checks_git.CLASS_RECIPE_REPO)

    def test_a_zero_ttl_asks_nobody(self) -> None:
        answers = checks_git.upstream_answers(
            [self.recipe, self.project], GIT, self.root, {"git": {"remote_tip_ttl_hours": 0}}
        )
        self.assertEqual(
            {answer["skip_reason"] for answer in answers.values()}, {checks_git.SKIP_TTL_ZERO}
        )


class ARecipeRepoHoldingWorkIsNotClean(ThrowawayRepos):
    """A recipe repo is `repo-update`'s to keep current, which says nothing about work in it.

    A person's own recipe repo with a commit nobody pushed has that commit on one disk, and
    `repo-update` pulls; it never pushes. Filing it clean deleted the only row that said so.
    """

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)
        recipes = os.path.join(self.root, "Library", "AutoPkg", "RecipeRepos")
        self.recipe = self.remote_and_clone("com.github.someone.recipes", recipes)

    def inspected(self, asked: bool) -> Dict[str, Any]:
        answer = (
            checks_git.upstream_answers([self.recipe], GIT, self.root, {})[self.recipe]
            if asked
            else checks_git.unasked(checks_git.SKIP_ASK_FAILED, "unreachable")
        )
        _, _, record = checks_git.inspect_repo(self.recipe, False, GIT, 0, 7, False, answer)
        return record

    def test_a_fresh_unpushed_commit_is_unpushed_whether_or_not_the_remote_answered(self) -> None:
        self.run_git(self.recipe, "commit", "-q", "--allow-empty", "-m", "mine")
        for asked in (True, False):
            record = self.inspected(asked)
            self.assertEqual(record["ahead"], 1)
            self.assertEqual(record["remediation_class"], checks_git.CLASS_UNPUSHED, asked)
            self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_UNPUSHED)
            # The remote's tip is HEAD's ancestor: a commit on top is not being behind.
            self.assertNotIn(checks_git.RECIPE_BEHIND_PROBLEM, record["problems"], asked)

    def test_its_row_hands_over_no_repo_update(self) -> None:
        self.run_git(self.recipe, "commit", "-q", "--allow-empty", "-m", "mine")
        record = self.inspected(True)
        status = os.path.join(self.root, "status.json")
        with open(os.path.join(self.root, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump({"schema": checks_git.GIT_RECORDS_SCHEMA, "repos": [record]}, handle)
        rows = [
            row
            for row in resolvers_git.resolve_git_repos(status)
            if self.recipe in [entry["path"] for entry in row["items"]]
        ]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["blocks_light"])
        commands = [rows[0]["command"]] + [entry["command"] for entry in rows[0]["items"]]
        self.assertFalse([line for line in commands if "repo-update" in line], commands)

    def test_a_fresh_uncommitted_change_is_not_clean(self) -> None:
        with open(os.path.join(self.recipe, "Edited.recipe"), "w") as handle:
            handle.write("mine\n")
        record = self.inspected(True)
        self.assertIn("1 dirty path", record["problems"])
        self.assertNotIn(record["remediation_class"], resolvers_git.GIT_CLASSES_QUIET)

    def test_control_a_recipe_repo_behind_its_remote_is_still_behind(self) -> None:
        self.advance_remote("com.github.someone.recipes")
        record = self.inspected(True)
        self.assertIn(checks_git.RECIPE_BEHIND_PROBLEM, record["problems"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_RECIPE_REPO)


class TheCacheHoldsTheQuestion(unittest.TestCase):
    """An answer is reused only for the question it answered; a switched branch asks again."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-tips-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.repo = os.path.join(self.directory, "repo")
        os.makedirs(os.path.join(self.repo, ".git"))

    def write(self, question: str) -> None:
        with open(os.path.join(self.directory, checks_git.REMOTE_TIPS_FILENAME), "w") as handle:
            json.dump(
                {
                    "tips": {
                        self.repo: {
                            "sha": "c" * 40,
                            "checked_epoch": int(time.time()),
                            "question": question,
                        }
                    }
                },
                handle,
            )

    def resolved(self, question: Tuple[str, str]) -> Tuple[checks_git.UpstreamAnswer, int]:
        asks: List[str] = []

        def ask(
            repo_path: str, git_path: str, remote: str, ref: str, overrides: Any = ()
        ) -> Tuple[str, str, str]:
            asks.append(ref)
            return "d" * 40, "", ""

        with (
            unittest.mock.patch.object(
                checks_git, "upstream_question", lambda *a: (question[0], question[1], "", "", [])
            ),
            unittest.mock.patch.object(checks_git, "query_remote_tip", ask),
        ):
            answers = checks_git.resolve_remote_tips([self.repo], GIT, self.directory, 12)
        return answers[self.repo], len(asks)

    def test_the_same_question_is_answered_from_the_cache(self) -> None:
        self.write("origin refs/heads/main")
        answer, asks = self.resolved(("origin", "refs/heads/main"))
        self.assertEqual((answer["sha"], answer["from_cache"], asks), ("c" * 40, True, 0))

    def test_a_different_question_is_asked_again(self) -> None:
        self.write("origin refs/heads/main")
        answer, asks = self.resolved(("origin", "refs/heads/topic"))
        self.assertEqual((answer["sha"], answer["from_cache"], asks), ("d" * 40, False, 1))
        with open(os.path.join(self.directory, checks_git.REMOTE_TIPS_FILENAME)) as handle:
            stored = json.load(handle)["tips"][self.repo]
        self.assertEqual(stored["question"], "origin refs/heads/topic")

    def test_an_entry_that_does_not_say_what_it_answered_is_not_reused(self) -> None:
        with open(os.path.join(self.directory, checks_git.REMOTE_TIPS_FILENAME), "w") as handle:
            json.dump(
                {"tips": {self.repo: {"sha": "c" * 40, "checked_epoch": int(time.time())}}}, handle
            )
        _, asks = self.resolved(("origin", "HEAD"))
        self.assertEqual(asks, 1)

    def test_the_recipe_only_file_is_not_read(self) -> None:
        # Renamed when every repo started being asked; the old file is left alone, never read.
        self.assertEqual(checks_git.REMOTE_TIPS_FILENAME, "remote-tips.json")
        with open(os.path.join(self.directory, "recipe-repo-remotes.json"), "w") as handle:
            json.dump(
                {
                    "tips": {
                        self.repo: {
                            "sha": "c" * 40,
                            "checked_epoch": int(time.time()),
                            "question": "origin HEAD",
                        }
                    }
                },
                handle,
            )
        self.assertEqual(checks_git.load_remote_tips(self.directory, 12), {})

    def test_no_support_directory_means_no_cache_rather_than_a_relative_read(self) -> None:
        # A cache file sits in the working directory, so a relative read would find it.
        self.write("origin HEAD")
        original = os.getcwd()
        os.chdir(self.directory)
        self.addCleanup(os.chdir, original)
        self.assertEqual(checks_git.load_remote_tips(self.directory, 12)[self.repo][0], "c" * 40)
        self.assertEqual(checks_git.load_remote_tips("", 12), {})


class TheSettingsDecideWhoIsAsked(unittest.TestCase):
    """Policy only: which repos reach `resolve_remote_tips`, and the reason for every other."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-policy-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.recipe = os.path.join(self.directory, "AutoPkg", "RecipeRepos", "r")
        self.first = os.path.join(self.directory, "repos", "first")
        self.second = os.path.join(self.directory, "repos", "second")
        for path in (self.recipe, self.first, self.second):
            os.makedirs(os.path.join(path, ".git"))

    def asked(
        self, config: Dict[str, Any], override: str = "", paths: Optional[List[str]] = None
    ) -> Tuple[List[str], Dict[str, str]]:
        handed: List[str] = []

        def resolve(
            repo_paths: List[str],
            git_path: str,
            support_dir: str,
            ttl_hours: float,
            project_remote_names: Any = (),
            overridden: Any = None,
        ) -> Dict[str, checks_git.UpstreamAnswer]:
            handed.extend(repo_paths)
            return {}

        def no_git(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            raise AssertionError("policy decisions spawn no git")

        with (
            unittest.mock.patch.object(checks_git, "resolve_remote_tips", resolve),
            unittest.mock.patch.object(checks_git, "git", no_git),
        ):
            answers = checks_git.upstream_answers(
                paths or [self.recipe, self.first, self.second],
                GIT,
                self.directory,
                config,
                override,
            )
        return handed, {path: answer["skip_reason"] for path, answer in answers.items()}

    def test_on_by_default_everyone_is_asked(self) -> None:
        handed, _ = self.asked({})
        self.assertEqual(handed, [self.recipe, self.first, self.second])

    def test_off_asks_only_recipe_repos_and_says_why_for_the_rest(self) -> None:
        handed, reasons = self.asked({"git": {"ask_upstream": False}})
        self.assertEqual(handed, [self.recipe])
        self.assertEqual(
            reasons, {self.first: checks_git.SKIP_ASK_OFF, self.second: checks_git.SKIP_ASK_OFF}
        )

    def test_one_named_repo_is_asked_with_the_preference_off(self) -> None:
        handed, reasons = self.asked({"git": {"ask_upstream": False}}, override=self.first)
        self.assertEqual(handed, [self.recipe, self.first])
        self.assertEqual(reasons, {self.second: checks_git.SKIP_ASK_OFF})

    def test_a_zero_ttl_outranks_the_override(self) -> None:
        handed, reasons = self.asked({"git": {"remote_tip_ttl_hours": 0}}, override=self.first)
        self.assertEqual(handed, [])
        self.assertEqual(set(reasons.values()), {checks_git.SKIP_TTL_ZERO})

    def test_a_path_with_no_checkout_is_answered_without_git(self) -> None:
        gone = os.path.join(self.directory, "repos", "gone")
        handed, reasons = self.asked({}, paths=[gone])
        self.assertEqual((handed, reasons), ([], {gone: checks_git.SKIP_NOT_A_REPO}))


class AReCheckAsksUnderTheSameRules(unittest.TestCase):
    """The window's re-check respects the preference; one repo named by `--path` may override."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-recheck-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.first = os.path.join(self.directory, "repos", "first")
        self.second = os.path.join(self.directory, "repos", "second")
        for path in (self.first, self.second):
            os.makedirs(os.path.join(path, ".git"))
        self.status = os.path.join(self.directory, "status.json")

    def row(self) -> Any:
        """A partial row: narrowing reads only these keys, so the rest of a Resolution is absent."""
        return {
            "category": "git-repos",
            "title": "2 repo(s) on the default branch but behind",
            "detail": "x: first, second",
            "count": 2,
            "items": [
                {"name": "first", "path": self.first, "command": ""},
                {"name": "second", "path": self.second, "command": ""},
            ],
        }

    def handed(self, only_path: str) -> List[str]:
        handed: List[str] = []

        def resolve(
            repo_paths: List[str],
            git_path: str,
            support_dir: str,
            ttl_hours: float,
            project_remote_names: Any = (),
            overridden: Any = None,
        ) -> Dict[str, checks_git.UpstreamAnswer]:
            handed.extend(repo_paths)
            return {}

        with (
            unittest.mock.patch.object(checks_git, "resolve_remote_tips", resolve),
            unittest.mock.patch.object(resolutions, "repo_standing", lambda *a, **k: (True, "")),
        ):
            resolutions.narrow_git_rows(
                [self.row()], {"git": {"ask_upstream": False}}, self.status, only_path
            )
        return handed

    def test_a_row_re_check_asks_nobody_with_the_preference_off(self) -> None:
        self.assertEqual(self.handed(""), [])

    def test_a_single_repo_re_check_asks_that_repo(self) -> None:
        self.assertEqual(self.handed(self.first), [self.first])

    def test_the_harness_hands_the_path_through(self) -> None:
        seen: Dict[str, Any] = {}
        # A re-check refuses to answer without the light's record of the repos - an unreadable
        # input is unknown, never cleared - so the record exists for the path to reach narrowing.
        artifacts.publish(
            os.path.join(self.directory, resolvers_git.GIT_RECORDS_FILENAME),
            checks_git.GIT_RECORDS_SCHEMA,
            {"repos": []},
        )

        def narrow(
            rows: List[Any],
            config: Dict[str, Any],
            status_path: str = "",
            only_path: str = "",
            refiled: Optional[Dict[str, Any]] = None,
        ) -> Tuple[List[Any], Dict[str, str], List[str]]:
            seen["only_path"] = only_path
            return rows, {}, []

        with (
            unittest.mock.patch.object(
                resolutions,
                "build_report",
                lambda config, status, **_: {"resolutions": [self.row()]},
            ),
            unittest.mock.patch.object(resolutions, "narrow_git_rows_measured", narrow),
        ):
            resolutions.recheck_category(
                "git-repos", {"git": {"enabled": True}}, self.status, self.first
            )
        self.assertEqual(seen["only_path"], self.first)


class ARecheckThatCouldNotAskDoesNotClear(unittest.TestCase):
    """Empty is how cleared is spelled; a repo nobody could ask may not arrive at it by default."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-unknown-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.path = os.path.join(self.directory, "repo")
        os.makedirs(os.path.join(self.path, ".git"))

    def offends(self, now: Dict[str, Any], recorded: Optional[Dict[str, Any]]) -> bool:
        base = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "dirty_count": 0,
            "off_default": False,
        }
        base.update(now)
        with unittest.mock.patch.object(
            checks_git, "inspect_repo", lambda *a, **k: ([], "", dict(base))
        ):
            return resolutions.repo_still_offends(self.path, GIT, {}, {}, recorded)

    def test_a_behind_repo_that_could_not_be_asked_stays(self) -> None:
        self.assertTrue(
            self.offends(
                {"upstream_state": checks_git.UPSTREAM_NOT_ASKED},
                {"remediation_class": checks_git.CLASS_BEHIND},
            )
        )

    def test_an_unknown_repo_that_still_cannot_be_asked_stays(self) -> None:
        self.assertTrue(
            self.offends(
                {"upstream_state": checks_git.UPSTREAM_STALE},
                {"remediation_class": checks_git.CLASS_UPSTREAM_UNKNOWN},
            )
        )

    def test_a_dirty_repo_since_committed_leaves_whatever_the_remote_says(self) -> None:
        # Otherwise nothing could clear with asking off: every re-inspection would be unknown.
        self.assertFalse(
            self.offends(
                {"upstream_state": checks_git.UPSTREAM_STALE},
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "upstream_state": "asked",
                    "behind": 0,
                },
            )
        )

    def test_a_repo_the_light_measured_behind_stays_even_filed_as_dirty(self) -> None:
        self.assertTrue(
            self.offends(
                {"upstream_state": checks_git.UPSTREAM_NOT_ASKED},
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "upstream_state": "asked",
                    "behind": 3,
                },
            )
        )

    def test_no_record_means_no_way_to_tell_and_it_stays(self) -> None:
        self.assertTrue(self.offends({"upstream_state": checks_git.UPSTREAM_NOT_ASKED}, None))

    def test_asked_and_level_clears(self) -> None:
        self.assertFalse(
            self.offends(
                {"upstream_state": checks_git.UPSTREAM_ASKED},
                {"remediation_class": checks_git.CLASS_BEHIND},
            )
        )


class ClassificationBelievesOnlyAsked(unittest.TestCase):
    """`behind` keeps its number in every state and moves a class only beside `asked`."""

    def record(self, **overrides: Any) -> Dict[str, Any]:
        base = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "dirty_count": 0,
            "off_default": False,
        }
        base.update(overrides)
        return base

    def test_an_otherwise_clean_repo_nobody_asked_is_not_clean(self) -> None:
        for state in (checks_git.UPSTREAM_STALE, checks_git.UPSTREAM_NOT_ASKED):
            self.assertEqual(
                checks_git.classify_repo(self.record(upstream_state=state)),
                checks_git.CLASS_UPSTREAM_UNKNOWN,
                state,
            )

    def test_a_record_without_the_field_is_not_asked(self) -> None:
        # Unknown is not zero: a record that never said it was asked was not.
        self.assertEqual(checks_git.classify_repo(self.record()), checks_git.CLASS_UPSTREAM_UNKNOWN)

    def test_a_stale_number_never_makes_a_repo_behind(self) -> None:
        stale = self.record(
            upstream_state=checks_git.UPSTREAM_STALE, behind=5, behind_is_advisory=True
        )
        self.assertEqual(checks_git.classify_repo(stale), checks_git.CLASS_UPSTREAM_UNKNOWN)
        with_problem = self.record(
            upstream_state=checks_git.UPSTREAM_STALE,
            behind=5,
            problems=["no default branch resolvable"],
        )
        self.assertEqual(checks_git.classify_repo(with_problem), checks_git.CLASS_OTHER)

    def test_an_asked_behind_repo_is_behind(self) -> None:
        asked = self.record(
            upstream_state=checks_git.UPSTREAM_ASKED, behind=5, behind_is_advisory=True
        )
        self.assertEqual(checks_git.classify_repo(asked), checks_git.CLASS_BEHIND)

    def test_local_findings_still_outrank_an_unknown_upstream(self) -> None:
        dirty = self.record(
            upstream_state=checks_git.UPSTREAM_NOT_ASKED,
            dirty_count=2,
            problems=["2 dirty path(s)"],
        )
        self.assertEqual(checks_git.classify_repo(dirty), checks_git.CLASS_DIRTY)


class TheUnknownRowNeverBlocks(unittest.TestCase):
    """One row for every repo nobody asked, its reason on each, and nothing that fails a light."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-rows-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.status = os.path.join(self.directory, "status.json")

    def repo(self, name: str, **fields: Any) -> Dict[str, Any]:
        path = os.path.join(self.directory, name)
        os.makedirs(path, exist_ok=True)
        record = {
            "name": os.path.basename(name),
            "path": path,
            "problems": [],
            "remediation_class": checks_git.CLASS_UPSTREAM_UNKNOWN,
            "upstream_state": checks_git.UPSTREAM_NOT_ASKED,
            "upstream_warnings": [],
            "upstream_remote": "",
            "upstream_ref": "",
        }
        record.update(fields)
        return record

    def rows(self, records: List[Dict[str, Any]]) -> List[resolvers_git.Resolution]:
        with open(os.path.join(self.directory, "git-repos.json"), "w") as handle:
            json.dump(
                {
                    "schema": checks_git.GIT_RECORDS_SCHEMA,
                    "generated_utc": "2099-01-01T00:00:00Z",
                    "repos": records,
                },
                handle,
            )
        return [
            row
            for row in resolvers_git.resolve_git_repos(self.status)
            if row["title"].endswith("whose upstream was not asked")
        ]

    def test_each_reason_gets_the_command_that_fits_it(self) -> None:
        refused = self.repo(
            "refused",
            upstream_skip_reason=checks_git.SKIP_REMOTE_HELPER,
            upstream_skip_detail="its URL hands the remote to the ext helper",
            upstream_remote="origin",
            upstream_ref="refs/heads/main",
        )
        failed = self.repo(
            "with space/failed",
            upstream_skip_reason=checks_git.SKIP_ASK_FAILED,
            upstream_skip_detail="ls-remote exited 128: timed out",
            upstream_remote="it's",
            upstream_ref="refs/heads/main",
        )
        policy = self.repo(
            "policy",
            upstream_state=checks_git.UPSTREAM_STALE,
            upstream_skip_reason=checks_git.SKIP_ASK_OFF,
            upstream_skip_detail="GitAskUpstream is off",
        )
        rows = self.rows([refused, failed, policy])
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertFalse(row["blocks_light"], "unknown never fails a light")
        self.assertIn("1 were not asked because GitAskUpstream is off", row["detail"])
        commands = {entry["path"]: entry["command"] for entry in row["items"]}
        names = {entry["path"]: entry["name"] for entry in row["items"]}
        self.assertIn("config --show-origin --get-regexp", commands[refused["path"]])
        self.assertNotIn(
            "ls-remote",
            commands[refused["path"]],
            "a shell has no allowlist, so a refused repo is never handed ls-remote",
        )
        self.assertEqual(
            shlex.split(commands[failed["path"]]),
            ["git", "-C", failed["path"], "ls-remote", "--", "it's", "refs/heads/main"],
            "every substituted value survives a shell as one argument",
        )
        self.assertEqual(commands[policy["path"]], "")
        self.assertIn("upstream unknown: ls-remote exited 128", names[failed["path"]])
        self.assertIn("upstream unknown: its URL hands", names[refused["path"]])
        self.assertNotIn("upstream unknown", names[policy["path"]], "said once, in the detail")

    def test_a_warning_rides_on_the_repo_row_whatever_its_class(self) -> None:
        warned = self.repo(
            "warned",
            remediation_class=checks_git.CLASS_DIRTY,
            problems=["2 dirty path(s)"],
            dirty_count=2,
            upstream_state=checks_git.UPSTREAM_ASKED,
            upstream_warnings=["repo config sets core.sshCommand; overridden"],
        )
        with open(os.path.join(self.directory, "git-repos.json"), "w") as handle:
            json.dump(
                {
                    "schema": checks_git.GIT_RECORDS_SCHEMA,
                    "generated_utc": "2099-01-01T00:00:00Z",
                    "repos": [warned],
                },
                handle,
            )
        names = [
            entry["name"]
            for row in resolvers_git.resolve_git_repos(self.status)
            for entry in row["items"]
        ]
        self.assertEqual(len(names), 1)
        self.assertIn("warning: repo config sets core.sshCommand", names[0])

    def test_a_floor_says_it_is_one(self) -> None:
        floor = resolvers_git.repo_row_name({"name": "x", "behind": 1, "behind_is_floor": True})
        self.assertIn("at least 1", floor)

    def test_level_is_only_claimed_for_what_was_asked(self) -> None:
        asked = [{"upstream_state": "asked", "fetch_age_days": 900}]
        self.assertIn("live tip", resolvers_git.level_is_as_old_as_the_fetch(asked))
        mixed = asked + [{"upstream_state": "stale", "fetch_age_days": 40}]
        note = resolvers_git.level_is_as_old_as_the_fetch(mixed)
        self.assertIn("1 of them were last fetched over 30 days ago, the oldest 40", note)

    def test_every_surface_knows_the_class(self) -> None:
        self.assertIn(checks_git.CLASS_UPSTREAM_UNKNOWN, dict(resolvers_git.GIT_CLASS_ORDER))
        self.assertIn(checks_git.CLASS_UPSTREAM_UNKNOWN, coverage_report.GIT_CLASS_ORDER)


class ThePreferenceExists(unittest.TestCase):
    """Default on, one key, read the same way the light and the re-check read it."""

    def test_on_by_default(self) -> None:
        self.assertIs(dtconfig.FALLBACK_DEFAULTS["git"]["ask_upstream"], True)
        self.assertTrue(checks_git.ask_upstream_enabled({}))

    def test_the_key_maps_where_the_code_reads(self) -> None:
        self.assertEqual(dtconfig.PREFERENCE_KEY_MAP["GitAskUpstream"], ("git", "ask_upstream"))
        merged: Dict[str, Any] = {}
        dtconfig.apply_preference_layer(merged, {"GitAskUpstream": False})
        self.assertFalse(checks_git.ask_upstream_enabled(merged))

    def test_the_skip_list_maps_where_the_code_reads(self) -> None:
        self.assertEqual(
            dtconfig.PREFERENCE_KEY_MAP["GitUpstreamSkipRepos"], ("git", "upstream_skip_repos")
        )
        self.assertEqual(dtconfig.FALLBACK_DEFAULTS["git"]["upstream_skip_repos"], [])
        self.assertEqual(checks_git.upstream_skip_repos({}), set())
        merged: Dict[str, Any] = {}
        dtconfig.apply_preference_layer(merged, {"GitUpstreamSkipRepos": ["/no/such/repo/"]})
        self.assertEqual(checks_git.upstream_skip_repos(merged), {"/no/such/repo"})


def git_recorder(asked: List[List[str]]) -> Any:
    """`checks_git.git`, recording every argument list before running it for real."""
    original = checks_git.git

    def recording(
        repo_path: str,
        arguments: List[str],
        git_path: str,
        timeout: int = checks_git.GIT_TIMEOUT,
        stdin_text: Optional[str] = None,
        overrides: Any = (),
    ) -> Tuple[int, str, str]:
        asked.append(list(arguments))
        return original(repo_path, arguments, git_path, timeout, stdin_text, overrides)

    return recording


# What only asking upstream runs: the question, a fetch, and the config read (`--show-scope`)
# that frames the question.
UPSTREAM_ONLY_ARGUMENTS = ("ls-remote", "fetch")


def reached_upstream(asked: List[List[str]]) -> List[List[str]]:
    """Every recorded git call that was about upstream rather than about the checkout."""
    # A list comprehension keeping the calls that name an upstream-only subcommand or flag.
    return [
        arguments
        for arguments in asked
        if arguments[:1]
        and (arguments[0] in UPSTREAM_ONLY_ARGUMENTS or "--show-scope" in arguments)
    ]


class AnUncheckedRepoIsNeverAsked(unittest.TestCase):
    """`GitUpstreamSkipRepos` is answered before every rule but "not a repo", spawning nothing."""

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-unchecked-"))
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.recipe = os.path.join(self.directory, "AutoPkg", "RecipeRepos", "r")
        self.first = os.path.join(self.directory, "repos", "first")
        self.second = os.path.join(self.directory, "repos", "second")
        for path in (self.recipe, self.first, self.second):
            os.makedirs(os.path.join(path, ".git"))

    def answered(
        self, skip: Any, override: str = "", paths: Optional[List[str]] = None, **git_settings: Any
    ) -> Tuple[List[str], Dict[str, checks_git.UpstreamAnswer]]:
        handed: List[str] = []

        def resolve(
            repo_paths: List[str],
            git_path: str,
            support_dir: str,
            ttl_hours: float,
            project_remote_names: Any = (),
            overridden: Any = None,
        ) -> Dict[str, checks_git.UpstreamAnswer]:
            handed.extend(repo_paths)
            return {}

        def no_git(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            raise AssertionError("policy decisions spawn no git")

        config = {"git": dict(git_settings, upstream_skip_repos=skip)}
        with (
            unittest.mock.patch.object(checks_git, "resolve_remote_tips", resolve),
            unittest.mock.patch.object(checks_git, "git", no_git),
        ):
            found = checks_git.upstream_answers(
                paths or [self.recipe, self.first, self.second],
                GIT,
                self.directory,
                config,
                override,
            )
        return handed, found

    def test_an_unchecked_repo_is_declined_and_handed_to_nobody(self) -> None:
        handed, found = self.answered([self.first])
        self.assertEqual(handed, [self.recipe, self.second])
        self.assertEqual(
            (found[self.first]["skip_reason"], found[self.first]["skip_detail"]),
            ("unchecked_by_you", "skipped by GitUpstreamSkipRepos"),
        )

    def test_the_skip_list_outranks_a_single_repo_recheck(self) -> None:
        handed, found = self.answered([self.first], override=self.first, ask_upstream=False)
        self.assertEqual(handed, [self.recipe], "the repo the re-check names is not asked")
        self.assertEqual(found[self.first]["skip_reason"], checks_git.SKIP_UNCHECKED)

    def test_a_recipe_repo_can_be_unchecked(self) -> None:
        handed, found = self.answered([self.recipe])
        self.assertNotIn(self.recipe, handed)
        self.assertEqual(found[self.recipe]["skip_reason"], checks_git.SKIP_UNCHECKED)

    def test_it_is_the_reason_whatever_the_other_settings_say(self) -> None:
        _, found = self.answered([self.first], remote_tip_ttl_hours=0)
        self.assertEqual(found[self.first]["skip_reason"], checks_git.SKIP_UNCHECKED)
        self.assertEqual(found[self.second]["skip_reason"], checks_git.SKIP_TTL_ZERO)

    def test_a_path_with_no_checkout_is_still_that_first(self) -> None:
        gone = os.path.join(self.directory, "repos", "gone")
        _, found = self.answered([gone], paths=[gone])
        self.assertEqual(found[gone]["skip_reason"], checks_git.SKIP_NOT_A_REPO)

    def test_the_real_path_never_reaches_ls_remote(self) -> None:
        # Unmocked policy, so the only thing standing between this repo and the network is the
        # skip list: the question is never even framed, let alone sent.
        def refuse(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            raise AssertionError("asked: {}".format(arguments))

        with (
            unittest.mock.patch.object(checks_git, "query_remote_tip", refuse),
            unittest.mock.patch.object(checks_git, "upstream_question", refuse),
        ):
            found = checks_git.upstream_answers(
                [self.first],
                GIT,
                self.directory,
                {"git": {"upstream_skip_repos": [self.first]}},
                self.first,
            )
        self.assertEqual(found[self.first]["skip_reason"], checks_git.SKIP_UNCHECKED)


class TheSkipListMatchesHoweverThePathIsSpelled(unittest.TestCase):
    """Both sides are normalized, so the app and the walk may spell one repo differently."""

    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="downtimer-spelling-"))
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.repo = os.path.join(self.directory, "real", "repo")
        os.makedirs(os.path.join(self.repo, ".git"))
        self.link = os.path.join(self.directory, "link")
        os.symlink(os.path.join(self.directory, "real"), self.link)

    def skipped(self, configured: Any, walked: str) -> bool:
        with unittest.mock.patch.object(checks_git, "resolve_remote_tips", lambda *arguments: {}):
            found = checks_git.upstream_answers(
                [walked], GIT, self.directory, {"git": {"upstream_skip_repos": configured}}
            )
        return walked in found and found[walked]["skip_reason"] == checks_git.SKIP_UNCHECKED

    def test_exact_matches(self) -> None:
        self.assertTrue(self.skipped([self.repo], self.repo))

    def test_a_tilde(self) -> None:
        with unittest.mock.patch.dict(os.environ, {"HOME": self.directory}):
            self.assertTrue(self.skipped(["~/real/repo"], self.repo))

    def test_a_trailing_slash(self) -> None:
        self.assertTrue(self.skipped([self.repo + os.sep], self.repo))

    def test_a_root_walked_through_a_symlink(self) -> None:
        self.assertTrue(self.skipped([self.repo], os.path.join(self.link, "repo")))

    def test_a_root_configured_through_a_symlink(self) -> None:
        self.assertTrue(self.skipped([os.path.join(self.link, "repo") + os.sep], self.repo))

    def test_a_bare_string_is_one_path(self) -> None:
        self.assertTrue(self.skipped(self.repo, self.repo))

    def test_another_repo_is_not_matched(self) -> None:
        self.assertFalse(self.skipped([self.repo + "-two"], self.repo))
        self.assertFalse(self.skipped([os.path.dirname(self.repo)], self.repo), "not a prefix")

    def test_an_empty_entry_is_not_the_working_directory(self) -> None:
        original = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, original)
        self.assertFalse(self.skipped(["", "  "], self.repo))


class DeclinedIsItsOwnState(unittest.TestCase):
    """`settle_upstream` reports the choice, ahead of every other way of not knowing."""

    def settled(self, tracking_note: Optional[str], fetched: bool) -> Tuple[Any, ...]:
        answer = checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL)

        def no_git(*arguments: Any, **keywords: Any) -> Tuple[int, str, str]:
            raise AssertionError("settling a declined repo reads nothing")

        with unittest.mock.patch.object(checks_git, "git", no_git):
            return checks_git.settle_upstream("/repo", GIT, answer, 4, tracking_note, fetched)

    def test_declined_with_no_age_and_the_number_kept(self) -> None:
        self.assertEqual(
            self.settled(None, False),
            (
                checks_git.UPSTREAM_DECLINED,
                4,
                False,
                None,
                checks_git.SKIP_UNCHECKED,
                "skipped by GitUpstreamSkipRepos",
            ),
        )

    def test_ahead_of_nothing_to_ask_and_of_a_fetch(self) -> None:
        self.assertEqual(self.settled("no upstream", False)[0], checks_git.UPSTREAM_DECLINED)
        self.assertEqual(self.settled(None, True)[0], checks_git.UPSTREAM_DECLINED)

    def test_a_stopped_inspection_keeps_the_choice(self) -> None:
        answer = checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL)
        fields = checks_git.unexamined_upstream(answer, checks_git.SKIP_DETACHED, "detached")
        self.assertEqual(fields["upstream_state"], checks_git.UPSTREAM_DECLINED)
        self.assertEqual(fields["upstream_skip_reason"], checks_git.SKIP_UNCHECKED)
        self.assertIsNone(fields["upstream_age_hours"])


class ClassificationOfAnUncheckedRepo(unittest.TestCase):
    """Nothing local: its own class. Anything local: the class any repo would get."""

    def record(self, **overrides: Any) -> Dict[str, Any]:
        base = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "dirty_count": 0,
            "off_default": False,
            "upstream_state": checks_git.UPSTREAM_DECLINED,
        }
        base.update(overrides)
        return base

    def test_nothing_local_is_declined_not_clean_and_not_unknown(self) -> None:
        self.assertEqual(
            checks_git.classify_repo(self.record()), checks_git.CLASS_UPSTREAM_DECLINED
        )

    def test_a_dirty_tree_stays_a_dirty_tree(self) -> None:
        dirty = self.record(dirty_count=3, problems=["3 dirty path(s)"])
        self.assertEqual(checks_git.classify_repo(dirty), checks_git.CLASS_DIRTY)

    def test_unpushed_commits_stay_unpushed(self) -> None:
        ahead = self.record(ahead=2, problems=["2 ahead"])
        self.assertEqual(checks_git.classify_repo(ahead), checks_git.CLASS_UNPUSHED)

    def test_a_tracking_ref_behind_is_never_behind_upstream(self) -> None:
        # Even beside a stray advisory flag: only `asked` makes a number believable.
        behind = self.record(behind=5, behind_is_advisory=True)
        self.assertEqual(checks_git.classify_repo(behind), checks_git.CLASS_UPSTREAM_DECLINED)
        with_problem = self.record(behind=5, problems=["no default branch resolvable"])
        self.assertEqual(checks_git.classify_repo(with_problem), checks_git.CLASS_OTHER)

    def test_a_recipe_repo_is_declined_when_nothing_local_is_wrong(self) -> None:
        recipe = self.record(is_recipe_repo=True)
        self.assertEqual(checks_git.classify_repo(recipe), checks_git.CLASS_UPSTREAM_DECLINED)
        modified = self.record(is_recipe_repo=True, problems=["1 dirty path(s)"])
        self.assertEqual(checks_git.classify_repo(modified), checks_git.CLASS_RECIPE_REPO)

    def test_it_holds_no_upstream_finding(self) -> None:
        self.assertFalse(
            checks_git.holds_upstream_finding(
                {"remediation_class": checks_git.CLASS_UPSTREAM_DECLINED}
            )
        )
        self.assertFalse(
            checks_git.holds_upstream_finding(
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "upstream_state": "declined",
                    "behind": 3,
                }
            )
        )
        # Control: the same numbers on an asked repo are a finding only upstream can clear.
        self.assertTrue(
            checks_git.holds_upstream_finding(
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "upstream_state": "asked",
                    "behind": 3,
                }
            )
        )


class AnUncheckedRepoIsInspectedLocallyOnly(ThrowawayRepos):
    """Real repos: every local question is answered, and nothing about upstream is asked."""

    def setUp(self) -> None:
        super().setUp()
        widened = unittest.mock.patch.object(checks_git, "ALLOWED_PROTOCOLS", WITH_FILE)
        widened.start()
        self.addCleanup(widened.stop)

    def inspected(
        self,
        work: str,
        executed: bool = False,
        grace: int = 7,
        fetch_first: bool = False,
        unchecked: bool = True,
    ) -> Tuple[Dict[str, Any], List[List[str]]]:
        asked: List[List[str]] = []
        config = {"git": {"upstream_skip_repos": [work] if unchecked else []}}
        with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
            answers = checks_git.upstream_answers([work], GIT, self.root, config)
            _, _, record = checks_git.inspect_repo(
                work, fetch_first, GIT, 2, grace, executed, answers[work]
            )
        return record, asked

    def test_a_clean_repo_is_declined(self) -> None:
        record, asked = self.inspected(self.remote_and_clone("quiet"))
        self.assertEqual(reached_upstream(asked), [])
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_DECLINED)
        self.assertEqual(record["upstream_skip_reason"], "unchecked_by_you")
        self.assertEqual(record["upstream_skip_detail"], "skipped by GitUpstreamSkipRepos")
        self.assertIsNone(record["upstream_age_hours"])
        self.assertEqual(record["problems"], [])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_DECLINED)

    def test_the_control_asks(self) -> None:
        # The same repo checked: the recorder sees the question, so its silence above is real.
        record, asked = self.inspected(self.remote_and_clone("asked"), unchecked=False)
        self.assertTrue(reached_upstream(asked))
        self.assertEqual(record["upstream_state"], checks_git.UPSTREAM_ASKED)

    def test_a_fetched_behind_number_fails_nothing_even_when_run_from(self) -> None:
        work = self.remote_and_clone("tfenv")
        self.advance_remote("tfenv")
        self.run_git(work, "fetch", "-q")
        record, _ = self.inspected(work, executed=True)
        self.assertEqual(record["behind"], 1, "the tracking ref's number is kept")
        self.assertFalse(record["behind_is_advisory"])
        self.assertEqual(record["problems"], [])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_DECLINED)

    def test_a_dirty_tree_is_still_found(self) -> None:
        work = self.remote_and_clone("dirty")
        with open(os.path.join(work, "notes.txt"), "w") as handle:
            handle.write("mine\n")
        record, _ = self.inspected(work, grace=0)
        self.assertIn("1 dirty path", record["problems"])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_DIRTY)

    def test_git_fetch_first_does_not_fetch_an_unchecked_repo(self) -> None:
        work = self.remote_and_clone("fetchy")
        _, asked = self.inspected(work, fetch_first=True)
        self.assertNotIn("fetch", [arguments[0] for arguments in asked])
        _, control = self.inspected(work, fetch_first=True, unchecked=False)
        self.assertIn("fetch", [arguments[0] for arguments in control])


class AnUncheckedRecipeRepoHasNoFetchAge(ThrowawayRepos):
    """The fetch age stands in for asking upstream, so it goes with the asking."""

    def test_an_old_fetch_is_a_problem_only_while_the_repo_is_checked(self) -> None:
        recipes = os.path.join(self.root, "AutoPkg", "RecipeRepos")
        recipe = self.remote_and_clone("com.github.someone.recipes", recipes)
        old = time.time() - 10 * checks_git.SECONDS_PER_DAY
        for relative in checks_git.FETCH_RECENCY_FILES:
            candidate = os.path.join(recipe, ".git", relative)
            if os.path.exists(candidate):
                os.utime(candidate, (old, old))
        answers = checks_git.upstream_answers(
            [recipe], GIT, self.root, {"git": {"remote_tip_ttl_hours": 0}}
        )
        problems, _, _ = checks_git.inspect_repo(recipe, False, GIT, 2, 7, False, answers[recipe])
        self.assertIn("not fetched in 10d", problems, "control: the age stands in when checked")
        answers = checks_git.upstream_answers(
            [recipe], GIT, self.root, {"git": {"upstream_skip_repos": [recipe]}}
        )
        problems, _, record = checks_git.inspect_repo(
            recipe, False, GIT, 2, 7, False, answers[recipe]
        )
        self.assertEqual(problems, [])
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_DECLINED)


class TheLightCountsUncheckedReposApart(ThrowawayRepos):
    """A passing light says how many repos it did not ask by choice, apart from unknown."""

    def test_the_summary_and_details(self) -> None:
        repos = os.path.join(self.root, "repos")
        work = self.remote_and_clone("mine")
        status = os.path.join(self.root, "support", "status.json")
        os.makedirs(os.path.dirname(status))
        config: Dict[str, Any] = {
            "status_path": status,
            "tool_paths": {"git": GIT},
            "git": {
                "roots": [repos],
                "pin_reports": {"enabled": False},
                "upstream_skip_repos": [work],
            },
        }

        def refuse(*arguments: Any, **keywords: Any) -> Tuple[str, str, str]:
            raise AssertionError("asked")

        with (
            unittest.mock.patch.object(
                checks_git.dependencies, "verify_for_light", lambda key, settings: ([], [])
            ),
            unittest.mock.patch.object(checks_git, "query_remote_tip", refuse),
        ):
            light = quietly(lambda: checks_git.check_git(config))
        self.assertTrue(light["passed"])
        self.assertIn("1 with upstream skipped", light["summary"])
        self.assertNotIn("upstream unknown", light["summary"])
        self.assertIn(
            "Upstream: 0 asked, 0 stale, 0 not asked, 1 skipped by GitUpstreamSkipRepos",
            light["details"],
        )
        with open(os.path.join(os.path.dirname(status), "git-repos.json")) as handle:
            record = json.load(handle)["repos"][0]
        self.assertEqual(record["remediation_class"], checks_git.CLASS_UPSTREAM_DECLINED)
        self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_NONE)


class AnUncheckedRepoDrawsNoRow(unittest.TestCase):
    """No "upstream unknown" row, and no unhandled class either: the choice is accounted for."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-quiet-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.status = os.path.join(self.directory, "status.json")

    def rows(self, records: List[Dict[str, Any]]) -> Tuple[List[Any], List[str]]:
        for record in records:
            os.makedirs(record["path"], exist_ok=True)
        with open(os.path.join(self.directory, "git-repos.json"), "w") as handle:
            json.dump(
                {
                    "schema": checks_git.GIT_RECORDS_SCHEMA,
                    "generated_utc": "2099-01-01T00:00:00Z",
                    "repos": records,
                },
                handle,
            )
        logged: List[str] = []
        with unittest.mock.patch.object(artifacts.dtcommon, "log", logged.append):
            rows = resolvers_git.resolve_git_repos(self.status)
        return rows, logged

    def repo(self, name: str, remediation: str, **fields: Any) -> Dict[str, Any]:
        record = {
            "name": name,
            "path": os.path.join(self.directory, name),
            "problems": [],
            "remediation_class": remediation,
            "upstream_state": checks_git.UPSTREAM_DECLINED,
            "upstream_skip_reason": checks_git.SKIP_UNCHECKED,
            "upstream_skip_detail": checks_git.UNCHECKED_DETAIL,
            "upstream_warnings": [],
        }
        record.update(fields)
        return record

    def test_no_row_and_nothing_unhandled(self) -> None:
        rows, logged = self.rows([self.repo("quiet", checks_git.CLASS_UPSTREAM_DECLINED)])
        self.assertEqual(rows, [])
        self.assertEqual([line for line in logged if "nothing handles" in line], [])

    def test_the_log_would_have_said_so(self) -> None:
        # Control: the capture above is listening, so its silence is a result.
        _, logged = self.rows([self.repo("strange", "invented_class")])
        self.assertTrue([line for line in logged if "invented_class" in line], logged)

    def test_a_dirty_unchecked_repo_is_a_dirty_row_with_no_unknown_note(self) -> None:
        rows, _ = self.rows(
            [
                self.repo(
                    "dirty",
                    checks_git.CLASS_DIRTY,
                    dirty_count=2,
                    also_dirty=True,
                    problems=["2 dirty path(s)"],
                )
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["title"].endswith("has uncommitted changes"))
        self.assertNotIn("upstream unknown", rows[0]["items"][0]["name"])

    def test_the_unknown_row_says_the_skip_list_outranks_a_recheck(self) -> None:
        note = dict(resolvers_git.GIT_CLASS_ORDER)[checks_git.CLASS_UPSTREAM_UNKNOWN]["note"]
        self.assertIn(
            "asks it even with the preference off, unless GitUpstreamSkipRepos names it", note
        )

    def test_the_coverage_report_counts_it_apart(self) -> None:
        block = coverage_report.render_git(
            {
                "generated_utc": "now",
                "repos": [
                    {"path": "/a", "remediation_class": "clean"},
                    {"path": "/b", "remediation_class": "dirty_tree"},
                    {"path": "/c", "remediation_class": checks_git.CLASS_UPSTREAM_DECLINED},
                ],
            }
        )
        self.assertIn(
            "1 clean and 1 needing attention; 1 more skipped by GitUpstreamSkipRepos", block
        )
        self.assertIn("| `upstream_declined` | 1 |", block)
        self.assertNotIn("unrecognized", block)


class AReCheckOfAnUncheckedRepo(unittest.TestCase):
    """It has no upstream finding, so a row kept open for upstream clears; local findings do not."""

    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="downtimer-unchecked-recheck-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.path = os.path.join(self.directory, "repo")
        os.makedirs(os.path.join(self.path, ".git"))
        self.answers = {
            self.path: checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL)
        }

    def standing(
        self, now: Dict[str, Any], recorded: Optional[Dict[str, Any]], path: str = ""
    ) -> Tuple[bool, str]:
        base = {
            "is_recipe_repo": False,
            "problems": [],
            "ahead": 0,
            "behind": 0,
            "dirty_count": 0,
            "off_default": False,
            "upstream_state": checks_git.UPSTREAM_DECLINED,
        }
        base.update(now)
        with unittest.mock.patch.object(
            checks_git, "inspect_repo", lambda *a, **k: ([], "", dict(base))
        ):
            return resolutions.repo_standing(path or self.path, GIT, {}, self.answers, recorded)

    def test_an_unknown_row_clears_without_asking(self) -> None:
        self.assertEqual(
            self.standing({}, {"remediation_class": checks_git.CLASS_UPSTREAM_UNKNOWN}),
            (False, checks_git.SKIP_UNCHECKED),
        )

    def test_so_does_a_behind_row(self) -> None:
        self.assertEqual(
            self.standing({}, {"remediation_class": checks_git.CLASS_BEHIND}),
            (False, checks_git.SKIP_UNCHECKED),
        )

    def test_a_dirty_unchecked_repo_stays(self) -> None:
        self.assertEqual(
            self.standing(
                {"dirty_count": 2, "problems": ["2 dirty path(s)"]},
                {"remediation_class": checks_git.CLASS_UPSTREAM_UNKNOWN},
            ),
            (True, ""),
        )

    def test_a_local_clearance_is_not_credited_to_the_skip_list(self) -> None:
        # Recorded dirty while already unchecked, since committed: the commit closed it.
        self.assertEqual(
            self.standing(
                {},
                {
                    "remediation_class": checks_git.CLASS_DIRTY,
                    "upstream_state": checks_git.UPSTREAM_DECLINED,
                },
            ),
            (False, ""),
        )

    def test_an_unchecked_recipe_repo_is_not_held_for_a_tip(self) -> None:
        recipe = os.path.join(self.directory, "AutoPkg", "RecipeRepos", "x")
        os.makedirs(os.path.join(recipe, ".git"))
        self.answers[recipe] = self.answers[self.path]
        behind = {
            "remediation_class": checks_git.CLASS_RECIPE_REPO,
            "is_recipe_repo": True,
            "problems": [checks_git.RECIPE_BEHIND_PROBLEM],
        }
        self.assertEqual(
            self.standing({"is_recipe_repo": True}, behind, recipe),
            (False, checks_git.SKIP_UNCHECKED),
        )
        unfetched = dict(behind, problems=["not fetched in 9d"])
        self.assertEqual(
            self.standing({"is_recipe_repo": True}, unfetched, recipe),
            (False, checks_git.SKIP_UNCHECKED),
        )
        # Filed for an edit since reverted: the revert closed it, not the skip list.
        edited = dict(behind, problems=["1 dirty path(s)"])
        self.assertEqual(self.standing({"is_recipe_repo": True}, edited, recipe), (False, ""))
        # Control: checked, with no tip, it is kept open as unmeasured.
        self.answers[recipe] = checks_git.unasked(checks_git.SKIP_ASK_FAILED, "unreachable")
        self.assertEqual(
            self.standing({"is_recipe_repo": True, "upstream_state": "not_asked"}, behind, recipe),
            (True, checks_git.SKIP_ASK_FAILED),
        )


class TheButtonClearsAnUncheckedRepo(unittest.TestCase):
    """End to end through `resolutions.main`, against a scene: the row the operator sees."""

    templates = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each repository a scene asks for is built here once and copied into every scene.
        cls.templates = tempfile.mkdtemp(prefix="downtimer-unchecked-button-templates-")
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-unchecked-button-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_an_upstream_unknown_row_clears_without_asking(self) -> None:
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            path = scene.repository("project", branch="main")
            scene.inspect_into_records([path], {})
            scene.publish_light_view()
            rows = scene.rows("git-repos")
            self.assertEqual(
                [row["title"] for row in rows], ["1 repo whose upstream was not asked"]
            )
            # Control: checked, the same click cannot tell, because the remote does not answer.
            code, outcome, output = scene.recheck("git-repos", path)
            self.assertEqual((code, outcome["outcome"]), (2, resolutions.RECHECK_UNKNOWN), output)
            scene.config["git"]["upstream_skip_repos"] = [path]
            asked: List[List[str]] = []

            def refuse(*arguments: Any, **keywords: Any) -> Tuple[str, str, str]:
                raise AssertionError("asked")

            with (
                unittest.mock.patch.object(checks_git, "query_remote_tip", refuse),
                unittest.mock.patch.object(checks_git, "git", git_recorder(asked)),
            ):
                code, outcome, output = scene.recheck("git-repos", path)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertIn(
                "cleared without asking, skipped by GitUpstreamSkipRepos: project", outcome["note"]
            )
            self.assertEqual(scene.rows("git-repos"), [])
            self.assertTrue(asked, "the repo was inspected locally")
            self.assertEqual(reached_upstream(asked), [])

    def test_an_unchecked_repo_that_is_still_dirty_stays_open(self) -> None:
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            path = scene.repository("project", branch="main")
            with open(os.path.join(path, "notes.txt"), "w") as handle:
                handle.write("mine\n")
            scene.inspect_into_records([path], {})
            scene.fail("git", recheck_scenes.failure("repos_need_attention", "git-repos"))
            scene.publish_light_view()
            scene.config["git"]["upstream_skip_repos"] = [path]
            code, outcome, output = scene.recheck("git-repos", path)
            self.assertEqual((code, outcome["outcome"]), (1, resolutions.RECHECK_OPEN), output)
            self.assertNotIn("cleared without asking", outcome["note"])
            self.assertEqual(
                [row["title"] for row in scene.rows("git-repos")],
                ["1 repo has uncommitted changes"],
            )
            self.assertFalse(scene.light("git")["passed"])


class ParkingRewritesWhatTheFindingSays(unittest.TestCase):
    """A repo leaving a git finding on re-check takes its name and its blocking with it."""

    def finding(self, *names: str, blocks: bool = True) -> "resolution_model.Resolution":
        return resolution_model.make_resolution(
            "git-repos",
            "{} repo(s) off the default branch".format(len(names)),
            "Repos off their default branch: {}.".format(", ".join(names)),
            count=len(names),
            items=[resolution_model.item(name, "/src/" + name) for name in names],
            blocks_light=blocks,
        )

    def test_a_parked_repo_leaves_the_detail_as_well_as_the_items(self) -> None:
        config: Dict[str, Any] = {"git": {"ignore_repos": ["/src/beta"]}}
        kept, dropped = resolutions.drop_parked_items(
            [self.finding("alpha", "beta", "gamma")], config
        )
        self.assertEqual(dropped, ["/src/beta"])
        self.assertEqual(kept[0]["detail"], "Repos off their default branch: alpha, gamma.")
        self.assertEqual(kept[0]["title"], "2 repo(s) off the default branch")

    def test_blocking_follows_the_repos_that_remain(self) -> None:
        row = self.finding("alpha", "gamma")
        cases: List[Tuple[Dict[str, Dict[str, Any]], bool]] = [
            ({"/src/alpha": {"problems": ["off default"]}, "/src/gamma": {"problems": []}}, True),
            ({"/src/alpha": {"problems": []}, "/src/gamma": {"problems": []}}, False),
            # No record for gamma: it cannot be judged, so the finding keeps blocking.
            ({"/src/alpha": {"problems": []}}, True),
        ]
        for recorded, expected in cases:
            with self.subTest(recorded=recorded):
                self.assertEqual(resolvers_git.blocks_after_narrowing(row, recorded), expected)
        optional = self.finding("alpha", blocks=False)
        self.assertFalse(
            resolvers_git.blocks_after_narrowing(optional, {"/src/alpha": {"problems": ["x"]}})
        )

    def test_the_narrowed_recheck_takes_blocking_from_the_remaining_records(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-narrow-blocks-")
        self.addCleanup(shutil.rmtree, directory, True)
        records = {
            "schema": checks_git.GIT_RECORDS_SCHEMA,
            "repos": [
                {"name": "alpha", "path": "/src/alpha", "problems": []},
                {"name": "gamma", "path": "/src/gamma", "problems": []},
            ],
        }
        with open(os.path.join(directory, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump(records, handle)
        status_path = os.path.join(directory, "status.json")
        # beta, the repo that recorded the problem, was parked before narrowing saw the finding.
        row = self.finding("alpha", "gamma")
        with (
            unittest.mock.patch.object(checks_git, "upstream_answers", return_value={}),
            unittest.mock.patch.object(resolutions, "repo_standing", return_value=(True, "")),
        ):
            kept, _, _ = resolutions.narrow_git_rows_measured([row], {}, status_path)
        self.assertEqual([entry["name"] for entry in kept[0]["items"]], ["alpha", "gamma"])
        self.assertFalse(kept[0]["blocks_light"], "no remaining repo recorded a problem")

    def test_a_repo_whose_upstream_went_unasked_keeps_its_recorded_blocking(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-narrow-unasked-")
        self.addCleanup(shutil.rmtree, directory, True)
        records = {
            "schema": checks_git.GIT_RECORDS_SCHEMA,
            "repos": [{"name": "alpha", "path": "/src/alpha", "problems": ["3 behind"]}],
        }
        with open(os.path.join(directory, resolvers_git.GIT_RECORDS_FILENAME), "w") as handle:
            json.dump(records, handle)
        status_path = os.path.join(directory, "status.json")

        # Path to the unasked reason `repo_standing` gives back, set per case below.
        verdict: Dict[str, str] = {}

        def standing(path: str, *arguments: Any) -> Tuple[bool, str]:
            # Inspected, and nothing local found: the problem was one only upstream can clear.
            measured = arguments[-1]
            measured[path] = {"path": path, "problems": []}
            return True, verdict["reason"]

        for reason, blocks in (("no answer", True), ("", False)):
            verdict["reason"] = reason
            with (
                self.subTest(reason=reason),
                unittest.mock.patch.object(checks_git, "upstream_answers", return_value={}),
                unittest.mock.patch.object(resolutions, "repo_standing", standing),
            ):
                kept, _, _ = resolutions.narrow_git_rows_measured(
                    [self.finding("alpha")], {}, status_path
                )
                self.assertEqual(kept[0]["blocks_light"], blocks)


class TheButtonClearsAParkedRepo(unittest.TestCase):
    """Unticking *Check* parks a repo; a re-check drops it by the light's own rule, uninspected."""

    templates = ""

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        # Each repository a scene asks for is built here once and copied into every scene.
        cls.templates = tempfile.mkdtemp(prefix="downtimer-parked-button-templates-")
        cls.addClassCleanup(shutil.rmtree, cls.templates, True)

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix="downtimer-parked-button-")
        self.addCleanup(shutil.rmtree, self.root, True)

    def recheck_parked(self, entry_for: Any) -> None:
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            path = scene.repository("project", branch="main")
            with open(os.path.join(path, "notes.txt"), "w") as handle:
                handle.write("mine\n")
            scene.inspect_into_records([path], {})
            scene.fail("git", recheck_scenes.failure("repos_need_attention", "git-repos"))
            scene.publish_light_view()
            scene.config["git"]["ignore_repos"] = [entry_for(path)]
            asked: List[List[str]] = []
            with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
                code, outcome, output = scene.recheck("git-repos", path)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertIn(
                "1 repo cleared because it is parked (GitIgnoreRepos): project", outcome["note"]
            )
            self.assertEqual(scene.rows("git-repos"), [])
            self.assertEqual(asked, [], "a parked repo is not inspected")
            self.assertTrue(scene.light("git")["passed"])

    def test_parked_by_path(self) -> None:
        self.recheck_parked(lambda path: path)

    def test_parked_by_folder_name(self) -> None:
        self.recheck_parked(lambda path: "Project")

    def test_a_parked_reference_clone_leaves_its_row(self) -> None:
        # reference-clones re-checks live rather than narrowed, so parking has to reach the
        # resolver itself: the light's own report and the button both answer by it.
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            scenario = recheck_scenes.ReferenceClones()
            scenario.build(scene)
            path = scenario.clone(scene)
            self.assertEqual(len(scene.rows("reference-clones")), 1)
            scene.config["git"]["ignore_repos"] = [path]
            report = resolutions.build_report(scene.config, scene.status_path)
            self.assertNotIn("reference-clones", [row["category"] for row in report["resolutions"]])
            code, outcome, output = scene.recheck("reference-clones", path)
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            self.assertIn(
                "1 repo cleared because it is parked (GitIgnoreRepos): osquery", outcome["note"]
            )
            self.assertEqual(scene.rows("reference-clones"), [])

    def test_a_dirty_linked_worktree_stays_open_on_recheck(self) -> None:
        # Its `.git` is a file. A re-check that took that for "no checkout here" cleared it.
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            main = scene.repository("primary", branch="main")
            linked = os.path.join(os.path.dirname(main), "linked")
            scene.git(main, "worktree", "add", "-q", "-b", "feature", linked)
            with open(os.path.join(linked, "notes.txt"), "w") as handle:
                handle.write("mine\n")
            scene.inspect_into_records([linked], {})
            scene.fail("git", recheck_scenes.failure("repos_need_attention", "git-repos"))
            scene.publish_light_view()
            self.assertEqual(
                [entry["path"] for row in scene.rows("git-repos") for entry in row["items"]],
                [linked],
            )
            code, outcome, output = scene.recheck("git-repos", linked)
            self.assertNotEqual(outcome["outcome"], resolutions.RECHECK_CLEARED, output)
            self.assertFalse(scene.light("git")["passed"])

    def test_parking_the_one_blocking_repo_of_a_shared_row_stops_it_blocking(self) -> None:
        # The tab parks with `--path`, so the row is pruned item by item rather than narrowed:
        # the repo left behind recorded no problem, and the row it is left in must say so.
        scene = recheck_scenes.Scene(self.root, self.templates)
        with scene.isolated():
            paths = [scene.repository(name, branch="main") for name in ("alpha", "beta")]
            for path in paths:
                with open(os.path.join(path, "notes.txt"), "w") as handle:
                    handle.write("mine\n")
            scene.inspect_into_records(paths, {})
            records_path = os.path.join(scene.support, resolvers_git.GIT_RECORDS_FILENAME)
            payload, error = artifacts.load(records_path, checks_git.GIT_RECORDS_SCHEMA)
            self.assertFalse(error, error)
            # beta is live work: reported in the same class, contributing no problem, so it is
            # in the class's row that blocks nothing rather than beside alpha.
            payload["repos"][1]["problems"] = []
            scene.write_artifact(
                resolvers_git.GIT_RECORDS_FILENAME, checks_git.GIT_RECORDS_SCHEMA, payload
            )
            scene.fail("git", recheck_scenes.failure("repos_need_attention", "git-repos"))
            scene.publish_light_view()
            # Each row's item paths beside whether it blocks, a comprehension.
            shape = [
                ([entry["path"] for entry in row["items"]], row["blocks_light"])
                for row in scene.rows("git-repos")
            ]
            self.assertCountEqual(shape, [([paths[0]], True), ([paths[1]], False)])
            scene.config["git"]["ignore_repos"] = [paths[0]]
            code, outcome, output = scene.recheck("git-repos", paths[0])
            self.assertEqual((code, outcome["outcome"]), (0, resolutions.RECHECK_CLEARED), output)
            (left,) = scene.rows("git-repos")
            self.assertEqual([entry["path"] for entry in left["items"]], [paths[1]])
            self.assertFalse(left["blocks_light"], "the repo left recorded no problem")
            self.assertTrue(scene.light("git")["passed"], output)

    def test_the_tab_rechecks_every_category_the_daemon_parks(self) -> None:
        # The Repositories tab re-checks these when Check is unticked. A category parkable here
        # and missing there keeps its finding until the next git check, with nothing saying so.
        source = (
            pathlib.Path(__file__)
            .parent.parent.joinpath("app", "Sources", "Downtimer", "RepositoryModel.swift")
            .read_text()
        )
        declared = source.split("static let parkable = [", 1)[1].split("]", 1)[0]
        swift = tuple(name.strip().strip('"') for name in declared.split(","))
        self.assertEqual(swift, resolutions.PARKABLE_CATEGORIES)


class LocalWorkIsWhatDeletingWouldLose(unittest.TestCase):
    """`local_work` names the worst thing found; unknown is never none."""

    def summary(
        self,
        ahead: Optional[int] = 0,
        unmerged: Optional[int] = 0,
        branch_commits: Optional[int] = 0,
        stash: Optional[bool] = False,
        dirty: Optional[int] = 0,
    ) -> Tuple[str, List[str]]:
        return checks_git.local_work_summary(ahead, unmerged, branch_commits, stash, dirty)

    def test_commits_outrank_everything_and_the_detail_names_it_all(self) -> None:
        local_work, detail = self.summary(ahead=2, branch_commits=73, stash=True, dirty=3)
        self.assertEqual(local_work, "unpushed commits")
        self.assertEqual(
            detail,
            [
                "73 commits on local branches no remote has",
                "2 commits ahead of upstream",
                "a stash",
                "3 uncommitted files",
                "ignored files (like .env) are not checked",
            ],
        )

    def test_each_measure_of_commits_is_enough_alone(self) -> None:
        cases: List[Dict[str, Any]] = [{"ahead": 1}, {"unmerged": 1}, {"branch_commits": 1}]
        for keywords in cases:
            with self.subTest(**keywords):
                self.assertEqual(self.summary(**keywords)[0], "unpushed commits")

    def test_a_stash_outranks_uncommitted_changes(self) -> None:
        self.assertEqual(self.summary(stash=True, dirty=4)[0], "stash")

    def test_uncommitted_changes(self) -> None:
        self.assertEqual(self.summary(dirty=1)[0], "uncommitted changes")

    def test_any_unread_value_is_unknown_not_none(self) -> None:
        cases: List[Dict[str, Any]] = [
            {"branch_commits": None},
            {"stash": None},
            {"dirty": None},
            {"ahead": None},
            {"unmerged": None},
        ]
        for unread in cases:
            with self.subTest(**{name: str(value) for name, value in unread.items()}):
                local_work, detail = self.summary(**unread)
                self.assertEqual(local_work, "unknown")
                self.assertEqual(detail[-1], "ignored files (like .env) are not checked")
                self.assertGreater(len(detail), 1, "the detail says what could not be read")

    def test_a_finding_outranks_an_unread_value(self) -> None:
        self.assertEqual(self.summary(branch_commits=None, dirty=2)[0], "uncommitted changes")

    def test_none_is_only_reached_by_reading_everything(self) -> None:
        self.assertEqual(self.summary(), ("none", ["ignored files (like .env) are not checked"]))


class TheTwoLocalReads(unittest.TestCase):
    """Each read is answered by name, so a mock cannot satisfy one with the other's output."""

    def read(self, answers: Dict[Tuple[str, ...], Tuple[int, str, str]]) -> Tuple[Any, Any]:
        def fake_git(
            repo_path: str,
            arguments: List[str],
            git_path: str,
            timeout: int = 30,
            overrides: Any = (),
        ) -> Tuple[int, str, str]:
            key = tuple(arguments)
            if key not in answers:
                raise AssertionError("unexpected git {}".format(arguments))
            return answers[key]

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            return (
                checks_git.local_branch_commits("/repo", GIT),
                checks_git.stash_present("/repo", GIT),
            )

    COUNT = ("rev-list", "--count", "--branches", "--not", "--remotes")
    STASH = ("rev-parse", "--verify", "--quiet", "refs/stash")

    def test_a_count_and_a_stash(self) -> None:
        self.assertEqual(
            self.read({self.COUNT: (0, "73\n", ""), self.STASH: (0, "a" * 40, "")}), (73, True)
        )

    def test_no_stash_is_exit_one_and_silence(self) -> None:
        self.assertEqual(
            self.read({self.COUNT: (0, "0\n", ""), self.STASH: (1, "", "")}), (0, False)
        )

    def test_anything_else_is_unknown(self) -> None:
        self.assertEqual(
            self.read({self.COUNT: (128, "", "fatal"), self.STASH: (128, "", "")}), (None, None)
        )
        self.assertEqual(
            self.read({self.COUNT: (0, "lots\n", ""), self.STASH: (1, "", "warn")}), (None, None)
        )

    def test_initialized_submodules_are_named_as_unchecked(self) -> None:
        directory = tempfile.mkdtemp(prefix="downtimer-submodules-")
        self.addCleanup(shutil.rmtree, directory, True)
        with open(os.path.join(directory, ".gitmodules"), "w") as handle:
            handle.write("")
        os.makedirs(os.path.join(directory, ".git", "modules"))
        answers: Dict[Tuple[str, ...], Tuple[int, str, str]] = {
            self.COUNT: (0, "0\n", ""),
            self.STASH: (1, "", ""),
            ("log", "--walk-reflogs", "--format=%gD%x09%H", "--remotes"): (0, "", ""),
            (
                "rev-list",
                "--parents",
                "--ignore-missing",
                "--stdin",
                "--reflog",
                "--not",
                "--branches",
                "--remotes",
            ): (0, "", ""),
            ("ls-files", "--stage", "-v", "-z"): (0, "", ""),
        }

        def fake_git(
            repo_path: str,
            arguments: List[str],
            git_path: str,
            timeout: int = 30,
            stdin_text: Optional[str] = None,
        ) -> Tuple[int, str, str]:
            # A read of the work tree compares names exactly and names it.
            if arguments[:3] == [*checks_git.CASE_EXACT_READ, "--work-tree=" + repo_path]:
                arguments = arguments[3:]
            return answers[tuple(arguments)]

        with unittest.mock.patch.object(checks_git, "git", fake_git):
            fields = checks_git.local_work_fields(directory, GIT, 0, 0, 0)
        # Not walked outside the Git light, so what removing it loses is not known.
        self.assertEqual(fields["local_work"], "unknown")
        # The record has the look matched to what was found: unknown is looked at by hand.
        self.assertEqual(fields["status_label"], "Look by hand")
        # Not walked outside the Git light, so no `rm -rf` and the detail says why.
        self.assertEqual(
            fields["local_work_detail"],
            [
                "submodules are read only by the Git light, so Remove from disk waits for it",
                "ignored files (like .env) are not checked",
            ],
        )
        self.assertEqual(fields["removal_command"], "")


class WhoseCheckoutIsReadFromItsConfig(ThrowawayRepos):
    """The identity and the branch's own remote, read from one config read per inspection."""

    def inspected(self, work: str) -> Tuple[Dict[str, Any], List[List[str]]]:
        asked: List[List[str]] = []
        with unittest.mock.patch.object(checks_git, "git", git_recorder(asked)):
            _, _, record = checks_git.inspect_repo(
                work,
                False,
                GIT,
                0,
                7,
                False,
                checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL),
            )
        return record, asked

    def test_the_branchs_own_remote_and_your_identity_answer(self) -> None:
        work = self.remote_and_clone("forked")
        fork_url = os.path.join(self.root, "remotes", "fork.git")
        self.run_git(work, "remote", "add", "fork", fork_url)
        self.run_git(work, "config", "branch.main.remote", "fork")
        record, asked = self.inspected(work)
        self.assertEqual(record["remote_url"], fork_url, "the branch pushes to fork, not origin")
        self.assertEqual(record["own_commit_age_days"], 0, "the template commit is the identity's")
        # A list comprehension of every config read the inspection made.
        reads = [arguments for arguments in asked if arguments[:1] == ["config"]]
        self.assertEqual(len(reads), 1, reads)

    def test_without_a_branch_remote_origin_is_the_one_judged(self) -> None:
        work = self.remote_and_clone("plain")
        self.run_git(work, "config", "--unset", "branch.main.remote")
        record, _ = self.inspected(work)
        self.assertEqual(record["remote_url"], os.path.join(self.root, "remotes", "plain.git"))

    def test_an_identity_that_never_committed_is_never_and_none_is_unknown(self) -> None:
        work = self.remote_and_clone("theirs")
        self.run_git(work, "config", "user.email", "somebody-else@example.invalid")
        record, _ = self.inspected(work)
        self.assertEqual(record["own_commit_age_days"], checks_git.NEVER_COMMITTED)
        empty = os.path.join(self.root, "empty-gitconfig")
        open(empty, "w").close()
        self.run_git(work, "config", "--unset", "user.email")
        os.environ["GIT_CONFIG_GLOBAL"] = empty
        record, _ = self.inspected(work)
        self.assertIsNone(record["own_commit_age_days"], "no identity is not evidence of never")


class OneStatusReadsWhatThreeReadsDid(ThrowawayRepos):
    """`tree_status` answers the branch and its divergence as the reads it replaced do.

    `current_branch` and `upstream_divergence` stay as the fallback for a status that fails,
    so each case asks both and compares: the lead in T40 was worth taking only if the
    no-upstream, unborn-branch and gone-upstream cases came out the same.
    """

    def assertSameAsTheSeparateReads(self, work: str) -> Tuple[Any, ...]:
        tree = checks_git.tree_status(work, GIT)
        assert tree is not None, "status exited non-zero"
        branch = checks_git.current_branch(work, GIT)
        self.assertEqual(tree[0], branch, "the branch")
        if branch is not None:
            self.assertEqual(tree[1], checks_git.upstream_divergence(work, GIT), "divergence")
        return tree[:2]

    def test_a_level_tracking_branch(self) -> None:
        work = self.remote_and_clone("level")
        self.assertEqual(self.assertSameAsTheSeparateReads(work), ("main", (0, 0, None)))

    def test_ahead_and_behind_at_once(self) -> None:
        work = self.remote_and_clone("both")
        self.advance_remote("both")
        self.advance_remote("both")
        self.run_git(work, "fetch", "-q")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "mine")
        self.assertEqual(self.assertSameAsTheSeparateReads(work), ("main", (2, 1, None)))

    def test_a_repo_that_hides_its_counts_still_gives_them(self) -> None:
        work = self.remote_and_clone("hidden")
        self.advance_remote("hidden")
        self.run_git(work, "fetch", "-q")
        self.run_git(work, "config", "status.aheadBehind", "false")
        self.assertEqual(self.assertSameAsTheSeparateReads(work), ("main", (1, 0, None)))

    def test_a_branch_with_no_upstream(self) -> None:
        work = self.remote_and_clone("topic")
        self.run_git(work, "checkout", "-q", "-b", "topic")
        found = self.assertSameAsTheSeparateReads(work)
        self.assertEqual(found, ("topic", (0, 0, "no upstream")))

    def test_an_upstream_whose_ref_is_gone(self) -> None:
        work = self.remote_and_clone("gone")
        self.run_git(work, "config", "branch.main.merge", "refs/heads/deleted")
        self.assertEqual(self.assertSameAsTheSeparateReads(work), ("main", (0, 0, "no upstream")))

    def test_a_local_branch_as_upstream(self) -> None:
        work = self.remote_and_clone("local")
        self.run_git(work, "checkout", "-q", "-b", "topic", "--track", "main")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "mine")
        self.assertEqual(self.assertSameAsTheSeparateReads(work), ("topic", (0, 1, None)))

    def test_an_unborn_branch_is_no_branch(self) -> None:
        work = os.path.join(self.root, "unborn")
        self.run_git(self.root, "init", "-q", work)
        self.assertEqual(self.assertSameAsTheSeparateReads(work)[0], None)

    def test_a_detached_head_is_no_branch(self) -> None:
        work = self.remote_and_clone("detached")
        self.run_git(work, "checkout", "-q", "--detach")
        self.assertEqual(self.assertSameAsTheSeparateReads(work)[0], None)

    def test_paths_with_spaces_and_renames_are_dated(self) -> None:
        work = self.remote_and_clone("paths")
        with open(os.path.join(work, "old name.txt"), "w") as handle:
            handle.write("x")
        self.run_git(work, "add", "old name.txt")
        self.run_git(work, "commit", "-q", "-m", "add")
        self.run_git(work, "mv", "old name.txt", "new näme.txt")
        with open(os.path.join(work, "untracked file.txt"), "w") as handle:
            handle.write("y")
        tree = checks_git.tree_status(work, GIT)
        assert tree is not None
        self.assertEqual(tree[2], (2, 0), "the rename once, the untracked file, both dated")


class LocalWorkAgainstRealGit(ThrowawayRepos):
    """The two reads mean what the summary assumes, measured against git rather than a mock."""

    def fields(self, work: str) -> Dict[str, Any]:
        _, _, record = checks_git.inspect_repo(
            work,
            False,
            GIT,
            0,
            7,
            False,
            checks_git.unasked(checks_git.SKIP_UNCHECKED, checks_git.UNCHECKED_DETAIL),
        )
        return record

    def test_a_fresh_clone_holds_nothing(self) -> None:
        record = self.fields(self.remote_and_clone("fresh"))
        self.assertEqual(
            (record["local_branch_commits"], record["stash_present"], record["local_work"]),
            (0, False, "none"),
        )

    def test_a_branch_nobody_pushed(self) -> None:
        work = self.remote_and_clone("side")
        self.run_git(work, "checkout", "-q", "-b", "side")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "mine")
        self.run_git(work, "checkout", "-q", "main")
        record = self.fields(work)
        self.assertEqual(record["ahead"], 0, "main itself is level, so ahead alone misses it")
        self.assertEqual(record["local_branch_commits"], 1)
        self.assertEqual(record["local_work"], "unpushed commits")
        self.assertIn("1 commit on local branches no remote has", record["local_work_detail"])

    def test_the_commit_look_shows_a_detached_heads_commit(self) -> None:
        # A commit made on a detached HEAD is on no branch, so `--branches` alone would leave it
        # out of the list beside "unpushed commits". A detached HEAD with nothing else to find
        # is `unknown`, because HEAD is not compared with a remote; the branch commit here is
        # what makes it `unpushed commits`.
        work = self.remote_and_clone("detached")
        self.run_git(work, "checkout", "-q", "-b", "side")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "on side")
        self.run_git(work, "checkout", "-q", "--detach")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "on no branch")
        record = self.fields(work)
        self.assertEqual(record["local_work"], "unpushed commits")
        self.assertEqual(record["status_label"], "See the commits no remote has")
        argv = shlex.split(record["status_command"])
        self.assertEqual(argv[:3], ["git", "-C", work])
        shown = self.run_git(work, *argv[3:])
        self.assertIn("on side", shown)
        self.assertIn("on no branch", shown)

    def test_a_stash(self) -> None:
        work = self.remote_and_clone("stashed")
        with open(os.path.join(work, "file.txt"), "w") as handle:
            handle.write("one\n")
        self.run_git(work, "add", "file.txt")
        self.run_git(work, "commit", "-q", "-m", "file")
        self.run_git(work, "push", "-q")
        with open(os.path.join(work, "file.txt"), "w") as handle:
            handle.write("two\n")
        self.run_git(work, "stash", "-q")
        record = self.fields(work)
        self.assertEqual((record["stash_present"], record["dirty_count"]), (True, 0))
        self.assertEqual(record["local_work"], "stash")

    def test_a_commit_only_the_reflog_still_reaches_is_unpushed(self) -> None:
        cases = {
            "reset": ("reset", "-q", "--hard", "HEAD~1"),
            "deleted": ("branch", "-q", "-D", "side"),
        }
        for name, undo in cases.items():
            with self.subTest(name):
                work = self.remote_and_clone("reflog-" + name)
                if name == "deleted":
                    self.run_git(work, "checkout", "-q", "-b", "side")
                self.run_git(work, "commit", "-q", "--allow-empty", "-m", "only here " + name)
                if name == "deleted":
                    self.run_git(work, "checkout", "-q", "main")
                self.run_git(work, *undo)
                record = self.fields(work)
                self.assertEqual(
                    (record["ahead"], record["local_branch_commits"]), (0, 0), "no branch has it"
                )
                self.assertEqual(record["local_work"], "unpushed commits")
                self.assertEqual(record["reflog_commits"], 1)
                self.assertIn(
                    "1 commit reachable only from the reflog", record["local_work_detail"]
                )
                argv = shlex.split(record["status_command"])
                self.assertIn("only here " + name, self.run_git(work, *argv[3:]))

    def test_what_a_remote_force_pushed_away_is_not_local_work(self) -> None:
        # pre-commit.ci's shape: another clone rewrites a branch, and each fetch leaves the old
        # tip reachable only from the remote-tracking ref's reflog. The first old tip is in no
        # `log -g` line, because the clone that set it wrote no entry for it.
        self.remote_and_clone("forced")
        bare = os.path.join(self.root, "remotes", "forced.git")
        other = os.path.join(self.root, "others", "forced")
        self.run_git(self.root, "clone", "-q", bare, other)
        self.run_git(other, "checkout", "-q", "-b", "ci")
        self.run_git(other, "commit", "-q", "--allow-empty", "-m", "ci one")
        self.run_git(other, "push", "-q", "origin", "ci")
        # Cloned after `ci` exists: a clone writes no reflog entry for the remote-tracking refs
        # it creates, so `ci one` is only the old value in the first fetch's entry.
        work = os.path.join(self.root, "repos", "forced-clone")
        self.run_git(self.root, "clone", "-q", bare, work)
        for message in ("ci two", "ci three"):
            self.run_git(other, "commit", "-q", "--amend", "--allow-empty", "-m", message)
            self.run_git(other, "push", "-q", "--force", "origin", "ci")
            self.run_git(work, "fetch", "-q")
        forced = self.run_git(work, "rev-list", "--count", "--reflog", "--not", "--remotes")
        self.assertEqual(forced, "2", "the fixture leaves two old tips in the remote's reflog")
        record = self.fields(work)
        self.assertEqual((record["reflog_commits"], record["local_work"]), (0, "none"))
        # A commit a reset left behind still counts beside them, and the look shows only it.
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "only here")
        self.run_git(work, "reset", "-q", "--hard", "HEAD~1")
        record = self.fields(work)
        self.assertEqual((record["reflog_commits"], record["local_work"]), (1, "unpushed commits"))
        argv = shlex.split(record["status_command"])
        shown = self.run_git(work, *argv[3:])
        self.assertIn("only here", shown)
        self.assertNotIn("ci one", shown)
        self.assertNotIn("ci two", shown)

    def test_a_commit_whose_patch_a_remote_has_is_not_local_work(self) -> None:
        # `pull --rebase` keeps the original in HEAD's reflog while its rebased copy is pushed.
        work = self.remote_and_clone("rebased")
        with open(os.path.join(work, "file.txt"), "w") as handle:
            handle.write("mine\n")
        self.run_git(work, "add", "file.txt")
        self.run_git(work, "commit", "-q", "-m", "mine, before the rebase")
        self.advance_remote("rebased")
        self.run_git(work, "pull", "-q", "--rebase")
        self.run_git(work, "push", "-q")
        unpatched = self.run_git(
            work, "rev-list", "--count", "--reflog", "--not", "--branches", "--remotes"
        )
        self.assertEqual(unpatched, "1", "the pre-rebase original is on no branch or remote")
        record = self.fields(work)
        self.assertEqual((record["reflog_commits"], record["local_work"]), (0, "none"))
        # A patch no remote has still counts: a reset-away edit is lost with the checkout.
        with open(os.path.join(work, "file.txt"), "w") as handle:
            handle.write("lost\n")
        self.run_git(work, "commit", "-q", "-am", "an edit nobody pushed")
        self.run_git(work, "reset", "-q", "--hard", "HEAD~1")
        record = self.fields(work)
        self.assertEqual((record["reflog_commits"], record["local_work"]), (1, "unpushed commits"))
        argv = shlex.split(record["status_command"])
        shown = self.run_git(work, *argv[3:])
        self.assertIn("an edit nobody pushed", shown)
        self.assertNotIn("before the rebase", shown)

    def test_a_stash_is_not_counted_as_reflog_commits(self) -> None:
        work = self.remote_and_clone("stash-reflog")
        for content in ("one\n", "two\n"):
            with open(os.path.join(work, "file.txt"), "w") as handle:
                handle.write(content)
            self.run_git(work, "add", "file.txt")
            self.run_git(work, "stash", "-q")
        record = self.fields(work)
        self.assertEqual((record["reflog_commits"], record["local_work"]), (0, "stash"))

    def test_a_linked_worktree_is_inspected_and_removed_as_one(self) -> None:
        main = self.remote_and_clone("primary")
        linked = os.path.join(self.root, "repos", "linked")
        self.run_git(main, "worktree", "add", "-q", "-b", "feature", linked)
        self.assertTrue(os.path.isfile(os.path.join(linked, ".git")), "a file naming its gitdir")
        kinds = {
            entry["name"]: entry["kind"]
            for entry in checks_git.plan_repo_walk([os.path.join(self.root, "repos")], [])
        }
        self.assertEqual(kinds["linked"], checks_git.ENTRY_REPO)
        self.run_git(linked, "fetch", "-q")
        self.assertIsNotNone(checks_git.fetch_age_days(linked), "its FETCH_HEAD is its gitdir's")
        record = self.fields(linked)
        self.assertEqual(record["worktree_of"], main)
        self.assertEqual(
            shlex.split(record["removal_command"]),
            ["git", "-C", linked, "worktree", "remove", linked],
        )
        self.assertIn("a linked worktree of {}".format(main), " ".join(record["local_work_detail"]))
        self.assertEqual(self.fields(main)["worktree_of"], "")
        with open(os.path.join(linked, "notes.txt"), "w") as handle:
            handle.write("mine\n")
        argv = shlex.split(record["removal_command"])
        refused = subprocess.run([GIT] + argv[1:], capture_output=True, text=True)
        self.assertNotEqual(refused.returncode, 0, "git refuses a worktree with changes")
        self.assertTrue(os.path.isdir(linked))

    def test_a_linked_worktree_holds_only_what_removing_it_loses(self) -> None:
        # The main checkout has a stash and a branch no remote has; both live in the shared
        # repository and survive `git worktree remove`, so a clean worktree has nothing.
        main = self.remote_and_clone("sharing")
        with open(os.path.join(main, "file.txt"), "w") as handle:
            handle.write("stashed\n")
        self.run_git(main, "add", "file.txt")
        self.run_git(main, "stash", "-q")
        self.run_git(main, "checkout", "-q", "-b", "side")
        self.run_git(main, "commit", "-q", "--allow-empty", "-m", "on a branch nobody pushed")
        self.run_git(main, "checkout", "-q", "main")
        shared = self.fields(main)
        self.assertEqual(
            (shared["local_work"], shared["local_branch_commits"]), ("unpushed commits", 1)
        )
        linked = os.path.join(self.root, "repos", "linked-clean")
        self.run_git(main, "worktree", "add", "-q", "-b", "feature", linked, "origin/main")
        record = self.fields(linked)
        self.assertEqual(record["worktree_of"], main)
        self.assertEqual(record["local_work"], checks_git.LOCAL_WORK_NONE, record)
        self.assertEqual(record["head_only_commits"], 0)
        detail = " ".join(record["local_work_detail"])
        self.assertNotIn("a stash", detail)
        self.assertNotIn("local branches", detail)
        self.assertEqual(resolvers_git.describe_uncommitted(record), "unknown state")
        # What removal does lose: a commit only its detached HEAD reaches, then a dirty tree.
        self.run_git(linked, "checkout", "-q", "--detach")
        self.run_git(linked, "commit", "-q", "--allow-empty", "-m", "only in the worktree")
        record = self.fields(linked)
        self.assertEqual(
            (record["local_work"], record["head_only_commits"]), ("unpushed commits", 1)
        )
        self.assertIn("1 commit only this worktree's HEAD reaches", record["local_work_detail"])
        self.assertEqual(resolvers_git.describe_uncommitted(record), "1 only its HEAD reaches")
        self.run_git(linked, "checkout", "-q", "feature")
        with open(os.path.join(linked, "notes.txt"), "w") as handle:
            handle.write("mine\n")
        # The detached commit is still in the worktree's own HEAD reflog, which removal deletes.
        self.assertEqual(self.fields(linked)["local_work"], checks_git.LOCAL_WORK_UNPUSHED)
        self.run_git(linked, "reflog", "expire", "--expire=all", "--all")
        self.assertEqual(self.fields(linked)["local_work"], checks_git.LOCAL_WORK_UNCOMMITTED)

    def test_a_commit_only_the_worktrees_own_reflog_or_refs_reach_is_its_work(self) -> None:
        # `git worktree remove` deletes `.git/worktrees/<name>`, its HEAD reflog and its
        # `refs/worktree/*` with it; a detached commit HEAD has since left was then unreachable.
        main = self.remote_and_clone("left-behind")
        linked = os.path.join(self.root, "repos", "linked-left")
        self.run_git(main, "worktree", "add", "-q", "--detach", linked, "origin/main")
        self.run_git(linked, "commit", "-q", "--allow-empty", "-m", "only in the reflog")
        self.run_git(linked, "checkout", "-q", "--detach", "origin/main")
        record = self.fields(linked)
        self.assertEqual(
            (record["local_work"], record["head_only_commits"]), ("unpushed commits", 1)
        )
        self.run_git(linked, "commit", "-q", "--allow-empty", "-m", "kept by a worktree ref")
        self.run_git(linked, "update-ref", "refs/worktree/keep", "HEAD")
        self.run_git(linked, "checkout", "-q", "--detach", "origin/main")
        self.run_git(main, "reflog", "expire", "--expire=all", "--all")
        self.run_git(linked, "reflog", "expire", "--expire=all", "--all")
        record = self.fields(linked)
        self.assertEqual(
            (record["local_work"], record["head_only_commits"]), ("unpushed commits", 1)
        )

    def test_a_commit_only_a_worktree_refs_reflog_names_is_its_work(self) -> None:
        # With `core.logAllRefUpdates=always`, a `refs/worktree/*` ref keeps its own reflog
        # under `.git/worktrees/<name>/logs/refs/worktree/`, which removal deletes too.
        main = self.remote_and_clone("worktree-ref-reflog")
        linked = os.path.join(self.root, "repos", "linked-ref-reflog")
        self.run_git(main, "worktree", "add", "-q", "--detach", linked, "origin/main")
        self.run_git(linked, "config", "core.logAllRefUpdates", "always")
        self.run_git(linked, "commit", "-q", "--allow-empty", "-m", "named by a ref's reflog")
        self.run_git(linked, "update-ref", "refs/worktree/keep", "HEAD")
        self.run_git(linked, "checkout", "-q", "--detach", "origin/main")
        self.run_git(linked, "update-ref", "refs/worktree/keep", "origin/main")
        self.run_git(linked, "reflog", "expire", "--expire=all", "HEAD")
        own = checks_git.own_git_dir(linked)
        self.assertTrue(os.path.isfile(os.path.join(own, "logs", "refs", "worktree", "keep")))
        record = self.fields(linked)
        self.assertEqual(
            (record["local_work"], record["head_only_commits"]), ("unpushed commits", 1)
        )

    def test_the_shared_refs_are_scanned_once_per_checkout(self) -> None:
        # Scanned by each read, a clone with 40,000 loose refs and reflogs paid it twice.
        main = self.remote_and_clone("scanned-once")
        with unittest.mock.patch.object(
            checks_git, "refs_unreadable", wraps=checks_git.refs_unreadable
        ) as scan:
            self.fields(main)
        self.assertEqual(scan.call_count, 1)

    def test_a_git_file_nobody_can_resolve_offers_no_removal(self) -> None:
        # Linked worktree or ordinary checkout is unknown, and `rm -rf` is wrong for the first.
        main = self.remote_and_clone("orphaned")
        linked = os.path.join(self.root, "repos", "orphan")
        self.run_git(main, "worktree", "add", "-q", "-b", "feature", linked)
        shutil.rmtree(os.path.join(main, ".git", "worktrees", "orphan"))
        fields = checks_git.local_work_fields(linked, GIT, 0, 0, 0)
        self.assertIsNone(fields["worktree_of"])
        self.assertEqual(fields["local_work"], checks_git.LOCAL_WORK_UNKNOWN)
        self.assertEqual(fields["removal_command"], "")

    def test_a_repo_with_no_remote_counts_every_commit(self) -> None:
        work = os.path.join(self.root, "repos", "alone")
        os.makedirs(work)
        self.run_git(work, "init", "-q")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "one")
        self.run_git(work, "commit", "-q", "--allow-empty", "-m", "two")
        record = self.fields(work)
        self.assertEqual(record["local_branch_commits"], 2)
        self.assertEqual(record["local_work"], "unpushed commits")


class TheRepositoriesCommandsSurviveAShell(unittest.TestCase):
    """One look per `local_work` value, each quoted per argument whatever the path contains.

    The tab exists to decide whether a checkout can be deleted, so the status command shows what
    deleting it would lose and nothing else, and the label says which that is.
    """

    PATH = "/tmp/it's a $(touch x) repo"
    # local_work -> (status_label, the argv the status command must split into after the path).
    EXPECTED = {
        "unpushed commits": (
            "See the commits no remote has",
            ["log", "--oneline", "--branches", "HEAD", "--not", "--remotes"],
        ),
        "stash": ("See the stash", ["stash", "list"]),
        "uncommitted changes": ("See the uncommitted changes", ["status", "--short"]),
        "unknown": ("Look by hand", ["status", "--short", "--branch"]),
    }

    def test_every_local_work_value_has_a_look(self) -> None:
        # Every enumerated value accounted for: a sixth `local_work` added without a look would
        # raise in the git light, and this names it first.
        values = {
            value
            for name, value in vars(checks_git).items()
            if name.startswith("LOCAL_WORK_") and isinstance(value, str)
        }
        self.assertEqual(set(checks_git.LOCAL_WORK_LOOKS), values)
        self.assertEqual(set(self.EXPECTED) | {"none", "work in submodules"}, values)

    def test_work_in_submodules_points_at_the_detail(self) -> None:
        # A `submodule foreach` look shows nothing for an embedded repository, a retired or
        # deinitialized submodule, or a commit only a reflog reaches: the detail names each.
        commands = checks_git.local_work_commands(self.PATH, "work in submodules")
        self.assertEqual((commands["status_label"], commands["status_command"]), ("", ""))

    def test_each_value_maps_to_its_label_and_one_quoted_command(self) -> None:
        for local_work, (label, arguments) in self.EXPECTED.items():
            with self.subTest(local_work=local_work):
                commands = checks_git.local_work_commands(self.PATH, local_work)
                self.assertEqual(commands["status_label"], label)
                command = commands["status_command"]
                lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
                lexer.whitespace_split = True
                # One command, the path one argument: no `;` or `&&` chaining a second look on.
                self.assertEqual(list(lexer), ["git", "-C", self.PATH] + arguments)
                # The only double quotes are shlex's `'"'"'` for the apostrophe, which contain
                # nothing a shell expands; the substitution itself sits inside single quotes.
                self.assertNotIn('"$', command)

    def test_none_has_nothing_to_show(self) -> None:
        # An empty command is how the app knows to hide the button.
        commands = checks_git.local_work_commands(self.PATH, "none")
        self.assertEqual((commands["status_label"], commands["status_command"]), ("", ""))
        self.assertEqual(shlex.split(commands["removal_command"]), ["rm", "-rf", self.PATH])

    def test_the_removal_command(self) -> None:
        for local_work in checks_git.LOCAL_WORK_LOOKS:
            command = checks_git.local_work_commands(self.PATH, local_work)["removal_command"]
            self.assertEqual(shlex.split(command), ["rm", "-rf", self.PATH], local_work)

    def test_an_ordinary_path_stays_readable(self) -> None:
        commands = checks_git.local_work_commands(
            "/Users/me/Documents/GitHub/repo", "unpushed commits"
        )
        self.assertEqual(commands["removal_command"], "rm -rf /Users/me/Documents/GitHub/repo")
        self.assertEqual(
            commands["status_command"],
            "git -C /Users/me/Documents/GitHub/repo log --oneline --branches HEAD --not --remotes",
        )

    def test_reflog_tips_are_positive_again_and_only_in_the_commit_look(self) -> None:
        tips = ["a" * 40, "b" * 40]
        for local_work in checks_git.LOCAL_WORK_LOOKS:
            with self.subTest(local_work=local_work):
                command = checks_git.local_work_commands(self.PATH, local_work, "", tips)
                expected = self.EXPECTED.get(local_work, ("", []))[1]
                if local_work == "unpushed commits":
                    expected = expected + ["--not"] + tips
                argv = shlex.split(command["status_command"])
                self.assertEqual(argv, ["git", "-C", self.PATH] + expected if expected else [])
