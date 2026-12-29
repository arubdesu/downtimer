"""tools/clean_mac_vm.sh, the maintainer's clean-Mac test VMs, run with no VM and no network.

Every program the script reaches that would touch a VM, the network, the Mac's DNS settings or its
free space (tart, ssh, nc, curl, scutil and df) is a fake on PATH that records its arguments. The
fake tart keeps each VM as a file holding its state. The fake ssh answers each remote command the
script sends by what it contains and fails on any other, so a changed command fails a test instead
of passing it. jq is the real /usr/bin/jq. HOME and TMPDIR are the fixture, so neither the
operator's ~/.ssh nor the system's temporary folder is touched. ssh-keygen is the real one, making
the script's own key pair in the fixture. The fake ssh runs the key's installation in a folder
standing for the VM's home, and accepts the key while that folder's authorized_keys lists it. The
IPSWs are small files in the fixture, named as Apple names them.
"""

import importlib.util
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest
from typing import Any, Dict, List, Mapping, Tuple

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO_ROOT, "tools", "clean_mac_vm.sh")
WINDOW_HELPER = os.path.join(REPO_ROOT, "tools", "vm_window.py")
BASH = "/bin/bash"
VM_IP = "192.168.64.5"
# Waits that a test needs to run out. The start of the VM is one of the script's waits, so they are
# still long enough for the fake tart run, in the background, to start on a busy Mac.
SHORT_WAITS = {"VM_WAIT_TRIES": "20", "VM_POLL_SECONDS": "0.1"}
LATEST = (
    '{"version": "0.1.0", "build": "20261226.0149", '
    '"zip": "/releases/0.1.0/20261226.0149/Downtimer-0.1.0-20261226.0149.zip", "dmg": null}'
)
LATEST_URL = (
    "https://upd8s.downtimer.jp.net/releases/0.1.0/20261226.0149/Downtimer-0.1.0-20261226.0149.zip"
)
NEWEST_IPSW = "UniversalMac_27.3.1_26C91_Restore.ipsw"
NEWEST_BASE = "macos-27.3.1-26C91"
PROVISIONING = (
    "--provisioning-opts=fullName=admin,username=admin,password=downtimer-test-vm,"
    "logsInAutomatically=true,enablesRemoteLogin=true"
)
OLD_URL = "https://upd8s.downtimer.jp.net/Downtimer-0.1.0-20261224.0757.zip"
ACCEPTED = (
    "/tmp/tmp.fixture/Downtimer.app: accepted\nsource=Notarized Developer ID\n"
    "origin=Developer ID Application: Fixture (TEAMID1234)"
)
REJECTED = "/tmp/tmp.fixture/Downtimer.app: rejected\nsource=Notarized Developer ID"
# Resolver #1 holds a usable server, a loopback one and a link-local one; resolver #2 and the
# scoped section hold servers that must not be taken. Documentation ranges only.
SCUTIL_DNS = """DNS configuration

resolver #1
  search domain[0] : example.invalid
  nameserver[0] : 192.0.2.53
  nameserver[1] : 127.0.0.1
  nameserver[2] : fe80::1%en0
  nameserver[3] : 198.51.100.53
  flags    : Request A records

resolver #2
  domain   : local
  nameserver[0] : 203.0.113.9

DNS configuration (for scoped queries)

resolver #1
  nameserver[0] : 203.0.113.10
"""
# The real VM's lines from 2026-12-26: the old copy says it restarts, the new one hands off.
SUBSYSTEM = " [com.github.arubdesu.downtimer:agents] "
# One compact-style line per (clock, process, message), joined into the log the fake ssh prints.
LOG_LINES = "".join(
    "2026-12-26 " + clock + " Df Downtimer[" + process + "]" + SUBSYSTEM + message + "\n"
    for clock, process, message in (
        ("04:28:01.467", "1213:375d", "Downtimer: update: build 20261226.0149 is staged"),
        ("04:30:00.000", "1213:375d", "something else entirely"),
        (
            "04:32:11.933",
            "1213:375d",
            "Downtimer: update: build 20261226.0149 installed; restarting",
        ),
        ("04:32:12.100", "1213:375d", "Downtimer: update: still the old copy"),
        ("04:32:12.803", "1317:3801", "Downtimer: hand-off: this copy stays"),
    )
)
# The VM_PYTHON shot runs: it must be handed -I and tools/vm_window.py, then prints FAKE_WINDOW,
# or the helper's reason and exit 1 when that is empty.
FAKE_PYTHON = """#!/bin/bash
printf "python %s\\n" "$*" >>"${FAKE_LOG}"
[ "$1" = -I ] && [ "${2##*/}" = vm_window.py ] || exit 97
[ -n "${FAKE_WINDOW:-}" ] || { echo "no Tart window is titled $3" >&2; exit 1; }
echo "${FAKE_WINDOW}"
"""
# One append for the whole line: the script leaves tart run in the background, so two fakes write to
# this log at once, and a line written in parts could be split by another's.
FAKE_HEADER = '#!/bin/bash\nprintf "%s%s\\n" "$(basename "$0")" "$(printf " %s" "$@")" '
FAKE_HEADER += '>>"${FAKE_LOG}"\n'
FAKES: Dict[str, str] = {
    # Each VM is a file under $FAKE_VMS holding its state.
    "tart": """case "$1" in
    list)
        [ "$2 $3" = "--format json" ] || exit 97
        separator=""
        printf '['
        for vm in "${FAKE_VMS}"/*; do
            [ -e "${vm}" ] || continue
            printf '%s{"Name": "%s", "Source": "local", "State": "%s"}' "${separator}" \\
                "$(basename "${vm}")" "$(cat "${vm}")"
            separator=", "
        done
        printf ']\\n' ;;
    create)
        [ "$3" = --from-ipsw ] && [ "$5" = --disk-size ] || exit 97
        [ -z "${FAKE_TART_CREATE_FAIL:-}" ] || { echo "create failed" >&2; exit 1; }
        [ -f "$4" ] && ! [ -e "${FAKE_VMS}/$2" ] || exit 1
        echo stopped >"${FAKE_VMS}/$2" ;;
    clone)
        [ -z "${FAKE_TART_CLONE_FAIL:-}" ] || { echo "clone failed" >&2; exit 1; }
        [ -e "${FAKE_VMS}/$2" ] || exit 1
        echo stopped >"${FAKE_VMS}/$3" ;;
    run)
        [ "$2" = --no-audio ] || { echo "started without --no-audio" >&2; exit 98; }
        shift
        [ -z "${FAKE_TART_RUN_FAIL:-}" ] || { echo "the VM failed to boot" >&2; exit 1; }
        # The first FAKE_TART_RUN_VZ_FAILS starts fail as the real one did on 2026-12-26.
        started=$(($(cat "${FAKE_VMS}.runs" 2>/dev/null || echo 0) + 1))
        echo "${started}" >"${FAKE_VMS}.runs"
        if [ "${started}" -le "${FAKE_TART_RUN_VZ_FAILS:-0}" ]; then
            printf 'Error Domain=VZErrorDomain Code=%s "%s"\n' "${FAKE_TART_RUN_VZ_CODE:-1}" \
                "The virtual machine failed to start." >&2
            echo 'UserInfo={NSLocalizedFailure=Internal Virtualization error.}' >&2
            exit 1
        fi
        echo running >"${FAKE_VMS}/$2" ;;
    delete)
        [ -e "${FAKE_VMS}/$2" ] || exit 1
        rm "${FAKE_VMS}/$2" ;;
    ip)
        [ -z "${FAKE_TART_NO_IP:-}" ] || exit 1
        [ "$(cat "${FAKE_VMS}/$2")" = running ] || exit 1
        echo "${FAKE_IP}" ;;
    *) exit 97 ;;
esac
""",
    "nc": 'exit "${FAKE_NC_EXIT:-0}"\n',
    # shot's capture: -x -o -l <window> <file>, writing a stand-in PNG unless told to fail.
    "screencapture": """[ "$1 $2 $3" = "-x -o -l" ] || exit 97
[ -z "${FAKE_CAPTURE_FAIL:-}" ] || exit 1
printf 'PNG' >"$5"
""",
    "scutil": '[ "$*" = "--dns" ] || exit 97\ncat "${FAKE_SCUTIL}"\n',
    # df -Pk's header and one volume, whose available KiB are FAKE_DF_AVAIL_KB.
    "df": """[ "$1" = -Pk ] || exit 97
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/disk3s5 482000000 380000000 ${FAKE_DF_AVAIL_KB:-100000000} 86% /System/Volumes/Data"
""",
    # The host's curl asks only for releases/latest.json.
    "curl": """[ -z "${FAKE_CURL_FAIL:-}" ] || exit 22
case "$*" in *"/releases/latest.json") printf '%s\\n' "${FAKE_LATEST}" ;; *) exit 97 ;; esac
""",
    # The remote command is the arguments after the login, joined with spaces as ssh joins them.
    # Every call but the key's records what it was handed on its input, which must be the password
    # for sudo's and nothing for any other: the Return prompt's answer is the script's.
    "ssh": """remote=""
identity=""
previous=""
after_login=""
for argument; do
    if [ -n "${after_login}" ]; then
        remote="${remote:+${remote} }${argument}"
    elif [[ "${argument}" == *@"${FAKE_IP}" ]]; then
        after_login=1
    fi
    [ "${previous}" != -i ] || identity="${argument}"
    previous="${argument}"
done
stopped_with() {
    [ "$1" -ne 255 ] || echo "ssh: connect to host ${FAKE_IP} port 22: No route to host" >&2
    exit "$1"
}
if [[ "${remote}" == *authorized_keys* ]]; then
    [ "${SSH_ASKPASS_REQUIRE:-}" = force ] || exit 96
    echo "askpass $("${SSH_ASKPASS}")" >>"${FAKE_LOG}"
    [ "${FAKE_SSH_KEY_EXIT:-0}" = 0 ] || stopped_with "${FAKE_SSH_KEY_EXIT}"
    cd "${FAKE_VM_HOME}" && exec /bin/bash -c "${remote}"
fi
cat >>"${FAKE_SSH_INPUT}"
case "${remote}" in
    true)
        [ -z "${FAKE_SSH_LOGIN_EXIT:-}" ] || stopped_with "${FAKE_SSH_LOGIN_EXIT}"
        if [ -n "${FAKE_SSH_LOGIN_FAIL_ONCE:-}" ] && ! [ -e "${FAKE_VM_HOME}/failed-once" ]; then
            touch "${FAKE_VM_HOME}/failed-once"
        elif grep -qxF "$(cat "${identity}.pub")" "${FAKE_VM_HOME}/.ssh/authorized_keys" 2>/dev/null
        then
            exit 0
        fi
        echo "${FAKE_IP}: Permission denied (publickey)." >&2
        exit 255 ;;
    "networksetup -listallnetworkservices")
        echo 'An asterisk (*) denotes that a network service is disabled.'
        printf '*Wi-Fi\\nEthernet\\n' ;;
    *"networksetup -setdnsservers"*) stopped_with "${FAKE_SSH_DNS_EXIT:-0}" ;;
    *NOPASSWD*) stopped_with "${FAKE_SSH_SUDO_EXIT:-0}" ;;
    *"pmset -a sleep 0"*) stopped_with "${FAKE_SSH_SETTINGS_EXIT:-0}" ;;
    "spctl --status 2>&1") echo "${FAKE_SPCTL_STATUS:-assessments enabled}" ;;
    *"ditto -xk"*)
        [ "${FAKE_SSH_DOWNLOAD_EXIT:-0}" = 0 ] || stopped_with "${FAKE_SSH_DOWNLOAD_EXIT}"
        echo /tmp/tmp.fixture ;;
    *"curl -sSI"*) stopped_with "${FAKE_SSH_DNS_CHECK_EXIT:-0}" ;;
    *"spctl --assess"*) printf '%s\\n' "${FAKE_VERDICT}"; exit 3 ;;
    "rm -rf "*) ;;
    *"shutdown -h now"*)
        if [ -z "${FAKE_SSH_NO_SHUTDOWN:-}" ]; then
            for vm in "${FAKE_VMS}"/*; do
                [ "$(cat "${vm}")" != running ] || echo stopped >"${vm}"
            done
        fi
        exit 255 ;;
    "open /Applications/Downtimer.app") stopped_with "${FAKE_SSH_OPEN_EXIT:-0}" ;;
    *"log show"*)
        [ "${FAKE_SSH_LOG_EXIT:-0}" = 0 ] || stopped_with "${FAKE_SSH_LOG_EXIT}"
        cat "${FAKE_LOG_LINES}" ;;
    *PlistBuddy*) printf '== installed CFBundleVersion\\n20261226.0149\\n' ;;
    # The ssh subcommand's own commands: one with an exit status of its choosing, and none at all.
    "sw_vers -productVersion") echo 27.3.1; exit "${FAKE_SSH_COMMAND_EXIT:-0}" ;;
    "") echo "a login shell" ;;
    *) exit 97 ;;
esac
""",
}


def write_executable(path: str, text: str) -> None:
    with open(path, "w") as handle:
        handle.write(text)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


class VMFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = os.path.realpath(tempfile.mkdtemp(prefix="clean-mac-vm-test."))
        self.addCleanup(shutil.rmtree, self.directory)
        self.fakes = os.path.join(self.directory, "fakes")
        self.vms = os.path.join(self.directory, "vms")
        os.makedirs(self.fakes)
        os.makedirs(self.vms)
        for name, body in FAKES.items():
            write_executable(os.path.join(self.fakes, name), FAKE_HEADER + body)
        self.log = os.path.join(self.directory, "calls.log")
        self.ssh_input = os.path.join(self.directory, "ssh-input")
        self.vm_home = os.path.join(self.directory, "vm-home")
        os.makedirs(self.vm_home)
        self.authorized_keys = os.path.join(self.vm_home, ".ssh", "authorized_keys")
        self.state = os.path.join(self.directory, "state")
        self.public_key = os.path.join(self.state, "vm_ed25519.pub")
        self.scutil = os.path.join(self.directory, "scutil-dns")
        self.write(self.scutil, SCUTIL_DNS)
        self.python = os.path.join(self.directory, "python")
        write_executable(self.python, FAKE_PYTHON)
        self.log_lines = os.path.join(self.directory, "log-lines")
        self.write(self.log_lines, LOG_LINES)
        self.ipsws = os.path.join(self.directory, "ipsws")
        os.makedirs(self.ipsws)
        for name in (
            "UniversalMac_26.7_25H20_Restore.ipsw",
            "UniversalMac_27.3_26C62_Restore.ipsw",
        ):
            self.add_ipsw(name)
        self.add_ipsw(NEWEST_IPSW, info_size=len(NEWEST_IPSW))
        # Neither is an IPSW name base reads.
        self.add_ipsw("UniversalMac_99_Restore.ipsw")
        self.add_ipsw("notes.txt")

    def write(self, path: str, text: str) -> None:
        with open(path, "w") as handle:
            handle.write(text)

    def add_ipsw(self, name: str, info_size: int = -1) -> str:
        """An IPSW whose content is its name, with AutoPkg's .info.json when info_size is given."""
        path = os.path.join(self.ipsws, name)
        self.write(path, name)
        if info_size >= 0:
            self.write(path + ".info.json", '{"file_size": %d}' % info_size)
        return path

    def add_vm(self, name: str, state: str) -> None:
        self.write(os.path.join(self.vms, name), state + "\n")

    def vm_state(self, name: str) -> str:
        with open(os.path.join(self.vms, name)) as handle:
            return handle.read().strip()

    def run_script(self, *arguments: str, stdin: str = "", **settings: str) -> Tuple[int, str]:
        environment = {
            "PATH": self.fakes + ":/usr/bin:/bin",
            "HOME": self.directory,
            "TMPDIR": self.directory,
            "VM_STATE_DIR": self.state,
            "VM_IPSW_DIR": self.ipsws,
            "VM_TIME_ZONE": "Asia/Tokyo",
            # Ten seconds at most. A wait ends at its first good answer, so this costs a passing
            # test nothing, and a slow start of the fake tart run does not use the looks up.
            "VM_WAIT_TRIES": "200",
            "VM_POLL_SECONDS": "0.05",
            "VM_START_RETRY_SECONDS": "0",
            "FAKE_LOG": self.log,
            "FAKE_VMS": self.vms,
            "FAKE_IP": VM_IP,
            "FAKE_SCUTIL": self.scutil,
            "FAKE_LATEST": LATEST,
            "FAKE_VERDICT": ACCEPTED,
            "FAKE_SSH_INPUT": self.ssh_input,
            "FAKE_VM_HOME": self.vm_home,
            "FAKE_LOG_LINES": self.log_lines,
            "VM_PYTHON": self.python,
            "FAKE_WINDOW": "4242",
        }
        environment.update(settings)
        finished = subprocess.run(
            [BASH, SCRIPT, *arguments],
            env=environment,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        return finished.returncode, finished.stdout + finished.stderr

    def calls(self, name: str) -> List[str]:
        if not os.path.exists(self.log):
            return []
        with open(self.log) as handle:
            return [line.rstrip("\n") for line in handle if line.startswith(name + " ")]

    def askpass_count(self) -> int:
        if not os.path.exists(self.log):
            return 0
        with open(self.log) as handle:
            return handle.read().count("askpass downtimer-test-vm\n")

    def authorized_lines(self) -> List[str]:
        with open(self.authorized_keys) as handle:
            return handle.read().splitlines()

    def public_key_line(self) -> str:
        with open(self.public_key) as handle:
            return handle.read().strip()

    def assert_every_ssh_call_skips_the_agent(self) -> None:
        private_key = os.path.join(self.state, "vm_ed25519")
        calls = self.calls("ssh")
        self.assertTrue(calls)
        for call in calls:
            self.assertIn("-o IdentityAgent=none", call)
            self.assertIn("-o IdentitiesOnly=yes", call)
            self.assertIn("-i " + private_key, call)

    def assert_fatal(self, result: Tuple[int, str], code: int, phrase: str) -> None:
        status, output = result
        self.assertEqual(status, code, output)
        self.assertIn("FATAL (exit {}): ".format(code), output)
        self.assertIn(phrase, output)


class Arguments(VMFixture):
    def test_help_prints_the_usage_and_runs_nothing(self) -> None:
        status, output = self.run_script("--help")
        self.assertEqual(status, 0, output)
        self.assertIn("usage: tools/clean_mac_vm.sh", output)
        self.assertEqual(self.calls("tart"), [])

    def test_a_wrong_argument_count_name_url_or_setting_is_a_usage_error(self) -> None:
        for arguments in (
            (),
            ("frobnicate",),
            ("prepare",),
            ("base", "a.ipsw", "extra"),
            ("new",),
            ("timeline", "a", "b"),
            ("new", "../escape"),
            ("install", "vm", "http://example.invalid/Downtimer.zip"),
            ("install", "vm", "https://example.invalid/Downtimer.zip?x=1"),
            ("install", "vm", "https://example.invalid/$(reboot).zip"),
            ("ssh",),
            ("shot", "vm"),
            ("shot", "vm", "capture.jpg"),
            ("shot", "vm", "a.png", "extra"),
        ):
            with self.subTest(arguments=arguments):
                status, output = self.run_script(*arguments)
                self.assertEqual(status, 64, output)
        for setting, value in (
            ("VM_USER", "Admin User"),
            ("VM_PASSWORD", "a,b-and-long-enough"),
            ("VM_PASSWORD", "admin"),
            ("VM_DISK_GB", "0"),
            ("VM_MIN_FREE_GB", "lots"),
        ):
            with self.subTest(setting=setting):
                status, output = self.run_script("base", **{setting: value})
                self.assertEqual(status, 64, output)
        self.assertEqual(self.calls("tart"), [])


class Base(VMFixture):
    def test_base_makes_the_newest_ipsws_base_and_leaves_it_stopped(self) -> None:
        status, output = self.run_script("base")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.vm_state(NEWEST_BASE), "stopped")
        ipsw = os.path.join(self.ipsws, NEWEST_IPSW)
        tart = self.calls("tart")
        self.assertIn(
            "tart create {} --from-ipsw {} --disk-size 50".format(NEWEST_BASE, ipsw), tart
        )
        # The first start provisions the account, automatic login and Remote Login.
        self.assertEqual(
            [call for call in tart if call.startswith("tart run ")],
            ["tart run --no-audio {} {}".format(NEWEST_BASE, PROVISIONING)],
        )
        self.assertEqual(self.calls("df"), ["df -Pk " + self.directory])
        self.assertIn("102 GB free, 50 GB needed", output)
        self.assertNotIn("Setup Assistant", output)
        self.assertIn("Gatekeeper accepts Downtimer-0.1.0-20261226.0149.zip", output)
        # The script made its own key pair, and the password put its public half in the VM once.
        self.assertTrue(self.public_key_line().endswith(" downtimer-clean-mac-vm"))
        self.assertEqual(self.askpass_count(), 1)
        self.assertEqual(self.authorized_lines(), [self.public_key_line()])
        self.assert_every_ssh_call_skips_the_agent()
        ssh_calls = self.calls("ssh")
        remotes = " | ".join(ssh_calls)
        # sudo's inner command is quoted with %q, and the settings are one remote of many lines.
        self.assertIn("NOPASSWD:\\ ALL", remotes)
        self.assertIn("EDITOR=tee\\ /usr/sbin/visudo\\ /etc/sudoers.d/admin-nopasswd", remotes)
        with open(self.log) as handle:
            log = handle.read()
        self.assertIn("\nsudo -n pmset -a sleep 0 displaysleep 0 disksleep 0\n", log)
        self.assertIn("AppleCurrentKeyboardLayoutInputSourceID -string com.apple.keylayout.US", log)
        self.assertIn("\nsudo -n ln -sf /var/db/timezone/zoneinfo/Asia/Tokyo /etc/localtime", log)
        self.assertNotIn("mdutil", log)
        # DNS comes from resolver #1 of the fake scutil, without loopback or link-local servers.
        self.assertIn("-setdnsservers Ethernet 192.0.2.53 198.51.100.53", remotes)
        for server in ("127.0.0.1", "fe80::1", "203.0.113"):
            self.assertNotIn(server, remotes)
        self.assertIn("spctl --status", remotes)
        self.assertNotIn("--global-enable", remotes)
        self.assertIn("curl -sSI https://upd8s.downtimer.jp.net/index.xml", remotes)
        self.assertIn(LATEST_URL, remotes)
        self.assertIn("rm -rf /tmp/tmp.fixture", remotes)
        # Every ssh call uses the VM's own known_hosts file, and the operator's is never written.
        known_hosts = os.path.join(self.state, NEWEST_BASE + ".known_hosts")
        for call in ssh_calls:
            self.assertIn("UserKnownHostsFile=" + known_hosts, call)
            self.assertIn("StrictHostKeyChecking=accept-new", call)
        self.assertFalse(os.path.exists(os.path.join(self.directory, ".ssh")))
        # Only sudo's call read anything, the password, and no password is on a command line.
        with open(self.ssh_input) as handle:
            self.assertEqual(handle.read(), "downtimer-test-vm\n")
        self.assertNotIn("sudo -S downtimer-test-vm", remotes)
        # The scratch folder, with the askpass script, is gone.
        self.assertEqual([name for name in os.listdir(self.state) if name.startswith("run.")], [])

    def test_the_newest_ipsw_is_by_version_not_by_spelling(self) -> None:
        self.add_ipsw("UniversalMac_27.10_26Z1_Restore.ipsw")
        status, output = self.run_script("base")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.vm_state("macos-27.10-26Z1"), "stopped")

    def test_an_older_guest_named_on_the_command_line_waits_for_setup_assistant(self) -> None:
        ipsw = os.path.join(self.ipsws, "UniversalMac_26.7_25H20_Restore.ipsw")
        status, output = self.run_script("base", ipsw, stdin="\n")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.vm_state("macos-26.7-25H20"), "stopped")
        self.assertEqual(
            [call for call in self.calls("tart") if call.startswith("tart run ")],
            ["tart run --no-audio macos-26.7-25H20"],
        )
        for step in (
            "Sign In with Your Apple Account: Set Up Later, then Skip.",
            "Create a Mac Account: Full Name admin, Account Name admin, "
            "Password downtimer-test-vm.",
            "System Settings > General > Sharing: turn Remote Login on.",
            "Automatically log in as: admin, then the password.",
        ):
            self.assertIn(step, output)

    def test_an_existing_base_is_set_up_again_without_creating_or_provisioning(self) -> None:
        self.add_vm(NEWEST_BASE, "stopped")
        status, output = self.run_script("base")
        self.assertEqual(status, 0, output)
        tart = self.calls("tart")
        self.assertEqual([call for call in tart if " create " in call], [])
        self.assertEqual(
            [call for call in tart if call.startswith("tart run ")],
            ["tart run --no-audio " + NEWEST_BASE],
        )
        self.assertEqual(self.calls("df"), [])
        self.add_vm(NEWEST_BASE, "running")
        os.remove(self.log)
        status, output = self.run_script("base")
        self.assertEqual(status, 0, output)
        self.assertEqual([call for call in self.calls("tart") if call.startswith("tart run ")], [])

    def test_vm_dns_overrides_the_hosts_resolvers(self) -> None:
        status, output = self.run_script("base", VM_DNS=" 1.1.1.1   1.0.0.1 ")
        self.assertEqual(status, 0, output)
        self.assertIn("-setdnsservers Ethernet 1.1.1.1 1.0.0.1", " | ".join(self.calls("ssh")))
        self.assertEqual(self.calls("scutil"), [])

    def test_missing_tools_stop_with_exit_1(self) -> None:
        os.remove(os.path.join(self.fakes, "tart"))
        self.assert_fatal(self.run_script("base"), 1, "tart is not on PATH")

    def test_a_state_folder_that_cannot_be_made_stops_with_exit_2(self) -> None:
        blocker = os.path.join(self.directory, "a-file")
        self.write(blocker, "")
        result = self.run_script("base", VM_STATE_DIR=os.path.join(blocker, "state"))
        self.assert_fatal(result, 2, "could not be made")

    def test_a_key_pair_that_cannot_be_made_stops_with_exit_3(self) -> None:
        write_executable(os.path.join(self.fakes, "ssh-keygen"), "#!/bin/bash\nexit 1\n")
        self.assert_fatal(self.run_script("base"), 3, "ssh-keygen could not make")
        self.assertEqual(self.calls("tart"), [])

    def test_no_ipsw_a_misnamed_one_or_an_unfinished_one_stops_with_exit_4(self) -> None:
        empty = os.path.join(self.directory, "empty")
        os.makedirs(empty)
        self.assert_fatal(self.run_script("base", VM_IPSW_DIR=empty), 4, "autopkg run")
        self.assert_fatal(self.run_script("base", os.path.join(empty, "x.ipsw")), 4, "not a file")
        misnamed = self.add_ipsw("macOS.ipsw")
        self.assert_fatal(self.run_script("base", misnamed), 4, "is not named UniversalMac_")
        self.add_ipsw(NEWEST_IPSW, info_size=25731481818)
        self.assert_fatal(self.run_script("base"), 4, "its download did not finish")
        self.assertEqual([call for call in self.calls("tart") if " create " in call], [])

    def test_too_little_free_space_stops_with_exit_5_before_creating(self) -> None:
        result = self.run_script("base", FAKE_DF_AVAIL_KB="40000000")
        self.assert_fatal(result, 5, "40 GB is free")
        self.assertEqual([call for call in self.calls("tart") if " create " in call], [])
        status, output = self.run_script("base", FAKE_DF_AVAIL_KB="40000000", VM_MIN_FREE_GB="30")
        self.assertEqual(status, 0, output)

    def test_a_failed_create_stops_with_exit_6(self) -> None:
        self.assert_fatal(self.run_script("base", FAKE_TART_CREATE_FAIL="1"), 6, "tart create")

    def test_a_base_that_does_not_start_stops_with_exit_10_and_is_kept(self) -> None:
        result = self.run_script("base", FAKE_TART_RUN_FAIL="1")
        self.assert_fatal(result, 10, "the VM failed to boot")
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(len(runs), 1, "a failure that is not VZErrorDomain is not retried")
        self.setUp()
        result = self.run_script("base", FAKE_TART_RUN_VZ_FAILS="2")
        self.assert_fatal(result, 10, "Internal Virtualization error.")
        self.assertEqual([call for call in self.calls("tart") if " delete " in call], [])
        self.setUp()
        result = self.run_script("base", FAKE_TART_RUN_VZ_FAILS="2", FAKE_TART_RUN_VZ_CODE="40003")
        self.assert_fatal(result, 10, "Code=40003")
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(len(runs), 1, "a provisioning refusal is not retried")
        self.assertEqual(self.vm_state(NEWEST_BASE), "stopped")

    def test_base_starts_once_more_after_a_virtualization_error(self) -> None:
        status, output = self.run_script("base", FAKE_TART_RUN_VZ_FAILS="1")
        self.assertEqual(status, 0, output)
        self.assertIn("starting it once more", output)
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(runs, ["tart run --no-audio {} {}".format(NEWEST_BASE, PROVISIONING)] * 2)

    def test_anything_but_return_at_setup_assistant_stops_with_exit_11(self) -> None:
        ipsw = os.path.join(self.ipsws, "UniversalMac_26.7_25H20_Restore.ipsw")
        for answer in ("no\n", " \n", ""):
            with self.subTest(answer=answer):
                self.setUp()
                result = self.run_script("base", ipsw, stdin=answer)
                self.assert_fatal(result, 11, "still running")
                self.assertEqual(self.calls("ssh"), [])

    def test_no_address_stops_with_exit_12(self) -> None:
        self.assert_fatal(
            self.run_script("base", FAKE_TART_NO_IP="1", **SHORT_WAITS), 12, "gave no address"
        )

    def test_no_ssh_port_stops_with_exit_13_and_names_local_network(self) -> None:
        result = self.run_script("base", FAKE_NC_EXIT="1", **SHORT_WAITS)
        self.assert_fatal(result, 13, "Local Network permission")
        self.assertEqual(len(self.calls("nc")), int(SHORT_WAITS["VM_WAIT_TRIES"]))

    def test_a_key_that_cannot_be_installed_stops_with_exit_14(self) -> None:
        result = self.run_script("base", FAKE_SSH_KEY_EXIT="255")
        self.assert_fatal(result, 14, "No route to host")
        self.assertIn("Local Network permission", result[1])

    def test_a_key_refused_after_the_password_installed_it_stops_with_exit_15(self) -> None:
        result = self.run_script("base", FAKE_SSH_LOGIN_EXIT="1")
        self.assert_fatal(result, 15, "after the key was installed")
        self.assertNotIn("Local Network", result[1])
        self.assertEqual(self.askpass_count(), 1)
        self.assertEqual(len([call for call in self.calls("ssh") if call.endswith(" true")]), 2)

    def test_sudo_that_cannot_be_set_up_stops_with_exit_16(self) -> None:
        self.assert_fatal(self.run_script("base", FAKE_SSH_SUDO_EXIT="1"), 16, "passwordless sudo")

    def test_settings_that_fail_stop_with_exit_17(self) -> None:
        result = self.run_script("base", FAKE_SSH_SETTINGS_EXIT="1")
        self.assert_fatal(result, 17, "time zone setting failed")

    def test_no_dns_server_or_a_failed_setting_stops_with_exit_18(self) -> None:
        self.write(self.scutil, "DNS configuration\n\nresolver #1\n  nameserver[0] : 127.0.0.1\n")
        self.assert_fatal(self.run_script("base"), 18, "set VM_DNS")
        self.setUp()
        self.assert_fatal(self.run_script("base", FAKE_SSH_DNS_EXIT="1"), 18, "setdnsservers")

    def test_gatekeeper_off_stops_with_exit_19(self) -> None:
        result = self.run_script("base", FAKE_SPCTL_STATUS="assessments disabled")
        self.assert_fatal(result, 19, "says 'assessments disabled'")
        self.assertEqual(self.calls("curl"), [])

    def test_dns_that_does_not_resolve_stops_with_exit_20(self) -> None:
        result = self.run_script("base", FAKE_SSH_DNS_CHECK_EXIT="6")
        self.assert_fatal(result, 20, "DNS or network")

    def test_a_missing_or_wrong_pointer_stops_with_exit_21(self) -> None:
        self.assert_fatal(self.run_script("base", FAKE_CURL_FAIL="1"), 21, "fetched")
        self.setUp()
        result = self.run_script("base", FAKE_LATEST='{"zip": "/../x.zip"}')
        self.assert_fatal(result, 21, "names no zip")

    def test_a_failed_download_stops_with_exit_22(self) -> None:
        result = self.run_script("base", FAKE_SSH_DOWNLOAD_EXIT="22")
        self.assert_fatal(result, 22, "could not download")

    def test_a_rejected_build_stops_with_exit_23(self) -> None:
        result = self.run_script("base", FAKE_VERDICT=REJECTED)
        self.assert_fatal(result, 23, "did not accept")
        self.assertIn("rejected", result[1])

    def test_a_vm_that_does_not_stop_stops_with_exit_24(self) -> None:
        result = self.run_script("base", FAKE_SSH_NO_SHUTDOWN="1")
        self.assert_fatal(result, 24, "was not stopped")


class NewInstallTimeline(VMFixture):
    def setUp(self) -> None:
        super().setUp()
        self.add_vm(NEWEST_BASE, "stopped")

    def test_new_clones_the_newest_base_starts_and_prints_the_ssh_command(self) -> None:
        for older in ("macos-27.3-26C62", "macos-26.7-25H20", "golden-gate-prepped"):
            self.add_vm(older, "stopped")
        status, output = self.run_script("new", "test-1")
        self.assertEqual(status, 0, output)
        self.assertIn("tart clone {} test-1".format(NEWEST_BASE), self.calls("tart"))
        self.assertEqual(self.vm_state("test-1"), "running")
        known_hosts = os.path.join(self.state, "test-1.known_hosts")
        printed = [line for line in output.splitlines() if line.startswith("ssh ")]
        self.assertEqual(len(printed), 1, output)
        self.assertIn("UserKnownHostsFile=" + known_hosts, printed[0])
        self.assertTrue(printed[0].endswith("admin@" + VM_IP), printed[0])
        self.assertIn("-o IdentityAgent=none", printed[0])
        self.assertIn("-o IdentitiesOnly=yes", printed[0])
        self.assertIn("-i " + os.path.join(self.state, "vm_ed25519"), printed[0])
        self.assertEqual(self.calls("scutil"), [])
        # The clone's base lists no key of this script's, so the password installed it.
        self.assertEqual(self.askpass_count(), 1)
        self.assertEqual(self.authorized_lines(), [self.public_key_line()])
        self.assert_every_ssh_call_skips_the_agent()

    def test_vm_base_overrides_the_newest_base(self) -> None:
        self.add_vm("macos-27.10-26Z1", "stopped")
        self.add_vm("my-base", "stopped")
        status, output = self.run_script("new", "test-1", VM_BASE="my-base")
        self.assertEqual(status, 0, output)
        self.assertIn("tart clone my-base test-1", self.calls("tart"))
        status, output = self.run_script("new", "test-2")
        self.assertEqual(status, 0, output)
        self.assertIn("tart clone macos-27.10-26Z1 test-2", self.calls("tart"))

    def test_a_virtualization_error_on_the_first_start_is_started_once_more(self) -> None:
        status, output = self.run_script("new", "test-1", FAKE_TART_RUN_VZ_FAILS="1")
        self.assertEqual(status, 0, output)
        self.assertIn("ended with a Virtualization framework error", output)
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(runs, ["tart run --no-audio test-1"] * 2)
        self.assertEqual(self.vm_state("test-1"), "running")
        self.assertEqual([call for call in self.calls("tart") if " delete " in call], [])

    def test_a_second_failed_start_deletes_the_clone_and_stops_with_exit_10(self) -> None:
        result = self.run_script("new", "test-1", FAKE_TART_RUN_VZ_FAILS="2")
        self.assert_fatal(result, 10, "Internal Virtualization error.")
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(len(runs), 2, result[1])
        self.assertIn("tart delete test-1", self.calls("tart"))
        self.assertFalse(os.path.exists(os.path.join(self.vms, "test-1")))
        self.assertEqual(self.vm_state(NEWEST_BASE), "stopped", "the base is kept")
        status, output = self.run_script("new", "test-1")
        self.assertEqual(status, 0, "the name is free again: " + output)

    def test_a_vm_that_takes_the_key_needs_no_password(self) -> None:
        self.run_script("new", "test-1")
        status, output = self.run_script("timeline", "test-1")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.askpass_count(), 1)

    def test_a_refused_key_is_installed_again_without_a_second_line(self) -> None:
        self.run_script("new", "test-1")
        status, output = self.run_script("install", "test-1", FAKE_SSH_LOGIN_FAIL_ONCE="1")
        self.assertEqual(status, 0, output)
        self.assertEqual(self.askpass_count(), 2)
        self.assertEqual(self.authorized_lines(), [self.public_key_line()])

    def test_a_cleared_state_folder_makes_a_new_key_that_heals_itself_in(self) -> None:
        self.run_script("new", "test-1")
        first_key = self.public_key_line()
        os.remove(self.public_key)
        status, output = self.run_script("install", "test-1")
        self.assertEqual(status, 0, output)
        self.assertNotEqual(self.public_key_line(), first_key)
        self.assertEqual(self.authorized_lines(), [first_key, self.public_key_line()])
        self.assertEqual(self.askpass_count(), 2)

    def test_new_refuses_no_base_a_missing_vm_base_a_taken_name_or_a_failed_clone(self) -> None:
        self.add_vm("test-1", "stopped")
        self.assert_fatal(self.run_script("new", "test-1"), 8, "already exists")
        self.assert_fatal(
            self.run_script("new", "test-2", VM_BASE="missing"), 7, "no VM named missing"
        )
        self.assert_fatal(
            self.run_script("new", "test-2", FAKE_TART_CLONE_FAIL="1"), 9, "tart clone"
        )
        os.remove(os.path.join(self.vms, NEWEST_BASE))
        self.assert_fatal(
            self.run_script("new", "test-2"), 7, "tools/clean_mac_vm.sh base makes one"
        )

    def test_install_defaults_to_the_build_latest_json_names(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("install", "test-1")
        self.assertEqual(status, 0, output)
        remotes = " | ".join(self.calls("ssh"))
        self.assertIn(LATEST_URL, remotes)
        self.assertIn("ditto -xk Downtimer-0.1.0-20261226.0149.zip /Applications", remotes)
        self.assertIn("spctl --assess -vv /Applications/Downtimer.app", remotes)
        self.assertIn("open /Applications/Downtimer.app", remotes)
        self.assertIn("source=Notarized Developer ID", output)

    def test_install_takes_another_zip_url(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("install", "test-1", OLD_URL)
        self.assertEqual(status, 0, output)
        self.assertIn(OLD_URL, " | ".join(self.calls("ssh")))
        self.assertEqual(self.calls("curl"), [])

    def test_install_starts_a_stopped_vm_and_waits_for_ssh(self) -> None:
        # Found on 2026-12-26: install on a stopped clone stopped with exit 25 and a tart run
        # command to paste, which new and base never ask for.
        self.add_vm("test-1", "stopped")
        status, output = self.run_script("install", "test-1")
        self.assertEqual(status, 0, output)
        runs = [call for call in self.calls("tart") if call.startswith("tart run ")]
        self.assertEqual(runs, ["tart run --no-audio test-1"])
        self.assertEqual(self.vm_state("test-1"), "running")
        self.assertIn("open /Applications/Downtimer.app", " | ".join(self.calls("ssh")))

    def test_install_starts_nothing_on_a_running_vm(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("install", "test-1")
        self.assertEqual(status, 0, output)
        self.assertEqual([call for call in self.calls("tart") if call.startswith("tart run ")], [])

    def test_install_of_a_vm_that_does_not_start_stops_with_exit_10_and_keeps_it(self) -> None:
        self.add_vm("test-1", "stopped")
        result = self.run_script("install", "test-1", FAKE_TART_RUN_VZ_FAILS="2")
        self.assert_fatal(result, 10, "Internal Virtualization error.")
        self.assertEqual([call for call in self.calls("tart") if " delete " in call], [])
        self.assertEqual(self.vm_state("test-1"), "stopped", "install never deletes a VM")

    def test_install_needs_ssh_on_the_started_vm_and_an_open_that_works(self) -> None:
        self.add_vm("test-1", "stopped")
        result = self.run_script("install", "test-1", FAKE_NC_EXIT="1", **SHORT_WAITS)
        self.assert_fatal(result, 13, "port 22")
        self.add_vm("test-1", "running")
        result = self.run_script("install", "test-1", FAKE_SSH_OPEN_EXIT="1")
        self.assert_fatal(result, 26, "open /Applications/Downtimer.app failed")

    def test_timeline_needs_a_running_vm(self) -> None:
        self.add_vm("test-1", "stopped")
        self.assert_fatal(self.run_script("timeline", "test-1"), 25, "is not running")
        self.assertEqual([call for call in self.calls("tart") if call.startswith("tart run ")], [])

    def test_timeline_prints_the_updater_lines_and_the_restart_time(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("timeline", "test-1")
        self.assertEqual(status, 0, output)
        self.assertIn("restart: 0.87s (pid 1213 -> pid 1317)", output)
        self.assertIn("is staged", output)
        self.assertNotIn("something else entirely", output)
        self.assertIn("20261226.0149", output)
        self.assertIn("sudo -n log show --last 6h --style compact", " | ".join(self.calls("ssh")))

    def test_timeline_without_a_restart_says_so(self) -> None:
        self.add_vm("test-1", "running")
        self.write(self.log_lines, LOG_LINES.splitlines()[0] + "\n")
        status, output = self.run_script("timeline", "test-1")
        self.assertEqual(status, 0, output)
        self.assertIn("restart: no restart to an update in these lines", output)

    def test_a_log_that_cannot_be_read_stops_with_exit_27(self) -> None:
        self.add_vm("test-1", "running")
        result = self.run_script("timeline", "test-1", FAKE_SSH_LOG_EXIT="1")
        self.assert_fatal(result, 27, "sudo log show failed")


class SshAndShot(VMFixture):
    def test_ssh_runs_the_command_with_the_scripts_key_and_exits_with_its_status(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("ssh", "test-1", "sw_vers", "-productVersion")
        self.assertEqual(status, 0, output)
        self.assertIn("27.3.1", output)
        # The key was refused once, so the password installed it, as every subcommand does.
        self.assertEqual(self.askpass_count(), 1)
        self.assert_every_ssh_call_skips_the_agent()
        last = self.calls("ssh")[-1]
        self.assertIn("-o BatchMode=yes", last)
        self.assertIn("UserKnownHostsFile=" + os.path.join(self.state, "test-1.known_hosts"), last)
        self.assertTrue(last.endswith("admin@{} sw_vers -productVersion".format(VM_IP)), last)
        self.assertEqual(self.calls("nc"), ["nc -z -G 3 {} 22".format(VM_IP)])
        self.assertEqual([call for call in self.calls("tart") if call.startswith("tart run ")], [])
        status, output = self.run_script(
            "ssh", "test-1", "sw_vers -productVersion", FAKE_SSH_COMMAND_EXIT="3"
        )
        self.assertEqual(status, 3, output)
        self.assertNotIn("FATAL", output)

    def test_ssh_without_a_command_opens_a_login_shell(self) -> None:
        self.add_vm("test-1", "running")
        status, output = self.run_script("ssh", "test-1")
        self.assertEqual(status, 0, output)
        self.assertIn("a login shell", output)
        self.assertTrue(self.calls("ssh")[-1].endswith(" admin@" + VM_IP))

    def test_ssh_needs_a_vm_that_exists_and_runs(self) -> None:
        self.assert_fatal(self.run_script("ssh", "test-1", "true"), 7, "no VM named test-1")
        self.add_vm("test-1", "stopped")
        self.assert_fatal(self.run_script("ssh", "test-1", "true"), 25, "is not running")
        self.assertEqual([call for call in self.calls("tart") if call.startswith("tart run ")], [])
        self.assertEqual(self.calls("ssh"), [])

    def test_shot_captures_the_vms_window_alone(self) -> None:
        self.add_vm("test-1", "running")
        capture = os.path.join(self.directory, "first-open.png")
        status, output = self.run_script("shot", "test-1", capture)
        self.assertEqual(status, 0, output)
        with open(capture) as handle:
            self.assertEqual(handle.read(), "PNG")
        self.assertEqual(self.calls("screencapture"), ["screencapture -x -o -l 4242 " + capture])
        python = self.calls("python")
        self.assertEqual(python, ["python -I {} test-1".format(WINDOW_HELPER)])
        # Nothing in the VM is reached for a capture.
        self.assertEqual(self.calls("ssh"), [])
        self.assertEqual(self.calls("nc"), [])

    def test_shot_needs_a_running_vm_python_a_window_and_a_capture(self) -> None:
        capture = os.path.join(self.directory, "shot.png")
        self.assert_fatal(self.run_script("shot", "test-1", capture), 7, "no VM named test-1")
        self.add_vm("test-1", "stopped")
        self.assert_fatal(self.run_script("shot", "test-1", capture), 25, "is not running")
        self.add_vm("test-1", "running")
        missing = os.path.join(self.directory, "no-python")
        result = self.run_script("shot", "test-1", capture, VM_PYTHON=missing)
        self.assert_fatal(result, 28, "MacAdmins Python")
        result = self.run_script("shot", "test-1", capture, FAKE_WINDOW="")
        self.assert_fatal(result, 29, "no Tart window is titled test-1")
        result = self.run_script("shot", "test-1", capture, FAKE_CAPTURE_FAIL="1")
        self.assert_fatal(result, 30, "screencapture of window 4242")
        self.assertFalse(os.path.exists(capture))


def load_window_helper() -> Any:
    spec = importlib.util.spec_from_file_location("vm_window", WINDOW_HELPER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class WindowHelper(unittest.TestCase):
    """tools/vm_window.py's choice among Quartz's window entries, without Quartz."""

    def setUp(self) -> None:
        self.helper = load_window_helper()

    def window(self, owner: str, name: str, layer: int, number: int) -> Mapping[str, Any]:
        entry: Dict[str, Any] = {
            "kCGWindowOwnerName": owner,
            "kCGWindowLayer": layer,
            "kCGWindowNumber": number,
        }
        if name:
            entry["kCGWindowName"] = name
        return entry

    def test_the_front_most_normal_tart_window_titled_with_the_vm_is_picked(self) -> None:
        windows = [
            self.window("Zed", "test-1", 0, 1),
            self.window("Tart", "test-1", 25, 2),
            self.window("Tart", "test-2", 0, 3),
            self.window("Tart", "test-1", 0, 4),
            self.window("Tart", "test-1", 0, 5),
        ]
        self.assertEqual(self.helper.pick_window(windows, "test-1"), 4)
        self.assertIsNone(self.helper.pick_window(windows, "test-3"))

    def test_the_reason_names_no_window_or_screen_recording(self) -> None:
        self.assertIn("--no-graphics", self.helper.why_not_found([], "test-1"))
        untitled = [self.window("Tart", "", 0, 1)]
        self.assertIn("Screen Recording", self.helper.why_not_found(untitled, "test-1"))
        titled = [self.window("Tart", "test-2", 0, 1)]
        self.assertEqual(
            self.helper.why_not_found(titled, "test-1"), "no Tart window is titled test-1"
        )

    def test_a_wrong_argument_count_exits_1_before_quartz(self) -> None:
        self.assertEqual(self.helper.main([]), 1)


class TheExitCodesClimb(unittest.TestCase):
    def test_the_exits_ascend_in_first_use_order_and_match_the_readme(self) -> None:
        with open(SCRIPT) as handle:
            script = handle.read()
        ladder = re.findall(r"^(EXIT_[A-Z_]+)=(\d+)$", script, re.M)
        codes = [int(code) for name, code in ladder if name != "EXIT_USAGE"]
        self.assertEqual(codes, list(range(1, len(codes) + 1)))
        self.assertEqual(re.findall(r"^[^#\n]*\bexit [1-9]\d*\b", script, re.M), [])
        references = re.findall(r'"\$\{(EXIT_[A-Z_]+)\}"', script)
        # The first appearance of each name, in file order.
        first_used = [
            name for index, name in enumerate(references) if name not in references[:index]
        ]
        declared = [name for name, code in ladder if name != "EXIT_USAGE"]
        self.assertEqual([name for name in first_used if name != "EXIT_USAGE"], declared)
        with open(os.path.join(REPO_ROOT, "docs", "build-and-delivery.md")) as handle:
            readme = handle.read()
        table = re.search(
            r"`tools/clean_mac_vm\.sh` exits:\n\n\| Code \| Meaning \|\n\| --- \| --- \|\n"
            r"((?:\|.*\n)+)",
            readme,
        )
        self.assertIsNotNone(table, "docs/build-and-delivery.md's clean_mac_vm.sh exit table moved")
        assert table is not None
        documented = [int(row) for row in re.findall(r"^\| (\d+) \|", table.group(1), re.M)]
        self.assertEqual(documented, codes)


if __name__ == "__main__":
    unittest.main()
