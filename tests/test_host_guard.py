"""The guard is worth having only while it refuses.

It sits on `subprocess.Popen.__init__`. Should a Python release start children somewhere else,
every undeclared spawn would run again and the suite would stay green, which is the failure the
guard exists to prevent - so the refusal itself is under test.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock
from typing import Any, Callable

import artifacts
import dtcommon
import host_guard
import munki_managed


class TheGuardRefusesASpawn(unittest.TestCase):
    def setUp(self) -> None:
        # Keyed on how the run started, not on whether the guard looks installed: a guard that
        # failed to install would otherwise skip the one test that notices.
        if not host_guard.GUARDED_RUN:
            self.skipTest("not running under `python -m host_guard`")

    def test_an_undeclared_program_never_starts(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "ran")
            with self.assertRaises(host_guard.HostRefused):
                subprocess.run(["/usr/bin/touch", marker], check=False)
            self.assertFalse(os.path.exists(marker), "the child started before the refusal")
        # Taken back out, or this deliberate refusal would fail the run it is proving.
        self.assertEqual(host_guard.REFUSED.pop(), "spawn: /usr/bin/touch " + marker)

    def test_a_declared_program_runs(self) -> None:
        self.assertEqual(subprocess.run(["/bin/sh", "-c", "exit 3"], check=False).returncode, 3)

    def test_an_in_process_preference_read_is_refused_too(self) -> None:
        # Under pyobjc a preference read spawns nothing, so the spawn guard alone would let a
        # test read the Mac's own autopkg domain. Without pyobjc the read is a spawn instead.
        if not dtcommon.PYOBJC_AVAILABLE:
            self.skipTest("no pyobjc here, so the read is a `defaults` spawn the guard refuses")
        with self.assertRaises(host_guard.HostRefused):
            dtcommon.read_user_domain("com.github.autopkg", ["CACHE_DIR"])
        self.assertEqual(
            host_guard.REFUSED.pop(),
            "preference read: CFPreferencesCopyValue com.github.autopkg CACHE_DIR",
        )


class NoBuiltHelperIsFound(unittest.TestCase):
    """A checkout `build.sh` ran in has a built inventory helper; a fresh worktree has none. The
    suite must answer the same in both, so under the guard no helper is ever found by default."""

    def setUp(self) -> None:
        if not host_guard.GUARDED_RUN:
            self.skipTest("not running under `python -m host_guard`")

    def test_the_default_lookup_finds_no_helper(self) -> None:
        self.assertEqual(munki_managed.resolve_inventory_helper({}), "")


class TheOperatorsLogIsNeverWritten(unittest.TestCase):
    """Not keyed on GUARDED_RUN: importing host_guard installs this guard, plain unittest too.

    Proved against a scratch directory standing in for the log directory, so a guard that has
    stopped refusing fails here without writing a byte to the operator's real log.
    """

    def setUp(self) -> None:
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch)
        self.real = host_guard.PROTECTED_LOG_DIRECTORY
        host_guard.PROTECTED_LOG_DIRECTORY = self.scratch.lower()
        self.addCleanup(setattr, host_guard, "PROTECTED_LOG_DIRECTORY", self.real)

    def refused(self, attempt: Callable[[], Any]) -> str:
        with self.assertRaises(host_guard.HostRefused):
            attempt()
        # Taken back out, or this deliberate refusal would fail the run it is proving.
        return host_guard.REFUSED.pop()

    def test_it_guards_the_directory_the_daemon_logs_to(self) -> None:
        expected = os.path.join(os.path.expanduser("~"), "Library", "Logs", "Downtimer")
        self.assertEqual(self.real, expected.lower())

    def test_the_daemons_own_log_opener_is_refused(self) -> None:
        with unittest.mock.patch.object(dtcommon, "LOG_DIRECTORY", self.scratch):
            refusal = self.refused(lambda: dtcommon.open_log_file("all"))
        self.assertEqual(refusal, "log write: os.mkdir " + self.scratch)
        self.assertIsNone(dtcommon._log_handle)  # pylint: disable=protected-access

    def test_every_way_of_writing_is_refused_and_reading_is_not(self) -> None:
        target = os.path.join(self.scratch, "all.log")
        host_guard.PROTECTED_LOG_DIRECTORY = self.real
        with open(target, "w", encoding="utf-8") as seeded:
            seeded.write("line\n")
        host_guard.PROTECTED_LOG_DIRECTORY = self.scratch.lower()
        # A lambda per writer, so each runs inside assertRaises rather than before it.
        self.assertIn("open", self.refused(lambda: open(target, "a", encoding="utf-8")))
        self.assertIn("open", self.refused(lambda: os.open(target, os.O_WRONLY)))
        self.assertIn("os.rename", self.refused(lambda: os.replace(target, target + ".1")))
        self.assertIn("os.mkdir", self.refused(lambda: os.mkdir(target + ".d")))
        with open(target, encoding="utf-8") as reread:
            self.assertEqual(reread.read(), "line\n")


class TheSupportDirectoryIsNeverWritten(unittest.TestCase):
    """A light's artifacts live there and the window reads them, so a test must never publish."""

    def setUp(self) -> None:
        self.scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.scratch)
        self.real = host_guard.PROTECTED_SUPPORT_DIRECTORY
        host_guard.PROTECTED_SUPPORT_DIRECTORY = self.scratch.lower()
        self.addCleanup(setattr, host_guard, "PROTECTED_SUPPORT_DIRECTORY", self.real)

    def test_it_guards_the_directory_the_lights_publish_to(self) -> None:
        expected = os.path.join(
            os.path.expanduser("~"), "Library", "Application Support", "Downtimer"
        )
        self.assertEqual(self.real, expected.lower())

    def test_a_publish_into_it_is_refused(self) -> None:
        target = os.path.join(self.scratch, "recipe-checks.json")
        with self.assertRaises(host_guard.HostRefused):
            artifacts.publish(target, 2, {"checks": []})
        # Taken back out, or this deliberate refusal would fail the run it is proving.
        self.assertIn("support write", host_guard.REFUSED.pop())
        self.assertFalse(os.path.exists(target))


class ParallelDiscoveryNeedsNoDiscoveryFlags(unittest.TestCase):
    """`--jobs` discovers the suite itself, and nobody promised `-s` or `-t`."""

    def test_bare_discover_takes_unittests_defaults(self) -> None:
        argv = ["host_guard", "discover", "-q"]
        self.assertEqual(host_guard.discovery_arguments(argv), (".", "test*.py", "."))

    def test_the_top_follows_the_start_unless_named(self) -> None:
        argv = ["host_guard", "discover", "-s", "/a b", "-p", "test_x.py"]
        self.assertEqual(host_guard.discovery_arguments(argv), ("/a b", "test_x.py", "/a b"))
        argv = ["host_guard", "discover", "--start-directory", "/a", "--top-level-directory", "/"]
        self.assertEqual(host_guard.discovery_arguments(argv), ("/a", "test*.py", "/"))


class TheFakeDomainReaderRefusesAnUnaskedDomain(unittest.TestCase):
    def test_only_the_scripted_domain_answers(self) -> None:
        read = host_guard.preference_reader({"com.github.autopkg": {"RECIPE_OVERRIDE_DIRS": []}})
        self.assertEqual(
            read("com.github.autopkg", ["RECIPE_OVERRIDE_DIRS"]), {"RECIPE_OVERRIDE_DIRS": []}
        )
        with self.assertRaises(host_guard.HostRefused):
            read("com.github.arubdesu.downtimer", ["StatusPath"])
        self.assertEqual(
            host_guard.REFUSED.pop(), "preference domain: com.github.arubdesu.downtimer"
        )

    def test_only_the_keys_asked_for_answer(self) -> None:
        # The real reader never hands back a key nobody asked for, which is what keeps autopkg's
        # token out of the daemon; a fake that did would let a caller depend on one silently.
        read = host_guard.preference_reader(
            {"com.github.autopkg": {"CACHE_DIR": "/cache", "GITHUB_TOKEN": "not-a-token"}}
        )
        self.assertEqual(read("com.github.autopkg", ["CACHE_DIR"]), {"CACHE_DIR": "/cache"})
        self.assertEqual(read("com.github.autopkg", ["RECIPE_REPOS"]), {})


if __name__ == "__main__":
    unittest.main()
