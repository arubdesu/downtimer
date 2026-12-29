"""What build.sh waits for before it replaces the installed copy, run without building anything.

The functions are read out of build.sh, from its wait settings to the end of quit_installed_copy,
and run by /bin/bash with INSTALLED and HOME in a fixture. pgrep, lsof, ps, osascript and sleep are
fakes on PATH that answer from a table of processes. The checks lock is a real file and a real
flock, held by this process where a check would hold it.
"""

import fcntl
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from typing import List, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(REPO_ROOT, "build.sh")
BASH = "/bin/bash"
FIRST_LINE = 'CHECK_WAIT_SECONDS="${CHECK_WAIT_SECONDS:-300}"\n'
LAST_LINE = "# What the app registered last, from its own record"
CHECKS_PROGRAM = "Contents/Helpers/Downtimer Checks.app/Contents/MacOS/DowntimerChecks"
# Each row of $TABLE is "pid|program name|executable|arguments".
FAKES = {
    "pgrep": """while IFS='|' read -r pid name executable arguments; do
    case "$1" in
        -x) [ "${name}" = "$2" ] && echo "${pid}" ;;
        -f) case "${arguments}" in *"$2"*) echo "${pid}" ;; esac ;;
        *) exit 97 ;;
    esac
done <"${TABLE}"
exit 0
""",
    "lsof": """[ "$1 $2 $4 $5 $6" = "-a -p -d txt -Fn" ] || exit 97
awk -F'|' -v pid="$3" '$1 == pid { print "p" pid; print "ftxt"; print "n" $3 }' "${TABLE}"
""",
    "ps": """[ "$1 $2 $3" = "-o args= -p" ] || exit 97
awk -F'|' -v pid="$4" '$1 == pid { print $4; found = 1 } END { exit !found }' "${TABLE}"
""",
    # The menubar copy quits when asked.
    "osascript": """echo osascript >>"${CALLS}"
grep -v '^100|' "${TABLE}" >"${TABLE}.new"
mv "${TABLE}.new" "${TABLE}"
""",
    # A running check ends during the wait when the test left the table to have after it.
    "sleep": """echo "sleep $1" >>"${CALLS}"
[ ! -e "${TABLE}.after" ] || mv "${TABLE}.after" "${TABLE}"
""",
}


def wait_functions() -> str:
    with open(BUILD) as handle:
        text = handle.read()
    start, end = text.index(FIRST_LINE), text.index(LAST_LINE)
    return text[start:end]


class BuildWaitsOnlyForARunningCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.mkdtemp(prefix="dt-build-wait-")
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.fakes = os.path.join(self.directory, "bin")
        self.installed = os.path.join(self.directory, "Applications", "Downtimer.app")
        self.table = os.path.join(self.directory, "processes")
        self.calls = os.path.join(self.directory, "calls")
        support = os.path.join(self.directory, "Library", "Application Support", "Downtimer")
        self.lock_path = os.path.join(support, "checks.lock")
        os.makedirs(self.fakes)
        os.makedirs(support)
        for name, body in FAKES.items():
            path = os.path.join(self.fakes, name)
            with open(path, "w") as handle:
                handle.write("#!/bin/bash\n" + body)
            os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        with open(self.calls, "w"):
            pass

    def menubar(self) -> str:
        return "100|Downtimer|{}/Contents/MacOS/Downtimer|Downtimer".format(self.installed)

    def scheduled(self) -> List[str]:
        """A scheduled check: launchd's process, with no path in its arguments, and its daemon."""
        daemon = os.path.join(self.installed, "Contents/Resources/daemon/downtimer.py")
        return [
            "200|DowntimerChecks|{}/{}|Downtimer --run-checks --only git --splay 900".format(
                self.installed, CHECKS_PROGRAM
            ),
            "201|Python|/usr/local/bin/managed_python3|managed_python3 {} --only git "
            "--splay 900".format(daemon),
        ]

    def rescan(self) -> str:
        """The menu's *Run all checks*, which has no start delay."""
        daemon = os.path.join(self.installed, "Contents/Resources/daemon/downtimer.py")
        return "300|Python|/usr/local/bin/managed_python3|managed_python3 {} --no-splay".format(
            daemon
        )

    def write_table(self, rows: List[str], suffix: str = "") -> None:
        with open(self.table + suffix, "w") as handle:
            handle.write("".join(row + "\n" for row in rows))

    def hold_lock_as_a_check(self) -> int:
        handle = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        self.addCleanup(self.close_quietly, handle)
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return handle

    @staticmethod
    def close_quietly(handle: int) -> None:
        try:
            os.close(handle)
        except OSError:
            pass

    def quit_copy(self, then: str = "", wait: str = "0") -> Tuple[int, str, List[str]]:
        script = 'set -euo pipefail\nINSTALLED="$1"\nPYTHON="$2"\nBUNDLE_ID=fixture\n'
        script += wait_functions()
        script += "\nif ! quit_installed_copy; then exit 2; fi\n" + then
        finished = subprocess.run(
            [BASH, "-c", script, "build.sh", self.installed, sys.executable],
            env={
                "PATH": self.fakes + ":/usr/bin:/bin",
                "HOME": self.directory,
                "TABLE": self.table,
                "CALLS": self.calls,
                "CHECK_WAIT_SECONDS": wait,
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            universal_newlines=True,
            timeout=60,
            check=False,
        )
        with open(self.calls) as handle:
            return finished.returncode, finished.stdout, handle.read().splitlines()

    def test_a_check_asleep_in_its_start_delay_is_not_waited_for(self) -> None:
        self.write_table([self.menubar()] + self.scheduled())
        code, output, calls = self.quit_copy()
        self.assertEqual(code, 0, output)
        self.assertEqual(calls, ["osascript"])
        self.assertIn("not waiting for a scheduled check asleep before its start", output)
        self.assertIn("--only git --splay 900", output)

    def test_a_scheduled_check_past_its_delay_stops_the_install(self) -> None:
        self.write_table([self.menubar()] + self.scheduled())
        self.hold_lock_as_a_check()
        code, output, calls = self.quit_copy()
        self.assertEqual(code, 2, output)
        self.assertIn("a check is still running", output)
        self.assertEqual(calls, [], "the menubar copy was asked to quit")

    def test_a_check_that_ends_during_the_wait_lets_the_install_go_on(self) -> None:
        self.write_table([self.menubar(), self.rescan()])
        self.write_table([self.menubar()], ".after")
        code, output, calls = self.quit_copy(wait="30")
        self.assertEqual(code, 0, output)
        self.assertEqual(calls, ["sleep 5", "osascript"])
        self.assertIn("the check finished", output)

    def test_a_rescan_from_the_menu_is_waited_for_without_the_lock(self) -> None:
        self.write_table([self.menubar(), self.rescan()])
        code, output, calls = self.quit_copy()
        self.assertEqual(code, 2, output)
        self.assertEqual(calls, [])

    def test_another_copys_check_holding_the_lock_is_not_waited_for(self) -> None:
        self.write_table([self.menubar()])
        self.hold_lock_as_a_check()
        code, output, calls = self.quit_copy()
        self.assertEqual(code, 0, output)
        self.assertEqual(calls, ["osascript"])

    def test_the_lock_is_held_through_the_swap_and_free_before_the_relaunch(self) -> None:
        """A check that wakes mid-swap must find the lock taken, and the new copy's must not."""
        self.write_table([self.menubar()] + self.scheduled())
        attempt = (
            '"${PYTHON}" -I -c \'import fcntl, sys\n'
            'fcntl.flock(open(sys.argv[1], "a"), fcntl.LOCK_SH | fcntl.LOCK_NB)\' '
            '"${CHECKS_LOCK}" 2>/dev/null && echo "$1 free" || echo "$1 held"'
        )
        then = "ask() {{ {}; }}\nask swap\nrelease_checks_lock\nask relaunch\n".format(attempt)
        code, output, _ = self.quit_copy(then=then)
        self.assertEqual(code, 0, output)
        self.assertEqual(output.splitlines()[-2:], ["swap held", "relaunch free"])

    def test_build_sh_releases_the_lock_between_the_swap_and_the_relaunch(self) -> None:
        with open(BUILD) as handle:
            text = handle.read()
        swap = text.index('mv "${INSTALLING}" "${INSTALLED}"')
        release = text.index("\n    release_checks_lock\n")
        relaunch = text.index('[ "${RELAUNCH}" = 1 ] && relaunch_installed')
        self.assertLess(swap, release)
        self.assertLess(release, relaunch)

    def test_a_mac_that_never_ran_a_check_has_no_lock_to_take(self) -> None:
        shutil.rmtree(os.path.dirname(self.lock_path))
        self.write_table([self.menubar()])
        code, output, _ = self.quit_copy()
        self.assertEqual(code, 0, output)
        self.assertFalse(os.path.exists(self.lock_path), "build.sh made the support folder")


if __name__ == "__main__":
    unittest.main()
