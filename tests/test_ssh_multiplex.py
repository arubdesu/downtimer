"""One SSH login per git host per run, and the rules that keep it from widening anything.

No test here starts ssh or reaches a host: every `ssh -G` and `ssh -O` goes to a scripted runner
that answers per argv, the "master" is a set the fake ask adds its host to, and the socket folder
is made under a temporary directory each test owns.
"""

import os
import shutil
import tempfile
import threading
import time
import unittest
import unittest.mock
from typing import Any, Dict, List, Sequence, Set, Tuple

import checks_git
import child_usage
import dtcommon
import dtconfig
import ssh_multiplex

HOSTS = {"git@example.invalid": "example.invalid", "git@github.com": "github.com"}


class FakeSsh:
    """`ssh -G` prints a host per destination, `-O check` answers from `masters`, `-O exit`
    empties it. Anything else is refused, so a test cannot pass by ssh doing something unasked."""

    def __init__(self) -> None:
        self.masters: Set[str] = set()
        # A master's pid, answered by `-O check` as OpenSSH's mux.c words it.
        self.pids: Dict[str, int] = {}
        self.calls: List[List[str]] = []
        self.lock = threading.Lock()

    def __call__(self, argv: Sequence[str], timeout: int = 0) -> Tuple[int, str, str]:
        arguments = list(argv)
        with self.lock:
            self.calls.append(arguments)
        target = arguments[-1]
        if arguments[:2] == ["ssh", "-G"]:
            host = HOSTS.get(target, "")
            return (
                (0, "hostname {}\nport 22\nuser git\n".format(host), "") if host else (255, "", "")
            )
        if "-O" in arguments:
            operation = arguments[arguments.index("-O") + 1]
            with self.lock:
                live = target in self.masters
                if operation == "exit":
                    self.masters.discard(target)
            if not live:
                return 255, "", "Control socket connect: No such file"
            pid = self.pids.get(target)
            return 0, "", "Master running (pid={})\r\n".format(pid) if pid else ""
        raise AssertionError("unexpected ssh: {}".format(arguments))

    def operations(self, operation: str) -> List[List[str]]:
        return [call for call in self.calls if "-O" in call and operation in call]


class SessionCase(unittest.TestCase):
    def setUp(self) -> None:
        # Under /tmp, as the daemon's is: $TMPDIR alone is 49 bytes, over the socket path budget.
        self.parent = tempfile.mkdtemp(prefix="dtssh", dir="/tmp")
        self.addCleanup(shutil.rmtree, self.parent, True)
        self.ssh = FakeSsh()
        logging = unittest.mock.patch.object(dtcommon, "log", lambda message: None)
        logging.start()
        self.addCleanup(logging.stop)

    def session(self, enabled: bool = True, parent: str = "") -> ssh_multiplex.Session:
        return ssh_multiplex.Session(enabled, parent or self.parent, runner=self.ssh)

    def ask_as_git(self, target: str, seen: List[str]) -> Any:
        """A fake ask: records the command and, when it names a ControlMaster, opens one."""

        def call(command: str) -> str:
            seen.append(command)
            if "ControlMaster" in command:
                with self.ssh.lock:
                    self.ssh.masters.add(target)
            return "answer"

        return call


class Destinations(unittest.TestCase):
    def test_urls_read_as_git_hands_them_to_ssh(self) -> None:
        cases = {
            "git@example.invalid:org/repo.git": ("", "git@example.invalid"),
            "ssh://git@example.invalid:2222/org/repo.git": ("2222", "git@example.invalid"),
            "git+ssh://example.invalid/repo": ("", "example.invalid"),
            "ssh://[::1]/repo": ("", "::1"),
            "-oProxyCommand=x:repo": None,
            "ssh://-oProxyCommand=x/repo": None,
        }
        for url, expected in cases.items():
            with self.subTest(url=url):
                self.assertEqual(ssh_multiplex.ssh_destination(url), expected)

    def test_host_classes_never_name_a_self_hosted_server(self) -> None:
        self.assertEqual(ssh_multiplex.host_class("ssh.github.com"), "github.com")
        self.assertEqual(ssh_multiplex.host_class("git.corp.example"), "self-hosted")


class SharedLogin(SessionCase):
    def test_the_first_ask_to_a_host_opens_the_master_before_any_other_starts(self) -> None:
        session = self.session()
        seen: List[str] = []
        running = {"now": 0, "most": 0, "first_done": False, "overlap_first": False}
        lock = threading.Lock()

        def call(command: str) -> str:
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
                if not running["first_done"] and running["now"] > 1:
                    running["overlap_first"] = True
            time.sleep(0.05)
            self.ask_as_git("git@example.invalid", seen)(command)
            with lock:
                running["now"] -= 1
                running["first_done"] = True
            return "answer"

        dtcommon.in_parallel(
            lambda _: session.ask("git@example.invalid:org/repo.git", False, call), range(6)
        )
        self.assertFalse(running["overlap_first"], "an ask started before the master opened")
        self.assertTrue(all("-oControlMaster=auto" in command for command in seen), seen)
        self.assertEqual(
            session.tally["self-hosted"], {"hosts": 1, "opened": 1, "reused": 5, "fell_back": 0}
        )
        summary = session.summary()
        self.assertIn("self-hosted: 1 host, 1 login opened, 5 asks reused", summary)
        self.assertNotIn("example.invalid", summary)
        session.close()

    def test_the_socket_folder_is_private_and_within_the_path_budget(self) -> None:
        session = self.session()
        session.ask("git@example.invalid:repo", False, self.ask_as_git("git@example.invalid", []))
        directory = session.directory
        self.assertEqual(os.stat(directory).st_mode & 0o777, 0o700)
        self.assertLessEqual(len(directory.encode()), ssh_multiplex.DIRECTORY_BUDGET)
        session.close()
        self.assertFalse(os.path.exists(directory))

    def test_the_default_folder_fits_the_budget_for_any_pid(self) -> None:
        # macOS pids stop at 99998, and mkdtemp adds 8 characters after the prefix.
        longest = "{}/{}{}.{}".format(
            ssh_multiplex.SOCKET_PARENT, ssh_multiplex.DIRECTORY_PREFIX, 99998, "x" * 8
        )
        self.assertLessEqual(len(longest.encode()), ssh_multiplex.DIRECTORY_BUDGET)
        self.assertRegex(os.path.basename(longest).replace("x", "a"), ssh_multiplex.DIRECTORY_NAME)

    def test_a_folder_over_the_budget_turns_sharing_off_and_creates_nothing(self) -> None:
        deep = os.path.join(self.parent, "a" * 40)
        os.mkdir(deep)
        session = self.session(parent=deep)
        seen: List[str] = []
        session.ask("git@example.invalid:repo", False, self.ask_as_git("git@example.invalid", seen))
        self.assertEqual(seen, [ssh_multiplex.SSH_COMMAND])
        self.assertEqual(os.listdir(deep), [])
        self.assertEqual(session.fell_back, {ssh_multiplex.FELL_BACK_PATH: 1})

    def test_a_gone_master_is_counted_as_fell_back(self) -> None:
        session = self.session()
        target = "git@example.invalid"
        session.ask("git@example.invalid:one", False, self.ask_as_git(target, []))
        self.ssh.masters.clear()
        session.ask("git@example.invalid:two", False, self.ask_as_git(target, []))
        self.assertEqual(session.fell_back, {ssh_multiplex.FELL_BACK_GONE: 1})
        session.close()


class YoloUnticked(SessionCase):
    def test_their_asks_never_name_the_master_and_run_one_at_a_time_per_host(self) -> None:
        session = self.session()
        seen: List[str] = []
        running = {"now": 0, "most": 0}
        lock = threading.Lock()

        def call(command: str) -> str:
            with lock:
                running["now"] += 1
                running["most"] = max(running["most"], running["now"])
            time.sleep(0.03)
            seen.append(command)
            with lock:
                running["now"] -= 1
            return "answer"

        dtcommon.in_parallel(
            lambda _: session.ask("git@example.invalid:org/repo.git", True, call), range(6)
        )
        self.assertEqual(seen, [ssh_multiplex.SSH_COMMAND] * 6)
        self.assertEqual(running["most"], 1, "own-login asks to one host overlapped")
        self.assertEqual(session.directory, "", "an own-login ask made a socket folder")
        self.assertIn("YOLO unticked: 6 asks on its own login", session.summary())

    def test_the_ask_path_passes_the_repos_override_to_the_session(self) -> None:
        """Through `ask_remote`: an unticked repo's ask gets the plain command, a ticked one's
        the shared one, with git answering only the URL question."""
        session = self.session()
        commands: Dict[str, str] = {}

        def fake_git(repo_path: str, arguments: List[str], *rest: Any, **keywords: Any) -> Any:
            if arguments[:2] != ["remote", "get-url"]:
                raise AssertionError("unexpected git: {}".format(arguments))
            return 0, "git@example.invalid:org/{}.git\n".format(os.path.basename(repo_path)), ""

        def fake_query(repo_path: str, *rest: Any, ssh_command: str = "", **keywords: Any) -> Any:
            commands[os.path.basename(repo_path)] = ssh_command
            if "ControlMaster" in ssh_command:
                self.ssh.masters.add("git@example.invalid")
            return "a" * 40, "", ""

        with (
            unittest.mock.patch.object(checks_git, "git", fake_git),
            unittest.mock.patch.object(checks_git, "query_remote_tip", fake_query),
        ):
            for name, overrides in (("ticked", []), ("unticked", ["-c", "credential.helper="])):
                checks_git.ask_remote(
                    "/repos/" + name, "git", "origin", "HEAD", "", "", [], None, overrides, session
                )
        self.assertEqual(commands["unticked"], ssh_multiplex.SSH_COMMAND)
        self.assertIn("-oControlMaster=auto", commands["ticked"])
        session.close()


class ClosedEveryTime(SessionCase):
    def test_an_error_in_the_run_still_closes_the_master_and_deletes_the_folder(self) -> None:
        made: Dict[str, str] = {}

        def run_that_fails(config: Dict[str, Any], session: ssh_multiplex.Session) -> Any:
            session.runner = self.ssh
            session.parent = self.parent
            session.ask(
                "git@example.invalid:repo", False, self.ask_as_git("git@example.invalid", [])
            )
            made["directory"] = session.directory
            raise RuntimeError("the walk failed")

        with unittest.mock.patch.object(checks_git, "check_git_in_session", run_that_fails):
            with self.assertRaises(RuntimeError):
                checks_git.check_git({"git": {}})
        self.assertEqual(len(self.ssh.operations("exit")), 1)
        self.assertEqual(self.ssh.masters, set())
        self.assertFalse(os.path.exists(made["directory"]))

    def test_the_master_and_folder_are_held_for_the_stop_handler_until_closed(self) -> None:
        # The stop handler ends the process without `close`, and the master is in a session of
        # its own, out of every child group it stops.
        self.ssh.pids["git@example.invalid"] = 424242
        session = self.session()
        session.ask("git@example.invalid:repo", False, self.ask_as_git("git@example.invalid", []))
        self.assertEqual(child_usage._held_processes.get(424242), "ssh")
        self.assertIn(session.directory, child_usage._temporary_paths)
        directory = session.directory
        session.close()
        self.assertNotIn(424242, child_usage._held_processes)
        self.assertNotIn(directory, child_usage._temporary_paths)

    def test_a_master_gone_is_no_longer_held(self) -> None:
        self.ssh.pids["git@example.invalid"] = 424243
        session = self.session()
        self.addCleanup(session.close)
        call = self.ask_as_git("git@example.invalid", [])
        session.ask("git@example.invalid:repo", False, call)
        with self.ssh.lock:
            self.ssh.masters.clear()
            self.ssh.pids["git@example.invalid"] = 424244
        session.ask("git@example.invalid:repo", False, lambda command: "answer")
        self.assertNotIn(424243, child_usage._held_processes)
        self.assertNotIn(424244, child_usage._held_processes)

    def test_a_crashed_runs_folder_is_removed_and_a_live_ones_kept(self) -> None:
        dead = os.path.join(self.parent, "dt.99999999.abcdefgh")
        live = os.path.join(self.parent, "dt.{}.abcdefgh".format(os.getpid()))
        unrelated = os.path.join(self.parent, "dt.notours")
        for path in (dead, live, unrelated):
            os.mkdir(path)
        linked = os.path.join(self.parent, "dt.99999998.linkedto")
        os.symlink(unrelated, linked)
        self.assertEqual(ssh_multiplex.remove_stale_directories(self.parent), 1)
        self.assertEqual(
            sorted(os.listdir(self.parent)),
            sorted(os.path.basename(path) for path in (live, unrelated, linked)),
        )


class TheSwitch(SessionCase):
    def run_check(self, values: Dict[str, Any], sources: Dict[str, str]) -> List[str]:
        """Loads the config as the daemon does and makes one ask through the run's session."""
        with unittest.mock.patch.object(
            dtcommon, "effective_preferences", return_value=(values, sources)
        ):
            config, error = dtconfig.load_config("/nonexistent/config.json")
        self.assertIsNone(error)
        seen: List[str] = []

        def run(config: Dict[str, Any], session: ssh_multiplex.Session) -> Any:
            session.runner = self.ssh
            session.parent = self.parent
            session.ask(
                "git@example.invalid:repo", False, self.ask_as_git("git@example.invalid", seen)
            )
            return None

        with unittest.mock.patch.object(checks_git, "check_git_in_session", run):
            checks_git.check_git(config)
        return seen

    def test_on_by_default(self) -> None:
        self.assertIn("-oControlMaster=auto", self.run_check({}, {})[0])

    def test_a_profile_forcing_it_off_removes_the_options_under_essentials_too(self) -> None:
        seen = self.run_check(
            {"GitSSHMultiplex": False, "EssentialsSettings": True},
            {"GitSSHMultiplex": "managed", "EssentialsSettings": "managed"},
        )
        self.assertEqual(seen, [ssh_multiplex.SSH_COMMAND])

    def test_essentials_leaves_a_persons_off_alone(self) -> None:
        seen = self.run_check(
            {"GitSSHMultiplex": False, "EssentialsSettings": True},
            {"GitSSHMultiplex": "user", "EssentialsSettings": "user"},
        )
        self.assertEqual(seen, [ssh_multiplex.SSH_COMMAND])
        self.assertIn("GitSSHMultiplex", dtconfig.ESSENTIALS_OPEN)


class TheAppAgrees(unittest.TestCase):
    def test_the_settings_checkbox_defaults_to_the_daemons_value(self) -> None:
        source_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "app",
            "Sources",
            "Downtimer",
            "SetupModel.swift",
        )
        with open(source_path) as handle:
            source = handle.read()
        default = dtconfig.FALLBACK_DEFAULTS["git"]["ssh_multiplex"]
        self.assertIn("static let defaultSSHMultiplex = {}".format(str(default).lower()), source)
        self.assertIn('sshMultiplexPreferenceKey = "GitSSHMultiplex"', source)
        self.assertEqual(dtconfig.PREFERENCE_KEY_MAP["GitSSHMultiplex"], ("git", "ssh_multiplex"))


if __name__ == "__main__":
    unittest.main()
